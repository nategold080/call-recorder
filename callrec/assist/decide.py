"""Decision layer for live assist: pick one option from a bounded set, fast. Stdlib only.
Contract: docs/LIVE_ASSIST.md, section "Decisions".

One interface, `decide(utterance, context, options, instructions="") -> Decision(choice, confidence, ms, provider)`,
used for (a) the utterance-type label that gates AUTO, (b) card/term routing, (c) the filler choice.

Providers (first one with a key wins when `assist_decider` is "auto": openai, openrouter, typesafe):
- "jev" via OpenRouter (OPENROUTER_API_KEY): POST https://openrouter.ai/api/alpha/decisions, model ~typesafe/jev-latest.
- "jev" via TypeSafe (TYPESAFE_API_KEY): POST https://api.typesafe.ai/v1/systemone, model jev-latest.
  Both take the Jev contract: {"model", "state", "questions": {name: {"type":"choice","instructions","criteria":
  {option: description}}}} -> {"answers": {name: {"type":"choice","choice","confidence","probabilities":{opt: p}}}}.
- "openai_decisions" (OPENAI_API_KEY): POST https://api.openai.com/v1/decisions, model gpt-6-luna. Luna contract:
  {"model","input","questions":[{"type":"choice","name","instructions","choices":[{"value","description"}]}]} ->
  {"answers":[{"type":"choice","name","choice","confidence","probabilities":[{"value","probability"}]}]}.
- synthetic example
  question shares the answer session).
Shapes from the OpenRouter Decisions reference, docs.typesafe.ai/api/system-one and the OpenAI decisions create
reference (2026-10-23). Keys come from the environment or ~/.config/call-recorder/keys.env (chmod 600), never the repo.
"""
import http.client
import json
import os
import re
import stat
import sys
import threading
import time
import urllib.parse
from collections import namedtuple

Decision = namedtuple("Decision", "choice confidence ms provider")

KEYS = {"openrouter": "OPENROUTER_API_KEY", "typesafe": "TYPESAFE_API_KEY", "openai": "OPENAI_API_KEY"}
ENDPOINTS = {
    "openrouter": ("https://openrouter.ai/api/alpha/decisions", "~typesafe/jev-latest", "jev"),
    "typesafe": ("https://api.typesafe.ai/v1/systemone", "jev-latest", "jev"),
    "openai": ("https://api.openai.com/v1/decisions", "gpt-6-luna", "luna"),
}
ORDER = ("openai", "openrouter", "typesafe")   # OpenAI Decisions is the default when its key is present
TIMEOUT = 2.0


class DecisionError(RuntimeError):
    pass


# ---------------------------------------------------------------- keys
def keys_path():
    from .. import core
    return os.path.join(os.path.dirname(core.cfg_path()), "keys.env")


def load_keys(path=None):
    """{ENV_NAME: value} from keys.env, overridden by the environment."""
    out = {}
    try:
        for ln in open(path or keys_path()):
            k, sep, v = ln.strip().partition("=")
            if sep and not k.startswith("#"):
                out[k.strip()] = v.strip().strip("'\"")
    except OSError:
        pass
    for env in KEYS.values():
        if os.environ.get(env):
            out[env] = os.environ[env]
    return out


def set_key(provider, value, path=None):
    if provider not in KEYS:
        raise ValueError(f"unknown provider {provider!r} (openrouter|typesafe|openai)")
    path = path or keys_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = []
    try:
        lines = [ln.rstrip("\n") for ln in open(path) if not ln.startswith(KEYS[provider] + "=")]
    except OSError:
        pass
    lines.append(f"{KEYS[provider]}={value.strip()}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def keys_main(argv):
    """callrec keys set openrouter|typesafe|openai [KEY]   (no KEY: read it from stdin, hidden on a terminal)
    callrec keys list"""
    a = list(argv)
    if a[:1] == ["set"] and len(a) >= 2:
        val = a[2] if len(a) > 2 else None
        if val is None:
            if sys.stdin.isatty():
                import getpass
                val = getpass.getpass(f"{KEYS.get(a[1], a[1])}: ")
            else:
                val = sys.stdin.readline()
        if not (val or "").strip():
            sys.exit("callrec keys: empty key")
        try:
            p = set_key(a[1], val)
        except ValueError as e:
            sys.exit(f"callrec keys: {e}")
        print(f"saved {KEYS[a[1]]} to {p} (mode 600)")
        return 0
    if a[:1] in (["list"], []):
        k = load_keys()
        for prov in ORDER:
            print(f"{prov:11s} {'set' if k.get(KEYS[prov]) else '-'}")
        return 0
    sys.exit("usage: callrec keys set openrouter|typesafe|openai [KEY] | list")


# ---------------------------------------------------------------- HTTP providers
def _http_transport(conns, lock):
    """Persistent HTTPS connection per host (keep-alive saves the TLS handshake on every decision)."""
    def send(url, headers, body, timeout):
        u = urllib.parse.urlsplit(url)
        for attempt in (0, 1):
            with lock:
                c = conns.pop(u.netloc, None)
            if c is None:
                c = http.client.HTTPSConnection(u.netloc, timeout=timeout)
            try:
                c.timeout = timeout
                if c.sock is not None:
                    c.sock.settimeout(timeout)
                c.request("POST", u.path, body=json.dumps(body), headers=headers)
                r = c.getresponse()
                data = r.read()
            except (OSError, http.client.HTTPException) as e:
                c.close()
                if attempt:
                    raise DecisionError(f"http: {e}")
                continue
            with lock:
                conns[u.netloc] = c
            if r.status >= 400:
                raise DecisionError(f"http {r.status}: {data[:200]!r}")
            try:
                return json.loads(data)
            except ValueError:
                raise DecisionError("bad json")
    return send


class HTTPDecider:
    """Jev (OpenRouter / TypeSafe) or OpenAI Decisions. `transport(url, headers, body, timeout) -> dict` is injectable
    (tests use the documented request/response shapes)."""

    def __init__(self, provider, key, model=None, url=None, transport=None, timeout=TIMEOUT):
        if provider not in ENDPOINTS:
            raise ValueError(provider)
        u, m, self.contract = ENDPOINTS[provider]
        self.provider, self.key, self.url, self.model = provider, key, url or u, model or m
        self.name = ("jev" if self.contract == "jev" else "openai_decisions") + f"@{provider}"
        self.timeout = timeout
        self._conns, self._clock = {}, threading.Lock()
        self.transport = transport or _http_transport(self._conns, self._clock)
        self.log = None
        self._fails, self._down_until = 0, 0.0   # network loss: skip HTTP (callers use the local rule) while backing off

    def body(self, utterance, context, options, instructions):
        state = (f"Context:\n{context}\n\n" if context else "") + f"Latest utterance: {utterance}"
        if self.contract == "jev":
            return {"model": self.model, "state": state,
                    "questions": {"pick": {"type": "choice", "instructions": instructions, "criteria": dict(options)}}}
        return {"model": self.model, "input": state,
                "questions": [{"type": "choice", "name": "pick", "instructions": instructions,
                               "choices": [{"value": k, "description": v or k} for k, v in options.items()]}]}

    @staticmethod
    def parse(resp):
        """-> (choice, confidence) from either contract; refusal or missing answer -> (None, 0.0)."""
        ans = (resp or {}).get("answers")
        a = None
        if isinstance(ans, dict):
            a = ans.get("pick") or next(iter(ans.values()), None)
        elif isinstance(ans, list):
            a = next((x for x in ans if isinstance(x, dict) and x.get("name") == "pick"), ans[0] if ans else None)
        if not isinstance(a, dict) or a.get("type") == "refusal" or a.get("choice") is None:
            return None, 0.0
        return str(a["choice"]), float(a.get("confidence") or 0.0)

    def decide(self, utterance, context, options, instructions="", purpose=""):
        t0 = time.time()
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        if time.time() < self._down_until:
            raise DecisionError("offline (backing off)")
        try:
            resp = self.transport(self.url, headers, self.body(utterance, context, options, instructions), self.timeout)
        except Exception:
            # Offline (DNS can block far longer than the socket timeout): after two failures in a row stop calling for
            # 5 s, doubling to 60 s; one request then probes. Labels, routing and fillers fall back meanwhile.
            self._fails += 1
            if self._fails >= 2:
                self._down_until = time.time() + min(60.0, 5.0 * 2 ** (self._fails - 2))
            raise
        self._fails, self._down_until = 0, 0.0
        choice, conf = self.parse(resp)
        if choice not in options:
            choice, conf = None, 0.0
        d = Decision(choice, conf, round((time.time() - t0) * 1000), self.name)
        _log(self, d, purpose)
        return d

    def warm(self):
        """Open the TLS connection now so the first real decision skips the handshake (also after a Mac wakes: the
        old connection is dead, and the backoff is forgotten)."""
        self._fails, self._down_until = 0, 0.0
        with self._clock:
            old = list(self._conns.values())
            self._conns.clear()
        for c in old:
            try:
                c.close()
            except Exception:
                pass

        def go():
            try:
                u = urllib.parse.urlsplit(self.url)
                c = http.client.HTTPSConnection(u.netloc, timeout=self.timeout)
                c.connect()
                with self._clock:
                    self._conns.setdefault(u.netloc, c)
            except Exception:
                pass
        threading.Thread(target=go, daemon=True).start()

    def close(self):
        pass


class HaikuDecider:
    """Fallback: a warm haiku session that answers with one option name. Its own session (separate from the answer
    synthetic example"""

    SYSTEM = ("You make one bounded decision about the latest thing said on a live call. Reply with exactly one of the "
              "option names given, nothing else.")

    def __init__(self, session=None, preload="", timeout=TIMEOUT + 1.0):
        if session is None:
            from .llm import ClaudeSession
            session = ClaudeSession("haiku", self.SYSTEM, preload or "Reply only 'ok'.")
        self.session, self.timeout, self.name, self.log = session, timeout, "haiku", None

    def decide(self, utterance, context, options, instructions="", purpose=""):
        t0 = time.time()
        opts = "\n".join(f"- {k}: {v}" if v else f"- {k}" for k, v in options.items())
        prompt = (f"{instructions}\nOptions:\n{opts}\n" + (f"Context:\n{context}\n" if context else "")
                  + f"Latest utterance: {utterance}\nReply with one option name only.")
        r = self.session.ask(prompt, timeout=self.timeout) or ""
        choice = None
        low = r.strip().lower()
        for k in sorted(options, key=len, reverse=True):
            if re.search(r"(?<![\w])" + re.escape(k.lower()) + r"(?![\w])", low):
                choice = k
                break
        d = Decision(choice, 1.0 if choice else 0.0, round((time.time() - t0) * 1000), self.name)
        _log(self, d, purpose)
        return d

    def warm(self):
        pass

    def close(self):
        try:
            self.session.close()
        except Exception:
            pass


def _log(dec, d, purpose):
    if dec.log:
        try:
            dec.log(purpose=purpose, provider=d.provider, ms=d.ms, choice=d.choice, confidence=round(d.confidence, 3))
        except Exception:
            pass


def make(cfg=None, keys=None, transport=None):
    """The configured HTTP decider, or None (callers then use their haiku path). cfg `assist_decider`:
    "auto" (default: first key found in openai, openrouter, typesafe), "jev", "openai_decisions" or "haiku"."""
    cfg = cfg or {}
    want = cfg.get("assist_decider") or "auto"
    if want == "haiku":
        return None
    keys = load_keys() if keys is None else keys
    order = {"jev": ("openrouter", "typesafe"), "openai_decisions": ("openai",)}.get(want, ORDER)
    for prov in order:
        k = keys.get(KEYS[prov])
        if k:
            return HTTPDecider(prov, k, transport=transport,
                               timeout=float(cfg.get("assist_decision_timeout", TIMEOUT)))
    return None


# ---------------------------------------------------------------- (a) utterance labels
LABELS = {
    "business_question_to_us": "The other party asks US a real question about the conversation's subject or about us in "
                               "relation to it: data, a price, a process, a timeline, terms, a concept to explain, who "
                               "we are, our age, team size, organization status, references, or why they should trust "
                               "us (a skeptical 'why would I...?' still counts).",
    "personal_question": "A question about the user's private life: hobbies, upbringing, school or college "
                         "('are you in college?'), feelings, tastes, plans. Age, team size, organization or trust "
                         "questions count as business_question_to_us.",
    "small_talk": "Pleasantries, greetings, how-are-you, weather, audio checks.",
    "statement_or_reaction": "A statement, remark, complaint or reaction (\"what? oh my god\", \"that's unacceptable\", "
                             "\"most of these lists are garbage\") that asks nothing of us, even if it ends in a question "
                             "mark.",
    "instruction_or_meta": "Talk about the call tool, the assistant, the screen or audio, or a command (\"run a command\", "
                           "\"open YouTube\", \"is it doing it?\").",
    "unclear": "Too fragmentary to tell.",
}
# synthetic example
# confidence 0.80-0.96; the one false "business" ("synthetic test line") had 0.34.
# synthetic example
# synthetic example
# counts only when the local rule agrees (it calls the latter personal).
BUSINESS_MIN_CONF = 0.5
BUSINESS_LOW_CONF = 0.35
LABEL_Q = "What kind of utterance is the latest thing the other party (Them) said on this call?"


def classifier_preload(context):
    return ("Labels:\n" + "\n".join(f"- {k}: {v}" for k, v in LABELS.items())
            + (f"\n\nThe call:\n{context[:1500]}" if context else "") + "\n\nReply only 'ok'.")


class Classifier:
    """label(text, recent=()) -> one of LABELS. Falls back to the local rule on any error or timeout."""

    def __init__(self, decider, context="", timeout=None, min_conf=BUSINESS_MIN_CONF):
        self.decider, self.context, self.timeout, self.min_conf = decider, context, timeout, min_conf

    def label(self, text, recent=()):
        ctx = "\n".join(recent[-3:])
        try:
            d = self.decider.decide(text, ctx, LABELS, LABEL_Q, purpose="label")
            if d.choice == "business_question_to_us" and d.confidence < self.min_conf:
                if d.confidence >= min(BUSINESS_LOW_CONF, self.min_conf) and local_label(text) == d.choice:
                    return d.choice                 # moderately sure and the local rule agrees
                return "unclear"                    # AUTO speaks only when the model is sure
            if d.choice in LABELS:
                return d.choice
        except Exception:
            pass
        return local_label(text)


_META = re.compile(r"\b(auto ?mode|assistant|the (app|panel|tool|chat|overlay|screen)|run (a|the) command|execute|"
                   r"terminal|open (a )?(browser|youtube|page)|clicked?|is it (actually )?(doing|working)|"
                   r"push.to.ask|hotkey)\b", re.I)
_PKW = (r"(life|future|feel|student|school|college|universit|grow(n|ing)? up|kid|hobb|family|weekend|week look|"
        r"free time|passion|dream|"
        r"personally|like being|quit your job|move in)")
_PERSONAL = re.compile(r"\b(you|your)\b.*\b" + _PKW + r"|\b" + _PKW + r"\b.*\b(you|your)\b|"
                       r"\b(got|get|brought|drew|draws) you (into|to)\b|\bmeaning of life\b|\babout yourself\b|"
                       r"\bwhere (did|do) you (grow|live|study|go to school)\b|\bwhat'?s it like (being|to be)\b", re.I)
_ASK = re.compile(r"\W*(?:(?:so|and|okay|ok|well|now)\W+)*(?:tell me|walk me through|talk me through|explain|describe|"
                  r"give me|i'?d love to hear|i'?m curious|curious about)\b", re.I)
_REACTION = re.compile(r"^\W*(what|huh|wait|no way|oh(?: my god)?|wow|really|seriously|come on)\s*[.!?,]", re.I)


def local_label(text):
    """Free rule used with no decider and as the fallback. Conservative: only clear business questions pass."""
    from . import route
    t = (text or "").strip()
    if not t:
        return "unclear"
    if route.is_small_talk(t):
        return "small_talk"
    if _META.search(t):
        return "instruction_or_meta"
    if not route.is_question(t):
        return "statement_or_reaction"
    if "?" not in t and not _ASK.match(t):      # "Which is kind of unacceptable." is a remark, not a question
        return "statement_or_reaction"
    if _REACTION.match(t) or len(route.words(t)) < 2:
        return "statement_or_reaction"
    if _PERSONAL.search(t):
        return "personal_question"
    q = [s for s in re.split(r"(?<=[.!?])\s+", t) if s.strip()]
    if q and not any(route.is_question(s) for s in q[-2:]):
        return "statement_or_reaction"
    return "business_question_to_us"


# ---------------------------------------------------------------- (c) filler choice
FILLER_Q = "Which stalling phrase fits best as a natural reply while the user thinks? Prefer neutral if unsure."


def pick_filler(decider, utterance, phrases, timeout_fallback=None):
    """Index-keyed decision over the filler phrases -> phrase, or None (caller rotates)."""
    opts = {f"f{i}": p for i, p in enumerate(phrases)}
    try:
        d = decider.decide(utterance or "", "", opts, FILLER_Q, purpose="filler")
        return opts.get(d.choice)
    except Exception:
        return None
