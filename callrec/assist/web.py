"""`callrec prep ui`: a local HTTP server (127.0.0.1 only) for the library's Prep page.

It serves the rebuilt library index.html and a small JSON API over callrec.assist.prep. A random token comes in the
opened URL (?token=), is swapped for an HttpOnly SameSite=Strict cookie, and is required (with the X-Callrec header) on
every /api request, so other local pages and other sites cannot read or write the prep store.
Scope strings are passed to prep unchanged: "project:NAME", "company:INTEGRATION:KEY", "call:ID" or "call:next".

`callrec prep ui --no-browser` serves in the foreground on an OS-assigned loopback port, printing only the ready
token URL to stdout (flushed). It has no idle timeout. Add `--exit-on-stdin-close` when an owning app holds a pipe
to stdin: closing the write end (including on an app crash) shuts down the server. Without that flag, stdin is
ignored, including EOF; the server runs until terminated. The default CLI still detaches and opens a browser."""
import http.server, json, os, re, secrets, subprocess, sys, tempfile, threading, time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, quote, unquote, urlparse

IDLE = 30 * 60
COOKIE = "callrec_prep"


def _prep():
    from . import prep
    return prep


def _audio_dir():
    from .. import core
    return core.audio_dir()


def scopes():
    """Scopes that have a file (prep.all_scopes), plus the default project and the next call."""
    out = ["project:" + _default_project(), "call:next"]
    try:
        out += list(_prep().all_scopes())
    except Exception:
        pass
    return list(dict.fromkeys(out))


def _default_project():
    try:
        from .. import core
        return core.cfg().get("assist_project") or "personal"
    except Exception:
        return "personal"


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=0, token=None, idle=IDLE):
        super().__init__(("127.0.0.1", port), Handler)
        self.token = token or secrets.token_urlsafe(24)
        self.idle, self.last = idle, time.time()
        if idle is not None:
            threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        while True:
            time.sleep(min(5, max(0.05, self.idle / 4)))
            if time.time() - self.last > self.idle:
                self.shutdown()
                return

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/?token={self.token}"


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    # -- plumbing
    def _send(self, code, body=b"", ctype="application/json", extra=()):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

    def _authed(self):
        c = SimpleCookie(self.headers.get("Cookie") or "")
        ok = COOKIE in c and secrets.compare_digest(c[COOKIE].value, self.server.token)
        h = self.headers.get("X-Callrec-Token")
        return ok or bool(h and secrets.compare_digest(h, self.server.token))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 5_000_000:
            raise ValueError("too large")
        j = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(j, dict):
            raise ValueError("expected an object")
        return j

    def _api(self, method, u):
        if not self._authed() or not self.headers.get("X-Callrec"):
            return self._send(403, {"error": "forbidden"})
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            prep, path = _prep(), u.path
            if method == "GET" and path == "/api/scopes":
                return self._send(200, {"scopes": scopes()})
            if method == "GET" and path == "/api/prep":
                return self._send(200, {"items": prep.items(q.get("scope") or None)})
            if method == "POST" and path == "/api/prep":
                b = self._body()
                kind, qq, a = b.get("kind"), (b.get("q") or "").strip(), b.get("a") or ""
                if kind not in ("card", "term") or not qq:
                    return self._send(400, {"error": "kind (card|term) and q are required"})
                scope = b.get("scope") or None
                if b.get("replace"):
                    prep.remove(b["replace"], scope)
                self._add(prep, kind, qq, a, scope)
                return self._send(200, {"ok": True})
            if method == "DELETE" and path.startswith("/api/prep/") and path != "/api/prep/import":
                prep.remove(unquote(path[len("/api/prep/"):]), q.get("scope") or None)
                return self._send(200, {"ok": True})
            if method == "POST" and path == "/api/prep/import":
                b = self._body()
                ext = os.path.splitext(os.path.basename(b.get("name") or ""))[1].lower()
                if ext not in (".md", ".csv"):
                    return self._send(400, {"error": "only .md or .csv"})
                with tempfile.TemporaryDirectory() as td:
                    p = os.path.join(td, "import" + ext)
                    with open(p, "w", encoding="utf-8") as f:
                        f.write(b.get("text") or "")
                    r = prep.import_file(p, b.get("scope") or None)
                return self._send(200, {"ok": True, "imported": r if isinstance(r, (int, list, str)) else None})
            return self._send(404, {"error": "not found"})
        except (ValueError, KeyError, TypeError) as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})

    @staticmethod
    def _add(prep, kind, q, a, scope):
        if kind == "term" and not a:
            try:  # one-sentence definition from the LLM, best effort (the term is saved either way)
                it = prep.define_missing([{"kind": "term", "q": q, "a": "", "source": "prepared", "aliases": []}])
                if it and it[0].get("a"):
                    return prep.add("term", q, it[0]["a"], scope, source=it[0].get("source") or "general knowledge")
            except Exception:
                pass
        prep.add(kind, q, a, scope)

    def _route(self, method):
        self.server.last = time.time()
        u = urlparse(self.path)
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        if u.path.startswith("/api/"):
            return self._api(method, u)
        if method != "GET":
            return self._send(405, {"error": "method not allowed"})
        tok = parse_qs(u.query).get("token", [""])[0]
        if tok:
            if not secrets.compare_digest(tok, self.server.token):
                return self._send(403, {"error": "bad token"})
            return self._send(302, b"", "text/plain", [
                ("Location", "/#prep"), ("Set-Cookie", f"{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Strict")])
        if not self._authed():
            return self._send(403, {"error": "open with `callrec prep ui`"})
        if u.path in ("/", "/index.html"):
            from .. import library
            html = open(library.build(_audio_dir()), "rb").read()
            return self._send(200, html, "text/html; charset=utf-8")
        m = re.fullmatch(r"/([\w.\-]+)/((?:mic|sys)(?:\.\d+)?\.m4a)", u.path)   # call audio, as the page links it
        if m:
            p = os.path.join(_audio_dir(), m.group(1), m.group(2))
            if os.path.isfile(p):
                return self._send(200, open(p, "rb").read(), "audio/mp4")
        return self._send(404, {"error": "not found"})

    def do_GET(self): self._route("GET")
    def do_POST(self): self._route("POST")
    def do_DELETE(self): self._route("DELETE")


def serve_foreground(exit_on_stdin_close=False):
    """Print the ready URL and serve until terminated, optionally shutting down on stdin EOF.

    Keep the owner's stdin pipe open for the whole server lifetime when exit_on_stdin_close is enabled.
    No browser, detached child, idle timer, or additional stdout output is created in this mode.
    """
    with Server(0, idle=None) as srv:
        if exit_on_stdin_close:
            def watch_stdin():
                try:
                    while os.read(sys.stdin.fileno(), 4096):
                        pass
                except (OSError, ValueError):  # a closed/unavailable stdin also means the owner is gone
                    pass
                srv.shutdown()
            threading.Thread(target=watch_stdin, daemon=True).start()
        print(srv.url, flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def serve_and_open(port=0, detach=False, idle=IDLE, open_browser=True):
    """Start the Prep server and open it in the browser. detach=True (the CLI) re-runs this module in a detached
    process and returns the URL; otherwise the server is returned (already serving in a thread) with its URL."""
    from .. import library
    if detach:
        token = secrets.token_urlsafe(24)
        if not port:
            import socket
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        subprocess.Popen([sys.executable, "-m", "callrec.assist.web", str(port), token, str(idle)],
                         cwd=os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        url = f"http://127.0.0.1:{port}/?token={token}"
        time.sleep(0.5)
    else:
        srv = Server(port, idle=idle)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = srv.url
    if open_browser:
        library.open_url(url)
    return url if detach else (srv, url)


if __name__ == "__main__":
    srv = Server(int(sys.argv[1]), sys.argv[2], float(sys.argv[3]))
    srv.serve_forever()
