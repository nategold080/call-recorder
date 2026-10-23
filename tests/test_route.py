import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec.assist.llm import FakeLLM
from callrec.assist.route import lexical_match, Fillers, HaikuRouter, Router, TermSpotter, is_question

TERMS = [
    {"id": "t-rag", "q": "RAG", "aliases": ["retrieval augmented generation"]},
    {"id": "t-fu", "q": "follow-up", "aliases": []},
    {"id": "t-cat", "q": "category", "aliases": ["taxonomy"]},
    {"id": "t-ai", "q": "AI"},
]
CARDS = [
    {"id": "c-price", "q": "How much does it cost?", "aliases": ["what is your pricing"]},
    {"id": "c-sec", "q": "How do you handle data security and privacy?"},
    {"id": "c-int", "q": "Which integrations do you support?"},
]


def test_spotter_basics():
    s = TermSpotter(TERMS)
    assert s.spot("we use rag a lot") == ["t-rag"]
    assert s.spot("RAGs are fine") == ["t-rag"]
    assert s.spot("the storage was fragile") == []  # whole word only
    assert s.spot("Retrieval-augmented generation helps") == ["t-rag"]
    assert s.spot("retrieval augmented  generation") == ["t-rag"]


def test_spotter_hyphen_plural_alias():
    s = TermSpotter(TERMS)
    assert s.spot("send a follow up") == ["t-fu"] and s.spot("two Follow-Ups") == ["t-fu"]
    assert s.spot("followup") == []
    assert s.spot("many categories here") == ["t-cat"] and s.spot("a category") == ["t-cat"]
    assert s.spot("our taxonomies") == ["t-cat"]
    assert s.spot("AI, and more AI") == ["t-ai"]
    assert s.spot("said it") == [] and s.spot("") == []


def test_spotter_spelled_out_acronym():
    s = TermSpotter([{"id": "t-e", "q": "EBITDA"}, {"id": "t-ai", "q": "AI"}])
    assert s.spot("E-B-I-T-D-A has been flat this year") == ["t-e"]   # live whisper spelled it out (e2e 095119)
    assert s.spot("our e.b.i.t.d.a. is flat") == ["t-e"] and s.spot("E B I T D A") == ["t-e"]
    assert s.spot("Our EBITDA is flat") == ["t-e"]
    assert s.spot("a, i think so") == []          # two-letter acronyms are never matched spelled out
    assert s.spot("e-b-i-t-d") == []
    assert s.spot("REBITDA has been flat this year.") == ["t-e"]   # "Our EBITDA" glued together by live whisper
    assert s.spot("rai") == []                                     # not for short acronyms


def test_spotter_order_and_punct():
    s = TermSpotter(TERMS)
    assert s.spot("Taxonomy first, then RAG. (AI)") == ["t-cat", "t-rag", "t-ai"]
    TermSpotter([{"id": "x", "q": "C++"}]).spot("no c here")  # odd chars must not raise
    assert TermSpotter([{"id": "e", "q": ""}]).spot("anything") == []


def test_is_question():
    for q in ["What does it cost", "how do you", "Can you walk me through it", "Is that right?", "so, why is that",
              "Tell me about your team", "You use Python?", "That's great. How do you scale it", "do you have",
              "Have you tried it", "Could you explain", "Which one", "Don't you think"]:
        assert is_question(q), q
    for q in ["We use Python.", "That's great.", "I think it costs a lot", "Have a nice day", "Do not worry about it",
              "", "   ", "The cost is high. We agree."]:
        assert not is_question(q), q


def test_fillers_rotation():
    f = Fillers()
    assert len(f.phrases) >= 8
    first = [f.pick() for _ in range(len(f.phrases))]
    assert len(set(first)) == len(first)
    assert f.pick("what does it cost?") == first[0]  # wraps
    # a statement never gets a question-praising filler
    h = Fillers()
    assert all(not Fillers.PRAISE.search(h.pick("We already have a vendor for that.")) for _ in range(16))
    assert all(len(p) < 70 for p in first)
    g = Fillers(["a", "b"])
    assert [g.pick() for _ in range(3)] == ["a", "b", "a"]


def test_router_is_abstract():
    try:
        Router()
    except TypeError:
        return
    raise AssertionError("Router should be abstract")


def test_haiku_paraphrase_and_none():
    llm = FakeLLM(lambda p: "1" if "pay" in p else "2" if "safe" in p else "NONE")
    r = HaikuRouter(CARDS, llm)
    assert r.route("what would I have to pay each month") == ["c-price"]
    assert r.route("is my stuff safe with you") == ["c-sec"]
    assert r.route("the weather has been nice lately") == []
    assert r.route("appreciate the time today") == []
    assert HaikuRouter(CARDS, FakeLLM({"x": "7"})).route("x marks the spot") == []  # unknown id dropped
    assert r.route("") == [] and len(llm.calls) == 4
    assert llm.calls[0] == "Utterance: what would I have to pay each month"


def test_parse_one_id_or_none():
    items = list(CARDS) + [{"id": "t-arr", "kind": "term", "q": "ARR", "a": "annual recurring revenue"}]
    r = HaikuRouter(items, FakeLLM())
    assert r.parse("NONE") == [] and r.parse("none.") == [] and r.parse("") == [] and r.parse(None) == []
    assert r.parse("2") == ["c-sec"] and r.parse(" 3\n") == ["c-int"]
    assert r.parse("g_4") == ["t-arr"] and r.parse("G_4") == ["t-arr"]
    assert r.parse("g_1") == []  # card 1 is not a glossary item
    assert r.parse("1, 2") == ["c-price"]  # at most one id
    assert r.parse("NONE 1") == []
    assert r.parse("I think none of them") == []
    assert r.parse("9") == []


def test_glossary_ids():
    items = list(CARDS) + [{"id": "t-arr", "kind": "term", "q": "ARR", "a": "annual recurring revenue"}]
    pre = HaikuRouter.preload(items)
    assert "g_4: glossary term 'ARR' -> annual recurring revenue" in pre and "ids starting g_" in HaikuRouter.SYSTEM
    r = HaikuRouter(items, FakeLLM(lambda p: "g_4" if "recurring" in p else "NONE"))
    assert r.route("sorry, what's the recurring number you mentioned") == ["t-arr"]
    assert r.route("hello there friend") == []


def test_lexical_fast_path():
    llm = FakeLLM(lambda p: "3")
    r = HaikuRouter(CARDS, llm)
    assert r.route("so how much does it cost for a team") == ["c-price"]
    assert llm.calls == []  # never asked
    assert r.route("how do you handle data security and privacy") == ["c-sec"] and llm.calls == []
    # one shared content word is never a lexical hit: the LLM decides
    assert lexical_match(CARDS, "what is your pricing", 0.9) == []
    assert lexical_match([{"id": "m", "q": "How did you make this?"}],
                         "Great, that makes sense. I really appreciate the time.", 0.8) == []


def test_timeout_and_failure():
    slow = FakeLLM({"": "1"}, ttft=5.0)
    r = HaikuRouter(CARDS, slow, timeout=0.3)
    t = time.time()
    assert r.route("what would I have to pay") == []
    assert time.time() - t < 1.5
    assert r.route("we handle data security") == []  # no loose lexical fallback

    def boom(p):
        raise RuntimeError("down")
    assert HaikuRouter(CARDS, FakeLLM(boom)).route("a totally unrelated sentence") == []
    # strict lexical still answers when the LLM is down
    assert HaikuRouter(CARDS, FakeLLM(boom)).route("so how much does it cost for us") == ["c-price"]


def test_preload():
    t = HaikuRouter.preload([dict(CARDS[0], a="About $5k.\nPer month."), CARDS[1]])
    assert "1: Q: How much does it cost? / what is your pricing -> A: About $5k. Per month." in t
    assert "2: Q: How do you handle data security and privacy?" in t and "->" not in t.split("\n")[-1]


def test_small_talk_rule_from_live_call():
    from callrec.assist.route import is_small_talk
    for t in ("Hey, how's your week going?", "How's your week going?", "How's your week?", "How are you doing today?",
              "Can you hear me?"):
        assert is_small_talk(t), t
    for t in ("What got you into this line of work?", "How should I explain our pricing?", "What's the meaning of life?",
              "How's the project going to scale?", "What's 10 times 10?"):
        assert not is_small_talk(t), t


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
    print("ALL PASSED")


def test_spotter_small_pe_not_substring():
    s = TermSpotter([{"id": "t-spe", "q": "Small PE"}])
    assert s.spot("How has your week been going so far? small talk") == []
    assert s.spot("small") == [] and s.spot("PE") == []
    assert s.spot("we look at small PE deals") == ["t-spe"] and s.spot("SMALL pe") == ["t-spe"]
