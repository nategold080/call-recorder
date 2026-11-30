"""Routing for live assist: which prep card does an utterance match, which vocab terms appear, is it a question.
Stdlib only. Contract: docs/LIVE_ASSIST.md, section "Routing".
"""
import abc
import re
import threading

ROUTE_TIMEOUT = 3.0
FAST_THRESHOLD = 0.9


def _get(o, k, default=None):
    return o.get(k, default) if isinstance(o, dict) else getattr(o, k, default)


# ---------------------------------------------------------------- words
_STOP = frozenset("""a an the and or but if so of to in on at for with from by as is are was were be been am do does did
have has had i you he she it we they me my your our their this that these those there here what who whom whose which when
where why how can could will would should shall may might not no yes just about into over than then also very really
like get got us them his her its up out any some more most""".split())


def stem(w):
    w = w.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ses", "xes", "ches", "shes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def words(text):
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", (text or "").lower().replace("’", "'"))


def content_words(text):
    return {stem(w) for w in words(text) if w not in _STOP}


# ---------------------------------------------------------------- Router interface
class Router(abc.ABC):
    """`route(utterance) -> list[card_id]`; `[]` means NONE.

    HaikuRouter is the first implementation. An `EmbedRouter` (local embeddings, no LLM round trip) is meant to slot in
    later: subclass Router, take the same `cards`, implement `route`, and the engine needs no change.
    """

    @abc.abstractmethod
    def route(self, utterance):
        ...


def _card_text(c):
    return " ".join([str(_get(c, "q", "") or "")] + [str(a) for a in (_get(c, "aliases") or [])])


def lexical_match(cards, utterance, threshold=0.8, min_words=2):
    """Ids of cards whose question (or an alias) has at least `threshold` of its content words in the utterance."""
    u = content_words(utterance)
    hits = []
    for c in cards:
        for phrase in [str(_get(c, "q", "") or "")] + [str(a) for a in (_get(c, "aliases") or [])]:
            cw = content_words(phrase)
            if cw and len(cw & u) / len(cw) >= threshold and len(cw & u) >= min_words:  # one shared word is never enough ("makes sense" ~ "How did you make this?")
                hits.append((len(cw & u) / len(cw), len(cw), _get(c, "id")))
                break
    hits.sort(key=lambda h: (-h[0], -h[1]))
    return [h[2] for h in hits]


class HaikuRouter(Router):
    """Cards (question AND answer) are preloaded into a warm session; the reply is one id or NONE.

    Prompt and catalog format are the benchmarked "full" setup (97.8% accuracy, 0% false show on 93 utterances,
    ~1 s p50). Q&A cards are numbered `1: Q: ... -> A: ...`; glossary items (kind "term") are `g_N: glossary term
    'X' -> definition`. Pass a session built with context `HaikuRouter.preload(cards)` (or omit `session` and one
    is created). A very strong lexical match (`fast`, default 0.9) skips the LLM; on an LLM error or no answer
    within `timeout` s the same strict lexical match (or []) is returned. There is no loose fallback: it only
    adds false shows.
    """

    SYSTEM = ("You route live-call utterances to cue cards. Reply with ONLY one card id or NONE. Cards are either "
              "Q&A cards or glossary cards (ids starting g_): show a glossary card when the speaker asks what that "
              "term means or says the bare term in a question. Show a card only if the speaker is asking (or "
              "starting to ask) exactly what the card answers; small talk, other questions and near-misses are "
              "NONE. Statements, thanks and pleasantries are NONE. If a Q&A card answers the question, give that Q&A card "
              "rather than a glossary card for a term the question merely mentions. "
              "Partial questions cut off mid-sentence count only if the intent is already unambiguous. "
              "No explanation.")

    def __init__(self, cards, session=None, timeout=ROUTE_TIMEOUT, fast=FAST_THRESHOLD):
        self.cards = list(cards)
        self.timeout, self.fast = timeout, fast
        self.ids = {self.label(i, c): _get(c, "id") for i, c in enumerate(self.cards)}
        if session is None:
            from .llm import ClaudeSession
            session = ClaudeSession("haiku", self.SYSTEM, self.preload(self.cards))
        self.session = session

    @staticmethod
    def label(i, c):
        """Q&A cards are numbered 1..n; glossary terms (kind "term") are g_N (the benchmark's glossary rule)."""
        return f"g_{i + 1}" if _get(c, "kind") == "term" else str(i + 1)

    @staticmethod
    def _one(s):
        return " ".join(str(s or "").split())

    @staticmethod
    def preload(cards):
        lines = []
        for i, c in enumerate(cards):
            lab, q, a = HaikuRouter.label(i, c), HaikuRouter._one(_get(c, "q")), HaikuRouter._one(_get(c, "a"))
            if _get(c, "kind") == "term":
                lines.append(f"{lab}: glossary term '{q}'" + (f" -> {a}" if a else ""))
            else:
                al = [HaikuRouter._one(x) for x in (_get(c, "aliases") or [])]
                lines.append(f"{lab}: Q: {q}" + (f" / {' / '.join(al)}" if al else "") + (f" -> A: {a}" if a else ""))
        return "CARDS (read once; reply only 'ok'):\n" + "\n".join(lines)

    def parse(self, reply):
        """First id in the reply wins (one id or NONE); unknown ids and NONE give []."""
        m = re.search(r"\bNONE\b|\bg_\d+\b|\b\d+\b", (reply or "").strip(), re.I)
        if not m:
            return []
        i = self.ids.get(m.group(0).lower())
        return [i] if i is not None else []

    def route(self, utterance):
        utterance = (utterance or "").strip()
        if not self.cards or not content_words(utterance):
            return []
        fast = lexical_match(self.cards, utterance, self.fast)
        if fast:
            return fast[:1]
        box, cancel = {}, threading.Event()

        def go():
            try:
                box["r"] = self.session.ask(f"Utterance: {utterance}", cancel=cancel, timeout=self.timeout + 2)
            except Exception:  # noqa: BLE001 (any LLM failure falls back to the strict lexical result, i.e. none)
                box["e"] = True
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(self.timeout)
        if t.is_alive() or "e" in box:
            cancel.set()
            return []
        return self.parse(box.get("r"))


class DecisionRouter(Router):
    """Routing through the decision layer (decide.py): one bounded choice over the card ids plus NONE. Same lexical
    fast path and fail-closed behaviour as HaikuRouter (an error or no choice is NONE)."""

    INSTRUCTIONS = ("Which cue card answers exactly what the speaker is asking (or starting to ask)? Glossary cards fit "
                    "when they ask what the term means or say the bare term in a question. If a Q&A card answers it, "
                    "prefer it over a glossary card. Small talk, statements, other questions and near-misses are NONE.")

    def __init__(self, cards, decider, fast=FAST_THRESHOLD):
        self.cards, self.decider, self.fast = list(cards), decider, fast
        self.options = {}
        for c in self.cards:
            q, a = HaikuRouter._one(_get(c, "q")), HaikuRouter._one(_get(c, "a"))
            if _get(c, "kind") == "term":
                self.options[_get(c, "id")] = f"glossary term '{q}'" + (f": {a}" if a else "")
            else:
                al = [HaikuRouter._one(x) for x in (_get(c, "aliases") or [])]
                self.options[_get(c, "id")] = f"Q: {q}" + (f" / {' / '.join(al)}" if al else "") + (f" -> A: {a}" if a else "")
        self.options["NONE"] = "No card: small talk, statements, other questions, near-misses, or too cut off to tell."

    def route(self, utterance):
        utterance = (utterance or "").strip()
        if not self.cards or not content_words(utterance):
            return []
        fast = lexical_match(self.cards, utterance, self.fast)
        if fast:
            return fast[:1]
        try:
            d = self.decider.decide(utterance, "", self.options, self.INSTRUCTIONS, purpose="route")
        except Exception:  # noqa: BLE001
            return []
        return [d.choice] if d.choice and d.choice != "NONE" else []

    def close(self):
        pass


# ---------------------------------------------------------------- terms
class TermSpotter:
    """`spot(text) -> [term_id]` in order of first appearance. Whole-word, case-insensitive, plural tolerant, hyphen and
    space interchangeable, on each term's `q` and `aliases`. Regexes are compiled once."""

    def __init__(self, terms):
        self.pats = []
        for t in terms:
            alts = []
            for phrase in [_get(t, "q", "")] + list(_get(t, "aliases") or []):
                p = self._pattern(str(phrase or ""))
                if p:
                    alts.append(p)
            if alts:
                self.pats.append((_get(t, "id"), re.compile(r"(?<![\w])(?:" + "|".join(alts) + r")(?![\w])", re.I)))

    @staticmethod
    def _word(w):
        w = w.lower()
        if len(w) > 3 and w.endswith("ies"):
            return re.escape(w[:-3]) + "(?:y|ies)"
        if len(w) > 2 and w.endswith("y") and w[-2] not in "aeiou":
            return re.escape(w[:-1]) + "(?:y|ies)"
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        return re.escape(w) + "(?:s|es)?"

    def _pattern(self, phrase):
        ws = re.findall(r"[^\W_]+", phrase)
        if not ws:
            return ""
        p = r"[\s\-]+".join(self._word(w) for w in ws)
        if len(ws) == 1 and ws[0].isalpha() and ws[0].isupper() and 3 <= len(ws[0]) <= 8:
            # an acronym the transcriber may spell out: "E-B-I-T-D-A", "E.B.I.T.D.A.", "E B I T D A"
            p += "|" + r"[\s.\-]+".join(re.escape(c) for c in ws[0].lower()) + r"\.?"
            if len(ws[0]) >= 5:  # ... or glues a short fragment of the preceding word onto the acronym
                p += "|" + r"[a-z]{1,2}" + re.escape(ws[0].lower()) + "s?"
        return p

    def spot(self, text):
        found = []
        for tid, rx in self.pats:
            m = rx.search(text or "")
            if m:
                found.append((m.start(), tid))
        return [tid for _, tid in sorted(found, key=lambda f: f[0])]


# ---------------------------------------------------------------- questions
_WH = frozenset("who whom whose what when where why how which".split())
_AUX = frozenset("""is are am was were do does did can could will would should shall may might isn't aren't wasn't
weren't don't doesn't didn't can't couldn't won't wouldn't shouldn't""".split())
_HAVE = frozenset("have has had haven't hasn't hadn't".split())
_PRON = frozenset("you we they i he she it there anyone anybody".split())
_LEAD = frozenset("so and but okay ok well um uh like right alright now then yeah and".split())
_PHRASES = ("tell me", "walk me through", "talk me through", "explain", "describe", "give me", "let's talk about",
            "i'd love to hear", "i would love to hear", "i'm curious", "curious about", "any thoughts", "thoughts on")


def _sentence_question(s):
    ws = words(s)
    while ws and ws[0] in _LEAD:
        ws = ws[1:]
    if not ws:
        return False
    w0, w1 = ws[0], ws[1] if len(ws) > 1 else ""
    if w0 in _WH:
        return True
    if w0 in _AUX:
        return w1 not in ("not", "n't")
    if w0 in _HAVE:
        return w1 in _PRON
    head = " ".join(ws)
    return any(head.startswith(p) for p in _PHRASES)


def is_question(text):
    """Heuristic, works on partial utterances ("how do you")."""
    t = (text or "").strip()
    if not t:
        return False
    if "?" in t:
        return True
    return any(_sentence_question(s) for s in re.split(r"[.!]+", t) if s.strip())


# ---------------------------------------------------------------- small talk
_GREET = frozenset("hey hi hello hiya yo so okay ok well um uh alright all right good morning afternoon evening again there".split())
_PERIOD = r"(?:week|weekend|day|morning|afternoon|evening|night|holiday|trip|flight|vacation|life|everything|things)"
_SMALL = tuple(re.compile(p) for p in (
    r"how(?: is|'s| was| has| have)? (?:your|ur|the|this) " + _PERIOD + r"(?: been| going| so far| treating you)*(?: today| lately| these days)?",
    r"how(?: is|'s)? (?:everything|everyone|life|it going|things)(?: going| with you)?(?: today| lately| these days)?",
    r"how(?: are|'re) (?:you|things|we|y'all)(?: doing| feeling| today| lately| these days| going)*",
    r"how have you been(?: lately| doing)?", r"how about you", r"what'?s up", r"what are you up to",
    r"(?:nice|good|great|pleasure) to (?:meet|see|talk to|hear from) you(?: too| again)?",
    r"can (?:you|y'all) (?:hear|see) (?:me|us|my screen)(?: okay| ok| alright| now)?",
    r"is (?:this|my (?:audio|mic|screen)) working",
    r"(?:thanks|thank you|cheers|bye|goodbye|see you|take care|have a (?:good|great|nice))[a-z ]*",
    r"are you there", r"you there", r"did you have a (?:good|great|nice) [a-z]+", r"are you (?:doing )?(?:well|okay|good)",
))


def is_small_talk(text):
    """Cheap local rule: pleasantries ("how's your week going?", "how are you", "can you hear me") are not questions
    anyone wants answered. Real questions about background, experience or opinion are NOT small talk."""
    ws = words(text)
    while ws and ws[0] in _GREET:
        ws = ws[1:]
    while ws and ws[-1] in _GREET:
        ws = ws[:-1]
    if not ws or len(ws) > 9:
        return False
    h = " ".join(ws)
    return any(rx.fullmatch(h) for rx in _SMALL)


# ---------------------------------------------------------------- fillers
class Fillers:
    DEFAULT = (
        "Good question, let me think about that for a second.",
        "Sure, give me a moment to pull that together.",
        "That's a fair thing to ask, let me think.",
        "Let me make sure I get that right.",
        "Hold on a second while I think that through.",
        "Okay, let me gather my thoughts on that.",
        "Right, let me think about the best way to put it.",
        "Interesting, give me just a moment.",
    )

    def __init__(self, phrases=None, decider=None):
        self.phrases = list(phrases) if phrases else list(self.DEFAULT)
        self.decider = decider          # decide.py decider: choose(context) asks it; pick() never blocks
        self._i = 0
        self._lock = threading.Lock()

    # Phrases that praise a question; they sound wrong after a statement (card-routing benchmark, 2026-10-23).
    PRAISE = re.compile(r"\b(good question|fair thing to ask|thanks for asking|great question)\b", re.I)

    def choose(self, context):
        """A decided filler for `context` (blocking, ~0.2 s with a decision model), or None. Call it off the engine
        lock; pick() is the instant local rotation."""
        if not self.decider or not context:
            return None
        from .decide import pick_filler
        p = pick_filler(self.decider, context, self.phrases)
        if p and self.PRAISE.search(p) and not is_question(context):
            return None
        return p

    def pick(self, context=None):
        """Rotate through the phrases. `context` (the question text) is the hook for a smarter pick later; for now a
        free local rule skips question-praising phrases when the context isn't a question."""
        with self._lock:
            skip_praise = context is not None and not is_question(context)
            for _ in range(len(self.phrases)):
                p = self.phrases[self._i % len(self.phrases)]
                self._i += 1
                if not (skip_praise and self.PRAISE.search(p)):
                    return p
            return p
