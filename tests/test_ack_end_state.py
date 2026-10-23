"""Every ack (the "…" dots / "Waiting for the end of the question…") ends: its answer replaces it, or it becomes
NO_ANSWER within a hard cap, or (an AUTO non-question, a superseded ask, an engine going away) it is cleared.
Mocked LLM and decision layer; no audio, no claude. Run: python3 tests/test_ack_end_state.py"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec.assist import engine as E  # noqa: E402
from callrec.assist.llm import LLMError  # noqa: E402
from test_engine import FakeLLM, FakeSTT, Labels, cards, mk, partial, until, utt  # noqa: E402


def resolved(out):
    """The panel's view: the last ack shown was followed by a card or by its own ack_clear."""
    last = max((i for i, m in enumerate(out) if m["type"] == "ack"), default=None)
    if last is None:
        return True
    kid = out[last]["id"]
    return any(m["type"] == "card" or (m["type"] == "ack_clear" and m["id"] == kid) for m in out[last + 1:])


class RaisingLLM:
    """Streams `pre` (if any) once the gate opens, then raises like a claude process that exited mid-turn."""
    def __init__(self, pre="", gated=False, err="claude exited"):
        self.pre, self.err, self.gate, self.prompts = pre, err, threading.Event(), []
        if not gated:
            self.gate.set()

    def ask(self, prompt, on_delta=None, cancel=None, timeout=None):
        self.prompts.append(prompt)
        self.gate.wait(5)
        if self.pre and on_delta:
            on_delta(self.pre)
        raise LLMError(self.err)


class HangingLLM:
    """Ignores its timeout (a wedged stdin write, a stuck session lock): only the engine's watchdog ends it."""
    def __init__(self):
        self.release, self.prompts = threading.Event(), []

    def ask(self, prompt, on_delta=None, cancel=None, timeout=None):
        self.prompts.append(prompt)
        self.release.wait(10)
        return ""


class HangingLabels:
    def __init__(self, raise_=False):
        self.release, self.raise_ = threading.Event(), raise_

    def label(self, text, recent=()):
        if self.raise_:
            raise RuntimeError("decision API 500")
        self.release.wait(10)
        return "business_question_to_us"


def speak(eng, clk):
    eng.on_stt({"type": "speech_start", "track": "sys", "t": 0, "wall": clk()})


# ---------------------------------------------------------------- waiting_question
def test_waiting_question_trailed_off_with_nothing_heard_says_no_answer():
    eng, clk, out = mk(llm=FakeLLM(), config={"assist_bind_wait": 0.2})
    speak(eng, clk)                                          # speech started, STT never produced a word
    eng.on_cmd({"cmd": "down"})
    assert out[-1].get("state") == "waiting_question"
    eng.join()
    assert cards(out)[-1]["text"] == E.NO_ANSWER and eng.ack is None and resolved(out)
    assert not eng.llm.prompts                               # nothing to answer: no guess at an old line


def test_waiting_question_trailed_off_answers_what_was_heard():
    eng, clk, out = mk(llm=FakeLLM("[general] About two weeks."), config={"assist_bind_wait": 0.2})
    speak(eng, clk)
    partial(eng, clk, "How long would the")
    eng.on_cmd({"cmd": "down"})
    eng.join()
    assert eng.llm.prompts[-1].endswith("Question to answer: How long would the")
    assert cards(out)[-1]["kind"] == "ANSWER" and resolved(out)


def test_waiting_question_keeps_waiting_while_them_still_talks():
    eng, clk, out = mk(llm=FakeLLM(), config={"assist_bind_wait": 0.3})
    speak(eng, clk)
    partial(eng, clk, "So what I wanted")
    eng.on_cmd({"cmd": "down"})
    for w in ("to ask", "is how", "long it"):                # a partial every 0.15 s for 0.45 s: quiet timer restarts
        time.sleep(0.15)
        partial(eng, clk, "So what I wanted " + w)
    assert not eng.llm.prompts                               # 0.45 s > bind_wait, but they never went quiet
    utt(eng, clk, "So what I wanted to ask is how long it takes?")
    eng.join()
    assert eng.llm.prompts[-1].endswith("how long it takes?") and resolved(out)


def test_waiting_question_backstop_when_resolve_wedges():
    class WedgedSTT(FakeSTT):
        def __init__(self):
            super().__init__()
            self.release = threading.Event()

        def partial(self, track):
            self.release.wait(10)                            # the whisper call never returns
            return ""
    stt = WedgedSTT()
    eng, clk, out = mk(llm=FakeLLM(), stt=stt, config={"assist_bind_wait": 0.05})
    speak(eng, clk)
    eng.on_cmd({"cmd": "down"})
    time.sleep(0.2)
    clk.adv(0.05 + 2.1); eng.tick()                          # ~6 s cap after the last partial (here 0.05 + 2)
    assert cards(out)[-1]["text"] == E.NO_ANSWER and eng.ack is None and resolved(out)
    stt.release.set(); eng.join()
    assert cards(out)[-1]["text"] == E.NO_ANSWER and not eng.llm.prompts   # the late resolve shows nothing


def test_waiting_question_keepalive_and_hello_keep_state():
    eng, clk, out = mk(llm=FakeLLM(), config={"assist_bind_wait": 30})
    speak(eng, clk)
    eng.on_cmd({"cmd": "down"})
    kid = out[-1]["id"]
    hello = eng.on_cmd({"cmd": "hello"})
    assert {"type": "ack", "id": kid, "title": "", "state": "waiting_question"} in hello
    for _ in range(3):                                       # Them still talking: resent every 5 s for the panel
        clk.adv(E.ACK_KEEPALIVE); partial(eng, clk, "and another thing"); eng.tick()
    acks = [m for m in out if m["type"] == "ack"]
    assert len(acks) == 4 and all(m["id"] == kid and m.get("state") == "waiting_question" for m in acks)
    utt(eng, clk, "And what does it cost?")
    eng.join(); clk.adv(1); eng.tick()
    assert resolved(out)


# ---------------------------------------------------------------- decision layer
def test_decision_error_falls_back_to_local_rule():
    eng, clk, out = mk(llm=FakeLLM(), classifier=HangingLabels(raise_=True))
    eng.on_cmd({"cmd": "up"})
    utt(eng, clk, "How long would the integration take?")
    eng.join(); clk.adv(1); eng.tick()
    assert cards(out)[-1]["kind"] == "ANSWER" and resolved(out)


def test_decision_timeout_never_blocks_and_ends():
    lab = HangingLabels()
    eng, clk, out = mk(llm=FakeLLM(), classifier=lab, config={"assist_decide_cap": 0.2})
    eng.on_cmd({"cmd": "up"})
    utt(eng, clk, "How long would the integration take?")
    assert until(lambda: cards(out) and cards(out)[-1]["kind"] == "ANSWER")
    assert "decision_timeout" in [e[0] for e in eng.log.events] and resolved(out)
    lab.release.set()


def test_decision_non_question_is_quiet():
    eng, clk, out = mk(llm=FakeLLM(), classifier=Labels({"Is that right?": "statement_or_reaction"}))
    eng.on_cmd({"cmd": "up"}); out.clear()
    utt(eng, clk, "Is that right?")
    eng.join(); clk.adv(E.ACK_TIMEOUT + 1); eng.tick()
    assert not [m for m in out if m["type"] in ("ack", "card")]


def test_auto_acked_answer_error_says_no_answer():
    llm = RaisingLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "up"})
    utt(eng, clk, "How long would the integration take?")
    assert until(lambda: eng.ack is not None)                # labelled business: the dots are up
    llm.gate.set(); eng.join()
    assert cards(out)[-1]["text"] == E.NO_ANSWER and eng.ack is None and resolved(out)


def test_auto_hidden_answer_error_is_quiet():
    lab = HangingLabels()
    eng, clk, out = mk(llm=RaisingLLM(), classifier=lab)
    eng.on_cmd({"cmd": "up"}); out.clear()
    utt(eng, clk, "How long would the integration take?")
    time.sleep(0.2)                                          # the answer failed while still hidden
    lab.release.set(); eng.join()
    assert not [m for m in out if m["type"] in ("ack", "card")]


def test_auto_skipped_question_never_touches_the_panel():
    """A personal / non-business question in AUTO: not an ack, a "...", a clear, a card or a filler, even with a card up
    and a slow gate (the previous card must not flicker)."""
    class SlowLabels:
        def __init__(self, lab):
            self.lab = lab

        def label(self, text, recent=()):
            time.sleep(0.15)
            return self.lab
    for lab in ("personal_question", "unclear", "small_talk", "statement_or_reaction"):
        eng, clk, out = mk(llm=FakeLLM(), classifier=SlowLabels(lab))
        eng.on_cmd({"cmd": "up"})
        utt(eng, clk, "How long would the integration take?"); eng.join()   # an earlier answer card is up
        out.clear(); eng.tick(); clk.adv(5); eng.tick()
        eng.on_stt({"type": "partial", "track": "sys", "text": "What got you into this?", "wall": clk()})
        utt(eng, clk, "What got you into this?")
        time.sleep(0.05)
        assert eng.ack is None                               # while the gate is still deciding
        eng.join(); clk.adv(3); eng.tick()
        assert not [m for m in out if m["type"] in ("ack", "ack_clear", "card")], (lab, out)


# ---------------------------------------------------------------- answer jobs
def test_answer_error_and_mid_turn_exit():
    eng, clk, out = mk(llm=RaisingLLM())
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"}); eng.join()
    assert cards(out)[-1]["text"] == E.NO_ANSWER and resolved(out)
    eng, clk, out = mk(llm=RaisingLLM(pre="[docs] About two"))      # the process recycled mid-answer
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"}); eng.join()
    assert cards(out)[-1]["text"].endswith("(cut off. ⌃⌥↓ to retry.)") and resolved(out)


def test_answer_budget_watchdog_when_llm_ignores_timeout():
    llm = HangingLLM()
    eng, clk, out = mk(llm=llm, config={"assist_answer_timeout": 0.2, "assist_filler": False})
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"})
    assert until(lambda: cards(out) and cards(out)[-1]["text"] == E.NO_ANSWER, 3)
    assert resolved(out)
    llm.release.set(); eng.join()


def test_ack_deadline_backstop_fails_the_answer():
    eng, clk, out = mk(llm=FakeLLM(gated=True), config={"assist_filler": False})
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"})
    assert until(lambda: eng.llm.prompts)
    clk.adv(E.ANSWER_TIMEOUT + 2.1); eng.tick()
    assert cards(out)[-1]["text"] == E.NO_ANSWER and resolved(out)
    eng.llm.gate.set(); eng.join()
    assert cards(out)[-1]["text"] == E.NO_ANSWER             # a late answer does not resurrect the failed job


def test_failure_held_behind_filler_still_lands():
    eng, clk, out = mk(llm=FakeLLM(gated=True))
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"})
    assert until(lambda: eng.llm.prompts)
    clk.adv(1.8); eng.tick()
    assert cards(out)[-1]["kind"] == "FILLER"
    eng._fail(eng.job, "timeout")                           # the watchdog fires right after the filler showed
    clk.adv(0.7); eng.tick()
    assert cards(out)[-1]["text"] == E.NO_ANSWER
    eng.llm.gate.set(); eng.join()


def test_superseded_by_newer_job():
    eng, clk, out = mk(llm=FakeLLM(gated=True))
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"})
    k1 = out[-1]["id"]
    eng.on_cmd({"cmd": "ptt_down"}); clk.adv(1); eng.on_cmd({"cmd": "ptt_up"})   # push-to-ask replaces it
    assert {"type": "ack_clear", "id": k1} in out                # no dots left over for the dropped ask
    eng.llm.gate.set(); eng.join(); clk.adv(1); eng.tick()
    assert cards(out)[-1]["kind"] == "ANSWER" and resolved(out)
    eng, clk, out = mk(llm=FakeLLM(gated=True), config={"assist_filler": False})
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"}); eng.on_cmd({"cmd": "down"})      # ↓ twice: the second ack replaces the first
    assert [m["type"] for m in out if m["type"].startswith("ack")] == ["ack", "ack"]
    eng.llm.gate.set(); eng.join(); clk.adv(1); eng.tick()
    assert resolved(out)


def test_ack_whose_job_ended_without_a_card_is_cleared():
    eng, clk, out = mk(llm=FakeLLM(gated=True))
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"})
    eng.job.cancel.set()                                     # any path that drops the job without touching its ack
    eng.tick()
    assert eng.ack is None and resolved(out)
    eng.llm.gate.set(); eng.join()


# ---------------------------------------------------------------- mode toggles, restart
def test_mode_toggle_mid_answer():
    eng, clk, out = mk(llm=FakeLLM(gated=True))
    utt(eng, clk, "How long does it take?")
    eng.on_cmd({"cmd": "down"})
    eng.on_cmd({"cmd": "up"}); eng.on_cmd({"cmd": "up"})       # AUTO on and off while the answer streams
    eng.llm.gate.set(); eng.join(); clk.adv(2); eng.tick()
    assert cards(out)[-1]["kind"] == "ANSWER" and resolved(out)
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "up"})
    utt(eng, clk, "How long would the integration take?")
    assert until(lambda: eng.ack is not None)
    eng.on_cmd({"cmd": "up"})                                # AUTO off with its acked answer in flight
    clk.adv(E.ACK_TIMEOUT + 0.1); eng.tick()
    assert cards(out)[-1]["text"] == E.NO_ANSWER and resolved(out)
    llm.gate.set(); eng.join()
    eng, clk, out = mk(llm=FakeLLM(gated=True))
    eng.on_cmd({"cmd": "up"})
    partial(eng, clk, "What is the price?")                  # a speculative (hidden) answer starts
    eng.on_cmd({"cmd": "up"}); eng.join(); clk.adv(E.ACK_TIMEOUT + 1); eng.tick()
    assert not [m for m in out if m["type"] == "ack"] and resolved(out)
    eng.llm.gate.set()


def test_engine_restart_clears_ack():
    eng, clk, out = mk(llm=FakeLLM(gated=True))
    speak(eng, clk)
    eng.on_cmd({"cmd": "down"})
    kid = out[-1]["id"]
    eng.close()                                              # recording stopped / engine restarting
    assert out[-1] == {"type": "ack_clear", "id": kid} or {"type": "ack_clear", "id": kid} in out
    assert eng.ack is None and resolved(out)
    eng.llm.gate.set(); eng.join()


# ---------------------------------------------------------------- no raw question before the final title
def test_raw_question_never_sent_before_final_title():
    raw = "Hey so I was wondering, what is your SLA for support on the enterprise plan?"
    llm = FakeLLM("Q: Support SLA?\n[docs] Four hours. Always.", gated=True)
    eng, clk, out = mk(llm=llm)
    utt(eng, clk, raw)
    out.clear()
    eng.on_cmd({"cmd": "down"})
    clk.adv(1.0); eng.tick()                                 # decided, routing/condensing still pending
    assert out and all(m["type"] == "ack" and m["title"] == "" and m.get("state") == "waiting_question" for m in out)
    llm.gate.set()
    eng.join()
    assert not any(raw in str(m) for m in out)               # the raw text is in no message at all
    cs = cards(out)
    assert cs and all(c["title"] == "Support SLA?" for c in cs) and eng.ack is None and resolved(out)


def test_filler_and_no_answer_carry_no_raw_question():
    raw = "Hey so what is your SLA for support on the enterprise plan?"
    eng, clk, out = mk(llm=RaisingLLM(gated=True))
    utt(eng, clk, raw)
    out.clear()
    eng.on_cmd({"cmd": "down"})
    clk.adv(2); eng.tick()                                   # the 1.7 s filler still comes, without the raw title
    assert cards(out)[-1]["kind"] == "FILLER" and cards(out)[-1]["title"] == ""
    eng.llm.gate.set()
    eng.join()
    clk.adv(2); eng.tick()
    assert cards(out)[-1]["text"] == E.NO_ANSWER and cards(out)[-1]["title"] == ""
    assert not any(raw in str(m) for m in out)


if __name__ == "__main__":  # no pytest needed
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL PASSED")
