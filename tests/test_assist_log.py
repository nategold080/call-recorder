import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec import core, transcript as tr
from callrec.assist import log


def rec(**kw):
    return {"id": "c_1", "kind": "CARD", "source": "prepared", "title": "Pricing", "text": "We charge\n$5.", "trigger": "route",
            "call_t": 65, "t_trigger": 100.0, "t_first": 100.4, "t_done": 101.2, **kw}


def test_log_write_and_render(tmp_path):
    assert log.render_md(str(tmp_path)) == ""
    a = log.AssistLog(str(tmp_path))
    a.card(rec())
    a.event("mode", mode="auto")
    a.card(rec(kind="TERM", source="", title="SOC2", text="", call_t=3, t_first=None, t_done=None))
    rows = [json.loads(l) for l in open(tmp_path / "assist.jsonl")]
    assert len(rows) == 3 and rows[0]["lat_first"] == 0.4 and rows[0]["lat_done"] == 1.2 and rows[1]["event"] == "mode"
    md = log.render_md(str(tmp_path)).splitlines()
    assert md == ["- [01:05] CARD (prepared) Pricing: We charge $5. (first 0.4 s, done 1.2 s)", "- [00:03] TERM SOC2"], md


def test_transcript_assist_inline(tmp_path):
    core.audio_dir = lambda: str(tmp_path)
    (tmp_path / "s1").mkdir()
    log.AssistLog(str(tmp_path / "s1")).card(rec())
    tr_ = tr.render("s1", "[00:00:01] **Me:** hi\n[00:01:10] **Them:** yo", "### Summary\n- x\n\n### Action items\n- [ ] Me: y", [])
    assert "## Assist" not in tr_ and "ction items" not in tr_ and "Send" not in tr_
    assert tr_.index("**Me:** hi") < tr_.index("> [00:01:05] Assist \u00b7 CARD: Pricing \u2192 We charge $5.") < tr_.index("**Them:** yo")
    (tmp_path / "s2").mkdir()
    assert "Assist" not in tr.render("s2", "t", None, [])


def test_ptt_marking_and_summary_exclusion(tmp_path):
    p = tmp_path / "ptt.json"
    p.write_text(json.dumps([{"start": 10, "end": 14}]))
    spans = tr.load_ptt(str(p))
    assert spans == [(10.0, 14.0)] and tr.load_ptt(str(tmp_path / "none.json")) == []
    lines = tr.merge([(1, 3, "hello there"), (10.5, 13, "what is our price")], [(5, 7, "ok go on")], me="Nate", ptt=spans)
    assert [l[2] for l in lines] == ["Nate", "Them", "Nate" + tr.PTT]
    assert tr.line_md(10.5, "Nate" + tr.PTT, "what is our price") == "[00:00:10] **Nate** _(to assistant)_: what is our price"
    # the same filter cli.process uses for the summary input
    plain = "\n".join(tr.plain_line(s, w, t) for s, e, w, t in lines if not w.endswith(tr.PTT))
    assert "price" not in plain and "hello there" in plain
    # e2e 040653: the system track also carried the spoken question (speakers); inside the span it is still ours
    both = tr.merge([(10.5, 13, "How should I explain our pricing?")], [(10.6, 13.1, "How should I explain our pricing?")],
                    me="Nate", ptt=spans)
    assert ("Nate" + tr.PTT) in [l[2] for l in both]
    # outside a span the same overlap is still their voice leaking into our mic: dropped
    leak = tr.merge([(20.5, 23, "How should I explain our pricing?")], [(20.6, 23.1, "How should I explain our pricing?")],
                    me="Nate", ptt=spans)
    assert [l[2] for l in leak] == ["Them"]


if __name__ == "__main__":
    import pathlib, tempfile
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory() as t:
                fn(pathlib.Path(os.path.realpath(t)))
            print("PASS", name)
    print("ALL PASSED")
