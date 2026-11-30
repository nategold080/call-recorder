"""Transcription (local Whisper), the two-track merge, mute markers, the summary (Claude Code, lean run) and the
transcript.md record."""
import array, difflib, json, math, os, re, shutil, subprocess, sys, threading, wave
from datetime import datetime, timedelta

from . import core

MUTED = " (muted)"  # suffix on our speaker label for mic lines spoken while the call app had us muted
PTT = " (to assistant)"  # suffix on our speaker label for mic lines spoken to the assistant (push-to-ask)
AUDIO_GAP = "audio gap"  # speaker value of a "(audio gap 3 s: Them)" line: a track was down after a device change
GAP = "gap"         # speaker value of the "reconnected after N min" marker line between segments


def model_path():
    want = core.cfg()["model"]
    for name in [want, "large-v3-turbo", "small.en"]:
        p = os.path.join(core.MODELS, f"ggml-{name}.bin")
        if os.path.exists(p):
            return p
    sys.exit(f"callrec: no whisper model in {core.MODELS}: run install.sh")


def fix_wav(path):
    """Make the WAV header match the data on disk (after a crash or a hard kill)."""
    if not os.path.exists(path) or os.path.getsize(path) < 44:
        return
    size = os.path.getsize(path)
    with open(path, "r+b") as f:
        h = f.read(44)
        if h[:4] != b"RIFF" or h[36:40] != b"data":
            return
        data = size - 44
        if int.from_bytes(h[40:44], "little") != data:
            f.seek(4); f.write((36 + data).to_bytes(4, "little"))
            f.seek(40); f.write(data.to_bytes(4, "little"))


def wav_seconds(p):
    try:
        with wave.open(p) as w:
            return w.getnframes() / w.getframerate()
    except (OSError, EOFError, wave.Error):
        return 0


def rms(path, start=0.0, end=None):
    """RMS level, 0..1, of a 16-bit WAV between start and end seconds (the whole file by default)."""
    try:
        w = wave.open(path)
    except (OSError, EOFError, wave.Error):
        return 0.0
    with w:
        sr = w.getframerate()
        w.setpos(min(w.getnframes(), int(start * sr)))
        n = (w.getnframes() if end is None else min(w.getnframes(), int(end * sr))) - w.tell()
        a = array.array("h", w.readframes(max(0, n))[: max(0, n) * 2])
    return (sum(x * x for x in a) / len(a)) ** 0.5 / 32768 if a else 0.0


def peak(path):
    """Loudest sample, 0..1 (cheap silence check so an empty track is never sent to whisper)."""
    try:
        w = wave.open(path)
    except (OSError, EOFError, wave.Error):
        return 0.0
    top = 0
    with w:
        while True:
            b = w.readframes(16000 * 30)
            if not b:
                break
            a = array.array("h", b[: len(b) // 2 * 2])
            top = max(top, max(a), -min(a))
    return top / 32768


def whisper_threads(n_files, cpus=None, recording=None):
    """Threads per whisper-cli run. While a call is recording (a live whisper-server may be serving assist), use half,
    so transcribing the previous call never starves the one in progress."""
    cpus = cpus or os.cpu_count() or 8
    if recording is None:
        try:
            recording = bool(core.recording())
        except Exception:
            recording = False
    per = cpus // max(1, n_files)
    return max(2, per // 2 if recording else per)


def transcribe(files, show, language=None):
    """Whisper (local, offline) on each WAV in parallel; segments cached beside it as <name>.json.
    files: [wav path] -> {wav path: [(s, e, text[, word_times])]}. Uses greedy decoding (-bs 1);
    -ojf keeps token times for resegment()."""
    exe = shutil.which("whisper-cli") or sys.exit("callrec: whisper-cli missing (run install.sh)")
    vad = os.path.join(core.MODELS, "ggml-silero-v5.1.2.bin")
    todo = [f for f in files if not os.path.exists(f[:-4] + ".json")]
    prog = {f: 0 for f in todo}
    procs = {}
    for f in todo:
        cmd = [exe, "-m", model_path(), "-f", f, "-l", language or core.cfg()["language"], "-ojf", "-of", f[:-4] + ".part", "-bs", "1", "-bo", "1",
               "-pp", "-t", str(whisper_threads(len(todo)))]
        if os.path.exists(vad):
            cmd += ["--vad", "-vm", vad]
        procs[f] = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

    def watch(f, p):
        for line in p.stderr:
            m = re.search(r"progress\s*=\s*(\d+)%", line)
            if m:
                prog[f] = int(m.group(1))
                show(f"transcribing {sum(prog.values()) // max(1, len(prog))}%")
    ths = [threading.Thread(target=watch, args=(f, p), daemon=True) for f, p in procs.items()]
    [th.start() for th in ths]
    for f, p in procs.items():
        if p.wait():
            raise RuntimeError(f"whisper failed on {os.path.basename(f)} (exit {p.returncode})")
        os.replace(f[:-4] + ".part.json", f[:-4] + ".json")
    [th.join(1) for th in ths]
    return {f: load_segs(f[:-4] + ".json") for f in files}


def load_segs(json_path):
    """Whisper JSON -> [(start_s, end_s, text)], plus a 4th item [(start_s, end_s, word)] when the JSON has token
    timestamps (`-ojf`, written since 2026-10-23) and its words add up to the segment text."""
    j = core.read_json(json_path) or {}
    out = []
    for s in j.get("transcription", []):
        seg = (s["offsets"]["from"] / 1000, s["offsets"]["to"] / 1000, s["text"].strip())
        w = token_words(s.get("tokens"))
        if valid_word_times(w, seg[2]):
            # with --vad, whisper-cli maps segment times back to the recording but leaves token times on the
            # VAD-trimmed clock: shift the words so the last one ends with the segment (whisper's segment ends are
            # reliable, its starts run early after silence; see speech_start), never before the segment start
            # Already-in-range times (including JSON made without VAD) need no shift: the segment may end in
            # silence. Moving those words to its end changes mute / push-to-ask ownership.
            d = seg[1] - w[-1][1] if w[0][0] < seg[0] or w[-1][1] > seg[1] else 0.0
            mapped = [(max(seg[0], x + d), max(seg[0], y + d), t) for x, y, t in w]
            if valid_word_times(mapped, seg[2]):
                seg += (mapped,)
        out.append(seg)
    return out

def token_words(tokens):
    """whisper-cli -ojf tokens -> [(start_s, end_s, word)]: a token starting with a space starts a word, others (",",
    "n't", "'s") extend it; special tokens ([_BEG_], [_TT_n]) are skipped."""
    out, boundary = [], False
    if not isinstance(tokens, list):
        return []
    for t in tokens:
        if not isinstance(t, dict):
            return []
        x, o = t.get("text") or "", t.get("offsets") or {}
        if not isinstance(x, str):
            return []
        if not x or x.startswith("[_"):
            continue
        if not x.strip():
            boundary = True
            continue
        try:
            a, b = float(o["from"]) / 1000, float(o["to"]) / 1000
        except (KeyError, TypeError, ValueError, OverflowError):
            return []
        if not (math.isfinite(a) and math.isfinite(b) and 0 <= a <= b):
            return []
        if x[0].isspace() or boundary or not out:
            out.append([a, b, x.strip()])
        else:
            out[-1][1], out[-1][2] = max(out[-1][1], b), out[-1][2] + x
        boundary = x[-1].isspace()
    return [tuple(w) for w in out]


def valid_word_times(wt, text):
    """Use word times only when they preserve the text and form a finite, ordered, nonempty interval."""
    try:
        return bool(wt) and [w for _, _, w in wt] == text.split() \
            and all(math.isfinite(a) and math.isfinite(b) and 0 <= a <= b for a, b, _ in wt) \
            and all(a <= c and b <= d for (a, b, _), (c, d, _) in zip(wt, wt[1:])) \
            and wt[0][0] < wt[-1][1]
    except (TypeError, ValueError):
        return False


def words(t):
    return re.findall(r"[a-z0-9']+", t.lower())


def sentences(t):
    toks = t.split()
    return sum(sentence_end(w, toks[i + 1] if i + 1 < len(toks) else "") for i, w in enumerate(toks)) \
        + int(bool(toks) and not sentence_end(toks[-1]))


def speech_start(s, e, text, per_word=0.45, slack=1.0, margin=2.0):
    """Whisper can pull a segment's start back across the silence before it while its end stays put.
    Synthetic example: "Which folder contains the workshop agenda?" spans 10-18 s with push-to-ask held over 15-20 s.
    When a segment runs more than `margin` s longer than its words take to say, start it where the speech
    plausibly began: `e - (per_word * words + slack)`. Other segments are unchanged."""
    need = per_word * max(1, len(words(text))) + slack
    return e - need if e - s > need + margin else s


def is_muted(s, e, spans):
    """True if most of [s, e] falls inside the muted spans [(start, end)]."""
    dur = max(e - s, 0.01)
    return sum(max(0.0, min(e, b) - max(s, a)) for a, b in spans) / dur >= 0.5


def split_at_edges(s, e, text, edges, word_times=None, min_part=1.5, min_words=2):
    """Cut one mic segment at each mute / push-to-ask span edge that falls inside it, so the part said inside the span
    is labelled on its own. Whisper can run one segment across a push-to-ask press (e2e run4: a 10 s segment of which
    only the last 4 s were to the assistant), and is_muted() wants most of a segment inside the span, so the
    "(to assistant)" mark was lost. Words are placed with `word_times` [(start, end, word)] when the segment has them,
    else proportionally to time. Edges within `min_part` s of either end, or cuts leaving a piece under `min_words`
    words, are ignored: whisper's segment starts are fuzzy, and speech_start() already handles an early start.
    -> [(s, e, text)]"""
    cuts = sorted({x for x in edges if s + min_part < x < e - min_part})
    toks = text.split()
    if not cuts or len(toks) < 2:
        return [(s, e, text)]
    if word_times and len(word_times) == len(toks):
        at = [(ws + we) / 2 for ws, we, _ in word_times]
    else:
        at = [s + (e - s) * (i + 0.5) / len(toks) for i in range(len(toks))]
    out, bounds = [], [s] + cuts + [e]
    for a, b in zip(bounds, bounds[1:]):
        part = [w for w, t in zip(toks, at) if a <= t < b or (b == e and t >= b)]
        if part:
            out.append((a, b, " ".join(part)))
    if len(out) < 2 or any(len(t.split()) < min_words for _, _, t in out):
        return [(s, e, text)]
    return out


def audio_gap_lines(gaps, me="Me", them="Them", end=None):
    """recorder.json "gaps" ([{"track": "sys"|"mic", "start", "end", "seconds", ...}], docs/LIVE_ASSIST.md) ->
    [(start, end, AUDIO_GAP, "(audio gap 3 s: Them)")] lines on the segment's clock."""
    out = []
    for g in gaps if isinstance(gaps, list) else []:
        try:
            a = float(g["start"])
        except (KeyError, TypeError, ValueError):
            continue
        who = them if g.get("track") == "sys" else me
        b = g.get("end")
        sec = g.get("seconds") if g.get("seconds") is not None else (float(b) - a if b is not None else None)
        if sec is None:
            text = f"(audio gap: {who} audio lost from here)"
        else:
            text = f"(audio gap {core.minutes(max(1.0, float(sec)))}: {who}{', not recovered' if g.get('unrecovered') else ''})"
        out.append((a, float(b) if b is not None else (end or a), AUDIO_GAP, text))
    return out


def load_mute(path):
    """mute[.N].json (written by the recorder from the call app's mute button, best effort) -> [(start_s, end_s)]."""
    try:
        j = json.load(open(path))
        return [(float(x["start"]), float("inf") if x.get("end") is None else float(x["end"])) for x in j.get("spans", [])]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def load_ptt(path):
    """ptt[.N].json (`[{"start","end"}]`, track seconds, written by the assist engine) -> [(start_s, end_s)]."""
    try:
        return [(float(x["start"]), float(x["end"])) for x in json.load(open(path))]
    except (OSError, ValueError, KeyError, TypeError):
        return []


_CLOSERS = "\"')]}\u201d\u2019"
_CAP = re.compile(r"(?!I\b|I')[A-Z]")
_TITLES = {"mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr."}
_ABBREVIATIONS = {"e.g.", "i.e.", "etc.", "vs.", "a.m.", "p.m."}


def continues_abbreviation(word, following):
    word = word.rstrip(_CLOSERS)
    return bool(following) and (word.lower() in _TITLES or bool(re.fullmatch(r"[A-Z]\.", word))
        or (word.lower() in _ABBREVIATIONS or bool(re.fullmatch(r"(?:[A-Za-z]\.){2,}", word)))
        and following[0].islower())


def sentence_end(word, following=""):
    word = word.rstrip(_CLOSERS)
    return word.endswith((".", "?", "!")) and not word.endswith("...") and not continues_abbreviation(word, following)

def resegment(segs, pause=2.0, max_words=45):
    """Whisper can cut a monologue into fixed-size pieces without respecting sentence boundaries. In a synthetic
    example, "The workshop starts next" / "Tuesday. Bring a notebook." splits a sentence across segments.
    Re-cut the word stream of consecutive segments [(s, e, text[, word_times])] into sentences: a sentence ends at
    . ? or !, where the speaker paused `pause` s or more between words, or where a whisper segment starts with a
    capital letter (a new sentence after one whisper left unpunctuated), and one longer than `max_words` words is
    split at the comma nearest its middle (or, with no comma, at its middle). Words keep their whisper word times when
    the segment has them, else they are spread evenly over the segment. -> [(s, e, text, word_times)]"""
    if max_words < 1:
        raise ValueError("max_words must be positive")
    words_ = []   # (start, end, word, starts a new whisper segment)
    for seg in segs:
        s, e, text = seg[0], seg[1], seg[2]
        toks = text.split()
        wt = seg[3] if len(seg) > 3 and valid_word_times(seg[3], text) else None
        if wt and not (s <= wt[0][0] and wt[-1][1] <= e):
            wt = None
        if wt:
            words_ += [(a, max(a, b), w, i == 0) for i, (a, b, w) in enumerate(wt)]
        else:
            n = len(toks)
            words_ += [(s + (e - s) * i / n, s + (e - s) * (i + 1) / n, w, i == 0) for i, w in enumerate(toks)]
    out, cur = [], []

    def flush():
        if cur:
            for part in _split_long(cur, max_words):
                out.append((part[0][0], part[-1][1], " ".join(x[2] for x in part), [x[:3] for x in part]))
            cur.clear()
    for i, w in enumerate(words_):
        # a new whisper segment that starts with a capital (not "I", "I'm", ...) starts a new sentence, even when the
        # one before had no closing punctuation
        if cur and (w[0] - cur[-1][1] >= pause or w[3] and _CAP.match(w[2].lstrip("\"'([\u201c\u2018"))
                    and not continues_abbreviation(cur[-1][2], w[2])):
            flush()
        cur.append(w)
        if sentence_end(w[2], words_[i + 1][2] if i + 1 < len(words_) else ""):
            flush()
    flush()
    return out

def _split_long(ws, max_words):
    if len(ws) <= max_words:
        return [ws]
    mid = len(ws) // 2
    commas = [i for i, w in enumerate(ws[:-1]) if w[2].endswith((",", ";", ":"))]
    k = min(commas, key=lambda i: abs(i + 1 - mid)) + 1 if commas else mid
    if k < 3 or len(ws) - k < 3:
        k = mid
    return _split_long(ws[:k], max_words) + _split_long(ws[k:], max_words)

def norm_chars(t):
    return re.sub(r"[^a-z0-9]", "", t.lower())

def mirror(text, other, min_block=3):
    """Share of `text`'s letters and digits that appear, in order, in `other` (runs of at least `min_block` characters;
    case, spacing and punctuation ignored). 1.0 = `text` is wholly contained in `other`."""
    a, b = norm_chars(text), norm_chars(other)
    if not a or not b:
        return 0.0
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return sum(x.size for x in m.get_matching_blocks() if x.size >= min_block) / len(a)


_NUMBER_WORDS = dict(zip(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
    "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion".split(),
    [str(n) for n in range(20)] + [str(n) for n in range(20, 100, 10)] + ["100", "1000", "1000000", "1000000000"]))
_NEGATIONS = set("no not never none nobody nothing neither without cannot cant dont doesnt didnt isnt arent wasnt "
                 "werent wont wouldnt shouldnt couldnt mustnt havent hasnt hadnt".split())


def echo_signature(text):
    """Protect negations and figures: a one-character correction can otherwise score as a near-perfect echo.

    Simple number words match their digit spelling (forty / 40); ambiguous compound spellings keep the mic line.
    Compare the entire nearby excerpt, preferring a missed duplicate over deleting a meaningful correction.
    """
    toks = re.findall(r"\d+(?:[.,]\d+)*|[a-z']+", text.lower().replace("\u2019", "'"))
    return ([t.replace("'", "") for t in toks if t.replace("'", "") in _NEGATIONS],
            [_NUMBER_WORDS.get(t, t.replace(",", "")) for t in toks if t[0].isdigit() or t in _NUMBER_WORDS])


def merge(mic, sys_, me="Me", them="Them", gap=1.5, window=1.0, echo=0.85, muted=(), max_sentences=2, ptt=(), stats=None,
          max_words=45):
    """Interleave our track and theirs into speaker-labelled lines.

    mic, sys_: [(start_s, end_s, text[, word_times])]. Segment starts are first moved to where the speech plausibly
    began (word times when given, else speech_start: whisper's starts run early after silence), then each track is
    re-cut into sentences (resegment). Mic sentences spoken mostly inside a `muted` span [(start_s, end_s)] are labelled
    me + MUTED, and inside a push-to-ask `ptt` span me + PTT; one that straddles a span edge is first split there
    (split_at_edges).

    Speaker bleed: with laptop speakers and no headphones, their voice reaches our raw mic and whisper writes it twice.
    A mic sentence of 2+ words whose letters near-exactly mirror (`echo`, see mirror()) what the system track said
    overlapping it in time (within `window` s) is dropped as that echo. Deliberately conservative: a looser match,
    differing negations or figures, a one-word line, or any overlap with a push-to-ask span is kept. Pass a
    dict as `stats` to get {"mic_lines", "echo_dropped", "dropped": [[start_s, mic_text, their_text]]}.

    Consecutive sentences from the same speaker (and mute state) less than `gap` seconds apart are joined while the
    line stays at `max_sentences` sentences and `max_words` words or fewer, so a long monologue reads as several
    timestamped lines. Returns [(start_s, end_s, speaker, text)]."""
    def start(seg):
        if len(seg) > 3 and valid_word_times(seg[3], seg[2]) and seg[0] <= seg[3][0][0] and seg[3][-1][1] <= seg[1]:
            return seg[3][0][0]
        return speech_start(seg[0], seg[1], seg[2])

    def prep(segs):
        return resegment(sorted(((start(x), x[1], x[2], x[3] if len(x) > 3 else None) for x in segs if words(x[2])),
                                key=lambda x: x[0]), max_words=max_words)
    edges = [x for a, b in list(ptt) + list(muted) for x in (a, b) if x != float("inf")]
    mic = [p for s, e, t, wt in prep(mic) for p in split_at_edges(s, e, t, edges, wt)]
    sys_ = prep(sys_)
    out, dropped = [], []
    for s, e, text in mic:
        w = words(text)
        if not w:
            continue
        in_ptt = bool(ptt) and is_muted(s, e, ptt)
        touches_ptt = any(max(s, a) < min(e, b) for a, b in ptt)
        if not touches_ptt and len(w) >= 2:   # even a short, unsplit push-to-ask overlap must never be dropped
            # A long system sentence may overlap now but contain the matching phrase much later. Use only its
            # nearby words, keeping token times through resegmentation (estimated times for old JSON).
            theirs = " ".join(word for ss, se, _, wt in sys_ if ss < e + window and se > s - window
                              for a, b, word in wt if a < e + window and b > s - window)
            if theirs and echo_signature(text) == echo_signature(theirs) and mirror(text, theirs) >= echo:
                dropped.append([round(s, 1), text.strip(), theirs])
                continue
        who = me + PTT if in_ptt else me + MUTED if muted and is_muted(s, e, muted) else me
        out.append((s, e, who, text.strip()))
    if stats is not None:
        stats.update(mic_lines=len(mic), echo_dropped=len(dropped), dropped=dropped)
    out += [(s, e, them, text.strip()) for s, e, text, _ in sys_]
    out.sort(key=lambda x: (x[0], x[2]))
    lines = []
    for s, e, who, text in out:
        if lines and lines[-1][2] == who and s - lines[-1][1] < gap and sentences(lines[-1][3] + " " + text) <= max_sentences \
                and len((lines[-1][3] + " " + text).split()) <= max_words:
            lines[-1] = (lines[-1][0], max(e, lines[-1][1]), who, lines[-1][3] + " " + text)
        else:
            lines.append((s, e, who, text))
    return lines


def gap_text(sec):
    m = round(sec / 60)
    return f"— reconnected after {m} min —" if m >= 1 else f"— reconnected after {max(1, round(sec))} s —"


def join_segments(parts):
    """parts: [(offset_s, gap_before_s, lines)] -> one line list on the call's clock with a marker line at each gap."""
    out = []
    for off, gap, lines in parts:
        if out or gap:
            if gap is not None and (out or gap):
                out.append((off, off, GAP, gap_text(gap)))
        out += [(s + off, e + off, who, t) for s, e, who, t in lines]
    return out


def parse_srt(text):
    segs = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "").strip()):
        m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)\s*\n(.*)", block, re.S)
        if m:
            g = [int(x) for x in m.groups()[:8]]
            segs.append((g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000, g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000,
                         " ".join(m.group(9).split())))
    return segs


def line_md(s, who, t):
    """One transcript line: "[00:00:11] **Nate:** ..."; spoken while muted: "**Nate** _(muted)_: ..."; a gap marker."""
    if not who:
        return t
    if who == GAP:
        return f"_{t}_"
    if who == AUDIO_GAP:
        return f"[{core.clock(s)}] _{t}_"
    if who.endswith(MUTED):         # kept on one line so hub_copy() can drop it whole
        return f"[{core.clock(s)}] **{who[:-len(MUTED)]}** _(muted)_: {' '.join(str(t).split())}"
    if who.endswith(PTT):
        return f"[{core.clock(s)}] **{who[:-len(PTT)]}** _(to assistant)_: {' '.join(str(t).split())}"
    return f"[{core.clock(s)}] **{who}:** {t}"


def private(who):
    """A line the others on the call did not hear: spoken while muted, or push-to-ask to the assistant."""
    return bool(who) and (who.endswith(MUTED) or who.endswith(PTT))


def plain_line(s, who, t):
    if not who:
        return t
    if who == GAP:
        return t
    return f"[{core.clock(s)}] {who}: {t}"


# ---------------------------------------------------------------- summary (Claude Code, optional)
SUMMARY_PROMPT = """Summarise this recorded call or meeting. {me} recorded it: \
lines labelled {me} are {me}'s microphone and lines labelled "Them" are everyone else on the call (the call audio; it \
can be more than one person). {when}{context}Notes {me} typed during the call are included; treat them as {me}'s own \
observations.{muted}{gaps}

Reply in Markdown with exactly this one section and nothing else:

### Summary
- **Gist:** one sentence: who the call was with and what it was about.
- **Who:** the people who spoke or were named as present, with their role or company only where it was said.
- **They need:** what the other side wants or the problem they described, in their terms.
- **We said:** what {me} explained, offered, answered or committed to.
- **Concerns:** worries, pushback or open questions they raised, each as "concern: how it was answered" (or "not \
answered").
- **Decisions:** only what both sides explicitly agreed. A suggestion or an idea still open is not a decision.
- **Numbers:** the figures that matter (prices, budgets, volumes, percentages, deadlines), each with what it refers to.
- **Next step:** one bullet per agreed next step: who does what, by when.

Rules:
- Use only what the transcript and the notes say. Never invent or infer a name, role, company, number, price, date or \
commitment. A name or company you cannot find in the transcript or the notes is left out; say "they" or "the other \
side" instead. The background below (if any) only helps you read the transcript: do not take facts from it.
- Keep the bullets in the order above. Leave out any bullet with nothing behind it (no figures were said: no \
**Numbers**), except **Next step**: if none was agreed, write "- **Next step:** none agreed."
- Short: each bullet one or two plain sentences, at most about 35 words; several items of one kind share a bullet, \
separated by semicolons. The whole summary stays under about 250 words. Write figures as they were said; do not round, \
convert, total or estimate.
- Dates: keep a relative date as said ("this Friday"){date_rule}
- A line can be mislabelled (the two tracks are separated by microphone, not by voice): if a line plainly belongs to \
the other speaker, read it that way, and never attribute a claim on the strength of one doubtful line.
- No preamble, no other headings, no checkboxes.

"""
SUMMARY_SYSTEM = "You summarise recorded calls and meetings accurately and briefly. Follow the requested format exactly."


def summary_prompt(me, company=None, project=None, muted=False, gaps=False, started=None):
    """The summary instructions. `started` (epoch seconds) gives the call's date, so "this Friday" can be pinned down."""
    ctx = " and ".join(x for x in (f"the contact or organization {company}" if company else "", f"the project {project}" if project else "") if x)
    day = datetime.fromtimestamp(started).astimezone() if started else None
    return SUMMARY_PROMPT.format(
        me=me, context=f"For context, this call is filed under {ctx}. " if ctx else "",
        when=f"The call took place on {day.strftime('%A %Y-%m-%d')}. " if day else "",
        date_rule=(", then its date in square brackets, looked up in this calendar (never computed), and only when the "
                   "transcript makes the day unambiguous: " + "; ".join(
                       (day + timedelta(days=k)).strftime("%a %b ") + str((day + timedelta(days=k)).day)
                       + (" (the call)" if k == 0 else "") for k in range(-7, 29)) + ".") if day else ".",
        muted=f" Lines marked (muted) were spoken while {me} was muted in the call app, so the others did not hear them."
        if muted else "",
        gaps=" A line like \"— reconnected after 2 min —\" marks where the call dropped and was rejoined; it is one call." if gaps else "")


NUM = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?")
SOURCE_STAMP = re.compile(r"^\s*\[\d+:\d{2}(?::\d{2})?\]\s*")
CALENDAR_DATE = re.compile(r"\[(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) "
                           r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (?:[1-9]|[12]\d|3[01])\]", re.I)


def number_source(transcript, notes=()):
    """Only utterances and typed notes authorize figures, never their recording metadata.

    `transcript` is the plain_line() text passed to summarize(), or an unlabelled text import. Strip timestamp and
    speaker prefixes, reconnect/audio-gap markers, and the timestamps attached to notes. Keep numbers inside the
    actual text, including brackets and spoken times. Prompt/calendar/background context must not be passed here.
    """
    out = []
    for line in (transcript or "").splitlines():
        if SOURCE_STAMP.match(line):
            line = SOURCE_STAMP.sub("", line, count=1)
            speaker, sep, text = line.partition(": ")
            if sep:
                if speaker == AUDIO_GAP:
                    continue
                line = text
        if re.fullmatch(r"_?— reconnected after \d+ (?:min|s) —_?", line.strip()):
            continue
        out.append(line)
    for note in notes:
        out.extend(SOURCE_STAMP.sub("", line, count=1) for line in note.splitlines())
    return "\n".join(out)


def unsupported_numbers(summary, source, notes=()):
    """Digits in the summary absent from the actual transcript/notes: a cheap lexical figure guard.

    Only calendar annotations like "[Fri Oct 30]" are exempt, not arbitrary bracketed quantities. Figures spelled
    out in words should stay as spoken (per the prompt); this does not infer conversions or validate their meaning.
    -> sorted list of the unsupported numbers as written.
    """
    have = {n.replace(",", "") for n in NUM.findall(number_source(source, notes))}
    out = set()
    for n in NUM.findall(CALENDAR_DATE.sub(" ", summary or "")):
        v = n.replace(",", "")
        if v not in have and (v.lstrip("0") or "0") not in have:
            out.add(n)
    return sorted(out)


def background_block(parts):
    """Optional background (calendar and project records) for the summary; capped."""
    parts = [p.strip() for p in parts if p and p.strip()]
    if not parts:
        return ""
    text = "\n\n".join(parts)[:4000]
    return ("Background, only to help you understand who is speaking and what they refer to. Do not summarise it and "
            "do not state anything from it that the transcript does not support:\n" + text + "\n\n")


SUMMARY_CHUNK_CHARS = 120000   # one claude call takes at most this many characters (~30K tokens); longer: map-reduce
SUMMARY_REDUCTION_ROUNDS = 8  # stop explicitly if a provider cannot compact the notes enough
CHUNK_PROMPT = """This is part {i} of {n} (consecutive, in order) of one recorded call. {me} recorded it: lines labelled \
{me} are {me}'s microphone and lines labelled "Them" are everyone else on the call.

Write concise Markdown bullet notes on this part only: who spoke, the points made, decisions, any numbers, prices or \
dates, and next steps. Use only what is in the text. Bullets only, no heading.

Part {i} of {n}:
"""
REDUCE_PROMPT = """Condense the following consecutive notes from one call to at most {target} characters.
Keep information from every section, in order, including late-call decisions, speakers, numbers, dates and next steps.
Combine repetition; do not invent facts or discard later sections to meet the length. Return only concise bullet notes.

Notes to condense:
"""


class SummaryInputError(ValueError):
    """A complete summary cannot be produced within the input budget."""


def _lean_cmd(exe, system, model=None):
    # Lean run: a pinned model, no tools, no MCP servers, no settings/CLAUDE.md and a one-line system prompt, so a summary
    # costs the transcript and not the whole Claude Code prompt (about 600 tokens of overhead instead of ~3K).
    return [exe, "-p", "--output-format", "json", "--model", model or core.cfg().get("summary_model") or "sonnet", "--tools", "",
            "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence", "--setting-sources", "",
            "--system-prompt", system]


def chunk_text(text, limit):
    """Split on line boundaries into pieces of at most `limit` characters (a single longer line is cut)."""
    if limit <= 0:
        raise SummaryInputError("summary instructions leave no room for call content")
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        out.append(cur)
    return out


def reduce_summary_notes(notes, budget, summarize_notes, show):
    """Fit ALL ordered notes into `budget`, using bounded recursive reduction, never prefix truncation.

    `summarize_notes(body)` must return nonempty notes or raise SummaryInputError. All map/reduce calls should use
    the caller's shared runner/usage collector. Each body is at most SUMMARY_CHUNK_CHARS; no-progress or exhausted
    reductions raise so the caller cannot save a successful-looking partial summary.
    """
    if budget <= 0:
        raise SummaryInputError("summary instructions leave no room for merged notes")
    text = "\n\n".join(notes)
    room = SUMMARY_CHUNK_CHARS - len(REDUCE_PROMPT.format(target=SUMMARY_CHUNK_CHARS))
    for level in range(SUMMARY_REDUCTION_ROUNDS):
        if len(text) <= budget:
            return text
        parts = chunk_text(text, room)
        target = max(1, min(budget // len(parts), room // 2))
        reduced = []
        for i, part in enumerate(parts, 1):
            if len(part) <= target:
                reduced.append(part)
                continue
            show(f"summarising notes, round {level + 1}, part {i}/{len(parts)}")
            result = summarize_notes(REDUCE_PROMPT.format(target=target) + part)
            if not result.strip() or len(result) >= len(part):
                raise SummaryInputError("summary note reduction did not contract; no sections were discarded")
            reduced.append(result)
        smaller = "\n\n".join(reduced)
        if len(smaller) >= len(text):
            raise SummaryInputError("summary note reduction did not contract; no sections were discarded")
        text = smaller
    if len(text) > budget:
        raise SummaryInputError("summary notes still exceed the input budget after bounded reduction")
    return text


def summary_body(transcript, head, me, summarize_notes, show):
    """Return (final body, transcript chunk count), preserving the whole call within SUMMARY_CHUNK_CHARS.

    `head` owns summary formatting/context; this helper owns only input chunking and reduction. The returned body
    can also ground a later validation/repair pass. Oversized instructions or failed notes raise SummaryInputError.
    """
    body = head + "Transcript:\n" + transcript
    if len(body) <= SUMMARY_CHUNK_CHARS:
        return body, 1
    # The number of parts cannot exceed the number of characters. Reserve enough digits before splitting, so
    # even exceptionally long transcripts or speaker names cannot make a map prompt exceed the budget.
    nmax = max(1, len(transcript))
    room = SUMMARY_CHUNK_CHARS - len(CHUNK_PROMPT.format(i=nmax, n=nmax, me=me))
    parts = chunk_text(transcript, room)
    chunks = len(parts)
    merge_head = (head + f"The call was too long to read in one pass, so below are notes on its {chunks} consecutive "
                  "parts, in order. It is one call; summarise the whole of it.\n\nNotes on the transcript:\n")
    budget = SUMMARY_CHUNK_CHARS - len(merge_head)
    if budget <= 0:
        raise SummaryInputError("summary instructions and typed notes exceed the input budget")
    got = []
    for i, part in enumerate(parts, 1):
        show(f"summarising part {i}/{chunks}")
        text = summarize_notes(CHUNK_PROMPT.format(i=i, n=chunks, me=me) + part)
        if not text.strip():
            raise SummaryInputError(f"summary part {i}/{chunks} returned no notes")
        got.append(f"#### Part {i} of {chunks}\n{text}")
    return merge_head + reduce_summary_notes(got, budget, summarize_notes, show), chunks


def _result(rc, stdout):
    try:
        j = json.loads(stdout)
    except (ValueError, TypeError):
        j = {}
    j = j if isinstance(j, dict) else {}
    return j, (j.get("result") or "").strip(), bool(rc or j.get("is_error"))


def claude_lean(body, system, model, cwd=None, timeout=900, runner=None):
    """One lean provider call; runner(cmd, body) injects a synthetic CLI response for tests."""
    exe = shutil.which("claude")
    if not exe and runner is None:
        return None, "claude not installed"
    cmd = _lean_cmd(exe or "claude", system, model)
    try:
        if runner is None:
            r = subprocess.run(cmd, input=body, capture_output=True, text=True, timeout=timeout, cwd=cwd)
            rc, stdout = r.returncode, r.stdout
        else:
            rc, stdout = runner(cmd, body)
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    j, text, bad = _result(rc, stdout)
    if bad:
        if rc and runner is None:
            from . import doctor
            problem = doctor.claude_problem()
            if problem:
                core.notify("No summary for this call", problem)
        return None, j or f"claude exit {rc}"
    return text, j


def summarize(sid, transcript, notes, me, company, show, project=None, muted=False, background="", gaps=False,
              started=None, runner=None):
    """Structured summary of the whole call, with bounded map/reduce and a source-only figure check.

    Every provider request shares one runner and usage collector, including note reduction and figure repair.
    Failed parts, noncontracting reductions and unsupported repaired figures never produce a partial summary.
    """
    p = os.path.join(core.sdir(sid), "summary.md")
    if os.path.exists(p):
        return open(p).read()
    if runner is None and (not shutil.which("claude") or not core.cfg()["summary"] or os.environ.get("CALLREC_NO_SUMMARY")):
        return None
    model = core.cfg().get("summary_model") or "sonnet"
    show("summarising")
    calls, chunks, checked, remaining = [], 1, [], []

    def call(body):
        if len(body) > SUMMARY_CHUNK_CHARS:
            raise SummaryInputError("summary input exceeds the character budget")
        text, info = claude_lean(body, SUMMARY_SYSTEM, model, cwd=core.sdir(sid), runner=runner)
        if isinstance(info, dict):
            calls.append(info)
        return text, info

    def summarize_notes(body):
        text, info = call(body)
        if not text:
            raise SummaryInputError("summary part/reduction failed; no partial summary saved")
        return text

    head = summary_prompt(me, company, project, muted, gaps, started) + (background or "")
    if notes:
        head += "Notes typed during the call:\n" + "\n".join(notes) + "\n\n"
    try:
        body, chunks = summary_body(transcript, head, me, summarize_notes, show)
        text, info = call(body)
        if not text or "### Summary" not in text:
            raise SummaryInputError(info if isinstance(info, str) else "no ### Summary in the reply")
        text = text[text.index("### Summary"):]
        checked = unsupported_numbers(text, transcript, notes)
        remaining = checked
        if checked:
            show("checking the summary")
            repair = ("\n\nYour summary was:\n\n" + text + "\n\nThese figures in it are not written that way anywhere in "
                      "the transcript or the notes: " + ", ".join(checked) + ". Check each against the transcript. "
                      "Keep a figure only if the transcript or notes say it, written as said; timestamps, speaker labels, "
                      "recording gaps and background context are not evidence for quantities. Remove unsupported figures. "
                      "Reply with the corrected summary in the same format and nothing else.\n\n")
            # Reserve the repair instructions first. Compact ALL evidence if necessary; never slice the end off
            # a long call or send an oversized second request. The original utterances remain the numeric authority.
            evidence = reduce_summary_notes([body[len(head):]], SUMMARY_CHUNK_CHARS - len(head) - len(repair),
                                            summarize_notes, show)
            fixed, info = call(head + repair + evidence)
            if fixed and "### Summary" in fixed:
                text = fixed[fixed.index("### Summary"):]
            remaining = unsupported_numbers(text, transcript, notes)
            if remaining:
                raise SummaryInputError("unsupported figures after one correction pass: " + ", ".join(remaining))
        with open(p, "w") as f:
            f.write(text + "\n")
        return text
    except (OSError, subprocess.TimeoutExpired, SummaryInputError) as e:
        print(f"callrec: summary skipped ({e})", file=sys.stderr)
        return None
    finally:
        usage = {}
        for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"):
            vals = [(c.get("usage") or {}).get(k) for c in calls]
            usage[k] = sum(v or 0 for v in vals) if any(v is not None for v in vals) else None
        costs = [c.get("total_cost_usd") for c in calls if c.get("total_cost_usd") is not None]
        models = dict.fromkeys(m for c in calls for m in (c.get("modelUsage") or {}))
        core.write_json(os.path.join(core.sdir(sid), "summary_usage.json"), {
            "model": ", ".join(models) or model,
            "total_cost_usd": round(sum(costs), 6) if costs else None, **usage,
            **({"chunks": chunks} if chunks > 1 else {}),
            **({"checked_figures": checked} if checked else {}),
            **({"unsupported_figures": remaining} if remaining else {})})


# ---------------------------------------------------------------- the record
def strip_actions(summary):
    """Drop any '### Action items' section (old summaries had one); the summary is bullets only."""
    out, skip = [], False
    for ln in (summary or "").splitlines():
        if ln.startswith("#"):
            skip = bool(re.match(r"^#+\s*action items", ln.strip(), re.I))
        if not skip:
            out.append(ln)
    return "\n".join(out).strip()


def assist_items(call_dir):
    """[(call_t seconds, kind, title, text)] from <call dir>/assist.jsonl (cards only, in time order)."""
    out = []
    try:
        with open(os.path.join(call_dir, "assist.jsonl"), encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if not isinstance(r, dict) or "event" in r or not r.get("kind"):
                    continue
                out.append((float(r.get("call_t") or 0), str(r["kind"]), " ".join(str(r.get("title") or "").split()),
                            " ".join(str(r.get("text") or "").split())))
    except OSError:
        pass
    return sorted(out, key=lambda x: x[0])


def assist_md(t, kind, title, text):
    body = f"{title} \u2192 {text}" if title and text else title or text
    return f"> [{core.clock(t)}] Assist \u00b7 {kind}: {body}".rstrip(": ")


def merge_assist(transcript, items):
    """Insert each assist item as a blockquote before the first transcript line stamped after its call time."""
    if not items:
        return transcript
    ts = re.compile(r"^\[(\d+):(\d{2}):(\d{2})\]")
    out, todo = [], list(items)
    for ln in transcript.split("\n"):
        m = ts.match(ln)
        if m:
            t = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
            while todo and todo[0][0] < t:
                out += [assist_md(*todo.pop(0)), ""]
        out.append(ln)
    while out and out[-1] == "":
        out.pop()
    for it in todo:
        out += ["", assist_md(*it)]
    return "\n".join(out) + ("\n" if transcript.endswith("\n") else "")


def who_line(a):
    n, e = a.get("name"), a.get("email")
    return f"{n} <{e}>" if n and e else n or e or "?"


def render(sid, transcript, summary, notes):
    m = core.meta(sid)
    when = datetime.fromtimestamp(m.get("started") or 0).astimezone()
    key, label = m.get("key"), m.get("label")
    ev = m.get("event") or {}
    company = "personal (not shared)" if key in (None, "personal") and not m.get("integration") else \
        (f"{label} ({key})" if label and label != key else key) or "not set"
    title = f"# Call with {label or key}" if key and key != "personal" else f"# {ev['title']}" if ev.get("title") else "# Call (personal)"
    L = [title, "", f"- company: {company}", f"- project: {m.get('project') or ''}",
         f"- integration: {m.get('integration') or 'none (personal)'}", f"- date: {when.strftime('%Y-%m-%d %H:%M %Z')}",
         f"- duration: {core.minutes(m.get('duration'))}", f"- participants: {m.get('participants', '')}"]
    if ev.get("title"):
        L.append(f"- event: {ev['title']}")
    att = [a for a in ev.get("attendees") or [] if not a.get("self")]
    if att:
        L.append("- attendees: " + "; ".join(who_line(a) for a in att))
    if m.get("also_joined"):
        L.append("- also joined: " + ", ".join(m["also_joined"]))
    elif m.get("names") and not att:
        L.append("- seen in the call: " + ", ".join(m["names"]))
    L += [f"- recorded by: {core.my_name()}", f"- source: {m.get('source', 'recorded')}", f"- audio: {core.sdir(sid)}", ""]
    L += ["## Summary", "", strip_actions(summary).replace("### ", "#### ").replace("#### Summary\n", "").strip() if summary else
          "_No summary (Claude Code not installed or the summary step failed). The full transcript is below._", ""]
    if notes:
        L += ["## Notes (typed during the call)", ""] + [f"- {n}" for n in notes] + [""]
    L += ["## Transcript", "", merge_assist(transcript, assist_items(core.sdir(sid))), ""]
    return "\n".join(L)


# What a project integration may receive: the summary and what was actually said on the call. Never muted
# asides, push-to-ask lines, assist cards/terms/answers or typed notes; those stay in the local transcript.md only.
_HUB_DROP = re.compile(r"^(?:\[\d+:\d{2}:\d{2}\] \*\*.*?\*\* _\((?:muted|to assistant)\)_: "
                       r"|> \[\d+:\d{2}:\d{2}\] Assist \u00b7|- audio: )")
_HUB_DROP_SECTIONS = ("## Notes (typed during the call)",)


def hub_copy(md):
    """The shareable copy of a rendered transcript.md (see above)."""
    out, skip = [], False
    for ln in (md or "").split("\n"):
        if ln.startswith("## "):
            skip = ln.strip() in _HUB_DROP_SECTIONS
        if skip or _HUB_DROP.match(ln):
            continue
        if ln == "" and out and out[-1] == "":
            continue
        out.append(ln)
    return "\n".join(out)


def compress(sid):
    """Keep the audio small on disk: WAV -> m4a once transcribed (the JSON transcripts are cached alongside)."""
    ff = shutil.which("ffmpeg")
    if not ff or os.environ.get("CALLREC_KEEP_WAV"):
        return
    for s in core.segments(sid):
        for t in ("mic", "sys"):
            w = core.seg_file(sid, t + ".wav", s["n"])
            if os.path.exists(w) and os.path.exists(w[:-4] + ".json") or (os.path.exists(w) and peak(w) <= 0.003):
                if subprocess.run([ff, "-nostdin", "-loglevel", "error", "-y", "-i", w, "-c:a", "aac", "-b:a", "48k",
                                   w[:-4] + ".m4a"], capture_output=True).returncode == 0:
                    os.remove(w)
