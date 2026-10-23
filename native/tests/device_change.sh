#!/usr/bin/env bash
# Device-change harness: records the sys track with CALLREC_TEST=1, simulates an output-device change (SIGUSR1) whose
# first 3 restarts fail (CALLREC_FAIL_SYS=3), and checks the retries (0.5, 1, 2 s), the recovery and the recorder.json
# "gaps" entry; also that the call dir and its files are owner-only (umask 077).
#   native/tests/device_change.sh <callrec binary> [work dir]
set -euo pipefail
BIN=$1; W=${2:-$(mktemp -d)}; D="$W/call"
CALLREC_TEST=1 CALLREC_FAIL_SYS=3 "$BIN" record --dir "$D" --no-mic 2>"$W/err.log" &
P=$!
sleep 1.5; kill -USR1 $P
sleep 5; kill -TERM $P; wait $P || true
cat "$W/err.log"
python3 - "$D" <<'PY'
import json, os, stat, sys
d = sys.argv[1]
r = json.load(open(os.path.join(d, "recorder.json")))
g = r.get("gaps", [])
print("gaps:", json.dumps(g), "sys:", r.get("sys"))
assert len(g) == 1 and g[0]["track"] == "sys" and g[0]["attempts"] == 4, g
assert g[0]["end"] is not None and 3.0 <= g[0]["seconds"] <= 5.0, g
assert r["sys"] == "ok", r["sys"]
modes = {f: oct(stat.S_IMODE(os.stat(os.path.join(d, f)).st_mode)) for f in os.listdir(d)}
modes["."] = oct(stat.S_IMODE(os.stat(d).st_mode))
print("modes:", modes)
assert all(m in ("0o600", "0o700") for m in modes.values()), modes
print("device-change harness passed")
PY
