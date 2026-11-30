"""Decision layer (callrec/assist/decide.py) against mocks of the documented request/response shapes.
python3 tests/test_decide.py   (set CALLREC_LIVE_DECISIONS=1 to also hit the real configured provider)"""
import json
import os
import stat
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec.assist import decide as D, route


class Transport:
    """Records requests; replies in the provider's documented format."""
    def __init__(self, contract, choice, conf=0.9):
        self.contract, self.choice, self.conf, self.reqs = contract, choice, conf, []

    def __call__(self, url, headers, body, timeout):
        self.reqs.append((url, headers, body))
        if self.contract == "jev":
            opts = body["questions"]["pick"]["criteria"]
            return {"answers": {"pick": {"type": "choice", "choice": self.choice, "confidence": self.conf,
                                         "probabilities": {k: (0.9 if k == self.choice else 0.01) for k in opts}}},
                    "id": "gen-dec-1", "model": "typesafe/jev-1.14-20261001", "provider": "TypeSafe",
                    "usage": {"cost": 0.00002, "input_tokens": 476, "output_tokens": 70}}
        opts = [c["value"] for c in body["questions"][0]["choices"]]
        return {"answers": [{"type": "choice", "name": "pick", "choice": self.choice, "confidence": self.conf,
                             "probabilities": [{"value": k, "probability": 0.9 if k == self.choice else 0.01} for k in opts]}],
                "model": "gpt-6-luna", "usage": {"input_tokens": 300, "output_tokens": 0, "total_tokens": 300}}


def test_openai_request_and_parse():
    tr = Transport("luna", "business_question_to_us")
    d = D.HTTPDecider("openai", "sk-test", transport=tr)
    logged = []
    d.log = lambda **kw: logged.append(kw)
    r = d.decide("What would the initial setup cost?", "Them: hi", D.LABELS, D.LABEL_Q, purpose="label")
    url, h, body = tr.reqs[0]
    assert url == "https://api.openai.com/v1/decisions" and h["Authorization"] == "Bearer sk-test"
    assert body["model"] == "gpt-6-luna" and "What would the initial setup cost?" in body["input"]
    q = body["questions"][0]
    assert q["type"] == "choice" and q["name"] == "pick" and q["instructions"] == D.LABEL_Q
    assert [c["value"] for c in q["choices"]] == list(D.LABELS) and all(c["description"] for c in q["choices"])
    assert r.choice == "business_question_to_us" and r.confidence == 0.9 and r.provider == "openai_decisions@openai"
    assert logged and logged[0]["purpose"] == "label" and "ms" in logged[0]
    print("PASS test_openai_request_and_parse")


def test_jev_request_and_parse():
    for prov, url, model in (("openrouter", "https://openrouter.ai/api/alpha/decisions", "~typesafe/jev-latest"),
                             ("typesafe", "https://api.typesafe.ai/v1/systemone", "jev-latest")):
        tr = Transport("jev", "small_talk")
        r = D.HTTPDecider(prov, "k", transport=tr).decide("How's your week?", "", D.LABELS, D.LABEL_Q)
        u, h, body = tr.reqs[0]
        assert u == url and body["model"] == model and "How's your week?" in body["state"]
        q = body["questions"]["pick"]
        assert q["type"] == "choice" and q["criteria"] == D.LABELS and q["instructions"] == D.LABEL_Q
        assert r.choice == "small_talk" and r.provider == "jev@" + prov
    print("PASS test_jev_request_and_parse")


def test_refusal_unknown_and_errors():
    assert D.HTTPDecider.parse({"answers": [{"type": "refusal", "name": "pick"}]}) == (None, 0.0)
    assert D.HTTPDecider.parse({}) == (None, 0.0)
    d = D.HTTPDecider("openai", "k", transport=Transport("luna", "not_an_option"))
    assert d.decide("x", "", {"a": "", "b": ""}).choice is None

    def boom(*a):
        raise D.DecisionError("http 403: preview")
    c = D.Classifier(D.HTTPDecider("openai", "k", transport=boom))
    assert c.label("Could you execute the sample command?") == "instruction_or_meta"  # local rule fallback
    low = D.Classifier(D.HTTPDecider("openai", "k", transport=Transport("luna", "business_question_to_us", 0.34)))
    assert low.label("Were those the last two topics we covered?") == "unclear"       # unsure: AUTO stays silent
    def at(conf):
        return D.Classifier(D.HTTPDecider("openai", "k", transport=Transport("luna", "business_question_to_us", conf)))
    # A business question at 0.41 shows when the local rule agrees; a personal one at 0.2 or 0.41 does not.
    assert at(0.41).label("Which systems do regional retailers use to coordinate their invoice approvals?") == "business_question_to_us"
    assert at(0.2).label("What drew you to this?") == "unclear"
    assert at(0.41).label("What drew you to this?") == "unclear"
    assert at(0.2).label("Which systems do regional retailers use to coordinate their invoice approvals?") == "unclear"
    print("PASS test_refusal_unknown_and_errors")


def test_make_order_and_keys():
    assert D.make({}, keys={}) is None
    k = {"OPENAI_API_KEY": "o", "OPENROUTER_API_KEY": "r", "TYPESAFE_API_KEY": "t"}
    assert D.make({}, keys=k).provider == "openai"                         # OpenAI Decisions is the default
    assert D.make({"assist_decider": "jev"}, keys=k).provider == "openrouter"
    assert D.make({"assist_decider": "jev"}, keys={"TYPESAFE_API_KEY": "t"}).provider == "typesafe"
    assert D.make({"assist_decider": "haiku"}, keys=k) is None
    p = os.path.join(tempfile.mkdtemp(), "keys.env")
    D.set_key("openai", "sk-a\n", p)
    D.set_key("openrouter", "or-b", p)
    D.set_key("openai", "sk-c", p)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    env = {e: os.environ.pop(e) for e in D.KEYS.values() if e in os.environ}
    try:
        assert D.load_keys(p) == {"OPENAI_API_KEY": "sk-c", "OPENROUTER_API_KEY": "or-b"}
    finally:
        os.environ.update(env)
    print("PASS test_make_order_and_keys")


def test_router_and_filler_through_decisions():
    cards = [{"id": "c_1", "kind": "card", "q": "How much does it cost?", "a": "We quote per customer."},
             {"id": "t_1", "kind": "term", "q": "EBITDA", "a": "Earnings before interest..."}]
    tr = Transport("luna", "c_1")
    r = route.DecisionRouter(cards, D.HTTPDecider("openai", "k", transport=tr))
    assert r.route("what would something like this run us") == ["c_1"]
    vals = [c["value"] for c in tr.reqs[0][2]["questions"][0]["choices"]]
    assert vals == ["c_1", "t_1", "NONE"]
    assert route.DecisionRouter(cards, D.HTTPDecider("openai", "k", transport=Transport("luna", "NONE"))).route("hi there all") == []
    f = route.Fillers(decider=D.HTTPDecider("openai", "k", transport=Transport("luna", "f1")))
    assert f.choose("How long will it take?") == f.phrases[1]
    praise = route.Fillers(decider=D.HTTPDecider("openai", "k", transport=Transport("luna", "f0")))
    assert praise.choose("Okay that makes sense.") is None                 # never "good question" after a statement
    print("PASS test_router_and_filler_through_decisions")


def test_haiku_decider_parses_reply():
    class S:
        def __init__(self, reply):
            self.reply, self.prompts = reply, []

        def ask(self, p, timeout=None, **kw):
            self.prompts.append(p)
            return self.reply
    s = S("personal_question")
    d = D.HaikuDecider(session=s)
    assert d.decide("How is your student project going?", "", D.LABELS, D.LABEL_Q).choice == "personal_question"
    assert "Latest utterance: How is your student project going?" in s.prompts[0]
    assert D.HaikuDecider(session=S("I think maybe")).decide("x", "", D.LABELS).choice is None
    print("PASS test_haiku_decider_parses_reply")


def test_live_provider():
    if not os.environ.get("CALLREC_LIVE_DECISIONS"):
        print("SKIP test_live_provider (set CALLREC_LIVE_DECISIONS=1)")
        return
    d = D.make({})
    assert d is not None, "no decision key configured"
    c = D.Classifier(d)
    for u, want in (("What would the initial setup cost?", "business_question_to_us"), ("Wait? That surprised me.", "statement_or_reaction"),
                    ("Could you execute the sample command?", "instruction_or_meta"), ("How is your student project going?", "personal_question")):
        got = c.label(u)
        assert got == want, (u, got)
    print("PASS test_live_provider", d.name)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ALL PASSED")
