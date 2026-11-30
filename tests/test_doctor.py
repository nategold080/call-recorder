#!/usr/bin/env python3
"""Tests for `callrec doctor` (the Setup Checklist's data) and the friendly Claude Code preflight. No network, no
Claude, no microphone: claude, curl and shasum are fakes, and everything lives in a temp folder.

  python3 tests/test_doctor.py"""
import contextlib, io, json, os, subprocess, sys, tempfile, time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="callrec-doctor-test-"))
CFG = os.path.join(TMP, "config.json")
os.environ.update(CALLREC_DIR=os.path.join(TMP, "calls"), CALLREC_CONFIG=CFG, CALLREC_NO_NOTIFY="1",
                  CALLREC_APP=os.path.join(TMP, "none.app"), CALLREC_PERMS=os.path.join(TMP, "permissions.json"))
for k in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "TYPESAFE_API_KEY"):
    os.environ.pop(k, None)
sys.path.insert(0, REPO)
from callrec import cli, core, doctor  # noqa: E402

FAILS = []
SELFTEST = os.path.join(TMP, "selftest.json")
MODELS = os.path.join(TMP, "models")
doctor.selftest_path = lambda: SELFTEST
core.MODELS = MODELS


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


class R:
    def __init__(self, out="", code=0):
        self.stdout, self.returncode = out, code


def fake_claude(out, exc=None):
    def run(cmd, **kw):
        if exc:
            raise exc
        return R(out)
    return run


def by_id(items):
    return {i["id"]: i for i in items}


def reset():
    for p in (CFG, SELFTEST, os.environ["CALLREC_PERMS"]):
        if os.path.exists(p):
            os.remove(p)


# ---------------------------------------------------------------- claude
which = lambda n: f"/bin/{n}"
check("claude missing", doctor.claude_state(which=lambda n: None)[0] == "missing")
check("claude logged out", doctor.claude_state(run=fake_claude('{"loggedIn": false}'), which=which)[0] == "logged_out")
st, det = doctor.claude_state(run=fake_claude('{"loggedIn": true, "email": "a@b.co"}'), which=which)
check("claude ok shows the account", st == "ok" and "a@b.co" in det)
check("claude: unparseable status is unknown, not a failure",
      doctor.claude_state(run=fake_claude("Usage: claude ..."), which=which)[0] == "unknown")
check("claude: a hung status is unknown",
      doctor.claude_state(run=fake_claude("", subprocess.TimeoutExpired("claude", 10)), which=which)[0] == "unknown")
msg = doctor.claude_problem(run=fake_claude('{"loggedIn": false}'), which=which)
check("claude_problem: logged out names the fix", msg and "logged in" in msg and "claude auth login" in msg)
check("claude_problem: not installed", "not installed" in doctor.claude_problem(which=lambda n: None))
check("claude_problem: ok and unknown say nothing",
      doctor.claude_problem(run=fake_claude('{"loggedIn": true}'), which=which) is None
      and doctor.claude_problem(run=fake_claude("??"), which=which) is None)

# ---------------------------------------------------------------- permissions
reset()
check("permissions: nothing known", doctor.permissions() == {"source": None})
core.write_json(SELFTEST, {"ts": time.time() - 3600, "mic_permission": "granted", "system_audio": True, "microphone": True,
                           "accessibility": "not granted"})
p = doctor.permissions()
check("permissions: self-test fallback", p["source"] == "selftest" and p["mic"] == "granted" and p["system_audio"] == "granted"
      and p["accessibility"] == "not granted")
core.write_json(os.environ["CALLREC_PERMS"], {"ts": time.time(), "mic": "denied", "system_audio": "not asked", "accessibility": "granted"})
p = doctor.permissions()
check("permissions: the app's report wins", p["source"] == "app" and p["mic"] == "denied")
core.write_json(os.environ["CALLREC_PERMS"], {"ts": time.time() - 30 * 86400, "mic": "denied"})
check("permissions: a month-old app report falls back to the self-test", doctor.permissions()["source"] == "selftest")
i = doctor.perm_item("mic", "Microphone", "denied", True, "Microphone", "why", "")
check("perm item: denied required is missing with an Allow fix", i["status"] == "missing" and i["fix"]["kind"] == "perm"
      and i["fix"]["arg"] == "mic" and "Privacy & Security > Microphone" in i["hint"])
check("perm item: optional denied is optional", doctor.perm_item("ax", "A", "not granted", False, "Accessibility", "", "")["status"] == "optional")
check("perm item: unknown", doctor.perm_item("mic", "M", None, True, "Microphone", "", "")["status"] == "unknown")
check("perm item: granted", doctor.perm_item("mic", "M", "granted", True, "Microphone", "", "")["status"] == "ok")

# ---------------------------------------------------------------- models
reset()
check("model files: default needs turbo + VAD, small.en extra",
      doctor.model_files({"model": "large-v3-turbo"}) == (["ggml-large-v3-turbo.bin", doctor.SILERO], ["ggml-small.en.bin"]))
check("model files: --small-model needs no extra", doctor.model_files({"model": "small.en"})[1] == [])
os.makedirs(MODELS, exist_ok=True)
open(os.path.join(MODELS, "ggml-small.en.bin"), "wb").write(b"x" * 10)
check("have_model: a truncated known model is missing", not doctor.have_model("ggml-small.en.bin"))
open(os.path.join(MODELS, "ggml-custom.bin"), "wb").write(b"x" * 10)
check("have_model: an unknown model only needs to exist", doctor.have_model("ggml-custom.bin") and not doctor.have_model("ggml-nope.bin"))

doctor.KNOWN["ggml-tiny-test.bin"] = ("abc123", 5)
calls = []


def fake_fetch(cmd, **kw):
    calls.append(cmd[0])
    if cmd[0] == "curl":
        open(cmd[cmd.index("-o") + 1], "wb").write(b"12345")
        return R()
    return R("abc123  file\n")


out = []
doctor.fetch_model("ggml-tiny-test.bin", MODELS, run=fake_fetch, out=out.append)
f = os.path.join(MODELS, "ggml-tiny-test.bin")
check("fetch_model: downloads, verifies and records the sha", os.path.getsize(f) == 5 and open(f + ".sha256").read().strip() == "abc123"
      and calls == ["curl", "shasum"] and any("sha256 verified" in x for x in out))
calls.clear()
doctor.fetch_model("ggml-tiny-test.bin", MODELS, run=fake_fetch, out=out.append)
check("fetch_model: a verified file is not fetched again", calls == [])
os.remove(f)
os.remove(f + ".sha256")
bad = lambda cmd, **kw: (open(cmd[cmd.index("-o") + 1], "wb").write(b"12345"), R())[1] if cmd[0] == "curl" else R("ffff  f\n")
try:
    doctor.fetch_model("ggml-tiny-test.bin", MODELS, run=bad, out=out.append)
    check("fetch_model: sha mismatch raises", False)
except RuntimeError as e:
    check("fetch_model: sha mismatch raises and deletes", "sha256" in str(e) and not os.path.exists(f))

# ---------------------------------------------------------------- self-test item
reset()
s = doctor.selftest_item()
check("selftest: never run is required and missing", s["status"] == "missing" and s["required"] and s["fix"]["arg"] == ["selftest"])
core.write_json(SELFTEST, {"ts": time.time() - 60, "passed": True})
check("selftest: passed", doctor.selftest_item()["status"] == "ok" and "just now" in doctor.selftest_item()["detail"])
core.write_json(SELFTEST, {"ts": time.time(), "passed": False, "system_audio": False, "microphone": True, "transcript_match": 0.2})
s = doctor.selftest_item()
check("selftest: failed says why", s["status"] == "missing" and "call audio silent" in s["detail"] and "did not match" in s["detail"])
core.write_json(SELFTEST, {"ts": time.time(), "system_audio": True, "microphone": True, "transcript_match": 0.9, "labelled": True})
check("selftest: an older result without 'passed' is judged like selftest does", doctor.selftest_item()["status"] == "ok")

# ---------------------------------------------------------------- the whole checklist
reset()
items = doctor.checks(claude=("logged_out", "Claude Code is installed but not logged in"), which=lambda n: None, keys={},
                      vmic_dir=os.path.join(TMP, "no.driver"))
b = by_id(items)
check("checks: every item has the documented shape", all(set(i) == {"id", "title", "status", "required", "detail", "hint", "fix"}
                                                          for i in items) and json.loads(json.dumps(items)) == items)
check("checks: the ids the app knows", [i["id"] for i in items] == ["app", "mic", "audio", "ax", "tools", "models", "claude",
                                                                    "google", "vmic", "openai", "project", "selftest"])
need = doctor.needs_setup(items)
check("checks: fresh Mac needs app, tools, models and self-test, but not Claude",
      {"app", "tools", "models", "selftest"} <= set(need) and not {"claude", "google", "vmic"} & set(need))
check("checks: Claude logged out is optional and explains its purpose",
      b["claude"]["status"] == "optional" and not b["claude"]["required"] and "summaries" in b["claude"]["detail"])
check("checks: claude logged out -> Log In in Terminal", b["claude"]["fix"] == {"label": "Log In…", "kind": "terminal", "arg": "claude auth login"})
for state in ("missing", "logged_out", "unknown"):
    optional_claude = doctor.checks(claude=(state, state), which=which, keys={}, vmic_dir=TMP)
    all_else_ready = [dict(i, status="ok") if i["id"] != "claude" else i for i in optional_claude]
    check(f"checks: {state} Claude does not block local setup",
          "claude" not in doctor.needs_setup(all_else_ready) and doctor.report(all_else_ready).endswith("Ready: every required item is done."))
check("checks: google optional with Connect", b["google"]["status"] == "optional" and b["google"]["fix"]["arg"] == ["google", "connect"])
check("checks: mic via install-mic", b["vmic"]["fix"]["arg"] == ["install-mic"] and not b["vmic"]["required"])
check("checks: models fix downloads", b["models"]["fix"]["arg"] == ["models", "fetch"])
check("checks: project fix picks a folder", b["project"]["fix"]["kind"] == "folder" and b["project"]["status"] == "optional")
check("checks: unknown permissions are not counted as missing", "mic" not in need and b["mic"]["status"] == "unknown")
secret = "sk-test-SECRET-123"
items = doctor.checks(claude=("ok", "logged in"), which=which, keys={"OPENAI_API_KEY": secret}, vmic_dir=TMP)
b = by_id(items)
check("checks: a set key is ok and never shown", b["openai"]["status"] == "ok" and secret not in json.dumps(items))
check("checks: tools + claude ok", b["tools"]["status"] == "ok" and b["claude"]["status"] == "ok" and b["vmic"]["status"] == "ok")
text = doctor.report(items)
check("report: FIX lines with a hint, and a count", "FIX " in text and "-> callrec selftest" in text and "required item(s) to fix" in text)
ready = [dict(i, status="ok") for i in items]
check("report: all ok says Ready", doctor.report(ready).endswith("Ready: every required item is done.") and doctor.needs_setup(ready) == [])

# ---------------------------------------------------------------- CLI
buf = io.StringIO()
orig_checks = doctor.checks
doctor.checks = lambda: [dict(i) for i in items]
with contextlib.redirect_stdout(buf):
    rc = cli.main(["doctor", "--json"])
j = json.loads(buf.getvalue())
check("cli: doctor --json", rc == 0 and [i["id"] for i in j["items"]] == [i["id"] for i in items] and "selftest" in j["needs_setup"])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cli.main(["doctor"])
check("cli: doctor text exits 1 while something required is missing", rc == 1 and "Self-test" in buf.getvalue())
doctor.checks = orig_checks
try:
    cli.main(["models", "nonsense"])
    check("cli: models usage", False)
except SystemExit as e:
    check("cli: models usage", "usage" in str(e))

# ---------------------------------------------------------------- friendly Live Assist preflight
from callrec.assist import engine  # noqa: E402
orig = doctor.claude_problem
doctor.claude_problem = lambda **kw: "Live Assist and summaries need Claude Code to be logged in."
started = []
orig_bg = cli.bg
cli.bg = lambda *a, **k: started.append(a)
try:
    engine.main(["on", "2026-10-23-120000"])
    check("assist on: refuses with the reason", False)
except SystemExit as e:
    check("assist on: refuses with the reason, starts nothing", "logged in" in str(e) and not started)
doctor.claude_problem = lambda **kw: None
os.makedirs(core.sdir("2026-10-23-120000"), exist_ok=True)
with contextlib.redirect_stdout(io.StringIO()):
    engine.main(["on", "2026-10-23-120000"])
check("assist on: starts when Claude Code is fine", len(started) == 1)
doctor.claude_problem, cli.bg = orig, orig_bg

# ---------------------------------------------------------------- selftest writes 'passed'
src = open(os.path.join(REPO, "callrec", "cli.py")).read()
check("selftest records passed", 'res["passed"] = bool(good)' in src)

print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
