import array
import math
import os
import shutil
import subprocess
import threading
import sys
import time
import unittest
import wave

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec.assist import stt

CLIPS = os.path.expanduser(os.environ.get("CALLREC_TEST_STT_CLIPS_DIR", ""))
CHUNK = stt.SR // 10  # the recorder flushes every 100 ms


def tone(sec, amp=8000, hz=220):
    n = int(sec * stt.SR)
    return array.array("h", [int(amp * math.sin(2 * math.pi * hz * i / stt.SR)) for i in range(n)])


def silence(sec, amp=0):
    import random
    r = random.Random(1)
    n = int(sec * stt.SR)
    if not amp:
        return array.array("h", [0] * n)
    return array.array("h", [r.randint(-amp, amp) for _ in range(n)])


def run_endpointer(samples, silence_s=0.6):
    gate, ep = stt.EnergyGate(), stt.Endpointer(silence_s)
    evs = []
    for i in range(len(samples) // stt.FRAME):
        t = i * stt.FRAME_S
        for ev in ep.feed(gate.feed(samples[i * stt.FRAME:(i + 1) * stt.FRAME]), t):
            evs.append((ev, t))
            if ev[0] == "candidate":
                ep.reset()
    return evs


def test_gate_tone_vs_silence(tmp_path):
    g = stt.EnergyGate()
    s = silence(1.0, amp=30) + tone(0.5) + silence(1.0, amp=30)
    flags = [g.feed(s[i * stt.FRAME:(i + 1) * stt.FRAME]) for i in range(len(s) // stt.FRAME)]
    assert not any(flags[:40]) and all(flags[52:73]) and not any(flags[85:])
    assert g.floor < 100


def test_gate_adapts_to_noise(tmp_path):
    g = stt.EnergyGate()
    quiet = silence(1.0, amp=30)
    for i in range(50):
        g.feed(quiet[i * stt.FRAME:(i + 1) * stt.FRAME])
    noise = silence(8.0, amp=400)  # noise steps up; the floor must follow so it stops reading as speech
    flags = [g.feed(noise[i * stt.FRAME:(i + 1) * stt.FRAME]) for i in range(len(noise) // stt.FRAME)]
    assert not any(flags[-100:]), "floor did not adapt"


def test_endpoint_tone(tmp_path):
    evs = run_endpointer(silence(0.5, 20) + tone(1.5) + silence(1.5, 20))
    assert [e[0][0] for e in evs] == ["start", "candidate"], evs
    start, cand = evs[0][0], evs[1][0]
    assert abs(start[1] - 0.5) < 0.05
    assert abs(cand[2] - 2.0) < 0.05 and abs(evs[1][1] - 2.6) < 0.05  # detected 0.6 s after speech ends


def test_endpoint_short_gap_not_split(tmp_path):
    evs = run_endpointer(tone(1.0) + silence(0.4, 20) + tone(1.0) + silence(1.0, 20))
    assert [e[0][0] for e in evs] == ["start", "candidate"] and abs(evs[1][0][2] - 2.4) < 0.05


def test_endpoint_two_utterances_and_click(tmp_path):
    evs = run_endpointer(silence(0.3, 20) + tone(0.04) + silence(1.0, 20) + tone(1.0) + silence(1.0, 20)
                         + tone(1.0) + silence(1.0, 20))
    assert [e[0][0] for e in evs] == ["start", "candidate", "start", "candidate"]  # the 40 ms click is ignored


def test_endpoint_resume_and_validity(tmp_path):
    gate, ep = stt.EnergyGate(), stt.Endpointer(0.6)
    s = tone(0.5) + silence(0.7, 20) + tone(0.5) + silence(0.7, 20)
    cands = 0
    for i in range(len(s) // stt.FRAME):
        for ev in ep.feed(gate.feed(s[i * stt.FRAME:(i + 1) * stt.FRAME]), i * stt.FRAME_S):
            if ev[0] == "candidate":
                cands += 1
                ep.resume(i * stt.FRAME_S)  # Silero says "still speaking"
    assert 2 <= cands <= 6 and ep.valid and ep.t0 == 0.0  # rate-limited rechecks, still one utterance


def test_tail_reader_growing_with_header_rewrites(tmp_path):
    p = tmp_path / "sys.wav"
    raw = tone(1.0).tobytes()
    p.write_bytes(bytes(44))
    tail = stt.WavTail(str(p))
    got = array.array("h")
    off = 0
    for step, n in enumerate([1000, 7, 3001, 1, 4000, 5000, 2]):  # odd byte counts: a half sample is never consumed
        with open(p, "r+b") as f:
            f.seek(44 + off)
            f.write(raw[off:off + n])
            off += n
            if step % 2:  # the recorder rewrites the header each second
                f.seek(0)
                f.write(b"RIFF" + (step * 99).to_bytes(4, "little") + b"WAVEfmt " + bytes(28))
        got.extend(tail.poll())
        assert tail.pos * 2 <= off
    assert got.tobytes() == raw[: len(got) * 2] and len(got) == off // 2
    assert tail.read(10, 20).tobytes() == raw[20:40]
    assert len(tail.poll()) == 0
    assert len(stt.WavTail(str(tmp_path / "nope.wav")).poll()) == 0


def test_hallucination_filter(tmp_path):
    f = stt.clean_text
    assert f("[BLANK_AUDIO]") == "" and f(" (silence) ") == "" and f("[Music]") == "" and f("") == ""
    assert f("Thank you.", 80) == "" and f("Thanks for watching!", 100) == "" and f("you", 50) == ""
    assert f("Thank you.", 5000) == "Thank you."  # clearly spoken: keep
    assert f("the the the the the the the the") == ""
    assert f("What is your pricing for the pro plan?", 50) != ""
    assert f("[BLANK_AUDIO] hello there", 2000) == "hello there"


def test_prompt_echo_dropped(tmp_path):
    f, p = stt.clean_text, "We talked about EBITDA and ARR."
    assert f("We talked about EBITDA and ARR.", 3000, p) == "" and f("talked about EBITDA", 3000, p) == ""
    assert f("EBITDA?", 3000, p) == "EBITDA?"  # a lone spoken term still passes
    assert f("Can we estimate this EBITDA?", 3000, p) == "Can we estimate this EBITDA?"


def test_term_whole_word_on_final_text(tmp_path):
    from callrec.assist import route
    s = route.TermSpotter([{"id": "t1", "q": "EBITDA"}])
    # Invented utterances: a near-sounding phrase, "EBIT", or a larger word must never fire the term.
    assert s.spot("Please tap the arrow beside that caption. The layout looks odd. EBIT") == []
    assert s.spot("Maybe the auto mode stayed on.") == [] and s.spot("EBITDAR margins") == [] and s.spot("preEBITDA") == []
    assert s.spot("Please tap the arrow beside that caption. The layout looks odd. EBITDA appears in the next row.") == ["t1"]
    assert s.spot("Can we estimate this EBITDA?") == ["t1"] and s.spot("Our EBITDA estimate includes seasonal sales") == ["t1"]


# Optional synthetic speech corpus: synthesize each invented script below as a 16 kHz mono WAV, and point
# CALLREC_TEST_PROMPT_AUDIO_DIR at that directory. Short and longer contexts check prompt bias in both directions.
PROMPT_CASES = [
    ("term-absent-context.wav", "Please tap the arrow beside that caption. The layout looks odd. Maybe the auto mode stayed on.", False),
    ("term-absent-short.wav", "Maybe the auto mode stayed on.", False),
    ("term-absent-long.wav", "We can reopen the settings after this check. Please tap the arrow beside that caption. The layout looks odd. Maybe the auto mode stayed on.", False),
    ("term-present-short.wav", "EBITDA.", True),
    ("term-present-question.wav", "Can we estimate this EBITDA?", True),
    ("term-present-statement.wav", "Our EBITDA has grown steadily through this quarter.", True),
]


def test_whisper_prompt_on_scripted_audio(tmp_path):
    audio_dir = os.path.expanduser(os.environ.get("CALLREC_TEST_PROMPT_AUDIO_DIR", ""))
    if not audio_dir:
        raise unittest.SkipTest("set CALLREC_TEST_PROMPT_AUDIO_DIR to the optional synthetic speech corpus")
    import re
    from callrec.assist import prep
    model = os.path.expanduser("~/.cache/call-recorder/models/ggml-small.en.bin")
    if not (shutil.which("whisper-cli") and os.path.isfile(model)
            and all(os.path.isfile(os.path.join(audio_dir, filename)) for filename, _, _ in PROMPT_CASES)):
        raise unittest.SkipTest("synthetic speech clips, whisper-cli or small.en are missing")
    prompt = prep.whisper_prompt([{"q": "EBITDA"}])[0]
    for filename, script, said in PROMPT_CASES:
        wav = os.path.join(audio_dir, filename)
        out = subprocess.run(["whisper-cli", "-m", model, "-l", "en", "-nt", "-np", "--prompt", prompt, "-f", wav],
                             capture_output=True, text=True, check=True).stdout
        assert bool(re.search(r"\bEBITDA\b", out)) == said, (filename, script, out)


def test_vad_parse(tmp_path):
    out = ("Detected 2 speech segments:\nSpeech segment 0: start = 0.00, end = 323.00\n"
           "Speech segment 1: start = 400.50, end = 512.00\n")
    assert stt.parse_vad_segments(out) == [(0.0, 3.23), (4.005, 5.12)]


def _hdr(n):
    le = lambda v, k: v.to_bytes(k, "little")
    return (b"RIFF" + le(36 + n, 4) + b"WAVEfmt " + le(16, 4) + le(1, 2) + le(1, 2) + le(stt.SR, 4)
            + le(stt.SR * 2, 4) + le(2, 2) + le(16, 2) + b"data" + le(n, 4))


def test_hanging_vad_does_not_delay_utterance(tmp_path):
    """A VAD subprocess that sleeps 10 s must not delay the utterance event beyond the budget."""
    fake = tmp_path / "fake-vad"
    fake.write_text("#!/bin/sh\nsleep 10\n")
    fake.chmod(0o755)
    model = tmp_path / "vad.bin"
    model.write_bytes(b"x")
    s = stt.LiveSTT(str(tmp_path), on_event=lambda e: None, port=8199, models_dir=str(tmp_path))
    s.vad_exe, s.vad_model = str(fake), str(model)
    s.server.alive = lambda: True
    s.server.ready.set()
    s.server.post = lambda wav, prompt=None: "hello there world"
    events = []
    s.on_event = events.append
    p = tmp_path / "sys.wav"
    audio = silence(0.5, 15) + tone(1.0) + silence(1.5, 15)
    p.write_bytes(_hdr(len(audio) * 2) + audio.tobytes())
    tr = stt._Track("sys", 1)
    tr.tail, tr.start_wall = stt.WavTail(str(p)), time.time()
    s.threads = [threading.Thread(target=f, daemon=True) for f in (s._decode, s._dispatch)]
    for t in s.threads:
        t.start()
    t0 = time.time()
    s._finish(tr, 0.5, 1.5)
    try:
        while time.time() - t0 < 3 and not any(e["type"] == "utterance" for e in events):
            time.sleep(0.01)
        dt = time.time() - t0
        assert any(e["type"] == "utterance" for e in events), "utterance delayed by hanging VAD"
        assert dt < stt.VAD_BUDGET + 0.1, dt
        time.sleep(stt.VAD_BUDGET + 0.5)
        assert subprocess.run(["pgrep", "-f", str(fake)], capture_output=True).returncode != 0, "VAD process not killed"
    finally:
        s.stop()


def test_live(tmp_path):
    model = os.path.join(stt.MODELS_DIR, "ggml-small.en.bin")
    clip = os.path.join(CLIPS, "u01.wav")
    if not (CLIPS and shutil.which("whisper-server") and os.path.exists(model) and os.path.isfile(clip)):
        raise unittest.SkipTest("whisper-server, model or u01.wav in CALLREC_TEST_STT_CLIPS_DIR is missing")
    w = wave.open(clip)
    speech = array.array("h")
    speech.frombytes(w.readframes(w.getnframes()))
    audio = silence(0.5, 15) + speech + silence(1.5, 15)
    p = tmp_path / "sys.wav"
    p.write_bytes(_hdr(0))
    events = []
    s = stt.LiveSTT(str(tmp_path), on_event=events.append, port=8191)
    s.start()
    try:
        assert s.server.ready.wait(30), s.server.error
        raw = audio.tobytes()
        end_idx = int(0.5 * stt.SR) + len(speech)
        speech_end = None
        start = time.time()
        with open(p, "r+b") as f:
            for i in range(0, len(audio), CHUNK):  # grow in real time; rewrite the header each second
                f.seek(44 + i * 2)
                f.write(raw[i * 2:(i + CHUNK) * 2])
                if i % stt.SR == 0:
                    f.seek(0)
                    f.write(_hdr(min(i + CHUNK, len(audio)) * 2))
                f.flush()
                if i <= end_idx < i + CHUNK:
                    speech_end = time.time()
                while time.time() - start < (i + CHUNK) / stt.SR:
                    time.sleep(0.005)
        deadline = time.time() + 8
        while time.time() < deadline and not any(e["type"] == "utterance" for e in events):
            time.sleep(0.05)
        utt = [e for e in events if e["type"] == "utterance"]
        assert utt, events
        u = utt[0]
        print("  live: text=%r latency(speech end->text)=%.2fs wall-end_wall=%.2fs partials=%d" % (
            u["text"], u["wall"] - speech_end, u["wall"] - u["end_wall"], sum(e["type"] == "partial" for e in events)))
        assert u["wall"] - u["end_wall"] < 1.5, u
        assert abs(u["end_wall"] - speech_end) < 0.4, (u["end_wall"], speech_end)
        assert any(e["type"] == "speech_start" for e in events)
        assert len(u["text"].split()) >= 3
        assert s.decode_span("sys", 0.5, 0.5 + len(speech) / stt.SR).split()[:2] == u["text"].split()[:2]
        assert abs(s.track_time("sys", time.time()) - len(audio) / stt.SR) < 4
    finally:
        s.stop()


def test_never_reuses_a_foreign_whisper_port(tmp_path):
    """Security review #9: something else listening on the configured port is never used as our whisper-server."""
    import socket as so
    squat = so.socket()
    squat.bind(("127.0.0.1", 0))
    squat.listen(16)
    port = squat.getsockname()[1]
    try:
        assert stt._free_port(port) != port
        pids = stt._listener_pids(port)
        assert pids is None or os.getpid() in pids
        model = stt._model_path("small.en")
        if not shutil.which("whisper-server") or not os.path.exists(model):
            print("SKIP live server part (whisper-server or small.en missing)")
            return
        srv = stt.Server("small.en", port)
        srv.start()
        try:
            assert srv.ready.wait(60), srv.error
            assert srv.port != port and srv.proc.pid in (stt._listener_pids(srv.port) or {srv.proc.pid})
            assert isinstance(srv.post(stt.make_wav(stt.array.array("h", [0] * stt.SR))), str)
        finally:
            srv.stop()
    finally:
        squat.close()


def _tail_run(tmp_path, audio, post):
    s = stt.LiveSTT(str(tmp_path), on_event=lambda e: None, port=8199, models_dir=str(tmp_path), tracks=("sys",))
    s.vad_exe = None
    s.server.alive = lambda: True
    s.server.ready.set()
    s.server.post = post
    events = []
    s.on_event = events.append
    p = tmp_path / "sys.wav"
    raw, step = audio.tobytes(), int(stt.SR * 0.05) * 2       # the recorder appends 50 ms at a time (real time)
    p.write_bytes(_hdr(len(raw)) + raw[:step])
    s.threads = [threading.Thread(target=f, daemon=True) for f in (s._decode, s._dispatch)]
    for t in s.threads:
        t.start()
    tr = s.tracks["sys"]
    s._open(tr, False)
    start, i = time.monotonic(), step
    end = start + len(audio) / stt.SR + 6
    try:
        while time.monotonic() < end and not any(e["type"] == "utterance" for e in events):
            # Catch up after scheduling delays, just as a real audio callback does.
            target = min(len(raw), int((time.monotonic() - start) * stt.SR) * 2 + step)
            if i < target:
                with open(p, "ab") as f:
                    f.write(raw[i:target])
                i = target
            s._poll_track(tr)
            time.sleep(0.05)
        return events
    finally:
        s.stop()


def test_tail_partial_stands_in_for_the_final(tmp_path):
    """Trailing silence: the whole utterance is decoded once (a partial), and with no speech after it, that text is the
    final (no second decode, so the final lands sooner)."""
    calls = []

    def post(wav, prompt=None):
        calls.append(len(wav))
        return "what does it cost?"
    ev = _tail_run(tmp_path, silence(0.3, 15) + tone(1.2) + silence(1.5, 15), post)
    kinds = [e["type"] for e in ev]
    assert "utterance" in kinds and kinds.index("partial") < kinds.index("utterance"), kinds
    assert [e["text"] for e in ev if e["type"] == "utterance"] == ["what does it cost?"]
    assert len(calls) == kinds.count("partial"), (calls, kinds)   # partials only: no extra decode for the final


def test_speech_after_tail_partial_decodes_the_final(tmp_path):
    """Them pauses (a tail partial is taken) and goes on: the final is decoded afresh over the whole utterance."""
    calls = []

    def post(wav, prompt=None):
        calls.append(len(wav))
        return "first part" if len(calls) == 1 else "first part and the rest?"
    ev = _tail_run(tmp_path, silence(0.3, 15) + tone(1.2) + silence(0.35, 15) + tone(1.0) + silence(1.5, 15), post)
    assert [e["text"] for e in ev if e["type"] == "utterance"] == ["first part and the rest?"], ev
    assert len(calls) >= 2


if __name__ == "__main__":  # no pytest needed: python3 tests/test_stt.py
    import pathlib, tempfile
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                with tempfile.TemporaryDirectory() as t:
                    fn(pathlib.Path(os.path.realpath(t)))
            except unittest.SkipTest as exc:
                print("SKIP", name, "-", exc)
                continue
            print("PASS", name)
    print("ALL PASSED")
