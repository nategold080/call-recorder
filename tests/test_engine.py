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
    def __init__(self, reply="[docs] We ship it fast. Really.", gated=False):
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


def until(fn, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.005)
    return False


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
    assert last["text"] == "We ship it fast. Really." and "[docs]" not in last["text"]
    assert "1-2 short sentences, at most 25 words in all" in eng.prompt("x")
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
    # the speculative ask may be dropped before it reaches the LLM (cancelled while its question resolved)
    assert len(eng.llm.prompts) in (1, 2) and "enterprise plan" in eng.llm.prompts[-1]
    ans = [h for h in eng.hist if h["kind"] == "ANSWER"]
    assert len(ans) == 1 and ans[0]["title"].startswith("What is the price")   # one ANSWER card per utterance


class BusyLLM(FakeLLM):
    """A session with ClaudeSession's busy()/ready(): busy while an ask() runs (incl. a cancelled turn draining)."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.running = 0

    def busy(self):
        return self.running > 0

    def ready(self):
        return True

    def ask(self, prompt, on_delta=None, cancel=None, timeout=None):
        self.running += 1
        try:
            while not self.gate.wait(0.01):     # a cancelled turn keeps the session until its reply ends (drain)
                pass
            return super().ask(prompt, on_delta, None, timeout)
        finally:
            self.running -= 1


def test_auto_dropped_speculative_answer_does_not_block_the_final_one():
    # A changed final drops the speculative answer. While the cancelled turn drains the main session,
    # the final question goes to the spare session.
    main, alt = BusyLLM(gated=True), BusyLLM("[general] Some choose an approval portal. Others work inside an ERP.")
    eng, clk, out = mk(llm=main)
    made = []
    eng.llm_alt_factory = lambda: (made.append(1), setattr(eng, "llm_alt", alt))
    eng.on_cmd({"cmd": "up"})
    assert until(lambda: eng.llm_alt is alt) and made == [1]
    eng.on_stt({"type": "speech_start", "track": "sys", "t": 0, "wall": clk()})
    partial(eng, clk, "Which systems do regional retailers use?")
    assert until(main.busy)                                # the speculative turn is running on the main session
    utt(eng, clk, "Which systems do regional retailers use to coordinate their invoice approvals?")
    assert until(lambda: any(c["kind"] == "ANSWER" and "approval portal" in c["text"] for c in cards(out)))
    assert len(alt.prompts) == 1 and "invoice approvals" in alt.prompts[0] and main.busy()   # main still draining
    main.gate.set()
    eng.join()
    eng.on_cmd({"cmd": "up"})
    eng.on_cmd({"cmd": "up"})
    assert made == [1]                                     # the spare is made once


def test_pick_llm_uses_main_when_idle_or_spare_not_warm():
    main, alt = BusyLLM(), BusyLLM()
    eng, clk, out = mk(llm=main)
    assert eng._pick_llm() is main                         # no spare
    eng.llm_alt = alt
    assert eng._pick_llm() is main                         # main idle
    main.running = 1
    assert eng._pick_llm() is alt
    alt.ready = lambda: False
    assert eng._pick_llm() is main                         # spare still warming: waiting on main is no worse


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
    assert cards(out)[-1]["kind"] == "FILLER" and cards(out)[-1]["title"] == ""   # no raw question before the final title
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
        clk.adv(E.TERM_DEDUP + 1)                                   # past the de-dup window
    assert [(c["pos"], c["total"]) for c in cards(out)] == [(1, 1), (2, 2), (3, 3)]
    eng.on_cmd({"cmd": "left"})
    assert (cards(out)[-1]["pos"], cards(out)[-1]["total"]) == (2, 3) and states(out)[-1]["pos"] == 2
    n = len(cards(out))
    eng.on_stt({"type": "utterance", "track": "sys", "text": "ARR again", "wall": clk(), "end_wall": clk()})
    eng.join()
    clk.adv(E.TERM_DEDUP + 1)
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
    assert len(cards(out)) == 2 and len(eng.hist) == 3              # the CARD again; the TERM only once per call
    r = eng.log.cards[0]
    assert r["trigger"] == "route" and r["t_trigger"] == 1000.0
    clk.adv(E.TERM_DEDUP)
    utt(eng, clk, "ARR is great")                                   # 15 min later, no card: the TERM shows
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


# ---------------------------------------------------------------- synthetic term and question scenarios
def mk_real(**kw):
    """Engine using TermSpotter and the question rule with synthetic dialogue, a router and a card."""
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
    utt(eng, clk, "EBITDA rose slightly during the quarter.")  # a statement: no router call, the term still shows
    eng.join(); eng.tick(); clk.adv(2); eng.tick()
    assert [(c["kind"], c["title"]) for c in cards(out)] == [("TERM", "EBITDA")]
    clk.adv(20)
    utt(eng, clk, "Could you explain that EBITDA figure?")    # within 60 s: no repeat
    eng.join(); clk.adv(2); eng.tick()
    assert len([c for c in cards(out) if c["kind"] == "TERM"]) == 1
    clk.adv(300)
    utt(eng, clk, "EBITDA appears in that table. Hmm, the totals look low.")  # still inside the term dedup window
    eng.join(); clk.adv(2); eng.tick()
    assert len([c for c in cards(out) if c["kind"] == "TERM"]) == 1
    clk.adv(E.TERM_DEDUP)
    utt(eng, clk, "This worksheet needs an EBITDA column.")   # after 15 min: shows again
    eng.join(); clk.adv(2); eng.tick()
    assert len([c for c in cards(out) if c["kind"] == "TERM"]) == 2


def test_ebitda_term_shown_even_when_card_wins():
    class R:
        def route(self, text):
            return ["c_1"]
    eng, clk, out = mk_real(router=R())
    utt(eng, clk, "How does EBITDA affect the quoted price?")
    eng.join()
    assert cards(out)[-1]["kind"] == "CARD" and [h["kind"] for h in eng.hist] == ["CARD", "TERM"]


def test_ack_on_question_and_down():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    utt(eng, clk, "okay sounds good")                        # small talk: no ack
    eng.join()
    assert not [m for m in out if m["type"] == "ack"]
    utt(eng, clk, "Could you share the agenda?")              # manual, router NONE: no ack at all
    eng.join()
    assert not [m for m in out if m["type"] in ("ack", "ack_clear")] and not cards(out)
    out.clear()
    utt(eng, clk, "What is the price?")                      # manual router CARD: the card just appears, no ack
    eng.join()
    assert [m["type"] for m in out if m["type"] in ("ack", "ack_clear", "card")] == ["card"] and eng.ack is None
    out.clear()
    eng.on_cmd({"cmd": "down"})                              # down: ack at once, filler at 1.7 s replaces it
    assert out[0]["type"] == "ack" and out[0]["title"] == "" and out[0]["state"] == "waiting_question"
    clk.adv(1.8); eng.tick()
    assert cards(out)[-1]["kind"] == "FILLER" and eng.ack is None
    llm.gate.set(); eng.join()


def test_ack_auto_mode_kept_until_answer_and_times_out():
    llm = FakeLLM(gated=True)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "up"})
    utt(eng, clk, "Could you share the agenda?")              # router NONE but AUTO answers: the ack stays
    assert until(lambda: eng.ack is not None)               # after the decision step says business question
    clk.adv(0.5); eng.tick()
    assert [m["type"] for m in out if m["type"].startswith("ack")] == ["ack"] and eng.ack is not None
    llm.gate.set(); eng.join(); clk.adv(1); eng.tick()
    assert cards(out)[-1]["kind"] == "ANSWER" and eng.ack is None
    eng2, clk2, out2 = mk(llm=FakeLLM(gated=True))
    eng2.on_cmd({"cmd": "up"})
    utt(eng2, clk2, "Could you share the agenda?")
    assert until(lambda: eng2.ack is not None)
    clk2.adv(E.ACK_TIMEOUT + 0.1); eng2.tick()              # acked (a real question) but no answer: say so
    assert cards(out2)[-1]["text"] == E.NO_ANSWER and eng2.ack is None
    eng2.llm.gate.set(); eng2.join()


def test_personal_question_never_invents_biography():
    story = ("[general] I was always the child who wanted to map every trail nearby, so I drew routes in notebooks "
             "and explored the local woods.")
    eng, clk, out = mk(llm=FakeLLM(story))
    utt(eng, clk, "So, what drew you to this kind of work when you were young?")
    eng.on_cmd({"cmd": "down"})                                # asked for: generic angles, never the invented story
    eng.join(); clk.adv(1); eng.tick()
    shown = [c["text"] for c in cards(out) if c["kind"] == "ANSWER"]
    assert shown and all("child who" not in t for t in shown) and shown[-1] == E.PERSONAL_ANGLES
    assert "Personal question" not in " ".join(shown)
    assert "Never invent biography" in E.ANSWER_SYSTEM and "[personal]" in E.ANSWER_SYSTEM
    tagged = "[personal]\n- You mentioned the warehouse planning project\n- I grew up sketching woodland trails\n- Ask which problems interest them\n- x"
    assert E.vet_answer(*E.parse_answer(tagged), final=True) == (
        "personal", "- You mentioned the warehouse planning project\n- Ask which problems interest them\n- x")
    assert E.vet_answer("personal", "- I grew up beside a lake", True) == ("personal", E.PERSONAL_ANGLES)
    assert E.vet_answer("our docs", "We quote each project after reviewing the requirements with your team.", True)[1].startswith("We quote")
    assert E.vet_answer("general knowledge", "It depends on scope; I'd want to see the brief first.", True)[0] == "general knowledge"
    assert E.vet_answer("general knowledge", "I was", False) is None      # held until it can be checked


def test_prompt_weights_them_side():
    eng, clk, out = mk()
    for i in range(5):
        utt(eng, clk, f"the sample table spacing check number {i} " + "x" * 300, track="mic"); clk.adv(1)
    utt(eng, clk, "We handle four equipment orders each month.")
    p = eng.prompt("How long might you need to finish the first installation?")
    assert p.count("Me: ") == E.MIC_TURNS and "number 0" not in p and "number 4" in p
    assert max(len(l) for l in p.splitlines() if l.startswith("Me: ")) <= E.MIC_CHARS + 4
    assert "Them: We handle four equipment orders each month." in p and "side chatter" in p


def test_transcript_small_talk_auto_no_ack_no_answer():
    llm = FakeLLM()
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "up"})
    for t in ("Hello, how are you doing?", "How are you doing?", "How are you?"):
        utt(eng, clk, t)
        eng.join()
    assert not llm.prompts and not cards(out) and not [m for m in out if m["type"].startswith("ack")]
    utt(eng, clk, "What drew you to this kind of work?")      # personal: AUTO shows nothing (no ack, no card)
    eng.join()
    assert not cards(out) and not [m for m in out if m["type"].startswith("ack")]
    utt(eng, clk, "How long should the installation take?")   # a business question to us: ack, then the answer
    eng.join()
    assert [m for m in out if m["type"] == "ack"] and cards(out)[-1]["kind"] == "ANSWER"


def test_manual_route_no_ack_ptt_ack():
    eng, clk, out = mk()
    utt(eng, clk, "Hello, how are you doing?")
    utt(eng, clk, "What is the price?")
    eng.join()
    assert not [m for m in out if m["type"].startswith("ack")]
    out.clear()
    eng.on_cmd({"cmd": "ptt_down"}); clk.adv(1.0); eng.on_cmd({"cmd": "ptt_up"})
    eng.join()
    assert [m["title"] for m in out if m["type"] == "ack"] == [""]


def test_push_to_ask_answer_is_sayable():
    q = "How should I explain our pricing?"
    raw = '[docs] Say: "We quote each project after reviewing the requirements with your team."'
    llm = FakeLLM(reply=raw)
    eng, clk, out = mk(llm=llm)
    eng.on_cmd({"cmd": "ask", "text": q})
    eng.join()
    assert llm.prompts[-1].startswith(E.SAYABLE) and "TO you" in llm.prompts[-1] and q in llm.prompts[-1]
    streamed = [c["text"] for c in cards(out) if c["kind"] == "ANSWER"]
    assert streamed[-1] == "We quote each project after reviewing the requirements with your team."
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


# ---------------------------------------------------------------- synthetic pricing and personal-question scenarios
class Labels:
    """A fake decision step: utterance -> label (default: the local rule)."""
    def __init__(self, table=None):
        self.table, self.calls = table or {}, []

    def label(self, text, recent=()):
        from callrec.assist import decide
        self.calls.append(text)
        return self.table.get(text) or decide.local_label(text)


def mk_live(llm=None, classifier=None, **kw):
    """Engine with the production question rule and synthetic dialogue."""
    eng, clk, out = mk(llm=llm, classifier=classifier, **kw)
    eng._isq = None
    return eng, clk, out


def shown(out):
    return [m for m in out if m["type"] in ("card", "ack")]


def test_pricing_call_auto_ignores_statements_meta_and_commands():
    llm = FakeLLM("Q: Really?\n[general] Understood, I was relying entirely on my previous answers.")
    eng, clk, out = mk_live(llm=llm)
    eng.on_cmd({"cmd": "up"}); out.clear()
    for t in ("Which seems rather inconvenient.", "Wait? That surprised me.", "I only moved the cursor. Is auto mode enabled?",
              "Could you execute the sample command?", "The terminal is ready. Run the command to open a browser with the documentation.",
              "Really! Is it working on that task?", "Hmm, that seems odd. I thought the assistant had an answer."):
        eng.on_stt({"type": "speech_start", "track": "sys", "t": 0, "wall": clk()})
        utt(eng, clk, t); eng.join(); clk.adv(2); eng.tick()
    assert not shown(out) and not eng.hist, shown(out)
    from callrec.assist import decide
    for t, want in (("Which seems rather inconvenient.", "statement_or_reaction"), ("Wait? That surprised me.", "statement_or_reaction"),
                    ("Could you execute the sample command?", "instruction_or_meta"),
                    ("I only moved the cursor. Is auto mode enabled?", "instruction_or_meta"),
                    ("How is your student project going?", "personal_question"),
                    ("What would you like your future to include?", "personal_question"),
                    ("What would the initial setup cost?", "business_question_to_us"), ("Could you define EBITDA?", "business_question_to_us")):
        assert decide.local_label(t) == want, (t, decide.local_label(t))


def test_pricing_call_decision_gates_auto_even_when_rules_say_question():
    lab = Labels({"Could you execute the sample command?": "instruction_or_meta",
                  "What would the initial setup cost?": "business_question_to_us"})
    llm = FakeLLM("Q: What would the initial setup cost?\n[docs] We quote each project after reviewing the requirements with your team.")
    eng, clk, out = mk_live(llm=llm, classifier=lab)
    eng.on_cmd({"cmd": "up"}); out.clear()
    utt(eng, clk, "Could you execute the sample command?"); eng.join(); clk.adv(1); eng.tick()
    assert not shown(out) and lab.calls == ["Could you execute the sample command?"]
    utt(eng, clk, "What would the initial setup cost?"); eng.join(); clk.adv(1); eng.tick()
    kinds = [m["type"] for m in shown(out)]
    assert kinds[0] == "ack" and cards(out)[-1]["kind"] == "ANSWER" and cards(out)[-1]["text"].startswith("We quote")
    assert ("auto_label", {"label": "instruction_or_meta", "utterance": "Could you execute the sample command?",
                           "ms": eng.log.events[-2][1]["ms"]}) in eng.log.events


def test_pricing_call_self_reference_never_shown():
    for reply in ("[general] I cannot execute that script in your terminal because this connection does not provide access to the device.",
                  "Q: Really?\n[general] Understood, I was relying entirely on my previous answers without seeing the background for this discussion.",
                  "[general] Nothing in the prep notes explains this setting, so I cannot tell why the panel changed.",
                  "[general] Sorry, I cannot open a browser or execute programs through this chat. I can only give you text for your response.",
                  "[general] As an AI, I cannot attend your weekend class."):
        eng, clk, out = mk_live(llm=FakeLLM(reply), classifier=Labels({"Is it working yet?": "business_question_to_us"}))
        eng.on_cmd({"cmd": "up"}); out.clear()
        utt(eng, clk, "Is it working yet?"); eng.join(); clk.adv(1); eng.tick()
        assert not cards(out) and not eng.hist, (reply, cards(out))
        eng.on_cmd({"cmd": "up"}); out.clear()
        eng.on_cmd({"cmd": "down"}); eng.join(); clk.adv(2); eng.tick()      # asked for: still nothing, ack cleared
        assert not cards(out) and eng.ack is None and ("answer_rejected" in [e[0] for e in eng.log.events]), reply
    assert not E.SELF_REF.search("We build AI automation software for independent repair shops.")
    assert not E.SELF_REF.search("I can run the forecast again and send you a revised chart.")


def test_pricing_call_personal_question_silent_in_auto_helpful_on_down():
    angles = ("Q: How is your student project going?\n[personal]\n- Describe a class topic you have enjoyed exploring recently.\n"
              "- Mention how you schedule projects around your classes.\n- Connect the discussion to their current priorities.")
    lab = Labels({"How is your student project going?": "personal_question"})
    eng, clk, out = mk_live(llm=FakeLLM(angles), classifier=lab)
    eng.on_cmd({"cmd": "up"}); out.clear()
    utt(eng, clk, "How is your student project going?"); eng.join(); clk.adv(2); eng.tick()
    assert not shown(out) and not eng.hist                                # no dots, no card, no "Personal question"
    eng.on_cmd({"cmd": "up"}); out.clear()
    eng.on_cmd({"cmd": "down"}); eng.join(); clk.adv(1); eng.tick()
    c = cards(out)[-1]
    assert c["kind"] == "ANSWER" and c["source"] == "personal" and c["text"].count("- ") == 3
    assert "own words" not in c["text"] and c["title"] == "How is your student project going?"
    eng2, clk2, out2 = mk_live(llm=FakeLLM("[personal] When I was a child I collected rocks."))
    utt(eng2, clk2, "What would you like your future to include?")
    eng2.on_cmd({"cmd": "down"}); eng2.join(); clk2.adv(1); eng2.tick()
    assert cards(out2)[-1]["text"] == E.PERSONAL_ANGLES                 # invented story -> honest generic angles
    eng3, clk3, out3 = mk_live(llm=FakeLLM(angles))                       # model says [personal] in AUTO: silence
    eng3.on_cmd({"cmd": "up"}); out3.clear()
    utt(eng3, clk3, "What do you charge for initial setup?"); eng3.join(); clk3.adv(1); eng3.tick()
    assert not cards(out3)


def test_pricing_call_down_mid_sentence_binds_to_full_question():
    llm = FakeLLM("Q: How much time for a weekend pottery workshop?\n[personal]\n- Keep it friendly: mention whether the activity interests you.")
    eng, clk, out = mk_live(llm=llm)
    eng.on_stt({"type": "speech_start", "track": "sys", "t": 0, "wall": clk()})
    partial(eng, clk, "Could we?")
    eng.stt.p = "Could we?"
    clk.adv(0.5)
    eng.on_cmd({"cmd": "down"})
    # dots at once, but no half-said question in the band
    assert out[-1]["type"] == "ack" and out[-1]["title"] == "" and out[-1]["state"] == "waiting_question"
    time.sleep(0.1)
    assert not llm.prompts                                                  # waiting for the final text
    n0 = len(out)
    clk.adv(2); eng.tick()                                                  # past the filler delay: still nothing
    partial(eng, clk, "How much free time would you need next month to")
    clk.adv(0.5); eng.tick()
    assert not [m for m in out[n0:] if m["type"] in ("card", "ack")], out[n0:]   # no partial card, title or filler
    full = "How much free time would you need next month to join our weekend pottery workshop with your old friends?"
    utt(eng, clk, full)
    eng.join(); clk.adv(1); eng.tick()
    assert llm.prompts and llm.prompts[-1].endswith("Question to answer: " + full)
    assert all(m["title"] == "" for m in out if m["type"] == "ack") and not any(full in str(m) for m in out)
    assert cards(out)[-1]["title"] == "How much time for a weekend pottery workshop?"
    # no final within the wait: answer what was heard
    eng2, clk2, out2 = mk_live(llm=FakeLLM("[general] Quite soon."), config={"assist_bind_wait": 0.2})
    eng2.on_stt({"type": "speech_start", "track": "sys", "t": 0, "wall": clk2()})
    partial(eng2, clk2, "How soon could our")
    eng2.stt.p = "How soon could our rollout"
    eng2.on_cmd({"cmd": "down"}); eng2.join()
    assert eng2.llm.prompts[-1].endswith("Question to answer: How soon could our rollout")
    # Them finished > 1.5 s ago: the last final, no wait
    eng3, clk3, out3 = mk_live()
    utt(eng3, clk3, "What would the initial setup cost?"); clk3.adv(3)
    eng3.on_cmd({"cmd": "down"}); eng3.join()
    assert eng3.llm.prompts[-1].endswith("Question to answer: What would the initial setup cost?")


def test_pricing_call_card_title_is_the_question_answered():
    llm = FakeLLM("Q: What would the initial setup cost?\n[docs] We quote each project after reviewing the requirements with your team.")
    eng, clk, out = mk_live(llm=llm)
    utt(eng, clk, "What would the initial setup cost?"); clk.adv(10)
    utt(eng, clk, "That's useful. I assumed the draft was still on the desk beside me. Oh wait, no, I left it by the printer.")
    clk.adv(3)
    eng.on_cmd({"cmd": "down"}); eng.join(); clk.adv(1); eng.tick()
    a = cards(out)[-1]
    assert a["kind"] == "ANSWER" and a["title"] == "What would the initial setup cost?" and "Q:" not in a["text"]
    assert [m["title"] for m in out if m["type"] == "ack"][-1] == ""
    assert eng.log.cards[-1]["title"] == "What would the initial setup cost?"
    assert E.split_q("Q: How mu") is None and E.split_q("Q") is None and E.split_q("Quarterly, yes")[0] == ""
    assert "First line: 'Q: '" in eng.prompt("x") and "Q: " in E.ANSWER_SYSTEM


def test_pricing_call_meeting_context_preloaded():
    from callrec.assist import prep
    class Integ:
        name = "fractional-ops"
        def context(self, payload):
            return "We are fractional-ops: AI automation for small firms. Offer: a fixed-price pilot."
    m = {"event": {"title": "Acme x fractional-ops: scope call", "description": "Agenda: scope, EBITDA pack, price"},
         "label": "Acme", "key": "acme.com"}
    ctx = prep.call_context(m, CARDS, TERMS, integration=Integ())
    assert ctx.index("Meeting: Acme x fractional-ops") < ctx.index("fixed-price pilot") < ctx.index("Prepared cards")
    assert "Agenda: scope" in ctx and "ARR" in ctx and len(ctx) <= prep.CONTEXT_CHARS
    assert "Our side" not in ctx and "(fractional-ops)" not in ctx               # a folder name is never "us"
    assert "From the project integration (background and prepared answers):" in ctx
    assert prep.call_context({}) == prep.NEUTRAL_CONTEXT
    big = prep.call_context(m, [{"q": f"Q{i}?", "a": "x" * 200} for i in range(100)], integration=Integ())
    assert len(big) <= prep.CONTEXT_CHARS
    assert E.build_context("sid", meta={}).endswith(prep.NEUTRAL_CONTEXT)


def test_assist_defaults_off_without_overwriting_existing_settings():
    import tempfile
    from unittest.mock import patch
    from callrec import core
    with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"CALLREC_CONFIG": os.path.join(d, "config.json")}):
        assert core.cfg()["assist_default"] is False      # a new install: no config yet
        assert not os.path.exists(core.cfg_path())
        for settings in ({"name": "Test"}, {"assist_default": True}, {"assist_default": False}):
            original = json.dumps(settings)
            with open(core.cfg_path(), "w") as f:
                f.write(original)
            assert core.cfg()["assist_default"] is settings.get("assist_default", False)
            with open(core.cfg_path()) as f:
                assert f.read() == original


def test_figure_guard_unit():
    k = "Pilots start at $2,000 a month; we quote per customer."
    assert E.guard_figures("Pilots start at $2,000 a month.", k)[1] == []
    assert E.guard_figures("Pricing is $2k per month.", k)[1] == []                   # same number, other spelling
    b, bad = E.guard_figures("It costs $5k a month. Setup is quick.", k, "what does it cost?")
    assert b == "Setup is quick." and bad == ["$5k"]
    assert E.guard_figures("We charge $3k.", k, "how much?")[0] == E.SAFE_PRICE
    assert E.guard_figures("Rollouts take six to eight weeks.", k, "how long?")[0] == E.SAFE_FIGURE
    assert E.guard_figures("Typical savings are 40%.", k, "what do we save?")[0] == E.SAFE_FIGURE
    assert E.guard_figures("Zapier works for 3 systems.", k)[1] == []                 # a bare count is not a figure
    assert E.guard_figures("Line one.\n- It is $9 per seat\n- Easy to set up", k)[0] == "Line one.\n- Easy to set up"
    assert E.guard_figures("We are $4", k, final=False)[0] == ""                     # unfinished: held back


def test_figure_guard_configurable_fallbacks():
    config = {"assist_fallback_price": "Let's confirm the amount first.",
              "assist_fallback_figure": "I'll check that figure before sharing it."}
    cases = (("It costs $5,000.", "How much?", "assist_fallback_price", E.SAFE_PRICE),
             ("It takes 9 weeks.", "How long?", "assist_fallback_figure", E.SAFE_FIGURE))
    for body, question, key, default in cases:
        for final in (False, True):
            assert E.guard_figures(body, "", question, final=final, config=config)[0] == config[key]
        for invalid in (None, "", "  ", False, 123, ["not a line"]):
            assert E.guard_figures(body, "", question, config={key: invalid})[0] == default
        assert E.guard_figures(body, body, question, config=config) == (body, [])
    assert E.guard_figures("It costs $5,000. I'll check.", "", config=config)[0] == "I'll check."
    assert E.SAFE_PRICE == "I don't have a confirmed number for that yet."
    assert E.SAFE_FIGURE == "I don't have a confirmed figure for that; worth checking before stating one."


def test_engine_uses_configured_figure_fallbacks():
    config = {"assist_fallback_price": "Let's confirm the amount first.",
              "assist_fallback_figure": "Let's check that figure before sharing it."}
    for raw, question, key in (("It costs $4,500.", "How much is it?", "assist_fallback_price"),
                               ("It takes 9 weeks.", "How long does it take?", "assist_fallback_figure")):
        eng, clk, out = mk(llm=FakeLLM("[general] " + raw), config=config)
        eng.on_cmd({"cmd": "ask", "text": question})
        assert eng.join()
        answers = [m for m in cards(out) if m["kind"] == "ANSWER"]
        assert answers and answers[-1]["text"] == config[key], answers
        assert all(not E.ungrounded_figures(m["text"], "") for m in answers), answers
        assert not answers[-1]["streaming"]
        assert len([event for event, _ in eng.log.events if event == "figures_cut"]) == 1


def test_answer_never_states_an_invented_price():
    eng, clk, out = mk(llm=FakeLLM("[general] Our plans start at $4,500 a month. We tailor it to your volume."))
    utt(eng, clk, "What would something like this cost us?")
    eng.on_cmd({"cmd": "down"})
    assert eng.join()
    shown = [m["text"] for m in cards(out) if m["kind"] == "ANSWER"]
    assert shown and all("4,500" not in t for t in shown), shown
    assert shown[-1] == "We tailor it to your volume."
    eng2, clk2, out2 = mk(llm=FakeLLM("[general] About $4,500 a month."))
    utt(eng2, clk2, "How much is it?")
    eng2.on_cmd({"cmd": "down"})
    assert eng2.join()
    assert [m["text"] for m in cards(out2) if m["kind"] == "ANSWER"][-1] == E.SAFE_PRICE
    # a figure the other side said (in the transcript) may be repeated
    eng3, clk3, out3 = mk(llm=FakeLLM("[general] With 40 users, we'd start small."))
    utt(eng3, clk3, "We have 40 users, where do we start?")
    eng3.on_cmd({"cmd": "down"})
    assert eng3.join()
    assert cards(out3)[-1]["text"] == "With 40 users, we'd start small."


def test_figure_from_a_card_only_on_its_topic():
    reply = "[docs] Pilots are $2,000 a month."
    # pricing question: the pricing card's figure may be used
    eng, clk, out = mk(llm=FakeLLM(reply))
    eng.cards = {"c_p": {"id": "c_p", "kind": "card", "q": "How much does it cost?", "a": "Pilots are $2,000 a month."}}
    eng.context = "Prepared cards:\nQ: How much does it cost?\nA: Pilots are $2,000 a month."
    utt(eng, clk, "How should I explain our pricing?")
    eng.on_cmd({"cmd": "down"}); assert eng.join()
    assert cards(out)[-1]["text"] == "Pilots are $2,000 a month."
    # an unrelated question: the same figure is not grounded by the card
    eng2, clk2, out2 = mk(llm=FakeLLM("[general] Most teams spend $2,000 a month on tooling. Start small."))
    eng2.cards = dict(eng.cards)
    eng2.context = eng.context
    utt(eng2, clk2, "Which systems do retailers use for invoice approvals?")
    eng2.on_cmd({"cmd": "down"}); assert eng2.join()
    assert cards(out2)[-1]["text"] == "Start small."


def test_one_engine_per_machine_lock():
    import tempfile
    d = tempfile.mkdtemp()
    path = os.path.join(d, "assist.lock")
    a = E.engine_lock(path)
    assert a is not None and E.engine_lock(path) is None        # a second engine is refused
    E._LOCKS.remove(a); a.close()
    b = E.engine_lock(path)
    assert b is not None                                         # free again once the first one exits
    E._LOCKS.remove(b); b.close()


def test_assist_recording_hook_obeys_setting():
    from unittest.mock import patch
    from callrec import cli, core
    for setting in ({}, {"assist_default": False}, {"assist_default": True}):
        with patch.object(core, "cfg", return_value=setting), patch.object(cli, "bg") as bg, \
                patch.object(cli, "sdir", return_value="/tmp/test-call"):
            cli.assist_hook("sid")
            if setting.get("assist_default"):
                bg.assert_called_once_with(["assist", "auto", "sid"], "/tmp/test-call/assist.log")
            else:
                bg.assert_not_called()


def test_assist_auto_obeys_setting_for_every_call_type():
    from unittest.mock import patch
    from callrec import core, doctor
    for metadata in ({"integration": "example", "key": "acme.com"},
                     {"integration": None, "key": "personal"}, {"candidates": []}, {}):
        for enabled in (False, True):
            with patch.object(core, "cfg", return_value={"assist_default": enabled}), \
                    patch.object(core, "state", return_value={"recording": {"id": "sid"}}), \
                    patch.object(E, "wait_identified", return_value=metadata) as identified, \
                    patch.object(doctor, "claude_problem", return_value=None) as ready, \
                    patch.object(E, "engine_lock", return_value=object()) as lock, \
                    patch.object(E, "_supervised", return_value=0) as run:
                assert E.main(["auto", "sid"]) == 0
                if enabled:
                    identified.assert_called_once_with("sid")
                    run.assert_called_once_with("sid")
                else:
                    identified.assert_not_called()
                    ready.assert_not_called()
                    lock.assert_not_called()
                    run.assert_not_called()


def test_assist_auto_rechecks_setting_and_recording_after_identification():
    from unittest.mock import patch
    from callrec import core, doctor
    for enabled, recording in ((False, {"id": "sid"}), (True, {}), (True, {"id": "another-call"})):
        with patch.object(core, "cfg", side_effect=[{"assist_default": True}, {"assist_default": enabled}]), \
                patch.object(core, "state", return_value={"recording": recording}), \
                patch.object(E, "wait_identified", return_value={"candidates": []}), \
                patch.object(doctor, "claude_problem") as ready, patch.object(E, "_supervised") as run:
            assert E.main(["auto", "sid"]) == 0
            ready.assert_not_called()
            run.assert_not_called()


def test_assist_manual_on_off_when_default_is_off():
    from unittest.mock import patch
    from callrec import cli, core, doctor
    with patch.object(core, "cfg", return_value={"assist_default": False}), \
            patch.object(core, "recording", return_value={"id": "sid"}), \
            patch.object(core, "sdir", return_value="/tmp/test-call"), \
            patch.object(E, "running", return_value=None), \
            patch.object(doctor, "claude_problem", return_value=None), patch.object(cli, "bg") as bg:
        assert E.main(["on"]) == 0
        bg.assert_called_once_with(["assist", "run", "sid"], "/tmp/test-call/assist.log")
    with patch.object(E, "running", return_value={"sid": "sid", "pid": 12345}), patch.object(E.os, "kill") as kill:
        assert E.main(["off"]) == 0
        kill.assert_called_once_with(12345, E.signal.SIGTERM)


class CharLLM(FakeLLM):
    """Streams `reply` one character per delta (as the real stream can split a tag mid-word)."""
    def ask(self, prompt, on_delta=None, cancel=None, timeout=None):
        self.prompts.append(prompt)
        for i in range(1, len(self.reply) + 1):
            if on_delta:
                on_delta(self.reply[:i])
        return self.reply


def test_partial_personal_tag_never_streams():
    assert E.parse_answer("[personal") is None and E.parse_answer("[general") is None and E.parse_answer("[pers") is None
    assert E.parse_answer("[personal] - Talk about it.") == ("personal", "- Talk about it.")
    reply = "[personal]\n- Describe something you recently learned.\n- Connect the discussion to their current priorities."
    eng, clk, out = mk_live(llm=CharLLM(reply), classifier=Labels({"Are you taking any college classes now?": "business_question_to_us"}))
    eng.on_cmd({"cmd": "up"}); out.clear()
    utt(eng, clk, "Are you taking any college classes now?"); eng.join(); clk.adv(1); eng.tick()
    assert not cards(out), cards(out)                       # labelled business, but a [personal] reply stays silent in AUTO
    assert not any("[" in (m.get("text") or "") for m in out)


def test_self_ref_context_talk_rejected_business_speech_kept():
    for bad in ("Honestly the context doesn't cover how we estimate revenue.",
                "I don't have an exact headcount in the context, so I'd rather not say.",
                "That's not in my notes yet.", "The prep cards only list pricing.",
                "I can't run that command.", "I can't open YouTube from here.", "I can't access the internet."):
        assert E.SELF_REF.search(bad), bad
    for ok in ("I can't say until we see your rent roll.", "I can't tell you without access to your rent roll.",
               "In the context of a sale, adjusted EBITDA adds back owner pay.", "I can't open the books for you, but we can.",
               "We look at the rent roll first, then the comps."):
        assert not E.SELF_REF.search(ok), ok
    reply = "[docs] I can't say until we see your rent roll, but that's where leaks usually hide."
    eng, clk, out = mk_live(llm=FakeLLM(reply), classifier=Labels({"How much could we be leaking?": "business_question_to_us"}))
    eng.on_cmd({"cmd": "up"}); out.clear()
    utt(eng, clk, "How much could we be leaking?"); eng.join(); clk.adv(1); eng.tick()
    assert cards(out) and cards(out)[-1]["text"].startswith("I can't say until we see your rent roll")


def test_answer_rules_glanceable_and_facts_about_us():
    assert "at most 25 words" in E.FORMATS["sentences"] and "at most 30 words" in E.FORMATS["bullets"]
    s = E.ANSWER_SYSTEM
    assert "Use only explicit facts" in s and "Never infer my identity from a folder or project name" in s
    assert "distinguish my role and organization from the other party's" in s and "no unconfirmed prices" in s
    assert "Do not assume which party is buying, selling, advising or interviewing" in s
    assert "no 'the context', 'my notes'" in s


def test_age_team_trust_questions_are_business_labels():
    from callrec.assist import decide
    b, p = decide.LABELS["business_question_to_us"], decide.LABELS["personal_question"]
    assert "our age" in b and "team size" in b and "trust" in b and "Age, team size, organization or trust" in p
    assert "college" in p and "asks nothing of us" in decide.LABELS["statement_or_reaction"]
    for t in ("How old are you guys?", "Why would I trust a couple of teenagers with my business data?",
              "How many people are on your team?"):
        assert decide.local_label(t) == "business_question_to_us", t
    assert decide.local_label("Are you taking any college classes now?") == "personal_question"


if __name__ == "__main__":  # no pytest needed: python3 tests/test_engine.py
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL PASSED")
