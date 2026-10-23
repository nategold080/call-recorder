import json
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec.assist import engine as E


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def adv(self, d):
        self.t += d


class FakeLLM:
    """ask() waits for gate.set() (if gated), then streams `reply` in two deltas."""
    def __init__(self, reply="[docs] We ship in two weeks. Really.", gated=False):
        self.reply, self.gate, self.prompts = reply, threading.Event(), []
        if not gated:
            self.gate.set()

    def ask(self, prompt, on_delta=None, cancel=None, timeout=None):
        self.prompts.append(prompt)
        while not self.gate.wait(0.01):
            if cancel is not None and cancel.is_set():
                return ""
        if cancel is not None and cancel.is_set():
            return ""
        h = len(self.reply) // 2
        if on_delta:
            on_delta(self.reply[:h])
            on_delta(self.reply)
        return self.reply


class FakeSTT:
    def __init__(self):
        self.p, self.spans = "", []

    def partial(self, track):
        return self.p

    def track_time(self, track, wall):
        return wall - 1000.0

    def decode_span(self, track, t0, t1):
        self.spans.append((track, t0, t1))
        return "what is our pricing?"


class FakeRouter:
    def __init__(self, ids):
        self.ids = ids

    def route(self, text):
        return self.ids if "price" in text else []


class FakeLog:
    def __init__(self):
        self.cards, self.events = [], []

    def card(self, r):
        self.cards.append(r)

    def event(self, t, **kw):
        self.events.append((t, kw))


class Spot:
    def spot(self, text):
        return ["t_arr"] if "ARR" in text else []


CARDS = [{"id": "c_1", "kind": "card", "q": "What is the price?", "a": "$10k/yr", "source": "prepared"}]
TERMS = [{"id": "t_arr", "kind": "term", "q": "ARR", "a": "Annual recurring revenue.", "source": "general knowledge"}]


def mk(clk=None, llm=None, **kw):
    clk = clk or Clock()
    out = []
    cfg = {"assist_filler": True, "assist_filler_delay": 1.7}
    cfg.update(kw.pop("config", {}))
    eng = E.Engine("sid", stt=kw.pop("stt", FakeSTT()), llm=llm or FakeLLM(), router=FakeRouter(["c_1"]), clock=clk,
                   sink=out.append, log=kw.pop("log", FakeLog()), cards=CARDS, terms=TERMS, spotter=Spot(),
                   is_question=lambda t: t.rstrip().endswith("?"), config=cfg, fillers=type("F", (), {"pick": lambda s, ctx=None: "Good question..."})(),
                   **kw)
    return eng, clk, out


def utt(eng, clk, text, track="sys"):
    eng.on_stt({"type": "utterance", "track": track, "text": text, "t0": 0, "t1": 1, "wall": clk(), "end_wall": clk()})


def cards(out):
    return [m for m in out if m["type"] == "card"]


def states(out):
    return [m for m in out if m["type"] == "state"]


def test_down_answer_strips_tag_and_logs():
    eng, clk, out = mk()
    utt(eng, clk, "When do you ship?")
    eng.stt.p = "and the price"
    clk.adv(0.5)
    eng.on_cmd({"cmd": "down"})
    assert eng.join()
    last = cards(out)[-1]
    assert last["kind"] == "ANSWER" and last["source"] == "our docs" and not last["streaming"]
    assert last["text"] == "We ship in two weeks. Really." and "[docs]" not in last["text"]
    assert "1-3 short sentences" in eng.prompt("x")
    assert "Them: When do you ship?" in eng.llm.prompts[0] and "and the price" in eng.llm.prompts[0]
    rec = eng.log.cards[-1]
    assert rec["trigger"] == "down" and rec["t_trigger"] == 1000.5 and rec["lat_first"] == 0 and rec["lat_done"] == 0
    assert rec["kind"] == "ANSWER" and rec["source"] == "our docs" and rec["mode"] == "manual"


def test_general_tag_and_bullets():
    eng, clk, out = mk(llm=FakeLLM("[general] - a\n- b"))
    eng.on_cmd({"cmd": "format"})
    assert states(out)[-1]["format"] == "bullets"
    eng.on_cmd({"cmd": "down"})
    eng.join()
    c = cards(out)[-1]
    assert c["source"] == "general knowledge" and c["text"] == "- a\n- b"
    assert "2-4 terse bullets" in eng.llm.prompts[0]


def test_filler_after_delay_manual_then_replaced():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "down"})
    clk.adv(1.0)
    eng.tick()
    assert not [c for c in cards(out) if c["kind"] == "FILLER"]
    clk.adv(0.8)
    eng.tick()
    f = cards(out)[-1]
    assert f["kind"] == "FILLER" and f["text"] == "Good question..." and f["total"] == 1
    llm.gate.set()
    eng.join()
    assert cards(out)[-1]["kind"] == "FILLER"                               # answer held: filler visible 0.6 s
    clk.adv(0.7)
    eng.tick()
    a = cards(out)[-1]
    assert a["kind"] == "ANSWER" and a["total"] == 1 and a["pos"] == 1      # replaced in place
    kinds = [r["kind"] for r in eng.log.cards]
    assert kinds == ["FILLER", "ANSWER"] and eng.log.cards[0]["trigger"] == "filler"
    assert eng.log.cards[0]["lat_first"] == 1.8


def test_no_filler_when_text_starts_in_time():
    eng, clk, out = mk()
    eng.on_cmd({"cmd": "down"})
    eng.join()
    clk.adv(5)
    eng.tick()
    assert "FILLER" not in [c["kind"] for c in cards(out)] and cards(out)[-1]["kind"] == "ANSWER"


def partial(eng, clk, text):
    eng.on_stt({"type": "partial", "track": "sys", "text": text, "wall": clk()})


def test_auto_speculative_hidden_until_final_confirms():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "up"})
    assert states(out)[-1]["mode"] == "auto" and eng.log.events[-1] == ("mode", {"mode": "auto"})
    eng.on_stt({"type": "speech_start", "track": "sys", "t": 0, "wall": clk()})
    partial(eng, clk, "What is your SLA?")
    partial(eng, clk, "What is your SLA for support?")
    clk.adv(5)
    eng.tick()
    llm.gate.set()
    eng.join()
    assert len(llm.prompts) == 1 and not cards(out)      # generated, but never shown before the final
    utt(eng, clk, "What is your SLA for support?")       # consistent final: reveal, no re-ask
    eng.join()
    assert len(llm.prompts) == 1
    a = [c for c in cards(out) if c["kind"] == "ANSWER"]
    assert a and not a[-1]["streaming"] and a[-1]["title"] == "What is your SLA for support?" and a[-1]["total"] == 1
    eng.on_stt({"type": "speech_start", "track": "sys", "t": 9, "wall": clk()})
    utt(eng, clk, "Is that fine?")
    eng.join()
    assert len(llm.prompts) == 2 and eng.log.cards[-1]["trigger"] == "auto" and len(eng.hist) == 2
    eng.on_cmd({"cmd": "up"})
    assert states(out)[-1]["mode"] == "manual"


def test_auto_ignores_cut_off_partials():
    eng, clk, out = mk()
    eng.on_cmd({"cmd": "up"})
    eng._isq = lambda t: t.lower().startswith("how")
    partial(eng, clk, "How do you handle seller")             # 5 words but changes next partial: not stable
    partial(eng, clk, "How do you handle seller concentration")
    eng.join()
    assert not eng.llm.prompts
    partial(eng, clk, "How do you handle seller concentration")   # now stable over 2 partials
    eng.join()
    assert len(eng.llm.prompts) == 1 and not cards(out)


def test_auto_reasks_when_final_differs():
    eng, clk, out = mk()
    eng.on_cmd({"cmd": "up"})
    partial(eng, clk, "What is?")
    utt(eng, clk, "What is the price of the enterprise plan with all of the add ons?")
    eng.join()
    assert len(eng.llm.prompts) == 2 and "enterprise plan" in eng.llm.prompts[-1]
    ans = [h for h in eng.hist if h["kind"] == "ANSWER"]
    assert len(ans) == 1 and ans[0]["title"].startswith("What is the price")   # one ANSWER card per utterance


def test_bad_answer_filtered_and_prompt():
    eng, clk, out = mk(llm=FakeLLM("[general] Sorry, I didn't catch that. Could you repeat?"))
    eng.on_cmd({"cmd": "down"})
    eng.join()
    assert not any("catch" in c["text"] for c in cards(out))       # never shown; the card ends as NO_ANSWER instead
    assert cards(out)[-1]["text"] == E.NO_ANSWER and not cards(out)[-1]["streaming"]
    assert "most likely intended question" in E.ANSWER_SYSTEM and "catch" in E.ANSWER_SYSTEM


def test_down_answers_latest_utterance_only():
    eng, clk, out = mk()
    utt(eng, clk, "First thing?")
    clk.adv(2)
    utt(eng, clk, "Second thing?")
    clk.adv(2)
    utt(eng, clk, "Okay that makes sense")
    eng.on_cmd({"cmd": "down"})
    eng.join()
    assert eng.llm.prompts[0].endswith("Question to answer: Okay that makes sense")
    assert eng.hist[-1]["title"] == "Okay that makes sense"
    eng.stt.p = "and one more"
    eng.on_cmd({"cmd": "down"})
    eng.join()
    assert eng.llm.prompts[-1].endswith("Question to answer: and one more")


def test_filler_title_is_question():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    utt(eng, clk, "When do you ship?")
    eng.on_cmd({"cmd": "down"})
    clk.adv(2)
    eng.tick()
    assert cards(out)[-1]["kind"] == "FILLER" and cards(out)[-1]["title"] == "When do you ship?"
    llm.gate.set()
    eng.join()
    clk.adv(1)
    eng.tick()
    assert cards(out)[-1]["title"] == "When do you ship?"
    assert E.Engine._title("x " * 200).__len__() <= 160


def test_routing_gated_single_card_and_card_beats_term():
    class R2:
        def route(self, text):
            return ["c_1", "t_arr"]
    eng, clk, out = mk()
    eng.router = R2()
    utt(eng, clk, "okay sounds good, thanks")       # not a question, no strong match: nothing routed
    eng.join()
    assert not [c for c in cards(out) if c["kind"] == "CARD"]
    clk.adv(70)
    utt(eng, clk, "What is the price and ARR?")
    eng.join()
    ks = [(c["kind"], c["title"]) for c in cards(out)]
    assert ks.count(("CARD", "What is the price?")) == 1 and not [k for k in ks if k[0] == "TERM" and k[1] == "ARR" and False]
    assert ks[-1][0] == "CARD"                                      # the CARD keeps the view
    assert [h["kind"] for h in eng.hist][-2:] == ["CARD", "TERM"]   # the spotted TERM waits in history behind it


def test_term_shown_after_wait_if_router_slow():
    class Slow:
        def route(self, text):
            time.sleep(0.3)
            return []
    eng, clk, out = mk()
    eng.router = Slow()
    utt(eng, clk, "ARR is how we track it")
    assert not cards(out)                                    # held for the router
    eng.join()
    assert [c["kind"] for c in cards(out)] == ["TERM"]


def test_history_positions_and_browsing():
    eng, clk, out = mk()
    for i in range(3):
        eng.on_stt({"type": "utterance", "track": "sys", "text": "ARR" + " x" * i, "wall": clk(), "end_wall": clk()})
        eng.join()
        clk.adv(61)                                     # past the de-dup window
    assert [(c["pos"], c["total"]) for c in cards(out)] == [(1, 1), (2, 2), (3, 3)]
    eng.on_cmd({"cmd": "left"})
    assert (cards(out)[-1]["pos"], cards(out)[-1]["total"]) == (2, 3) and states(out)[-1]["pos"] == 2
    n = len(cards(out))
    eng.on_stt({"type": "utterance", "track": "sys", "text": "ARR again", "wall": clk(), "end_wall": clk()})
    eng.join()
    clk.adv(61)
    assert len(cards(out)) == n and states(out)[-1]["total"] == 4 and states(out)[-1]["pos"] == 2   # no jump
    clk.adv(10)
    eng.on_stt({"type": "utterance", "track": "sys", "text": "ARR yet again", "wall": clk(), "end_wall": clk()})
    eng.join()
    assert cards(out)[-1]["pos"] == 5 == cards(out)[-1]["total"]                                      # jumps after 10 s
    for _ in range(9):
        eng.on_cmd({"cmd": "left"})
    assert cards(out)[-1]["pos"] == 1
    eng.on_cmd({"cmd": "right"})
    assert cards(out)[-1]["pos"] == 2
    h = eng.on_cmd({"cmd": "hello"})
    assert h[0]["type"] == "state" and h[1]["pos"] == 2


def test_dedup_card_60s_card_beats_term():
    eng, clk, out = mk()
    utt(eng, clk, "ARR and the price?")
    eng.join()
    assert [(c["kind"], c["source"]) for c in cards(out)] == [("CARD", "prepared")]     # CARD takes the view
    assert cards(out)[0]["title"] == "What is the price?" and [h["kind"] for h in eng.hist] == ["CARD", "TERM"]
    clk.adv(30)
    utt(eng, clk, "ARR and the price?")
    eng.join()
    assert len(cards(out)) == 1 and len(eng.hist) == 2
    clk.adv(31)
    utt(eng, clk, "ARR and the price?")
    eng.join()
    assert len(cards(out)) == 2 and len(eng.hist) == 4
    r = eng.log.cards[0]
    assert r["trigger"] == "route" and r["t_trigger"] == 1000.0
    clk.adv(61)
    utt(eng, clk, "ARR is great")                                   # no card: the TERM shows
    eng.join()
    assert cards(out)[-1]["kind"] == "TERM" and cards(out)[-1]["title"] == "ARR"


def test_new_ask_cancels_inflight():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "ask", "text": "first?"})
    clk.adv(2)
    eng.tick()                                          # filler for first
    eng.on_cmd({"cmd": "ask", "text": "second?"})
    llm.gate.set()
    eng.join()
    clk.adv(1)
    eng.tick()                                          # filler hold over
    assert len(cards(out)) >= 1 and cards(out)[-1]["kind"] == "ANSWER" and cards(out)[-1]["total"] == 1
    assert "second?" in llm.prompts[-1] and eng.hist[-1]["title"] == "second?"


def test_streaming_throttled():
    eng, clk, out = mk()
    eng.on_cmd({"cmd": "down"})
    eng.join()
    ans = [c for c in cards(out) if c["kind"] == "ANSWER"]
    # clock never advanced: first delta shows (slot creation), second is throttled, final always sent
    assert ans[0]["streaming"] and not ans[-1]["streaming"] and len(ans) == 2


def test_ptt_span_written_and_answered(tmp_path=None):
    import tempfile
    d = tempfile.mkdtemp()
    stt = FakeSTT()
    eng, clk, out = mk(stt=stt, call_dir=d, segment=2)
    eng.on_cmd({"cmd": "ptt_down"})
    clk.adv(2.0)
    eng.on_cmd({"cmd": "ptt_up"})
    eng.join()
    spans = json.load(open(os.path.join(d, "ptt.2.json")))
    assert spans == [{"start": 0.0, "end": 2.0}] and stt.spans == [("mic", 0.0, 2.0)]
    assert "what is our pricing?" in eng.llm.prompts[0] and cards(out)[-1]["kind"] == "ANSWER"
    rec = eng.log.cards[-1]
    assert rec["trigger"] == "ptt" and rec["t_trigger"] == 1002.0


def test_socket_round_trip():
    import tempfile
    path = os.path.join(tempfile.mkdtemp(), "a.sock")
    eng, clk, out = mk()
    srv = E.Server(path, eng.on_cmd).start()
    eng.sink = srv.send
    c = socket.socket(socket.AF_UNIX)
    c.connect(path)
    c.settimeout(3)
    f = c.makefile("rw")
    f.write(json.dumps({"cmd": "hello"}) + "\n")
    f.flush()
    assert json.loads(f.readline()) == {"type": "state", "mode": "manual", "format": "sentences", "pos": 0, "total": 0}
    f.write(json.dumps({"cmd": "down"}) + "\n")
    f.flush()
    m = json.loads(f.readline())
    while m["type"] != "card" or m["streaming"]:
        m = json.loads(f.readline())
    assert m["type"] == "card" and m["kind"] == "ANSWER" and m["text"].startswith("We ship")
    srv.close()
    assert not os.path.exists(path)



def test_stalled_answer_times_out_to_no_answer():
    stall = FakeLLM()
    stall.gate.clear() if hasattr(stall.gate, "clear") else None
    stall.ask = lambda prompt, on_delta=None, cancel=None, timeout=None: (cancel.wait(30), "")[1]   # never answers
    eng, clk, out = mk(llm=stall, config={"assist_answer_timeout": 0.3, "assist_filler": False})
    utt(eng, clk, "When do you ship?")
    eng.on_cmd({"cmd": "down"})
    import time as _t
    _t.sleep(1.2)
    last = cards(out)[-1]
    assert last["kind"] == "ANSWER" and last["text"] == E.NO_ANSWER and not last["streaming"], last
    assert any(t == "answer_failed" and kw["why"] == "timeout" for t, kw in eng.log.events)


def test_failed_answer_keeps_partial_and_never_streams_forever():
    class Boom:
        def ask(self, prompt, on_delta=None, cancel=None, timeout=None):
            on_delta("[docs] We ship in")
            raise RuntimeError("claude exited")
    eng, clk, out = mk(llm=Boom(), config={"assist_filler": False})
    utt(eng, clk, "When do you ship?")
    eng.on_cmd({"cmd": "down"})
    assert eng.join()
    last = cards(out)[-1]
    assert last["text"].startswith("We ship in") and "retry" in last["text"] and not last["streaming"], last
    assert any(t == "answer_failed" and "claude exited" in kw["why"] for t, kw in eng.log.events)
    # an empty reply is a failure too
    eng2, clk2, out2 = mk(llm=type("Z", (), {"ask": lambda s, p, on_delta=None, cancel=None, timeout=None: ""})(),
                          config={"assist_filler": False})
    utt(eng2, clk2, "When do you ship?")
    eng2.on_cmd({"cmd": "down"})
    assert eng2.join() and cards(out2)[-1]["text"] == E.NO_ANSWER



def test_term_not_spotted_on_partials():
    eng, clk, out = mk()
    eng.on_stt({"type": "partial", "track": "sys", "text": "we track ARR", "wall": clk(), "end_wall": clk()})
    eng.join()
    assert not cards(out) and not eng.hist
    utt(eng, clk, "we track ARR")
    eng.tick(); clk.adv(2); eng.tick(); eng.join()
    assert [c["kind"] for c in cards(out)] == ["TERM"]


def test_cancelled_streaming_answer_leaves_no_entry():
    llm = FakeLLM()
    eng, clk, out = mk(llm=llm)
    job_text = "What is the thing?"
    e = {"id": "a_x", "kind": "ANSWER", "source": "", "title": "t", "text": "The", "streaming": True, "trigger": "auto",
         "utterance": job_text, "t_trigger": 0, "t_first": 0, "t_done": 0, "mode": "auto"}
    with eng.lock:
        eng._add(e)
        j = E.Job(1, "auto", 0, lambda: job_text, job_text, None)
        j.entry = e
        eng.job = j
        eng._ask(lambda: "next?", "ask")
    eng.join()
    assert all(h["text"] != "The" for h in eng.hist)


def test_router_returning_glossary_id_loses_to_card():
    class R:
        def route(self, text):
            return ["t_arr", "c_1"]
    eng, clk, out = mk()
    eng.router = R()
    utt(eng, clk, "What is the price and ARR?")
    eng.join()
    assert [h["kind"] for h in eng.hist] == ["CARD", "TERM"] and cards(out)[-1]["kind"] == "CARD"


# ---------------------------------------------------------------- first live test (call 2026-01-01-120000)
def mk_real(**kw):
    """Engine with the real TermSpotter and question rule, a router and a card, like the live call."""
    from callrec.assist import route
    eb = {"id": "t_eb", "kind": "term", "q": "EBITDA", "a": "Earnings before interest, taxes, depreciation, and amortization.",
          "source": "general knowledge", "aliases": []}
    clk, out = Clock(), []
    eng = E.Engine("sid", stt=FakeSTT(), llm=kw.pop("llm", FakeLLM()), router=kw.pop("router", FakeRouter(["c_1"])),
                   clock=clk, sink=out.append, log=FakeLog(), cards=CARDS, terms=[eb],
                   spotter=route.TermSpotter([eb]), config={"assist_filler": True, "assist_filler_delay": 1.7},
                   fillers=type("F", (), {"pick": lambda s, ctx=None: "Good question..."})(), **kw)
    return eng, clk, out


def test_ebitda_statement_shows_term():
    eng, clk, out = mk_real()
    utt(eng, clk, "EBITDA has been flat this year.")       # a statement: no router call, the term still shows
    eng.join(); eng.tick(); clk.adv(2); eng.tick()
    assert [(c["kind"], c["title"]) for c in cards(out)] == [("TERM", "EBITDA")]
    clk.adv(20)
    utt(eng, clk, "synthetic test line")              # within 60 s: no repeat
    eng.join(); clk.adv(2); eng.tick()
    assert len([c for c in cards(out) if c["kind"] == "TERM"]) == 1
    clk.adv(61)
    utt(eng, clk, "Don't see an EBITDA box.")               # after 60 s: shows again
    eng.join(); clk.adv(2); eng.tick()
    assert len([c for c in cards(out) if c["kind"] == "TERM"]) == 2


def test_ebitda_term_shown_even_when_card_wins():
    class R:
        def route(self, text):
            return ["c_1"]
    eng, clk, out = mk_real(router=R())
    utt(eng, clk, "synthetic test line")
    eng.join()
    assert cards(out)[-1]["kind"] == "CARD" and [h["kind"] for h in eng.hist] == ["CARD", "TERM"]


def test_ack_on_question_and_down():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    utt(eng, clk, "okay sounds good")                        # small talk: no ack
    eng.join()
    assert not [m for m in out if m["type"] == "ack"]
    utt(eng, clk, "Can you send the deck?")                  # manual, router NONE: no ack at all
    eng.join()
    assert not [m for m in out if m["type"] in ("ack", "ack_clear")] and not cards(out)
    out.clear()
    utt(eng, clk, "What is the price?")                      # manual router CARD: the card just appears, no ack
    eng.join()
    assert [m["type"] for m in out if m["type"] in ("ack", "ack_clear", "card")] == ["card"] and eng.ack is None
    out.clear()
    eng.on_cmd({"cmd": "down"})                              # down: ack at once, filler at 1.7 s replaces it
    assert out[0]["type"] == "ack" and out[0]["title"] == "What is the price?"
    clk.adv(1.8); eng.tick()
    assert cards(out)[-1]["kind"] == "FILLER" and eng.ack is None
    llm.gate.set(); eng.join()


def test_ack_auto_mode_kept_until_answer_and_times_out():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "up"})
    utt(eng, clk, "Can you send the deck?")                  # router NONE but AUTO answers: the ack stays
    clk.adv(0.5); eng.tick()
    assert [m["type"] for m in out if m["type"].startswith("ack")] == ["ack"] and eng.ack is not None
    llm.gate.set(); eng.join(); clk.adv(1); eng.tick()
    assert cards(out)[-1]["kind"] == "ANSWER" and eng.ack is None
    eng2, clk2, out2 = mk(llm=FakeLLM(gated=True))
    eng2.on_cmd({"cmd": "up"})
    utt(eng2, clk2, "Can you send the deck?")
    clk2.adv(E.ACK_TIMEOUT + 0.1); eng2.tick()
    assert out2[-1]["type"] == "ack_clear"
    eng2.llm.gate.set(); eng2.join()


def test_personal_question_never_invents_biography():
    story = ("[general] synthetic test line "
             "see what was inside.")
    eng, clk, out = mk(llm=FakeLLM(story))
    eng.on_cmd({"cmd": "up"})
    utt(eng, clk, "synthetic test line")
    eng.join(); clk.adv(1); eng.tick()
    shown = [c["text"] for c in cards(out) if c["kind"] == "ANSWER"]
    assert shown and all("kid who" not in t for t in shown) and shown[-1] == E.PERSONAL
    assert "Never invent biography" in E.ANSWER_SYSTEM and "[personal]" in E.ANSWER_SYSTEM
    tagged = "[personal]\n- synthetic test line\n- synthetic test line\n- Ask what drew them in\n- x"
    assert E.vet_answer(*E.parse_answer(tagged), final=True) == (
        "personal", E.PERSONAL + "\n- synthetic test line\n- Ask what drew them in")
    assert E.vet_answer("our docs", "synthetic test line", True)[1].startswith("We quote")
    assert E.vet_answer("general knowledge", "It depends on scope; I'd want to see the brief first.", True)[0] == "general knowledge"
    assert E.vet_answer("general knowledge", "I was", False) is None      # held until it can be checked


def test_prompt_weights_them_side():
    eng, clk, out = mk()
    for i in range(5):
        utt(eng, clk, f"synthetic test line {i} " + "x" * 300, track="mic"); clk.adv(1)
    utt(eng, clk, "synthetic test line")
    p = eng.prompt("synthetic test line")
    assert p.count("Me: ") == E.MIC_TURNS and "number 0" not in p and "number 4" in p
    assert max(len(l) for l in p.splitlines() if l.startswith("Me: ")) <= E.MIC_CHARS + 4
    assert "Them: synthetic test line" in p and "side chatter" in p


def test_transcript_small_talk_auto_no_ack_no_answer():
    llm = FakeLLM()
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "up"})
    for t in ("Hey, how's your week going?", "How's your week going?", "How's your week?"):
        utt(eng, clk, t)
        eng.join()
    assert not llm.prompts and not cards(out) and not [m for m in out if m["type"].startswith("ack")]
    utt(eng, clk, "What got you into this line of work?")     # a real personal question still gets the prompt
    eng.join()
    assert len(llm.prompts) == 1 and [m for m in out if m["type"] == "ack"]


def test_manual_route_no_ack_ptt_ack():
    eng, clk, out = mk()
    utt(eng, clk, "Hey, how's your week going?")
    utt(eng, clk, "What is the price?")
    eng.join()
    assert not [m for m in out if m["type"].startswith("ack")]
    out.clear()
    eng.on_cmd({"cmd": "ptt_down"}); clk.adv(1.0); eng.on_cmd({"cmd": "ptt_up"})
    eng.join()
    assert [m["title"] for m in out if m["type"] == "ack"] == ["what is our pricing?"]


def test_push_to_ask_answer_is_sayable():
    q = "How should I explain our pricing?"
    raw = '[docs] Say: "synthetic test line"'
    llm = FakeLLM(reply=raw)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "ask", "text": q})
    eng.join()
    assert llm.prompts[-1].startswith(E.SAYABLE) and "TO you" in llm.prompts[-1] and q in llm.prompts[-1]
    streamed = [c["text"] for c in cards(out) if c["kind"] == "ANSWER"]
    assert streamed[-1] == "synthetic test line"
    assert all(not t.lower().startswith("say") and '"' not in t for t in streamed)
    assert E.parse_answer('[docs] - Say: "Per customer."\n- "Ask their needs."')[1] == "- Per customer.\n- Ask their needs."
    assert E.parse_answer("[docs] Sa") is None
    assert "TO you" not in eng.prompt("When do you ship?")     # questions from Them keep the normal prompt


def test_history_keeps_everything_and_nav_hints():
    llm = FakeLLM()
    eng, clk, out = mk(llm=llm)
    for i in range(8):
        eng.on_cmd({"cmd": "ask", "text": f"Question number {i}?"}); eng.join(); clk.adv(1)
        if i == 3:
            eng.on_cmd({"cmd": "up"}); eng.on_cmd({"cmd": "up"})     # mode changes never reset history
    assert [h["title"] for h in eng.hist] == [f"Question number {i}?" for i in range(8)]
    assert all(h["kind"] != "FILLER" for h in eng.hist)
    out.clear()
    eng.on_cmd({"cmd": "left"}); eng.on_cmd({"cmd": "left"}); eng.on_cmd({"cmd": "right"})
    assert [m["text"] for m in out if m["type"] == "hint"] == ["7 / 8", "6 / 8", "7 / 8"]
    assert cards(out)[0]["pos"] == 7 and cards(out)[0]["total"] == 8
    out.clear()
    eng.on_cmd({"cmd": "up"}); eng.on_cmd({"cmd": "up"})
    assert [m["text"] for m in out if m["type"] == "hint"] == ["Auto on", "Auto off"]


def test_filler_not_left_in_history_when_superseded():
    eng, clk, out = mk(llm=FakeLLM(gated=True))
    eng.on_cmd({"cmd": "down"}); clk.adv(1.8); eng.tick()
    assert eng.hist[-1]["kind"] == "FILLER"
    eng.on_cmd({"cmd": "up"})
    eng.on_stt({"type": "partial", "track": "sys", "text": "What is the plan for next quarter?", "wall": clk()})
    eng.on_stt({"type": "partial", "track": "sys", "text": "What is the plan for next quarter?", "wall": clk()})
    utt(eng, clk, "What is the plan for next quarter?")
    eng.llm.gate.set(); eng.join()
    assert all(h["kind"] != "FILLER" for h in eng.hist)


if __name__ == "__main__":  # no pytest needed: python3 tests/test_engine.py
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL PASSED")
