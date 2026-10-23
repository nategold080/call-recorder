"""Warm `claude -p` stream-json sessions for live assist, plus a FakeLLM for tests. Stdlib only.

Measured on this machine (2026-10-23, haiku, lean flags, warm process): first delta 0.57 s on a second turn
(1.0 s on the very first turn of a fresh process), a ~25-token reply done in 0.86 s total.
Contract: docs/LIVE_ASSIST.md, section "LLM".
"""
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time

LEAN_FLAGS = ["--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
              "--setting-sources", ""]
DEFAULT_SYSTEM = "You are a fast assistant for a live call. Be brief."
MAX_TURNS = 30
MAX_CONTEXT_TOKENS = 40000
OFFLINE_AFTER = 2       # consecutive failed asks (errors, timeouts, warm-ups) before the session counts as offline
BACKOFF = (5.0, 60.0)   # s; offline: fail at once for 5 s, doubling to 60 s, then let one ask through as a probe


class LLMError(RuntimeError):
    pass


class _Proc:
    """One claude subprocess with a reader thread that turns stdout into parsed JSON events on a queue."""

    def __init__(self, cmd):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, bufsize=1, cwd=tempfile.gettempdir())
        self.q = queue.Queue()
        self.tokens = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.p.stdout:
                try:
                    self.q.put(json.loads(line))
                except ValueError:
                    pass
        except (OSError, ValueError):
            pass
        self.q.put(None)

    def alive(self):
        return self.p.poll() is None

    def send(self, text):
        msg = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}
        try:
            self.p.stdin.write(json.dumps(msg) + "\n")
            self.p.stdin.flush()
        except (OSError, ValueError) as e:
            raise LLMError(f"claude stdin closed ({e})")

    def kill(self):
        try:
            self.p.kill()
        except OSError:
            pass
        for f in (self.p.stdin, self.p.stdout):
            try:
                f.close()
            except (OSError, ValueError):
                pass
        threading.Thread(target=self.p.wait, daemon=True).start()

    def run_turn(self, text, on_delta=None, cancel=None, timeout=60.0, drain=3.0):
        """Send one user turn and read until its `result` event. Returns (text, finished_cleanly, cancelled)."""
        self.send(text)
        acc, deadline, cancelled = "", time.time() + timeout, False
        while True:
            if cancel is not None and cancel.is_set() and not cancelled:
                cancelled, deadline = True, min(deadline, time.time() + drain)
            try:
                ev = self.q.get(timeout=0.05)
            except queue.Empty:
                if time.time() > deadline:
                    return acc, False, cancelled
                continue
            if ev is None:
                raise LLMError("claude exited")
            t = ev.get("type")
            if t == "stream_event":
                e = ev.get("event") or {}
                d = e.get("delta") or {}
                if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                    acc += d.get("text", "")
                    if on_delta and not cancelled and not (cancel is not None and cancel.is_set()):
                        on_delta(acc)
            elif t == "result":
                u = ev.get("usage") or {}
                self.tokens = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                         "cache_read_input_tokens", "output_tokens"))
                if ev.get("is_error") and not cancelled:
                    raise LLMError(str(ev.get("result") or "claude error")[:200])
                return (ev.get("result") or acc if not cancelled else acc), True, cancelled


class _Slot:
    """A process being built (spawn plus context turn) in a background thread."""

    def __init__(self, owner):
        self.proc, self.err, self.ev, self.owner = None, None, threading.Event(), owner
        threading.Thread(target=self._build, daemon=True).start()

    def _build(self):
        o = self.owner
        try:
            p = _Proc(o._cmd())
            try:
                _, ok, _ = p.run_turn(o.context or "Reply with OK.", timeout=o.start_timeout)
                if not ok:
                    raise LLMError("warm-up timed out")
            except BaseException:
                p.kill()
                raise
            self.proc = p
            if o._closed:
                p.kill()
                self.proc = None
        except Exception as e:  # noqa: BLE001 (surface to ask())
            self.err = e
        finally:
            self.ev.set()

    def get(self, timeout):
        if not self.ev.wait(timeout) or self.proc is None:
            raise LLMError(f"claude not ready ({self.err or 'timeout'})")
        return self.proc


class ClaudeSession:
    def __init__(self, model="haiku", system="", context="", exe=None, max_turns=MAX_TURNS,
                 max_tokens=MAX_CONTEXT_TOKENS, extra_args=(), start_timeout=60.0):
        self.model, self.system, self.context = model, system or DEFAULT_SYSTEM, context
        self.exe = exe or shutil.which("claude")
        if not self.exe:
            raise LLMError("claude CLI not found")
        self.max_turns, self.max_tokens, self.extra = max_turns, max_tokens, list(extra_args)
        self.start_timeout = start_timeout
        self._lock = threading.Lock()
        self._closed = False
        self._turns = 0
        self._cur = _Slot(self)   # warm-up in the background
        self._next = None         # pre-warmed spare
        self._bad = False
        self._fails, self._down_until = 0, 0.0   # network loss: consecutive failures and the backoff deadline
        self._want_refresh = False

    def _cmd(self):
        return [self.exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--include-partial-messages", "--model", self.model, *LEAN_FLAGS, "--system-prompt", self.system,
                *self.extra]

    def _retire(self, slot):
        def go():
            slot.ev.wait(self.start_timeout + 5)
            if slot.proc:
                slot.proc.kill()
        threading.Thread(target=go, daemon=True).start()

    def _swap(self):
        old, self._cur = self._cur, self._next or _Slot(self)
        self._next, self._turns, self._bad = None, 0, False
        self._retire(old)

    def _near_limit(self, p):
        return (self._turns >= self.max_turns - max(1, self.max_turns // 10)
                or p.tokens >= self.max_tokens * 0.8)

    def offline(self):
        return time.time() < self._down_until

    def _failed(self):
        self._fails += 1
        if self._fails >= OFFLINE_AFTER:
            self._down_until = time.time() + min(BACKOFF[1], BACKOFF[0] * 2 ** (self._fails - OFFLINE_AFTER))

    def refresh(self):
        """After a Mac sleep: the warm process's connections may be dead. Pre-warm a fresh process now and switch to
        it on the next ask; forget the offline backoff (the network may be back)."""
        self._fails, self._down_until, self._want_refresh = 0, 0.0, True
        if self._lock.acquire(timeout=0.05):
            try:
                if not self._closed and self._next is None:
                    self._next = _Slot(self)
            finally:
                self._lock.release()

    def ask(self, prompt, on_delta=None, cancel=None, timeout=60.0):
        """One answer within `timeout` s. Offline (OFFLINE_AFTER failures in a row) it raises at once instead of
        spawning a process per ask, until the backoff lets a probe through; a success resets it."""
        if self.offline():
            raise LLMError(f"claude offline (network?); retry in {self._down_until - time.time():.0f} s")
        try:
            text = self._ask(prompt, on_delta, cancel, timeout)
        except LLMError as e:
            if not any(x in str(e) for x in ("busy", "closed")):
                self._failed()
            raise
        self._fails, self._down_until = 0, 0.0
        return text

    def _ask(self, prompt, on_delta=None, cancel=None, timeout=60.0):
        deadline = time.time() + timeout

        def left():
            return max(0.0, deadline - time.time())

        if not self._lock.acquire(timeout=left()):
            raise LLMError("claude busy")
        try:
            if self._closed:
                raise LLMError("session closed")
            if self._want_refresh:
                self._want_refresh, self._bad = False, True
            p = self._cur.proc if self._cur.ev.is_set() else None
            if (self._bad or self._turns >= self.max_turns or (p and p.tokens >= self.max_tokens)
                    or (p and not p.alive())):
                self._swap()
            try:
                p = self._cur.get(left())
            except LLMError:
                failed_fast = self._cur.ev.is_set()
                self._swap()  # fresh process in the background for a later ask
                if not failed_fast or left() <= 0:
                    raise
                p = self._cur.get(left())  # one retry within the remaining budget
            try:
                text, clean, cancelled = p.run_turn(prompt, on_delta, cancel, left())
            except LLMError:
                self._swap()
                raise
            self._turns += 1
            if not clean:  # could not drain (cancel) or timed out: this process is unusable, replace it now
                self._swap()
                if not cancelled:
                    raise LLMError("claude timed out")
            elif self._next is None and self._near_limit(p):
                self._next = _Slot(self)
            return text
        finally:
            self._lock.release()

    def busy(self):
        """A turn is running (or a cancelled one still draining): a new ask() would wait behind it."""
        return self._lock.locked()

    def ready(self):
        """Warm: an ask() now would not wait for the process to start."""
        return self._cur.ev.is_set() and self._cur.proc is not None and not self._closed

    def close(self):
        self._closed = True
        for s in (self._cur, self._next):
            if s is not None:
                self._retire(s)


class FakeLLM:
    """Same interface as ClaudeSession. `script` is {substring: reply} (first match wins, else "") or callable(prompt)."""

    def __init__(self, script=None, ttft=0.0, tps=0.0):
        self.script, self.ttft, self.tps = script or {}, ttft, tps
        self.calls = []
        self.closed = False

    def reply(self, prompt):
        if callable(self.script):
            return self.script(prompt)
        for k, v in self.script.items():
            if k in prompt:
                return v
        return ""

    def ask(self, prompt, on_delta=None, cancel=None, timeout=60.0):
        self.calls.append(prompt)
        evt = cancel or threading.Event()
        words = (self.reply(prompt) or "").split(" ")
        if self.ttft and evt.wait(self.ttft):
            return ""
        acc = ""
        for i, w in enumerate(words):
            if evt.is_set():
                break
            acc = acc + (" " if i else "") + w
            if on_delta:
                on_delta(acc)
            if self.tps and i < len(words) - 1 and evt.wait(1.0 / self.tps):
                break
        return acc

    def close(self):
        self.closed = True
