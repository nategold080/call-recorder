"""Tests for callrec.assist.prep: python3 tests/test_prep.py"""
import json, os, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
tmp = tempfile.mkdtemp()
os.environ["CALLREC_CONFIG"] = os.path.join(tmp, "config.json")
AUD = os.path.join(tmp, "audio")
os.makedirs(AUD)
os.environ.pop("CALLREC_DIR", None)
json.dump({"audio_dir": AUD, "projects": []}, open(os.environ["CALLREC_CONFIG"], "w"))
from callrec import core
from callrec.assist import prep

# Synthetic call IDs preserve the timestamp-shaped scope format.
SID = "2000-01-01-100000"
os.makedirs(core.sdir(SID))
fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# default project, ids
check("default project personal", prep.norm_scope() == "project:personal")
it = prep.add("card", "What is pricing?", "$10")
check("id format", it["id"].startswith("c_") and len(it["id"]) == 10
      and it["id"] == prep.item_id("card", "project:personal", "what is PRICING?"))
check("term id prefix", prep.add("term", "RAG")["id"].startswith("t_"))
check("file location", os.path.exists(os.path.join(AUD, "prep", "project", "personal.json")))
check("add replaces by q", len(prep.items()) == 2 and prep.add("card", "what is pricing?", "$20") and len(prep.items()) == 2)

# scope merge
prep.add("card", "What is pricing?", "company answer", "company:acme:acme.com")
prep.add("card", "Who owns it?", "company only", "company:acme:acme.com")
prep.add("card", "What is pricing?", "call answer", f"call:{SID}")
core.meta(SID, integration="acme", key="acme.com")
prep.add("term", "Zeta", "proj acme", "project:acme")
prep.add("term", "RAG", "acme rag", "project:acme")
r = prep.load_for_call(SID)
check("call wins duplicate", [c["a"] for c in r["cards"] if c["q"].lower() == "what is pricing?"] == ["call answer"])
check("order call, company, project", [c["q"] for c in r["cards"]] == ["What is pricing?", "Who owns it?"]
      and [t["q"] for t in r["terms"]] == ["Zeta", "RAG"])
check("project from meta, not default", all(t["a"] != "" for t in r["terms"]))
core.meta(SID, integration=None, key=None)
check("unidentified uses default project", [t["q"] for t in prep.load_for_call(SID)["terms"]] == ["RAG"])

# remove
rid = prep.add("term", "Temp", "", "project:acme")["id"]
check("remove across scopes", prep.remove(rid) == 1 and all(x["id"] != rid for x in prep.items("acme")))

# import
md = os.path.join(tmp, "k.md")
open(md, "w").write("- Alpha: first letter\n- Beta\n\n## Why us?\nWe are fast.\nAnd cheap.\n\n## Next?\nSoon\n")
got = prep.import_file(md, "project:imp")
check("md import", [(g["kind"], g["q"], g["a"]) for g in got] == [
    ("term", "Alpha", "first letter"), ("term", "Beta", ""), ("card", "Why us?", "We are fast. And cheap."),
    ("card", "Next?", "Soon")])
cs = os.path.join(tmp, "k.csv")
open(cs, "w").write("type,question,answer,term,definition\ncard,How much?,Ten,,\n")
open(cs + "2.csv", "w").write("type,term,definition\nterm,Gamma,third\nterm,Delta,\nbogus,x,y\n")
check("csv cards", [(g["q"], g["a"]) for g in prep.import_file(cs, "imp2")] == [("How much?", "Ten")])
g2 = prep.import_file(cs + "2.csv", "imp2")
check("csv terms", [(g["q"], g["a"]) for g in g2] == [("Gamma", "third"), ("Delta", "")])

# define_missing
calls = []
def fake(prompt, model):
    calls.append((prompt, model))
    return 'Sure: {"beta": "The second letter.", "Delta": "A river mouth."}'
its = prep.items("project:imp") + prep.items("imp2")
out = prep.define_missing(its, runner=fake)
d = {x["q"]: x for x in out}
check("define one batched call", len(calls) == 1 and calls[0][1] == "haiku" and "Beta" in calls[0][0] and "Delta" in calls[0][0]
      and "Alpha" not in calls[0][0])
check("define fills + source", d["Beta"]["a"] == "The second letter." and d["Beta"]["source"] == "general knowledge"
      and d["Alpha"]["source"] == "prepared" and d["Why us?"]["source"] == "prepared")
check("define bad output is safe", prep.define_missing([{"kind": "term", "q": "Q", "a": "", "source": "prepared"}],
      runner=lambda p, m: "nope")[0]["a"] == "")
prep.define_scope("project:imp", runner=fake)
check("define_scope persists", next(x for x in prep.items("project:imp") if x["q"] == "Beta")["a"] == "The second letter.")

# pull with a fake integration
proj = os.path.join(tmp, "fakeproj")
os.makedirs(proj)
open(os.path.join(proj, "prep.py"), "w").write(
    "import json,sys\np=json.load(sys.stdin)\n"
    "print(json.dumps({'cards':[{'q':'Hello '+str(p['key']),'a':'hi '+p['label']}],'terms':[{'term':'Foo','definition':'bar'},{'term':'Baz'}]}))\n")
json.dump({"name": "fake", "prep": ["python3", "prep.py"]}, open(os.path.join(proj, ".callrecorder.json"), "w"))
nop = os.path.join(tmp, "noprep")
os.makedirs(nop)
json.dump({"name": "nop"}, open(os.path.join(nop, ".callrecorder.json"), "w"))
core.set_cfg(projects=[proj, nop])
prep.add("term", "Foo", "mine", "company:fake:k1")
prep.add("card", "stale", "x", "company:fake:k1", source="our docs")
core.meta(SID, integration="fake", key="k1", label="K One")
res = prep.pull(SID)
its = prep.items("company:fake:k1")
check("pull company scope", list(res) == ["company:fake:k1"])
check("pull replaces our docs, keeps prepared", sorted(x["q"] for x in its) == ["Baz", "Foo", "Hello k1"]
      and next(x for x in its if x["q"] == "Foo")["source"] == "prepared"
      and next(x for x in its if x["q"] == "Hello k1")["a"] == "hi K One"
      and next(x for x in its if x["q"] == "Hello k1")["source"] == "our docs")
check("pull target and project scope", list(prep.pull("fake")) == ["project:fake"]
      and list(prep.pull("fake:k2")) == ["company:fake:k2"] and prep.pull("nop") == {})

# whisper_prompt
p, o = prep.whisper_prompt(["b", "a", "c"])
check("whisper order", p == "We talked about b, a and c." and o == [])
terms = [f"term{i:03d}" for i in range(200)]
p, o = prep.whisper_prompt(terms)
import math
kept = p[len("We talked about "):-1].replace(" and ", ", ").split(", ")
check("whisper budget + overflow", math.ceil(len(p) / 3.5) <= 224 and p.endswith(".") and p.startswith("We talked about term000, term001")
      and o and o[0] == terms[len(terms) - len(o)] and len(kept) + len(o) == 200
      and math.ceil(len(p + ", " + o[0]) / 3.5) > 224)
check("whisper accepts items", prep.whisper_prompt([{"q": "X"}, {"q": "Y"}])[0] == "We talked about X and Y.")
check("whisper empty", prep.whisper_prompt([]) == ("", []))
# Sentence framing gives a term context without asking for a glossary-style completion.
check("whisper term sentence framing", prep.whisper_prompt([{"q": "EBITDA"}])[0] == "We talked about EBITDA."
      and "Glossary" not in prep.whisper_prompt(["EBITDA", "ARR"])[0])

# next.json
prep.add("card", "Prepared early", "yes", "next")
prep.add("term", "RAG", "dup", "next")
nx = os.path.join(AUD, "prep", "call", "next.json")
check("next file", os.path.exists(nx) and prep.norm_scope("next") == "call:next")
SID2 = "2000-01-02-090000"
os.makedirs(core.sdir(SID2))
check("attach_next moves", prep.attach_next(SID2) == 2 and not os.path.exists(nx)
      and os.path.exists(os.path.join(core.sdir(SID2), "prep.json")))
check("attached items load", {c["q"] for c in prep.load_for_call(SID2)["cards"]} >= {"Prepared early"}
      and prep.attach_next(SID2) == 0)

# CLI
check("cli add-card", prep.main(["add-card", "CLI Q", "CLI A", "--project", "cli"]) == 0
      and prep.items("cli")[0]["a"] == "CLI A")
check("cli add-term no-define", prep.main(["add-term", "Zed", "--project", "cli", "--no-define"]) == 0
      and prep.items("cli")[1]["a"] == "")
check("cli rm", prep.main(["rm", prep.items("cli")[0]["id"]]) == 0 and len(prep.items("cli")) == 1)


# Browser-free native integration: real foreground child processes, using only the temp config above.
def test_ui_default_browser_and_detach():
    import contextlib, io
    from unittest import mock
    from callrec import cli, library
    from callrec.assist import web

    output = io.StringIO()
    with contextlib.redirect_stdout(output), mock.patch.object(web.subprocess, "Popen") as launch, \
            mock.patch.object(web.time, "sleep"), mock.patch.object(library, "open_url") as browser:
        assert cli.main(["prep", "ui"]) == 0
    url = output.getvalue().strip()
    assert url.startswith("http://127.0.0.1:") and "/?token=" in url
    assert output.getvalue() == url + "\n"
    browser.assert_called_once_with(url)
    launch.assert_called_once()
    args, kwargs = launch.call_args
    assert args[0][:3] == [sys.executable, "-m", "callrec.assist.web"]
    assert int(args[0][3]) > 0
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == web.subprocess.DEVNULL


def test_ui_stdin_flag_requires_no_browser():
    from unittest import mock
    from callrec import cli
    from callrec.assist import web

    with mock.patch.object(web, "serve_and_open") as launch:
        try:
            cli.main(["prep", "ui", "--exit-on-stdin-close"])
        except SystemExit as e:
            assert "requires --no-browser" in str(e)
        else:
            raise AssertionError("stdin lifecycle flag accepted without --no-browser")
    launch.assert_not_called()


def test_ui_startup_failure_exit():
    import subprocess

    script = ("from callrec import cli\n"
              "from callrec.assist import web\n"
              "def failed_server(*a, **k):\n"
              "    raise OSError('test bind failure')\n"
              "web.Server = failed_server\n"
              "cli.main()\n")
    env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    result = subprocess.run([sys.executable, "-c", script, "prep", "ui", "--no-browser"],
                            cwd=tmp, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr == "callrec: prep: test bind failure\n"


def test_ui_foreground_lifecycle(exit_on_stdin_close=False, immediate_eof=False):
    import http.cookiejar, select, signal, socket, subprocess
    import urllib.error, urllib.parse, urllib.request

    # Fail safely if a regression attempts to detach a child or open a real browser.
    script = ("from callrec import cli, library\n"
              "def forbidden(*a, **k):\n"
              "    raise AssertionError('browser or detached child launched')\n"
              "library.open_url = forbidden\n"
              "cli.subprocess.Popen = forbidden\n"
              "cli.main()\n")
    command = [sys.executable, "-c", script, "prep", "ui", "--no-browser"]
    if exit_on_stdin_close:
        command.append("--exit-on-stdin-close")
    env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env.pop("PYTHONUNBUFFERED", None)  # the ready line must be explicitly flushed
    # No lifecycle flag: stdin starts at EOF and the server must keep serving.
    stdin = subprocess.PIPE if exit_on_stdin_close and not immediate_eof else subprocess.DEVNULL
    process = subprocess.Popen(command, cwd=tmp, env=env, stdin=stdin,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        ready, _, _ = select.select([process.stdout], [], [], 5)
        assert ready, "ready URL was not flushed promptly"
        line = process.stdout.readline()
        parsed = urllib.parse.urlparse(line.rstrip("\n"))
        assert line.endswith("\n") and line == parsed.geturl() + "\n"
        assert parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port > 0
        assert parsed.path == "/" and urllib.parse.parse_qs(parsed.query).get("token", [""])[0]

        if not immediate_eof:
            assert process.poll() is None, "server detached or exited before serving"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with opener.open(parsed.geturl(), timeout=5) as response:
                assert response.status == 200 and b"Call Library" in response.read()
            base = f"http://127.0.0.1:{parsed.port}"
            request = urllib.request.Request(base + "/api/scopes", headers={"X-Callrec": "1"})
            with opener.open(request, timeout=5) as response:
                assert "project:personal" in json.load(response)["scopes"]
            try:
                unauthenticated = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                unauthenticated.open(base + "/api/scopes", timeout=5)
            except urllib.error.HTTPError as e:
                assert e.code == 403
                e.close()
            else:
                raise AssertionError("Prep API accepted an unauthenticated request")
            assert process.poll() is None

        if exit_on_stdin_close:
            if process.stdin is not None:
                process.stdin.close()
                process.stdin = None
            stdout, stderr = process.communicate(timeout=5)
            assert process.returncode == 0, stderr
        else:
            process.terminate()
            stdout, stderr = process.communicate(timeout=5)
            assert process.returncode == -signal.SIGTERM
        assert stdout == "" and stderr == "", (stdout, stderr)
        with socket.socket() as connection:
            connection.settimeout(1)
            assert connection.connect_ex(("127.0.0.1", parsed.port)) != 0, "server survived its owning process"
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()


test_ui_default_browser_and_detach()
check("prep ui keeps default detached/browser behavior", True)
test_ui_stdin_flag_requires_no_browser()
check("prep ui stdin-close flag requires no-browser", True)
test_ui_startup_failure_exit()
check("prep ui no-browser startup failure exits 1 without a ready URL", True)
test_ui_foreground_lifecycle()
check("prep ui no-browser prints ready URL, serves until SIGTERM despite stdin EOF, closes socket", True)
test_ui_foreground_lifecycle(exit_on_stdin_close=True)
check("prep ui no-browser stdin-close flag exits cleanly on owner EOF and closes socket", True)
test_ui_foreground_lifecycle(exit_on_stdin_close=True, immediate_eof=True)
check("prep ui no-browser handles stdin EOF at startup", True)

if fails:
    print(f"{len(fails)} FAILED")
    sys.exit(1)
print("all passed")
