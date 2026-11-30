"""Browser-only library checks; run through the authorized end-to-end UI harness."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_library import cl, filed

pytestmark = pytest.mark.skipif(os.environ.get("CALLREC_E2E_LIBRARY_BROWSER") != "1",
                                reason="Opt-in browser check: CALLREC_E2E_LIBRARY_BROWSER=1")


@pytest.fixture(autouse=True)
def _no_user_config(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "CONFIG", str(tmp_path / "no-config.json"))


# ---------------------------------------------------------------- the page itself, headless (skipped without playwright)
def test_page_in_browser(tmp_path):
    pw = pytest.importorskip("playwright.sync_api")
    calls = tmp_path / "calls"
    calls.mkdir()
    for i, (co, proj) in enumerate([("Acme", "storage"), ("Beta", "insurance"), ("Gamma", "storage")]):
        filed(calls, f"c{i}", 100 + i, company=co, project=proj, ref=None,
              text=f"hello from {co}" + (" with a rent roll question" if co == "Beta" else ""))
    path = cl.build(str(calls))
    try:
        p = pw.sync_playwright().start()
        b = p.chromium.launch()
    except Exception as e:  # no browser installed
        pytest.skip(f"no chromium: {e}")
    try:
        pg = b.new_page(viewport={"width": 1200, "height": 800})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.add_init_script("window.__clip='';navigator.clipboard.writeText=async t=>{window.__clip=t}")
        pg.goto(cl.url_for(path))
        pg.wait_for_selector("#list .item.sel")
        sel = lambda: pg.eval_on_selector("#list .item.sel .t", "e=>e.textContent")  # noqa: E731
        assert sel() == "Gamma"                                    # newest first, selected
        assert pg.eval_on_selector("#view h2", "e=>e.textContent") == "Gamma"
        on = lambda co: pg.wait_for_function(  # noqa: E731
            "co=>(document.querySelector('#list .item.sel .t')||{}).textContent===co"
            "&&document.querySelector('#view h2').textContent===co", arg=co)
        pg.keyboard.press("j"); on("Beta")
        pg.keyboard.press("j"); on("Acme")
        pg.keyboard.press("j"); pg.wait_for_timeout(100); on("Acme")   # stops at the end
        pg.keyboard.press("k"); on("Beta")
        assert pg.eval_on_selector("#view li b", "e=>e.textContent") == "Who:"   # **bold** label rendered as <b>
        pg.click("#copysum")
        pg.wait_for_function("window.__clip.length>0")
        clip = pg.evaluate("window.__clip")
        assert clip.startswith("Call with Beta \u2014 ") and "- Who: Dana Ruiz" in clip and "**" not in clip
        # search: list narrows, snippet + call view highlighted with <mark>
        pg.keyboard.press("/")
        pg.keyboard.type("Roll QUESTION")                          # all words, any case
        pg.wait_for_function("document.querySelectorAll('#list .item').length===1")
        assert sel() == "Beta"
        assert pg.eval_on_selector("#list .item .sn mark", "e=>e.textContent.toLowerCase()") in ("roll", "question")
        marks = pg.eval_on_selector_all("#view mark", "m=>m.map(x=>x.textContent.toLowerCase())")
        assert "roll" in marks and "question" in marks and "match" in pg.eval_on_selector("#mc", "e=>e.textContent")
        pg.keyboard.press("Enter")
        assert pg.eval_on_selector_all("#view mark.cur", "m=>m.length") == 1
        pg.keyboard.press("Escape")
        pg.wait_for_function("document.querySelectorAll('#list .item').length===3")
        assert pg.eval_on_selector_all("#view mark", "m=>m.length") == 0
        # filter by project and by company, persisted across a reload
        pg.select_option("#fil", "p:storage")
        pg.wait_for_function("document.querySelectorAll('#list .item').length===2")
        assert pg.eval_on_selector_all("#list .item .t", "m=>m.map(x=>x.textContent)") == ["Gamma", "Acme"]
        pg.select_option("#fil", "c:Beta")
        pg.wait_for_function("document.querySelectorAll('#list .item').length===1")
        pg.reload()
        pg.wait_for_selector("#list .item")
        assert pg.eval_on_selector_all("#list .item", "m=>m.length") == 1 and pg.input_value("#fil") == "c:Beta"
        assert not errs, errs
    finally:
        b.close()
        p.stop()
