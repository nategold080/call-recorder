import json
import os
import sys
import contextlib
import io
import subprocess
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from callrec import library as cl


def mk(root, cid, company, started, text="hello", personal=False):
    d = root / cid
    d.mkdir()
    co = "personal (not shared)" if personal else company
    (d / "transcript.md").write_text(
        f"# Call\n\n- company: {co}\n- date: 2026-10-23 10:00 EDT\n- duration: 5 min\n- participants: A, B\n"
        f"- recorded by: nate\n\n## Summary\n\n- First point about {company}.\n\n#### Action items\n- Send deck\n\n"
        f"## Transcript\n\n[00:00:07] **Nate:** {text}\n[00:00:09] **Them:** reply\n")
    (d / "meta.json").write_text(json.dumps({"id": cid, "started": started, "key": "personal" if personal else company}))
    (d / "mic.m4a").write_bytes(b"x")


def test_build_two_calls(tmp_path):
    mk(tmp_path, "c1", "me", 1, personal=True)
    mk(tmp_path, "c2", "Acme", 2, text="<script>alert(1)</script>")
    html = open(cl.build(str(tmp_path))).read()
    assert "Personal" in html and "Acme" in html and "c1" in html and "c2" in html
    assert "<script>alert(1)" not in html and "\\u003cscript\\u003ealert(1)" in html
    assert html.index('"id": "c2"') < html.index('"id": "c1"')  # newest first
    calls = cl.load_calls(str(tmp_path))
    assert calls[0]["summary"] == ["- First point about Acme."] and "actions" not in calls[0] and "audio" not in calls[0]
    assert "<audio" not in html and "Action items" not in html and "callrec.sidebar" in html and 'id="tog"' in html


def test_size_50(tmp_path):
    for i in range(50):
        mk(tmp_path, f"c{i}", "Acme", i, text="word " * 200)
    assert os.path.getsize(cl.build(str(tmp_path))) < 1_000_000


def test_company_from_meta(tmp_path):
    mk(tmp_path, "c1", "acme.com", 1)
    (tmp_path / "c1" / "meta.json").write_text(json.dumps({"id": "c1", "started": 1, "key": "acme.com", "label": "Acme"}))
    mk(tmp_path, "c2", "x", 2)
    (tmp_path / "c2" / "transcript.md").write_text("# Call\n\n- company: not set\n\n## Transcript\n\n")
    (tmp_path / "c2" / "meta.json").write_text(json.dumps({"id": "c2", "started": 2, "key": None}))
    got = {c["id"]: c["company"] for c in cl.load_calls(str(tmp_path))}
    assert got == {"c1": "Acme", "c2": "Unfiled"}  # filed after processing -> meta wins; no company is not "Personal"


def test_meeting_title_for_personal_and_project_calls(tmp_path):
    for i, key in enumerate(("personal", None, "acme.com")):
        cid = f"c{i}"
        mk(tmp_path, cid, "Personal", i, personal=True)
        (tmp_path / cid / "meta.json").write_text(json.dumps(
            {"id": cid, "started": i, "key": key, "label": "Acme", "event": {"id": "ev1", "title": "Roadmap review"}}))
    calls = {c["id"]: c for c in cl.load_calls(str(tmp_path))}
    assert {c["title"] for c in calls.values()} == {"Roadmap review"}
    assert calls["c0"]["company"] == "Personal" and calls["c2"]["company"] == "Acme"


def test_open_uses_browser_and_fragment(tmp_path):
    mk(tmp_path, "2026-10-23-004207", "Acme", 5)
    runs = []
    real_run, real_browser = cl.subprocess.run, cl.browser
    cl.subprocess.run, cl.browser = (lambda a, **k: runs.append(a)), (lambda: "com.google.chrome")
    try:
        url = cl.open_call("latest", str(tmp_path))
    finally:
        cl.subprocess.run, cl.browser = real_run, real_browser
    assert url == "file://" + str(tmp_path) + "/index.html#2026-10-23-004207"
    assert runs == [["open", "-b", "com.google.chrome", url]]


def test_open_without_browser_returns_path_and_bakes_selection(tmp_path):
    mk(tmp_path, "c1", "Acme", 1)
    mk(tmp_path, "c2", "Acme", 2)
    with mock.patch.object(cl, "open_url", side_effect=AssertionError("browser opened")):
        path = cl.open_call("c1", str(tmp_path), open_browser=False)
        assert path == str(tmp_path / "index.html") and os.path.isabs(path)
        assert 'let START="c1";' in open(path).read()
        assert cl.open_call("latest", str(tmp_path), open_browser=False) == path
        assert 'let START="c2";' in open(path).read()


def test_cli_open_no_browser_stdout_and_default_browser(tmp_path):
    from callrec import cli
    audio = tmp_path / "fake audio"
    audio.mkdir()
    cid, latest = "2026-10-23-100000", "2026-10-24-100000"
    mk(audio, cid, "Acme", 1)
    mk(audio, latest, "Acme", 2)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"audio_dir": str(audio), "projects": []}))

    class Output(io.StringIO):
        flushes = 0

        def flush(self):
            self.flushes += 1
            super().flush()

    with mock.patch.dict(os.environ, {"CALLREC_CONFIG": str(config), "CALLREC_DIR": "", "CALLREC_NO_APP": "1"}), \
            mock.patch.object(cli.subprocess, "run", side_effect=AssertionError("application opened")):
        for args, selected in ((["open", cid, "--no-browser"], cid),
                               (["open", "--no-browser", cid], cid),
                               (["open", "--no-browser"], latest),
                               (["open", "missing-call", "--no-browser"], "")):
            output = Output()
            with contextlib.redirect_stdout(output), mock.patch.object(cl, "open_url") as browser:
                cli.main(args)
            assert output.getvalue() == str(audio / "index.html") + "\n"
            assert output.flushes == 1
            assert f'let START="{selected}";' in (audio / "index.html").read_text()
            browser.assert_not_called()

        output = Output()
        with contextlib.redirect_stdout(output), mock.patch.object(cl, "open_url") as browser:
            cli.main(["open", cid])
        expected = cl.url_for(str(audio / "index.html"), cid)
        assert output.getvalue() == expected + "\n"
        browser.assert_called_once_with(expected)


def test_cli_open_no_browser_empty_library_subprocess(tmp_path):
    audio = tmp_path / "empty audio"
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"audio_dir": str(audio), "projects": []}))
    # A regression must never open an actual application during this subprocess test.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    marker = tmp_path / "browser-opened"
    opener = fake_bin / "open"
    opener.write_text('#!/bin/sh\nprintf opened > "$CALLREC_TEST_BROWSER_MARKER"\nexit 1\n')
    opener.chmod(0o700)
    env = dict(os.environ, CALLREC_CONFIG=str(config), CALLREC_DIR="", CALLREC_NO_APP="1",
               PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
               PATH=str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
               CALLREC_TEST_BROWSER_MARKER=str(marker))
    result = subprocess.run([sys.executable, "-m", "callrec", "open", "--no-browser"],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0 and result.stderr == ""
    assert result.stdout == str(audio / "index.html") + "\n"
    assert 'let START="";' in (audio / "index.html").read_text()
    assert not marker.exists()


def test_cli_app_and_browser_routes(tmp_path):
    from callrec import cli
    audio = tmp_path / "calls"
    audio.mkdir()
    c1, c2 = "2026-10-23-100000", "2026-10-24-100000"
    mk(audio, c1, "Acme", 1)
    mk(audio, c2, "Beta", 2)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"audio_dir": str(audio), "projects": []}))
    app = tmp_path / "Recorder.app"
    app.mkdir()
    env = {"CALLREC_CONFIG": "", "CALLREC_DIR": "", "CALLREC_APP": str(app), "CALLREC_NO_APP": ""}
    # Every possible opener is mocked, including the enabled app path.
    cases = [
        (["open", c1], "", 0, c1, "app"),
        (["open"], "", 0, c2, "app"),
        (["open", c1], "1", 0, c1, "browser"),
        (["open", c1], "", 1, c1, "fallback"),
        (["open", c1, "--browser"], "", 0, c1, "browser"),
        (["open", "--browser", c1], "", 0, c1, "browser"),
        (["open", "--browser"], "", 0, c2, "browser"),
        (["open", "--no-browser", c1], "", 0, c1, "path"),
        (["open", c1, "--no-browser", "--browser"], "", 0, c1, "path"),
        (["open", c1, "--no-browser"], "1", 0, c1, "path"),
    ]
    for args, no_app, code, cid, route in cases:
        output = io.StringIO()
        with mock.patch.dict(os.environ, dict(env, CALLREC_NO_APP=no_app)), \
                mock.patch.object(cli.core, "audio_dir", return_value=str(audio)), \
                mock.patch.object(cli.subprocess, "run", return_value=mock.Mock(returncode=code)) as opener, \
                mock.patch.object(cl, "open_url") as browser, contextlib.redirect_stdout(output):
            cli.main(args)
        path = str(audio / "index.html")
        app_url, browser_url = "callrec://open/" + cid, cl.url_for(path, cid)
        assert output.getvalue() == {"app": app_url, "browser": browser_url, "fallback": browser_url,
                                    "path": path}[route] + "\n", args
        if route in ("app", "fallback"):
            opener.assert_called_once_with(["open", app_url], capture_output=True)
        else:
            opener.assert_not_called()
        if route in ("browser", "fallback"):
            browser.assert_called_once_with(browser_url)
        else:
            browser.assert_not_called()
        assert f'let START="{cid}";' in (audio / "index.html").read_text()

    for variable, value in (("CALLREC_NO_APP", "1"), ("CALLREC_DIR", str(audio)), ("CALLREC_CONFIG", str(config))):
        with mock.patch.dict(os.environ, dict(env, **{variable: value})), \
                mock.patch.object(cli.core, "audio_dir", return_value=str(audio)), \
                mock.patch.object(cli.subprocess, "run", side_effect=AssertionError("application opened")) as opener, \
                mock.patch.object(cl, "open_url") as browser:
            assert cli.open_library(c1) == cl.url_for(str(audio / "index.html"), c1)
            opener.assert_not_called()
            browser.assert_called_once()

    with mock.patch.dict(os.environ, dict(env, CALLREC_NO_APP="1")), \
            mock.patch.object(cli.core, "audio_dir", return_value=str(audio)), \
            mock.patch.object(cli.subprocess, "run", side_effect=AssertionError("application opened")), \
            mock.patch.object(cl, "open_url", side_effect=AssertionError("browser opened")):
        try:
            cli.open_library("missing-call")
        except SystemExit as exc:
            assert "no call matching" in str(exc)
        else:
            raise AssertionError("interactive unknown-call error was lost")


def test_open_empty_library_in_app(tmp_path):
    from callrec import cli
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"audio_dir": str(tmp_path / "calls"), "projects": []}))
    app = tmp_path / "Recorder.app"
    app.mkdir()
    with mock.patch.dict(os.environ, {"CALLREC_CONFIG": "", "CALLREC_DIR": "", "CALLREC_APP": str(app),
                                      "CALLREC_NO_APP": ""}), \
            mock.patch.object(cli.core, "audio_dir", return_value=str(tmp_path / "calls")), \
            mock.patch.object(cli.subprocess, "run", return_value=mock.Mock(returncode=0)) as opener, \
            mock.patch.object(cl, "open_url") as browser:
        assert cli.open_library() == "callrec://open/"
        opener.assert_called_once_with(["open", "callrec://open/"], capture_output=True)
        browser.assert_not_called()


def test_muted_lines(tmp_path):
    mk(tmp_path, "c1", "Acme", 1, text="hello\n[00:00:11] **Nate** _(muted)_: not heard by them")
    lines = cl.load_calls(str(tmp_path))[0]["lines"]
    assert ["00:00:11", "Nate (muted)", "not heard by them"] in lines and ["00:00:07", "Nate", "hello"] in lines



def test_resumed_call_gap_line_and_segment_audio(tmp_path):
    d = tmp_path / "c3"
    d.mkdir()
    (d / "transcript.md").write_text("# Call\n\n- company: Acme\n\n## Summary\n\n- x\n\n## Transcript\n\n"
                                     "[00:00:07] **Nate:** before\n\n_\u2014 reconnected after 2 min \u2014_\n\n[00:03:01] **Them:** after\n")
    (d / "meta.json").write_text(json.dumps({"id": "c3", "started": 3, "key": "acme.com", "label": "Acme"}))
    for f in ("mic.m4a", "sys.m4a", "mic.2.m4a", "sys.2.m4a"):
        (d / f).write_bytes(b"x")
    c = cl.parse_call(str(d))
    assert [l[1] for l in c["lines"]] == ["Nate", "\u2014", "Them"] and "reconnected after 2 min" in c["lines"][1][2]


def test_inline_assist_md(tmp_path):
    d = tmp_path / "c5"
    d.mkdir()
    (d / "transcript.md").write_text(
        "# Call\n\n- company: Acme\n\n## Summary\n\n- x\n\n## Transcript\n\n[00:00:07] **Nate:** hi\n\n"
        "> [00:00:08] Assist \u00b7 CARD: How much? \u2192 We quote per customer.\n\n[00:00:09] **Them:** ok\n")
    c = cl.parse_call(str(d))
    assert [l[1] for l in c["lines"]] == ["Nate", "@assist", "Them"]
    assert c["lines"][1] == ["00:00:08", "@assist", "How much? \u2192 We quote per customer.", "CARD", "How much?", "We quote per customer."]


def test_assist_section_and_ptt_line(tmp_path):
    d = tmp_path / "c4"
    d.mkdir()
    (d / "transcript.md").write_text(
        "# Call\n\n- company: Acme\n\n## Summary\n\n- x\n\n## Assist\n\n"
        "- [01:05] CARD (prepared) Pricing: We charge $5: per seat (first 0.4 s, done 1.2 s)\n- [00:03] TERM SOC2\n\n"
        "## Transcript\n\n[00:00:10] **Nate** _(to assistant)_: what is our price\n")
    (d / "meta.json").write_text(json.dumps({"id": "c4", "started": 4, "key": "acme.com"}))
    c = cl.parse_call(str(d))
    assert "assist" not in c   # old "## Assist" section is merged inline by time
    assert c["lines"][0][:4] == ["00:03", "@assist", "SOC2", "TERM"]
    assert c["lines"][1] == ["00:00:10", "Nate (to assistant)", "what is our price"]
    assert c["lines"][2] == ["01:05", "@assist", "Pricing \u2192 We charge $5: per seat", "CARD", "Pricing", "We charge $5: per seat"]
    html = open(cl.build(str(tmp_path))).read()
    assert "callrec prep ui" in html and "badge" in html




def test_to_assistant_and_muted(tmp_path):
    d = tmp_path / "c1"
    d.mkdir()
    (d / "transcript.md").write_text(
        "# Call\n\n- company: Acme\n- date: 2026-10-23 10:00 EDT\n- duration: 1 min\n- participants: A, B\n- recorded by: Nate\n\n"
        "## Transcript\n\n[00:00:05] **Nate** _(to assistant)_: How should I price this?\n"
        "[00:00:06] **Them:** Sure\n[00:00:09] **Nate** _(muted)_: Hold on.\n"
        "> [00:00:12] Assist · ANSWER: How should I price this? → Quote per customer.\n")
    (d / "meta.json").write_text(json.dumps({"id": "c1", "started": 1, "key": "Acme"}))
    c = cl.load_calls(str(tmp_path))[0]["lines"]
    assert c[0][1] == "Nate (to assistant)" and c[1][1] == "@assist" and c[1][3] == "ANSWER"   # answer pulled beneath
    assert c[3][1] == "Nate (muted)"
    html = open(cl.build(str(tmp_path))).read()
    assert "To assistant" in html and ".tag" in html and "muted" in html


# ---------------------------------------------------------------- project filter, hub link, data blocks, controls


def filed(root, cid, started, company="Acme", project="storage", ref="calls/nate/2026-10-23-1405-acme.com.md",
          summary="- **Who:** Dana Ruiz (ops lead, Acme)\n- **They need:** a rent-roll review", text="hello there"):
    d = root / cid
    d.mkdir()
    (d / "transcript.md").write_text(
        f"# Call with {company}\n\n- company: {company}\n- date: 2026-10-23 10:00 EDT\n- duration: 5 min\n"
        f"- participants: A, B\n- recorded by: Nate\n\n## Summary\n\n{summary}\n\n## Transcript\n\n"
        f"[00:00:07] **Nate:** {text}\n\n[00:00:09] **Them:** We need a quote for the storage facility by Friday.\n")
    (d / "meta.json").write_text(json.dumps({"id": cid, "started": started, "key": company.lower() + ".com", "label": company,
                                             "project": project, "integration": "fractional-ops" if ref else None,
                                             "filed": ref}))
    return d


def register(tmp_path, manifest, hub_files=()):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / ".callrecorder.json").write_text(json.dumps(manifest))
    for f in hub_files:
        p = repo / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# record")
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({"projects": [str(repo)]}))
    cl.CONFIG = str(cfg)
    return repo


def test_project_and_integration_fields(tmp_path):
    calls = tmp_path / "calls"
    calls.mkdir()
    filed(calls, "c1", 1)
    filed(calls, "c2", 2, company="Beta", project="", ref=None)
    by = {c["id"]: c for c in cl.load_calls(str(calls))}
    assert by["c1"]["project"] == "storage" and by["c1"]["integration"] == "fractional-ops"
    assert by["c1"]["filed"].startswith("calls/nate/")
    assert by["c2"]["project"] == "" and by["c2"]["integration"] == "" and by["c2"]["filed"] == ""




def test_hub_link_template(tmp_path):
    register(tmp_path, {"name": "fractional-ops", "hub_url": "https://github.com/x/fo/blob/main/hub/{ref}"})
    c = {"filed": "calls/nate/2026-10-23 1405-acme.com.md", "integration": "fractional-ops"}
    assert cl.hub_link(c) == "https://github.com/x/fo/blob/main/hub/calls/nate/2026-10-23%201405-acme.com.md"


def test_hub_link_local_file_and_none(tmp_path):
    repo = register(tmp_path, {"name": "fractional-ops"}, hub_files=["hub/calls/nate/a.md"])
    assert cl.hub_link({"filed": "calls/nate/a.md", "integration": "fractional-ops"}) == \
        cl.url_for(str(repo / "hub/calls/nate/a.md"))
    assert cl.hub_link({"filed": "calls/nate/missing.md", "integration": "fractional-ops"}) == ""
    assert cl.hub_link({"filed": "../../etc/passwd", "integration": "fractional-ops"}) == ""
    assert cl.hub_link({"filed": "", "integration": "fractional-ops"}) == ""          # not filed
    assert cl.hub_link({"filed": "calls/nate/a.md", "integration": "other"}) == ""     # project not registered
    assert cl.hub_link({"filed": "calls/nate/a.md", "integration": "fractional-ops"}, manifests={}) == ""


def test_build_hub_link_in_page(tmp_path):
    register(tmp_path, {"name": "fractional-ops", "hub_url": "https://example.test/hub/{ref}"})
    calls = tmp_path / "calls"
    calls.mkdir()
    filed(calls, "c1", 1)
    html = open(cl.build(str(calls))).read()
    assert '"hub": "https://example.test/hub/calls/nate/2026-10-23-1405-acme.com.md"' in html
    assert "Open in hub" in html


def test_data_blocks_escaped(tmp_path):
    calls = tmp_path / "calls"
    calls.mkdir()
    filed(calls, "c1", 1, text="</script><script>alert(1)</script> & x", summary="- a </script> b")
    html = open(cl.build(str(calls))).read()
    assert '<script type="application/json" id="data">' in html and '<script type="application/json" id="tx-0">' in html
    assert html.count("</script>") == html.count("<script")      # nothing from the data closes a block
    assert "\\u003c/script\\u003e" in html and "\\u0026" in html
    assert cl._js(["a\u2028b\u2029"]) == '["a\\u2028b\\u2029"]'
    data = html.split('id="data">', 1)[1].split("</script>", 1)[0]
    idx = json.loads(data)
    assert idx[0]["summary"] == ["- a </script> b"] and "lines" not in idx[0]
    tx = json.loads(html.split('id="tx-0">', 1)[1].split("</script>", 1)[0])
    assert tx[0][2].startswith("</script>")


def test_placeholders_in_data_are_not_expanded(tmp_path):
    calls = tmp_path / "calls"
    calls.mkdir()
    filed(calls, "c1", 1, text="say __DATA__ and __TX__ and __START__")
    html = open(cl.build(str(calls))).read()
    assert "say __DATA__ and __TX__ and __START__" in html


def test_new_controls_present(tmp_path):
    calls = tmp_path / "calls"
    calls.mkdir()
    filed(calls, "c1", 1)
    html = open(cl.build(str(calls))).read()
    for s in ('id="bcalls"', 'id="side"', 'id="fil"', "Copy summary", "Open in hub", '"mark"', "callrec.filter", '"j"', '"k"',
              "Enter next match", "scrollIntoView", "JSON.parse"):
        assert s in html, s


def test_library_javascript_without_browser(tmp_path):
    import shutil
    node = shutil.which("node")
    if not node:
        print("SKIP JavaScript runtime checks: node unavailable")
        return
    calls = tmp_path / "calls"
    calls.mkdir()
    for i, (company, project) in enumerate((("Acme", "storage"), ("Beta", "insurance"), ("Gamma", "storage"))):
        filed(calls, f"c{i}", i + 1, company=company, project=project, ref=None,
              text="literal rent.* [30] <tag>" if company == "Beta" else "Hello.")
    path = cl.build(str(calls))
    result = subprocess.run([node, os.path.join(os.path.dirname(__file__), "library_js_checks.js"), path],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS library JavaScript" in result.stdout


if __name__ == "__main__":  # no pytest or browser needed: python3 tests/test_library.py
    import pathlib, tempfile
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory() as t:
                root = pathlib.Path(os.path.realpath(t))
                config = root / "no-config.json"
                with mock.patch.object(cl, "CONFIG", str(config)), \
                        mock.patch.dict(os.environ, {"CALLREC_CONFIG": str(config), "CALLREC_DIR": str(root / "calls"),
                                                     "CALLREC_NO_APP": "1", "CALLREC_NO_NOTIFY": "1"}):
                    fn(root)
            print("PASS", name)
    print("ALL PASSED")
