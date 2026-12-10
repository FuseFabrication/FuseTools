"""
fusehost - runs the ORIGINAL Fuse tool programs without a network server.

Every Fuse tool is a Python program that starts a small web server (http.server)
and serves a page plus a few /api endpoints. Here the server is replaced by this
module: the tool's main() runs as normal, but the "server" it creates just hands us
its Handler class. The browser then sends each request here (through a web worker)
and we run the real Handler on it. Works the same in desktop Python (for testing)
and in Pyodide (inside the browser).
"""
import importlib.util
import io
import os
import sys
import traceback

import http.server
import socketserver
import threading
import webbrowser


class _StopServing(BaseException):
    pass


class _Out(io.BytesIO):
    def close(self):          # keep the bytes readable after the handler finishes
        pass


class _FakeSocket:
    def __init__(self, raw):
        self._raw = raw
        self.out = _Out()

    def makefile(self, mode="r", bufsize=-1, *a, **k):
        return io.BytesIO(self._raw) if "r" in mode else self.out

    def settimeout(self, *a): pass
    def setsockopt(self, *a): pass
    def sendall(self, b): self.out.write(b)
    def close(self): pass
    def shutdown(self, *a): pass
    def getsockname(self): return ("127.0.0.1", 0)


class _FakeServer:
    server_name = "fuse"
    server_port = 0
    server_address = ("127.0.0.1", 0)

    def __init__(self, address=None, handler=None, *a, **k):
        self.RequestHandlerClass = handler
        _STATE["handler"] = handler
        _STATE["server"] = self

    def serve_forever(self, *a, **k):
        if threading.current_thread() is threading.main_thread():
            raise _StopServing()

    def shutdown(self): pass
    def server_close(self): pass
    def handle_request(self): raise _StopServing()
    def __enter__(self): return self
    def __exit__(self, *a): pass


def _browser_patches():
    """Things desktop Python has that browser Python (Pyodide) does not."""
    import multiprocessing
    import subprocess

    class _SerialPool:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def map(self, fn, it, chunksize=None): return [fn(x) for x in it]
        def imap(self, fn, it, chunksize=1): return (fn(x) for x in it)
        imap_unordered = imap
        def starmap(self, fn, it, chunksize=None): return [fn(*x) for x in it]
        def apply(self, fn, args=(), kwds=None): return fn(*args, **(kwds or {}))
        def apply_async(self, fn, args=(), kwds=None, callback=None, error_callback=None):
            class R:
                def __init__(s, v): s.v = v
                def get(s, timeout=None): return s.v
                def ready(s): return True
                def wait(s, timeout=None): pass
            r = R(fn(*args, **(kwds or {})))
            if callback: callback(r.v)
            return r
        def close(self): pass
        def terminate(self): pass
        def join(self): pass

    multiprocessing.Pool = _SerialPool
    multiprocessing.cpu_count = lambda: 1

    class _NoProc:                      # "Open folder" buttons: nothing to open in a browser
        def __init__(self, *a, **k): self.returncode = 0
        def wait(self, *a, **k): return 0
        def communicate(self, *a, **k): return (b"", b"")
    subprocess.Popen = _NoProc

    def _run(*a, **k):
        raise FileNotFoundError("programs cannot be run inside the browser")
    subprocess.run = _run


_STATE = {"handler": None, "server": None, "module": None}


def load(tool_dir, script, argv=None):
    """Import tool_dir/script and run its main() until it asks to serve."""
    http.server.HTTPServer = _FakeServer
    http.server.ThreadingHTTPServer = _FakeServer
    socketserver.TCPServer = _FakeServer
    def _open(*a, **k):                       # "open the browser" = the tool is up, stop main()
        if _STATE["handler"] is not None and threading.current_thread() is threading.main_thread():
            raise _StopServing()
        return True
    webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = _open

    class _Timer:                             # no background timers needed (and none in Pyodide)
        def __init__(self, *a, **k): pass
        def start(self): pass
        def cancel(self): pass
        daemon = True
    threading.Timer = _Timer
    if sys.platform == "emscripten":
        _browser_patches()
    if not getattr(threading.Thread, "_fuse_patched", False):
        _start = threading.Thread.start
        def start(self):
            if getattr(self._target, "__name__", "") == "serve_forever":
                return                         # the fake server thread: nothing to run
            if sys.platform == "emscripten":   # browser Python has no threads: run the job right now
                self.run()
                return
            return _start(self)
        threading.Thread.start = start
        threading.Thread._fuse_patched = True
    if tool_dir not in sys.path:
        sys.path.insert(0, tool_dir)
    os.chdir(tool_dir)
    _STATE["handler"] = None
    sys.argv = [script] + list(argv or [])
    name = "fusetool_" + os.path.splitext(script)[0]
    spec = importlib.util.spec_from_file_location(name, os.path.join(tool_dir, script))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    try:
        if hasattr(mod, "main"):
            mod.main()
    except _StopServing:
        pass
    except SystemExit:
        pass
    _STATE["module"] = mod
    if _STATE["handler"] is None:
        raise RuntimeError("Tool did not create a request handler")
    return True


def request(method, path, headers=None, body=b""):
    """Run one HTTP request through the tool's real handler.
    Returns (status, {header: value}, body_bytes)."""
    headers = dict(headers or {})
    body = bytes(body or b"")
    headers["Content-Length"] = str(len(body))
    headers.setdefault("Host", "127.0.0.1")
    raw = ("%s %s HTTP/1.1\r\n" % (method, path)).encode("latin-1")
    raw += "".join("%s: %s\r\n" % (k, v) for k, v in headers.items()).encode("latin-1")
    raw += b"\r\n" + body
    sock = _FakeSocket(raw)
    try:
        _STATE["handler"](sock, ("127.0.0.1", 0), _STATE["server"])
    except _StopServing:
        pass
    except Exception:
        return 500, {"Content-Type": "text/plain"}, traceback.format_exc().encode()
    data = sock.out.getvalue()
    head, _, payload = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    try:
        status = int(lines[0].split()[1])
    except Exception:
        return 500, {"Content-Type": "text/plain"}, b"No response from tool"
    hdrs = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip()] = v.strip()
    return status, hdrs, payload
