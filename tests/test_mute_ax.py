"""Builds tests/test_mute_ax.m against native/callrec.m with clang and runs it (skips without clang).
Run as `python3 tests/test_mute_ax.py` or under pytest."""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
FLAGS = ["-fobjc-arc", "-fmodules", "-mmacosx-version-min=13.0", "-framework", "AppKit", "-framework", "AVFoundation",
         "-framework", "CoreAudio", "-framework", "ApplicationServices", "-framework", "Carbon",
         "-DHAVE_CONFIG_H", "-Wno-ambiguous-macro", "-I" + os.path.join(ROOT, "native", "speexdsp")]
SPEEX = [os.path.join(ROOT, "native", f) for f in (
    "mic_aec.c", "speexdsp/mdf.c", "speexdsp/preprocess.c", "speexdsp/fftwrap.c", "speexdsp/smallft.c",
    "speexdsp/filterbank.c")]


def build_and_run():
    """None when clang is missing, else (returncode, output)."""
    clang = shutil.which("clang")
    if not clang:
        return None
    out = os.path.join(tempfile.mkdtemp(prefix="test_mute_ax-"), "test_mute_ax")
    b = subprocess.run([clang, *FLAGS, os.path.join(ROOT, "tests", "test_mute_ax.m"),
                        os.path.join(ROOT, "native", "vmic_forward.m"), *SPEEX, "-o", out], capture_output=True, text=True)
    if b.returncode:
        return b.returncode, "build failed:\n" + b.stderr
    r = subprocess.run([out], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout + r.stderr


def test_mute_ax():
    res = build_and_run()
    if res is None:
        try:
            import pytest
            pytest.skip("clang not found")
        except ImportError:
            return
    code, out = res
    assert code == 0 and "FAIL" not in out, out


if __name__ == "__main__":
    res = build_and_run()
    if res is None:
        print("SKIP clang not found")
        sys.exit(0)
    print(res[1], end="")
    sys.exit(res[0])
