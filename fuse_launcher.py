"""
Fuse Fabrication Tool Launcher
------------------------------
Double-click (or run:  python fuse_launcher.py ) to open a home page with one
button per tool. Clicking a button starts that tool and opens it.

First run creates  launcher_config.json  next to this file. Edit that file to:
  - set the tool names, descriptions and file paths
  - set the company name, colors and logo file

No extra packages needed (standard library only).
"""
import json
import mimetypes
import re
import tempfile
import shutil
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FROZEN = bool(getattr(sys, "frozen", False))  # True inside the PyInstaller .exe
if FROZEN:
    HERE = os.path.dirname(os.path.abspath(sys.executable))
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
UPDATES_ENABLED = FROZEN
CONFIG_PATH = os.path.join(HERE, "launcher_config.json")
PORT = 8800
LOG_DIR = os.path.join(HERE, "logs")


CROS_BIN = "/opt/google/cros-containers/bin"


def say(*a):
    try:
        print(*a, flush=True)
    except Exception:
        pass


def find_opener():
    """Path of the best 'open this URL in the real browser' helper on Linux, or None.
    On a Chromebook the ChromeOS handler lives in /opt/google/cros-containers/bin,
    which is often NOT on PATH when the launcher is started from an app icon."""
    for name in ("garcon-url-handler", "xdg-open", "sensible-browser"):
        p = shutil.which(name) or os.path.join(CROS_BIN, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def open_browser(url):
    """Open a page in the user's browser (ChromeOS-aware)."""
    if os.name != "nt":
        opener = find_opener()
        if opener:
            try:
                subprocess.Popen([opener, url], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
                say("Opened the browser using " + opener)
                return
            except Exception as e:
                say("Could not use %s: %s" % (opener, e))
        else:
            say("No ChromeOS/xdg link opener found; trying Python's webbrowser")
    try:
        ok = webbrowser.open(url)
        say("webbrowser.open returned %s" % ok)
    except Exception as e:
        say("webbrowser.open failed: %s" % e)


def log_path(idx):
    return os.path.join(LOG_DIR, "tool_%d.log" % idx)

DEFAULT_CONFIG = {
    "company": "Fuse Fabrication",
    "subtitle": "Engineering Tools",
    "logo": "assets/fuse_logo.png",
    "theme": {
        "background": "#0f1419",
        "card": "#1a212b",
        "card_hover": "#232d3a",
        "accent": "#e8590c",
        "accent_text": "#ffffff",
        "text": "#e8edf2",
        "muted": "#8b98a8",
    },
    "tools": [
        {"name": "Saw Cut Nest Sheets", "icon": "📄",
         "description": "Drop a BOM PDF, get nested saw-cut sheets.",
         "path": "tools/Bom Cut Sheets/bom_web.py",
         "requires": ["reportlab", "PIL:pillow", "openpyxl", "xlrd", "anthropic", "pdfplumber"]},
        {"name": "Sheet Nesting", "icon": "🧩",
         "description": "Nest DXF parts onto stock sheets.",
         "path": "tools/Sheet NestingTool/nest_tool.py",
         "requires": ["numpy", "scipy", "PIL:pillow", "matplotlib", "openpyxl"]},
        {"name": "DXF to RADAN SYM", "icon": "🔄",
         "description": "Convert DXF files to RADAN .sym.",
         "path": "tools/DXF to RADAN SYM/dxf_to_radan_sym.py"},
        {"name": "RADAN SYM to DXF", "icon": "🔁",
         "description": "Convert RADAN .sym files to DXF.",
         "path": "tools/Radan Sym to DXF/sym_to_dxf.py"},
        {"name": "Weekly Production Report", "icon": "📊",
         "description": "Open Order Report built from JobBOSS2 exports.",
         "path": "tools/Weekly Production Report/make_open_order_report.py",
         "requires": ["openpyxl", "xlrd"]},
        {"name": "STEP Viewer", "icon": "🧊",
         "description": "View and shaded-render STEP files.",
         "path": "tools/STP Viewer/step_viewer.py",
         "args": ["--port", "8790"],
         "requires": ["cadquery"]},
        {"name": "Sheet Gauge Chart", "icon": "📏",
         "description": "Gauge to thickness: carbon steel, stainless, aluminum, galvanized.",
         "path": "tools/Sheet Gauge Chart/gauge_chart.py"},
        {"name": "Drill Chart", "icon": "🔩",
         "description": "Fraction, number, letter and metric drills in decimal order.",
         "path": "tools/Drill Chart/drill_chart.py"},
    ],
}

procs = {}  # tool index -> Popen


def load_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def resolve(path):
    return path if os.path.isabs(path) else os.path.join(HERE, path)


def howto_file(tool):
    """The instructions .txt that sits next to a tool's script (name contains 'how' or 'read me')."""
    if not tool.get("path"):
        return None
    try:
        folder = os.path.dirname(resolve(tool.get("path", "")))
        for n in sorted(os.listdir(folder)):
            low = n.lower()
            if low.endswith(".txt") and ("how" in low or "read me" in low or "readme" in low):
                return os.path.join(folder, n)
    except OSError:
        pass
    return None


def app_window(url):
    """Open a web address in its own window with no address bar or tabs
    (Chrome or Edge 'app' mode). Returns False if neither is installed."""
    cands = []
    if os.name == "nt":
        for ev in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            b = os.environ.get(ev)
            if b:
                cands.append(os.path.join(b, "Google", "Chrome", "Application", "chrome.exe"))
        for ev in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            b = os.environ.get(ev)
            if b:
                cands.append(os.path.join(b, "Microsoft", "Edge", "Application", "msedge.exe"))
    elif sys.platform == "darwin":
        cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]
    else:
        import shutil
        for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            w = shutil.which(n)
            if w:
                cands.append(w)
    for exe in cands:
        if os.path.exists(exe):
            try:
                subprocess.Popen([exe, "--app=" + url, "--window-size=1500,950"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 stdin=subprocess.DEVNULL)
                return True
            except Exception as e:  # noqa: BLE001
                say("Could not start %s: %s" % (exe, e))
    return False


def launch(idx):
    cfg = load_config()
    try:
        tool = cfg["tools"][idx]
    except IndexError:
        return False, "Unknown tool"
    if tool.get("url"):
        # A tile that opens a web page (for example a Claude artifact) in its own window
        if app_window(tool["url"]):
            return True, "Opened in its own window"
        open_browser(tool["url"])
        return True, "Opened in your browser (Chrome or Edge is needed for its own window)"
    path = resolve(tool["path"])
    if not os.path.exists(path):
        return False, f"File not found: {path}"
    ext = os.path.splitext(path)[1].lower()
    if ext in (".html", ".htm"):
        open_browser("file:///" + path.replace("\\", "/"))
        return True, "Opened"
    p = procs.get(idx)
    if p and p.poll() is None:
        return True, "Already running"
    args = [str(a) for a in tool.get("args", [])]
    req = tool.get("requires", [])
    if FROZEN and ext == ".py":
        # Installed program: the tool runs inside this same .exe (nothing to pip install)
        cmd = [sys.executable, "--run-script", path] + args
    elif ext == ".py":
        payload = json.dumps({"script": path, "args": args, "requires": req})
        cmd = [sys.executable, os.path.abspath(__file__), "--run-tool", payload]
    elif ext in (".bat", ".cmd"):
        if os.name != "nt":
            return False, "This tool is a Windows .bat file. Point its path at the .py file instead."
        cmd = ["cmd.exe", "/c", path] + args
    else:
        cmd = [path] + args
    kwargs = {"cwd": os.path.dirname(path)}
    if os.name == "nt" and FROZEN:
        # Installed program: no console windows; each tool writes its own log file
        os.makedirs(LOG_DIR, exist_ok=True)
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        kwargs.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      stdin=subprocess.DEVNULL,
                      env=dict(os.environ, FUSE_TOOL_LOG=log_path(idx)))
    elif os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    else:
        kwargs["start_new_session"] = True  # own process group, so Stop can close it all
        # No separate console on Linux/Mac: send the tool's output to a log file
        os.makedirs(LOG_DIR, exist_ok=True)
        logf = open(log_path(idx), "wb")
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        if "BROWSER" not in env:
            op = find_opener()
            if op:
                env["BROWSER"] = op + " %s"
        kwargs.update(stdout=logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                      env=env)
    try:
        os.makedirs(URL_DIR, exist_ok=True)
        if os.path.exists(url_file(idx)):
            os.remove(url_file(idx))
    except OSError:
        pass
    env = kwargs.get("env") or dict(os.environ)
    env.update({"FUSE_URL_FILE": url_file(idx), "FUSE_HOME_URL": LAUNCHER_URL,
                "FUSE_TOOL_IDX": str(idx), "FUSE_TOOL_NAME": tool.get("name", "Tool"),
                "FUSE_VERSION": local_version()})
    kwargs["env"] = env
    try:
        procs[idx] = subprocess.Popen(cmd, **kwargs)
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    return True, "Started"


def _pause():
    if os.name != "nt":
        return  # no separate window on Linux/Mac; messages are in the launcher's terminal
    try:
        input("\nPress Enter to close this window...")
    except EOFError:
        pass


# ---------------------------------------------------------------------------
# One-window mode: tools open in the SAME browser tab as the launcher, wearing
# the launcher's header (Home button + How to menu).  Done without touching the
# tools: inside each tool process we (1) swallow its "open a browser" call and
# hand the address to the launcher instead, and (2) add the header + colours to
# the tool's home page as it is served.
# ---------------------------------------------------------------------------
LAUNCHER_URL = "http://127.0.0.1:%d/" % PORT
URL_DIR = os.path.join(LOG_DIR, "urls")


def url_file(idx):
    return os.path.join(URL_DIR, "tool_%d.url" % idx)


SKIN_CSS = r"""
:root,:root[data-theme]{color-scheme:dark;
 --bg:#0f1419;--card:#1a212b;--surface:#1a212b;--panel:#1a212b;--ink:#e8edf2;--fg:#e8edf2;
 --mut:#8b98a8;--muted:#8b98a8;--line:#2c3745;--acc:#e8590c;--accent:#e8590c;--pacc:#e8590c;
 --acc2:#2b1b12;--accent-ink:#fff;--mark:#ff9a5c;--ok:#5fcf86;--err:#ff8a80;--bad:#ff8a80;
 --ok-bg:#16301f;--warn:#f2b35a;--warn-bg:#33270f;--bad-bg:#3a1a1c}
html{padding-top:64px;background:#0f1419}
body{background:#0f1419;color:#e8edf2}
#fuse-hdr{position:fixed;top:0;left:0;right:0;height:64px;z-index:2147483000;display:flex;align-items:center;
 gap:16px;padding:0 20px;background:#fff;color:#111;border-bottom:4px solid #e8590c;
 font:15px "Segoe UI",system-ui,sans-serif;box-sizing:border-box}
#fuse-hdr *{box-sizing:border-box}
#fuse-hdr img{height:38px;max-width:150px;object-fit:contain}
#fuse-hdr .t{border-left:3px solid #e8590c;padding-left:16px;line-height:1.15}
#fuse-hdr .t b{display:block;font-size:17px}
#fuse-hdr .t span{font-size:12px;color:#555}
#fuse-hdr .sp{flex:1}
#fuse-hdr button{font:600 14px "Segoe UI",system-ui,sans-serif!important;border-radius:8px!important;padding:8px 16px!important;cursor:pointer;
 border:2px solid #e8590c!important;background:#e8590c!important;color:#fff!important;
 box-shadow:0 2px 0 #a63f06,0 4px 8px rgba(0,0,0,.25)!important;transition:transform .08s,box-shadow .08s}
#fuse-hdr button.o{background:#fff!important;color:#e8590c!important}
#fuse-hdr button:hover{filter:brightness(1.08);transform:translateY(-1px)}
#fuse-hdr button:active{transform:translateY(2px);box-shadow:0 0 0 #a63f06!important}
#fuse-how{position:fixed;inset:0;z-index:2147483001;background:rgba(0,0,0,.6);display:none;align-items:flex-start;
 justify-content:center;padding:84px 16px 16px}
#fuse-how .b{background:#1a212b;color:#e8edf2;border:1px solid #2c3745;border-radius:12px;max-width:860px;width:100%;
 max-height:100%;display:flex;flex-direction:column;box-shadow:0 18px 50px rgba(0,0,0,.5);font:14px "Segoe UI",system-ui,sans-serif}
#fuse-how .h{display:flex;align-items:center;justify-content:space-between;padding:12px 18px;border-bottom:1px solid #2c3745;
 font-weight:700;font-size:16px;color:#e8590c}
#fuse-how .h button{background:none!important;border:1px solid #2c3745!important;color:#e8edf2!important;border-radius:6px!important;padding:4px 12px!important;cursor:pointer;font:inherit;box-shadow:none!important}
#fuse-how pre{margin:0;padding:16px 20px;overflow:auto;white-space:pre-wrap;font:13.5px/1.55 Consolas,ui-monospace,monospace;
 color:#e8edf2;background:none;border:0;max-height:none}
/* make light-only tool pages fit the dark look */
.card,.panel,.pcard{background:#1a212b!important;border-color:#2c3745!important;color:#e8edf2;box-shadow:none!important}
header:not(#fuse-hdr){background:#1a212b!important;color:#e8edf2!important;border-bottom:1px solid #2c3745}
header:not(#fuse-hdr) small,header:not(#fuse-hdr) p{color:#8b98a8!important}
input,select,textarea{background:#0f1419!important;color:#e8edf2!important;border-color:#2c3745!important}
/* buttons: one look in every tool - raised, orange outline; main actions are solid orange */
:where(button:not(.tab):not([role=tab]):not(.sw *):not(.rotate-btn):not(.rm):not(.rm-row):not(.bar-remove),a.btn,label.btn){
 background:#1a212b!important;color:#e8edf2!important;border:2px solid #e8590c!important;border-radius:8px!important;
 font-weight:600!important;cursor:pointer;text-decoration:none;
 box-shadow:0 3px 0 #7a2f05,0 6px 12px rgba(0,0,0,.45)!important;
 transition:transform .08s,box-shadow .08s,filter .1s}
:where(button:not(.tab):not([role=tab]):not(.sw *):not(.rotate-btn):not(.rm):not(.rm-row):not(.bar-remove),a.btn,label.btn):hover{
 filter:brightness(1.18);transform:translateY(-1px)}
:where(button:not(.tab):not([role=tab]):not(.sw *):not(.rotate-btn):not(.rm):not(.rm-row):not(.bar-remove),a.btn,label.btn):active{
 transform:translateY(3px);box-shadow:0 0 0 #7a2f05,0 1px 2px rgba(0,0,0,.5)!important}
button:disabled{opacity:.45;cursor:not-allowed;transform:none!important;box-shadow:none!important;filter:none!important}
button.primary,button.copper,.btn.copper,a.btn:not(.alt),a.b,#go,#make,#pmake,.tabs button.on,.seg button.on,button.on{
 background:#e8590c!important;border-color:#ff8a4d!important;color:#fff!important;
 box-shadow:0 3px 0 #a63f06,0 6px 14px rgba(232,89,12,.35)!important}
button.primary:active,button.copper:active,.btn.copper:active,a.btn:not(.alt):active,#go:active,#make:active,#pmake:active{
 box-shadow:0 0 0 #a63f06,0 1px 2px rgba(0,0,0,.5)!important}
#go,#make,#pmake,button.primary{font-size:16px!important;padding:12px 26px!important}
button.pdel{border-color:#ff8a80!important;color:#ff8a80!important;box-shadow:0 2px 0 #5a2220,0 4px 8px rgba(0,0,0,.4)!important}
button.small,.pbtn,.pdel,td button,.act button{padding:5px 11px!important;font-size:12.5px!important;
 box-shadow:0 2px 0 #7a2f05,0 3px 6px rgba(0,0,0,.4)!important}
button.primary:disabled,button.copper:disabled,.btn.copper:disabled,#go:disabled,#make:disabled,#pmake:disabled,button:disabled.pdel{
 box-shadow:none!important;opacity:.45;transform:none!important}
.sub,.hint,.mut{color:#8b98a8!important}
.ok{color:#5fcf86!important}.err{color:#ff8a80!important}
#drop{background:#1a212b!important;border-color:#3a4658!important;color:#8b98a8!important}
#drop.over,#drop.drag{background:#2b1b12!important;border-color:#e8590c!important}
tr.bad td{background:#3a1a1c!important}
.warn{background:#3a1a1c!important;border-color:#7a2f2c!important;color:#ffb4ab!important}.warn h2{color:#ffb4ab!important}
a{color:#ff9a5c}
#view{top:64px!important}#bar{top:74px!important}#msg{top:116px!important}#busy{top:74px!important}
"""


def install_embed():
    """Called inside a tool's own process (only when the launcher started it)."""
    uf = os.environ.get("FUSE_URL_FILE")
    if not uf:
        return
    import http.server
    home = os.environ.get("FUSE_HOME_URL", LAUNCHER_URL)
    idx = os.environ.get("FUSE_TOOL_IDX", "0")
    name = os.environ.get("FUSE_TOOL_NAME", "Fuse Tools")
    ver = os.environ.get("FUSE_VERSION", "")

    def _open(url, *a, **k):
        try:
            os.makedirs(os.path.dirname(uf), exist_ok=True)
            with open(uf, "w", encoding="utf-8") as f:
                f.write(url)
        except OSError:
            pass
        return True
    webbrowser.open = webbrowser.open_new = webbrowser.open_new_tab = _open

    snippet = (
        "<style id='fuse-skin'>" + SKIN_CSS + "</style>"
        "<div id='fuse-hdr'><button class='o' onclick='fuseHome()'>&#9664; Home</button>"
        "<img src='" + home + "logo' alt='' onerror='this.style.display=\"none\"'>"
        "<div class='t'><b id='fuse-name'></b><span id='fuse-ver'></span></div><div class='sp'></div>"
        "<button onclick='fuseHow(1)'>How to</button></div>"
        "<div id='fuse-how' onclick='if(event.target===this)fuseHow(0)'><div class='b'>"
        "<div class='h'><span id='fuse-how-t'></span><button onclick='fuseHow(0)'>Close</button></div>"
        "<pre id='fuse-how-p'>Loading...</pre></div></div>"
        "<script>(function(){var H=" + json.dumps(home) + ",I=" + json.dumps(idx) + ",N=" + json.dumps(name) + ",V=" + json.dumps(ver) + ";"
        "document.getElementById('fuse-name').textContent=N;"
        "document.getElementById('fuse-ver').textContent='Fuse Fabrication'+(V?'  \\u00b7  v'+V:'');"
        "document.getElementById('fuse-how-t').textContent='How to use: '+N;"
        "var loaded=false;"
        "window.fuseHome=function(){try{navigator.sendBeacon(H+'api/stop/'+I)}catch(e){}"
        "setTimeout(function(){location.href=H},60)};"
        "window.fuseHow=function(on){var m=document.getElementById('fuse-how');m.style.display=on?'flex':'none';"
        "if(on&&!loaded){fetch(H+'api/howto/'+I).then(function(r){return r.text()}).then(function(t){"
        "loaded=true;document.getElementById('fuse-how-p').textContent=t}).catch(function(){"
        "document.getElementById('fuse-how-p').textContent='Could not load the instructions.'})}};"
        "document.addEventListener('keydown',function(e){if(e.key==='Escape')fuseHow(0)});"
        "})();</script>"
    ).encode("utf-8")

    BH = http.server.BaseHTTPRequestHandler
    orig_end = BH.end_headers

    class _Inject(object):
        def __init__(self, w):
            self.w, self.b = w, bytearray()

        def write(self, d):
            self.b += d
            return len(d)

        def flush(self):
            if self.b:
                data, self.b = bytes(self.b), bytearray()
                i = data.lower().rfind(b"</body>")
                data = data[:i] + snippet + data[i:] if i >= 0 else data + snippet
                self.w.write(data)
            self.w.flush()

        def __getattr__(self, n):
            return getattr(self.w, n)

    def end_headers(self):
        try:
            buf = getattr(self, "_headers_buffer", None)
            path = (getattr(self, "path", "") or "").split("?")[0]
            if (buf and self.command == "GET" and path in ("/", "/index.html")
                    and b" 200 " in buf[0]
                    and any(l.lower().startswith(b"content-type: text/html") for l in buf[1:])):
                buf[:] = [l for l in buf if not l.lower().startswith(b"content-length")]
                buf.append(b"Connection: close\r\n")
                self.close_connection = True
                orig_end(self)
                self.wfile = _Inject(self.wfile)
                return
        except Exception:  # noqa: BLE001
            pass
        orig_end(self)
    BH.end_headers = end_headers



def run_tool_wrapper(payload):
    """Runs inside the tool's own window: install missing packages once,
    then run the tool. Closing/stopping this window stops the tool."""
    import importlib.util
    spec = json.loads(payload)
    missing = []
    for item in spec["requires"]:
        mod, _, pipname = item.partition(":")
        if importlib.util.find_spec(mod) is None:
            missing.append(pipname or mod)
    if missing:
        print("First run on this computer: installing " + ", ".join(missing))
        print("This can take a few minutes. Needs an internet connection.\n")
        base = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check"]
        r = subprocess.call(base + missing)
        if r != 0 and os.name != "nt":
            # Debian/Chromebook Linux blocks plain pip installs ("externally managed")
            print("\nRetrying with --user --break-system-packages (needed on Chromebook Linux)...\n")
            r = subprocess.call(base + ["--user", "--break-system-packages"] + missing)
        if r != 0:
            if os.name != "nt":
                print("\nIf it says 'No module named pip', run once:  sudo apt install python3-pip")
            print("\nCould not install: " + ", ".join(missing))
            print("Check the internet connection, then click the card again.")
            print("If it keeps failing, copy the messages above and send them to support.")
            _pause()
            sys.exit(1)
    script = spec["script"]
    env = dict(os.environ)
    rc = subprocess.call([sys.executable, os.path.abspath(__file__), "--embed-script", script] + spec["args"],
                         cwd=os.path.dirname(script), env=env)
    if rc != 0:
        print(f"\nThe tool stopped with an error (code {rc}). See messages above.")
        _pause()
    sys.exit(rc)


def status():
    out = {}
    for i, p in list(procs.items()):
        out[str(i)] = p.poll() is None
    return out


def kill_tree(p):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                       capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        import signal
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except Exception:
            p.terminate()


def stop(idx):
    p = procs.get(idx)
    if p and p.poll() is None:
        kill_tree(p)
        return True
    return False


# ---------------------------------------------------------------------------
# Installed-program (.exe) helpers
# ---------------------------------------------------------------------------
def frozen_setup():
    """Let the bundled tools find their own folders (also needed by worker processes)."""
    tools_dir = os.path.join(HERE, "tools")
    try:
        for name in sorted(os.listdir(tools_dir)):
            d = os.path.join(tools_dir, name)
            if os.path.isdir(d) and d not in sys.path:
                sys.path.append(d)
    except OSError:
        pass


def run_script(path, args):
    """Run one tool's main() inside this program (used for '--run-script')."""
    import importlib
    import traceback
    lp = os.environ.get("FUSE_TOOL_LOG")
    if lp:
        try:
            f = open(lp, "w", encoding="utf-8", errors="replace", buffering=1)
            sys.stdout = sys.stderr = f
        except OSError:
            pass
    install_embed()
    d = os.path.dirname(path)
    try:
        os.chdir(d)
        if d in sys.path:
            sys.path.remove(d)
        sys.path.insert(0, d)
        sys.argv = [path] + list(args)
        mod = importlib.import_module(os.path.splitext(os.path.basename(path))[0])
        entry = getattr(mod, "main", None)
        if entry is None:
            raise RuntimeError("%s has no main() function" % os.path.basename(path))
        rc = entry()
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        print("\nThe tool stopped with an error. See the messages above.")
        sys.exit(1)
    sys.exit(rc if isinstance(rc, int) else 0)


def log_launcher_crash():
    import traceback
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, "launcher.log"), "w", encoding="utf-8") as f:
            traceback.print_exc(file=f)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Offline updates: look for a FuseToolsUpdate folder on any attached drive
# ---------------------------------------------------------------------------
UPDATE_DIR_NAME = "FuseToolsUpdate"
update_info = {"available": False}
_update_lock = threading.Lock()


def local_version():
    try:
        with open(os.path.join(HERE, "version.txt"), encoding="utf-8-sig") as f:
            return f.read().strip() or "0"
    except OSError:
        return "0"


def version_key(text):
    parts = []
    for piece in re.split(r"[.\-]", str(text).strip().lstrip("vV")):
        parts.append(int(piece) if piece.isdigit() else 0)
    return tuple(parts)


def update_candidates():
    """Folders that might hold an update: 'update_path' from the config, then every
    removable, fixed and network drive."""
    found = []
    try:
        extra = load_config().get("update_path")
        if extra:
            found.append(extra)
    except Exception:  # noqa: BLE001
        pass
    if os.name == "nt":
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                if mask & (1 << i):
                    root = chr(65 + i) + ":\\"
                    if ctypes.windll.kernel32.GetDriveTypeW(root) in (2, 3, 4):
                        found.append(os.path.join(root, UPDATE_DIR_NAME))
        except Exception:  # noqa: BLE001
            pass
    else:
        import glob
        for pattern in ("/mnt/chromeos/removable/*", "/media/*/*", "/run/media/*/*", "/mnt/*",
                        "/Volumes/*"):
            for base in glob.glob(pattern):
                found.append(os.path.join(base, UPDATE_DIR_NAME))
    return found


NET_UPDATE_DEFAULT = [r"\\server\Fuse Fab Shared Documents\##Internal Tools"]
net_found = {}      # network folder -> version found there (filled by _net_loop)


def network_update_roots():
    """Shared server folders to look in (Windows only). Set 'update_network_paths' in
    launcher_config.json to change them. The update can sit directly in the folder
    or in a FuseToolsUpdate folder inside it."""
    if os.name != "nt":
        return []
    try:
        v = load_config().get("update_network_paths", NET_UPDATE_DEFAULT)
    except Exception:  # noqa: BLE001
        v = NET_UPDATE_DEFAULT
    if isinstance(v, str):
        v = [v]
    out = []
    for base in v or []:
        out += [os.path.join(base, UPDATE_DIR_NAME), base]
    return out


def platform_tag():
    """Which program a FULL update package must have been built for, e.g. windows,
    mac-arm64, linux-x86_64. Scripts-only packages carry no tag and fit every computer."""
    import platform
    if os.name == "nt":
        return "windows"
    mach = platform.machine().lower().replace("amd64", "x86_64").replace("aarch64", "arm64")
    return ("mac-" if sys.platform == "darwin" else "linux-") + mach


def read_update_folder(folder):
    """Version text of an update package in this folder, or None if there is none or it
    was built for another kind of computer."""
    vfile = os.path.join(folder, "version.txt")
    app = os.path.join(folder, "app")
    if not os.path.isfile(vfile):
        return None
    if os.name == "nt":
        ok = os.path.isdir(app)                  # the Windows updater copies the app folder
    else:
        ok = os.path.isdir(app) or os.path.isfile(app + ".tar.gz")
    if not ok:
        return None
    ptxt = os.path.join(folder, "platform.txt")
    if os.path.isfile(ptxt):
        with open(ptxt, encoding="utf-8-sig") as f:
            if f.read().strip() != platform_tag():
                return None
    with open(vfile, encoding="utf-8-sig") as f:
        return f.read().strip()


def _net_loop():
    """Looks on the server now and then. Runs on its own thread because an
    unreachable server can take a long time to answer, and drive checks must stay quick."""
    while True:
        res = {}
        for folder in network_update_roots():
            try:
                ver = read_update_folder(folder)
            except Exception:  # noqa: BLE001
                ver = None
            if ver:
                res[folder] = ver
        net_found.clear()
        net_found.update(res)
        time.sleep(60)


def check_for_update():
    """Sets update_info. Never raises. Looks on attached drives and on the server share."""
    current = version_key(local_version())
    best = None
    found = []
    for folder in update_candidates():
        try:
            ver = read_update_folder(folder)
            if ver:
                found.append((ver, folder))
        except Exception:  # noqa: BLE001
            continue
    found += [(v, f) for f, v in list(net_found.items())]
    for ver, folder in found:
        if version_key(ver) > current and (best is None or version_key(ver) > version_key(best[0])):
            best = (ver, folder)
    with _update_lock:
        update_info.clear()
        if best:
            update_info.update(available=True, version=best[0], source=best[1],
                               current=local_version())
        else:
            update_info["available"] = False


def _update_loop():
    while True:
        try:
            check_for_update()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(8)


def get_update_info():
    with _update_lock:
        return dict(update_info)


UPDATE_BAT = r"""@echo off
title Updating Fuse Tools
echo Updating Fuse Tools to version @VER@. Please wait and do not close this window.
taskkill /F /IM "@EXE@" >nul 2>&1
timeout /t 3 /nobreak >nul
robocopy "@DST@" "@DST@\backup\v@OLD@" *.py *.json *.txt /S /XD Output nest_output __pycache__ backup logs _internal /NFL /NDL /NJH /NJS /NP >nul
robocopy "@SRC@\app" "@DST@" /E /R:3 /W:2 /XF settings.json api_key.txt /XD Output nest_output /NFL /NDL /NJH /NJS /NP
set RC=%ERRORLEVEL%
if %RC% GEQ 8 (
  echo.
  echo The update could not be copied. Error code %RC%.
  echo Your earlier scripts and settings are saved in @DST@\backup\v@OLD@
  pause
  exit /b 1
)
copy /Y "@SRC@\version.txt" "@DST@\version.txt" >nul
echo Done. Restarting Fuse Tools...
start "" "@DST@\@EXE@"
exit /b 0
"""


def apply_update_posix(info):
    """Chromebook/Linux/Mac: unpack the update over this folder, then restart.
    The package is either app.tar.gz or an app folder (the format Windows uses), so one
    scripts-only package works on every computer."""
    import tarfile
    src = info["source"]
    tar_path = os.path.join(src, "app.tar.gz")
    app_dir = os.path.join(src, "app")
    if not (os.path.isfile(tar_path) or os.path.isdir(app_dir)):
        return False, "The update package is missing app.tar.gz or the app folder."
    old = info.get("current", "0")
    keep = {"settings.json", "api_key.txt"}
    skip_dirs = {"Output", "nest_output"}
    try:
        # light backup of scripts and settings
        bdir = os.path.join(HERE, "backup", "v" + old)
        for base, dirs, files in os.walk(HERE):
            dirs[:] = [d for d in dirs if d not in ("Output", "nest_output", "__pycache__",
                                                    "backup", "logs", "_internal")]
            for fn in files:
                if fn.lower().endswith((".py", ".json", ".txt")):
                    s_ = os.path.join(base, fn)
                    d_ = os.path.join(bdir, os.path.relpath(s_, HERE))
                    os.makedirs(os.path.dirname(d_), exist_ok=True)
                    shutil.copy2(s_, d_)
        # stop running tools so nothing holds old files
        for p in list(procs.values()):
            if p.poll() is None:
                kill_tree(p)
        if not os.path.isfile(tar_path):
            for base, dirs, files in os.walk(app_dir):
                dirs[:] = [d for d in dirs if d not in skip_dirs]
                rel = os.path.relpath(base, app_dir)
                os.makedirs(os.path.join(HERE, rel), exist_ok=True)
                for fn in files:
                    if fn in keep:
                        continue
                    dest = os.path.join(HERE, rel, fn)
                    try:
                        os.unlink(dest)
                    except OSError:
                        pass
                    shutil.copy2(os.path.join(base, fn), dest)
        else:
            with tarfile.open(tar_path, "r:gz") as tf:
                for m in tf.getmembers():
                    parts = [x for x in m.name.split("/") if x not in ("", ".")]
                    if not parts or os.path.basename(m.name) in keep \
                            or any(x in skip_dirs for x in parts):
                        continue
                    dest = os.path.join(HERE, *parts)
                    if not m.isdir():
                        try:
                            os.unlink(dest)  # a running program can't be overwritten, but it can be replaced
                        except OSError:
                            pass
                    try:
                        tf.extract(m, HERE, filter="data")
                    except TypeError:
                        tf.extract(m, HERE)
        shutil.copyfile(os.path.join(src, "version.txt"), os.path.join(HERE, "version.txt"))
        os.chmod(sys.executable, 0o755)
    except Exception as e:  # noqa: BLE001
        return False, "Update failed: %s" % e
    # restart after this page has had time to get its answer
    subprocess.Popen(["sh", "-c", 'sleep 2; exec "$0"', sys.executable],
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Timer(1.0, lambda: os._exit(0)).start()
    return True, "Updating"


def apply_update():
    info = get_update_info()
    if not UPDATES_ENABLED:
        return False, "Updates are applied by the installed Windows program."
    if not info.get("available"):
        return False, "No update is attached."
    src = info["source"]
    if not (os.path.isdir(os.path.join(src, "app")) or os.path.isfile(os.path.join(src, "app.tar.gz"))):
        return False, "The update folder is no longer reachable (drive removed or server offline). Try again."
    if os.name != "nt":
        return apply_update_posix(info)
    bat = os.path.join(tempfile.gettempdir(), "fuse_tools_update.bat")
    text = UPDATE_BAT
    for key, val in (("@VER@", info["version"]), ("@OLD@", info.get("current", "0")),
                     ("@SRC@", src), ("@DST@", HERE),
                     ("@EXE@", os.path.basename(sys.executable))):
        text = text.replace(key, val)
    try:
        with open(bat, "w", encoding="mbcs", errors="replace", newline="\r\n") as f:
            f.write(text)
        subprocess.Popen(["cmd.exe", "/c", bat], creationflags=subprocess.CREATE_NEW_CONSOLE)
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    return True, "Updating"


SETTINGS_PATH = os.path.join(HERE, "settings.json")


def load_prefs():
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            d = json.load(f).get("launcher", {})
        return {"order": [str(x) for x in d.get("order", [])],
                "hidden": [str(x) for x in d.get("hidden", [])]}
    except (OSError, ValueError, AttributeError):
        return {"order": [], "hidden": []}


def save_prefs(p):
    data = {}
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        pass
    data["launcher"] = {"order": [str(x) for x in p.get("order", [])],
                        "hidden": [str(x) for x in p.get("hidden", [])]}
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return True
    except OSError:
        return False


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Tool Launcher</title>
<style>
  :root{--bg:#0f1419;--card:#1a212b;--card2:#232d3a;--accent:#e8590c;
        --accent-text:#fff;--text:#e8edf2;--muted:#8b98a8}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:flex;flex-direction:column;background:var(--bg);color:var(--text);
       font-family:"Segoe UI",system-ui,-apple-system,sans-serif}
  header{display:flex;align-items:center;gap:22px;padding:0 40px;height:6vh;min-height:52px;max-height:72px;
         border-bottom:4px solid var(--accent);background:#ffffff;color:#111}
  header img{height:80%;max-width:300px;object-fit:contain}
  header h1{margin:0;font-size:19px;letter-spacing:.5px}
  header p{margin:0;color:#555;font-size:12px}
  header.logo-on .titles{border-left:3px solid var(--accent);padding-left:22px}
  header .vbadge{margin-left:auto;text-align:right;color:#555;font-size:12px;line-height:1.3}
  header .vbadge b{display:block;color:#111;font-size:17px}
  nav{display:flex;gap:6px;align-items:center;padding:0 40px;background:var(--card);border-bottom:1px solid #2a3442}
  nav button{background:none;border:0;border-bottom:3px solid transparent;color:var(--muted);
       padding:8px 18px;font-size:14px;font-weight:600;cursor:pointer;font-family:inherit}
  nav button:hover{color:var(--text)}
  nav button.on{color:var(--text);border-bottom-color:var(--accent)}
  main{max-width:1180px;width:100%;margin:0 auto;padding:14px 32px 8px;flex:1;display:flex;flex-direction:column}
  #toolsview{margin:auto 0}
  #howto{display:none;line-height:1.55;max-width:820px}
  #howto h2{margin:30px 0 8px;font-size:20px;color:var(--accent)}
  #howto h2:first-child{margin-top:0}
  #howto p,#howto li{color:var(--text);font-size:15px}
  #howto ul,#howto ol{padding-left:22px;margin:6px 0}
  #howto li{margin:5px 0}
  #howto .tl{background:var(--card);border:1px solid #2a3442;border-radius:10px;padding:12px 16px;margin:8px 0}
  #howto .tl span{color:var(--muted);font-size:14px}
  #howto a{color:var(--accent)}
  #howto .note{color:var(--muted);font-size:14px}
  .grid{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}
  @media(max-width:860px){.grid{grid-template-columns:repeat(auto-fill,minmax(240px,1fr))}}
  .card{background:var(--card);border:1px solid #2a3442;border-radius:10px;
        padding:18px 22px;cursor:grab;position:relative;overflow:hidden;
        transition:transform .15s,background .15s,border-color .15s,box-shadow .15s}
  .card:before{content:"";position:absolute;left:0;top:0;bottom:0;width:5px;
        background:var(--accent);opacity:.0;transition:opacity .15s}
  .card:hover{transform:translateY(-3px);background:var(--card2);
        border-color:var(--accent);box-shadow:0 10px 28px rgba(0,0,0,.35)}
  .card:hover:before{opacity:1}
  .icon{font-size:34px;line-height:1;display:block;margin-bottom:8px}
  .card h2{margin:0;font-size:18px;display:block}
  .card p{margin:6px 0 8px;color:var(--muted);font-size:12.5px;line-height:1.4;height:36px;overflow:hidden}
  .btn{display:inline-block;background:var(--accent);color:var(--accent-text);
       padding:6px 18px;border-radius:8px;font-weight:600;font-size:14px;
       border:2px solid #ff8a4d;box-shadow:0 3px 0 #a63f06,0 5px 10px rgba(0,0,0,.4);
       transition:transform .08s,box-shadow .08s,filter .1s}
  .card:hover .btn{filter:brightness(1.1)}
  .btn:active{transform:translateY(3px);box-shadow:0 0 0 #a63f06}
  .dot{position:absolute;top:14px;right:36px;font-size:12px;color:var(--muted);
       display:flex;align-items:center;gap:6px}
  .dot i{width:9px;height:9px;border-radius:50%;background:#3a4656;display:inline-block}
  .dot.on i{background:#37c871;box-shadow:0 0 8px #37c871}
  .stop{margin-left:8px;background:var(--card);border:2px solid var(--accent);color:var(--text);font-weight:600;
        padding:4px 12px;border-radius:8px;cursor:pointer;font-size:12px;display:none;
        box-shadow:0 2px 0 #7a2f05,0 3px 6px rgba(0,0,0,.4)}
  .on .stop{display:inline-block}
  #upd{display:none;align-items:center;justify-content:center;gap:16px;padding:12px 24px;
       background:var(--accent);color:var(--accent-text);font-size:15px}
  #upd button{background:#fff;color:#111;border:0;border-radius:8px;padding:7px 16px;
       font-weight:600;cursor:pointer}
  #toast{position:fixed;bottom:24px;left:50%;transform:translateX(-50%);
         background:var(--card2);border:1px solid var(--accent);padding:10px 20px;
         border-radius:10px;opacity:0;transition:opacity .2s;pointer-events:none}
  #toast.show{opacity:1}
  footer{text-align:center;color:var(--muted);font-size:12px;padding:10px}
  .card.dragging{opacity:.35}.card.over{border-color:var(--accent);box-shadow:0 0 0 2px var(--accent)}
  .hide{position:absolute;top:6px;right:8px;background:none;border:0;color:var(--muted);font-size:15px;
        cursor:pointer;padding:0 4px;line-height:1;opacity:0}
  .card:hover .hide{opacity:.9}.hide:hover{color:var(--text)}
  .bar{display:flex;gap:16px;align-items:center;justify-content:flex-end;padding:0 0 8px;font-size:12.5px;color:var(--muted)}
  .bar a{color:var(--muted);cursor:pointer;text-decoration:underline}.bar a:hover{color:var(--text)}
  #hidden{display:none;background:var(--card);border:1px solid #2a3442;border-radius:10px;padding:8px 12px;margin-bottom:10px;font-size:13px}
  #hidden .hi{display:inline-block;margin:3px 10px 3px 0}#hidden .hi a{color:var(--accent);cursor:pointer;margin-left:6px}
</style></head><body>
<header>
  <img id="logo" alt="" style="display:none">
  <div class="titles"><h1 id="company"></h1><p id="subtitle"></p></div>
  <div class="vbadge" id="vbadge" style="display:none;cursor:pointer" title="What changed in each version" onclick="showTab('howto');document.getElementById('h-hist').scrollIntoView()">Version<b id="vnum"></b></div>
</header>
<nav><button id="tab-tools" class="on" onclick="showTab('tools')">Tools</button>
<button id="tab-howto" onclick="showTab('howto')">How to</button></nav>
<div id="upd"><span>Update <b id="updv"></b> found on <span id="updsrc"></span></span><button onclick="applyUpdate()">Install update</button></div>
<main><div id="toolsview"><div class="bar"><span id="hcount"></span>
<a id="showhid" style="display:none" onclick="toggleHidden()">Show hidden tiles</a>
<a onclick="resetOrder()" title="Put the tiles back in the standard order and show all of them">Reset order</a>
<span>Drag a tile to move it</span></div>
<div id="hidden"></div>
<div class="grid" id="grid"></div></div>
<div id="howto">
  <h2>Opening a tool</h2>
  <ol><li>On the <b>Tools</b> tab, click the tool's card (or its <b>Open</b> button).</li>
  <li>The tool opens in a new browser tab. A green dot on its card means it is running.</li>
  <li>When you are finished, close the tool's tab. Click <b>Stop</b> on the card if you want to shut the tool down.</li>
  </ol>
  <p class="note">Everything runs on this computer. No internet is needed, except for the Saw Cut Nest Sheets tool when it reads a BOM with an AI key.</p>
  <h2>The tools</h2>
  <div id="toollist"></div>
  <h2 id="h-upd">Updating (no internet needed)</h2>
  <div id="s-upd"><ol><li>Plug in the USB drive (or open the shared folder) that holds the <b>FuseToolsUpdate</b> folder.</li>
  <li>Within a few seconds a bar appears at the top of this page: <b>Update ... found</b>.</li>
  <li>Click <b>Install update</b>. Fuse Tools closes and reopens by itself.</li></ol>
  <p class="note">On Windows computers on the shop network, the same bar also appears when a newer version is saved in the shared server folder (Fuse Fab Shared Documents, ##Internal Tools). It is checked about once a minute.</p>
  <p class="note">Your saved settings are kept, and the previous version is saved in a backup folder. The version number at the top right tells you which version you have.</p></div>
  <h2 id="h-hist">Revision history</h2>
  <pre id="hist" style="white-space:pre-wrap;background:var(--card);border:1px solid #2a3442;border-radius:10px;padding:14px 18px;font:13.5px/1.55 Consolas,monospace;color:var(--text)">Loading...</pre>
  <h2>If something does not work</h2>
  <ul><li>Click <b>Home</b> in the tool's top bar and open it again.</li>
  <li id="s-log">Click <b>Log</b> on the tool's card and send what it says to engineering, along with the version number shown at the top right.</li>
  <li>To close everything, use <b>Quit launcher</b> at the bottom of the page.</li></ul>
</div></main>
<footer>Tools run locally on this computer.<span id="ver"></span> &nbsp;·&nbsp; <a href="#" onclick="quitAll();return false" style="color:inherit">Quit launcher</a></footer>
<div id="toast"></div>
<script>
let tools=[];
function toast(m){const t=document.getElementById('toast');t.textContent=m;
  t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2200);}

let LOGS=false,prefs={order:[],hidden:[]},dragName=null;
function orderedIdx(){
  const names=tools.map(t=>t.name),out=[];
  (prefs.order||[]).forEach(n=>{const i=names.indexOf(n);if(i>=0&&!out.includes(i))out.push(i);});
  names.forEach((n,i)=>{if(!out.includes(i))out.push(i);});   // new tiles go at the end
  return out;}
function savePrefs(){fetch('/api/prefs',{method:'POST',body:JSON.stringify(prefs)});}
function cardHtml(i){const t=tools[i];
  return `<div class="card" id="c${i}" draggable="true" data-name="${esc(t.name)}" onclick="launch(${i})">
      <button class="hide" title="Hide this tile" onclick="event.stopPropagation();hideTile(${i})">\u2715</button>
      <div class="dot"><i></i><span></span></div>
      <span class="icon">${t.icon||'\ud83d\udd27'}</span><h2>${esc(t.name)}</h2><p title="${esc(t.description||'')}">${esc(t.description||'').replace(/\*\*(.+?)\*\*/g,'<b>$1</b>')}</p>
      <span class="btn">Open</span>
      ${LOGS?`<a href="/api/log/${i}" target="_blank" onclick="event.stopPropagation()" style="margin-left:10px;color:var(--muted);font-size:12px">Log</a>`:''}
      <button class="stop" onclick="stopTool(event,${i})">Stop</button>
    </div>`;}
function renderGrid(){
  const hid=prefs.hidden||[],ord=orderedIdx();
  document.getElementById('grid').innerHTML=ord.filter(i=>!hid.includes(tools[i].name)).map(cardHtml).join('');
  const nh=ord.filter(i=>hid.includes(tools[i].name));
  document.getElementById('showhid').style.display=nh.length?'':'none';
  document.getElementById('showhid').textContent='Show hidden tiles ('+nh.length+')';
  const hb=document.getElementById('hidden');
  if(!nh.length)hb.style.display='none';
  hb.innerHTML='Hidden: '+nh.map(i=>`<span class="hi">${esc(tools[i].name)}<a onclick="unhide(${i})">Show</a></span>`).join('')+
    (nh.length>1?' <a style="color:var(--muted);cursor:pointer" onclick="unhideAll()">Show all</a>':'');
  document.querySelectorAll('#grid .card').forEach(c=>{
    c.ondragstart=e=>{dragName=c.dataset.name;c.classList.add('dragging');e.dataTransfer.effectAllowed='move';
      try{e.dataTransfer.setData('text/plain',dragName);}catch(x){}};
    c.ondragend=()=>{c.classList.remove('dragging');document.querySelectorAll('.over').forEach(x=>x.classList.remove('over'));};
    c.ondragover=e=>{e.preventDefault();c.classList.add('over');};
    c.ondragleave=()=>c.classList.remove('over');
    c.ondrop=e=>{e.preventDefault();c.classList.remove('over');dropOn(c.dataset.name);};});
  refresh();}
function dropOn(target){
  if(!dragName||dragName===target)return;
  const names=orderedIdx().map(i=>tools[i].name);
  names.splice(names.indexOf(dragName),1);
  names.splice(names.indexOf(target),0,dragName);
  prefs.order=names;savePrefs();renderGrid();}
function hideTile(i){const n=tools[i].name;prefs.hidden=(prefs.hidden||[]).concat([n]);savePrefs();renderGrid();
  toast('Hidden. Use "Show hidden tiles" to bring it back.');}
function unhide(i){prefs.hidden=(prefs.hidden||[]).filter(n=>n!==tools[i].name);savePrefs();renderGrid();}
function unhideAll(){prefs.hidden=[];savePrefs();renderGrid();}
function toggleHidden(){const h=document.getElementById('hidden');h.style.display=h.style.display==='block'?'none':'block';}
function resetOrder(){prefs={order:[],hidden:[]};savePrefs();renderGrid();toast('Tiles are back in the standard order.');}
async function launch(i){
  const r=await fetch('/api/launch/'+i,{method:'POST'});const j=await r.json();
  if(!j.ok){toast('Error: '+j.message);refresh();return;}
  if(/opened/i.test(j.message)){toast(j.message);return;}
  toast('Opening '+tools[i].name+'...');
  for(let n=0;n<240;n++){
    await new Promise(r=>setTimeout(r,500));
    try{const u=await (await fetch('/api/url/'+i)).json();
      if(u.url){location.href=u.url;return;}
      if(!u.alive&&n>2){toast('This tool stopped. See Logs on the How to tab.');refresh();return;}
    }catch(e){}
  }
  toast('The tool is taking a long time to start.');refresh();}
async function stopTool(e,i){e.stopPropagation();
  await fetch('/api/stop/'+i,{method:'POST'});refresh();}
function showTab(t){
  document.getElementById('toolsview').style.display=t==='tools'?'':'none';
  document.getElementById('howto').style.display=t==='howto'?'block':'none';
  document.getElementById('tab-tools').classList.toggle('on',t==='tools');
  document.getElementById('tab-howto').classList.toggle('on',t==='howto');}
function esc(x){return String(x==null?'':x).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
async function quitAll(){
  if(!confirm('Stop all running tools and close the launcher?'))return;
  try{await fetch('/api/quit',{method:'POST'});}catch(e){}
  document.body.innerHTML='<p style="padding:60px;text-align:center;font:18px sans-serif">Launcher closed. You can close this tab.</p>';}
async function refresh(){
  const s=await (await fetch('/api/status')).json();
  tools.forEach((t,i)=>{const c=document.getElementById('c'+i);
    if(!c)return;const on=!!s[i];c.classList.toggle('on',on);
    c.querySelector('.dot span').textContent=on?'Running':'';
    c.querySelector('.dot').classList.toggle('on',on);});}
async function checkUpdate(){
  try{const u=await (await fetch('/api/update')).json();
    const b=document.getElementById('upd');
    if(u.available){document.getElementById('updv').textContent=u.version;
      document.getElementById('updsrc').textContent=u.source;b.style.display='flex';}
    else b.style.display='none';}catch(e){}}
async function applyUpdate(){
  if(!confirm('Install the update now? Running tools will be closed and the launcher will restart.'))return;
  const j=await (await fetch('/api/update/apply',{method:'POST'})).json();
  if(!j.ok){toast(j.message);return;}
  document.body.innerHTML='<p style="padding:60px;text-align:center;font:18px sans-serif">Updating... Fuse Tools will reopen by itself when the update is finished.</p>';}
async function init(){
  const cfg=await (await fetch('/api/config')).json();tools=cfg.tools;
  const th=cfg.theme||{},root=document.documentElement.style;
  const map={background:'--bg',card:'--card',card_hover:'--card2',accent:'--accent',
             accent_text:'--accent-text',text:'--text',muted:'--muted'};
  for(const k in map) if(th[k]) root.setProperty(map[k],th[k]);
  document.getElementById('company').textContent=cfg.company;
  document.getElementById('subtitle').textContent=cfg.subtitle||'';
  document.title=cfg.company+' Tools';
  if(cfg.has_logo){const l=document.getElementById('logo');l.src='/logo';
    l.style.display='block';document.querySelector('header').classList.add('logo-on');}
  LOGS=!!cfg.logs;prefs=await (await fetch('/api/prefs')).json();renderGrid();
  if(cfg.version&&cfg.version!=='0'){document.getElementById('ver').textContent=' \u00b7 version '+cfg.version;
    document.getElementById('vnum').textContent=cfg.version;document.getElementById('vbadge').style.display='block';}
  document.getElementById('toollist').innerHTML=tools.map((t,i)=>`
    <div class="tl"><b>${esc(t.icon||'')} ${esc(t.name)}</b><br><span>${esc(t.description||'')}</span>
    ${(cfg.howto&&cfg.howto[i])?`<br><a href="/api/howto/${i}" target="_blank">Full instructions for this tool</a>`:''}</div>`).join('');
  if(!cfg.updates)document.getElementById('s-upd').innerHTML='<p class="note">Updates are installed by the installed Fuse Tools program, not by this version.</p>';
  if(!cfg.logs)document.getElementById('s-log').style.display='none';
  fetch('/api/history').then(r=>r.text()).then(t=>{document.getElementById('hist').textContent=t;});
  refresh();setInterval(refresh,2000);
  if(cfg.updates){checkUpdate();setInterval(checkUpdate,4000);}}
init();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if self.path.startswith("/api/howto/") or self.path == "/logo":
            self.send_header("Access-Control-Allow-Origin", "*")  # tool pages read these
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif self.path == "/api/config":
            cfg = load_config()
            cfg["has_logo"] = os.path.exists(resolve(cfg.get("logo", "")))
            cfg["logs"] = os.name != "nt" or FROZEN
            cfg["updates"] = UPDATES_ENABLED
            cfg["version"] = local_version()
            cfg["howto"] = [bool(howto_file(t)) for t in cfg.get("tools", [])]
            self._send(200, json.dumps(cfg))
        elif self.path.startswith("/api/howto/") and self.path[11:].isdigit():
            tools_ = load_config().get("tools", [])
            i = int(self.path[11:])
            hp = howto_file(tools_[i]) if i < len(tools_) else None
            if hp and os.path.isfile(hp):
                with open(hp, "rb") as f:
                    self._send(200, f.read(), "text/plain; charset=utf-8")
            else:
                self._send(200, b"No instructions file was found for this tool.", "text/plain; charset=utf-8")
        elif self.path.startswith("/api/url/") and self.path[9:].isdigit():
            i = int(self.path[9:])
            u = ""
            try:
                with open(url_file(i), encoding="utf-8") as f:
                    u = f.read().strip()
            except OSError:
                pass
            p = procs.get(i)
            self._send(200, json.dumps({"url": u, "alive": bool(p and p.poll() is None)}))
        elif self.path == "/api/prefs":
            self._send(200, json.dumps(load_prefs()))
        elif self.path == "/api/history":
            txt = b"No revision history file was found."
            try:
                with open(resolve("assets/revision_history.txt"), "rb") as f:
                    txt = f.read()
            except OSError:
                pass
            self._send(200, txt, "text/plain; charset=utf-8")
        elif self.path == "/api/update":
            self._send(200, json.dumps(get_update_info()))
        elif self.path == "/api/status":
            self._send(200, json.dumps(status()))
        elif self.path.startswith("/api/log/") and self.path[9:].isdigit():
            lp = log_path(int(self.path[9:]))
            txt = b"(nothing yet - this tool has not been started)"
            if os.path.isfile(lp):
                with open(lp, "rb") as f:
                    txt = f.read()[-20000:] or b"(no output yet)"
            self._send(200, txt, "text/plain; charset=utf-8")
        elif self.path == "/logo":
            lp = resolve(load_config().get("logo", ""))
            if os.path.isfile(lp):
                ctype = mimetypes.guess_type(lp)[0] or "image/png"
                with open(lp, "rb") as f:
                    self._send(200, f.read(), ctype)
            else:
                self._send(404, b"")
        else:
            self._send(404, b"")

    def do_POST(self):
        if self.path == "/api/quit":
            self._send(200, json.dumps({"ok": True}))
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if self.path == "/api/prefs":
            try:
                n = int(self.headers.get("Content-Length", "0"))
                ok = save_prefs(json.loads(self.rfile.read(n) or b"{}"))
            except (ValueError, OSError):
                ok = False
            self._send(200, json.dumps({"ok": ok}))
            return
        if self.path == "/api/update/apply":
            ok, msg = apply_update()
            self._send(200, json.dumps({"ok": ok, "message": msg}))
            return
        parts = self.path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "api" and parts[2].isdigit():
            idx = int(parts[2])
            if parts[1] == "launch":
                ok, msg = launch(idx)
                self._send(200, json.dumps({"ok": ok, "message": msg}))
                return
            if parts[1] == "stop":
                self._send(200, json.dumps({"ok": stop(idx)}))
                return
        self._send(404, b"")


def already_running(port):
    """True if a Fuse launcher is already serving on this port."""
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/config" % port, timeout=1) as r:
            return b'"tools"' in r.read()
    except Exception:
        return False


def main():
    load_config()
    if already_running(PORT):
        print("The launcher is already running - opening it in your browser.")
        open_browser("http://127.0.0.1:%d/" % PORT)
        return
    port = PORT
    while True:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            port += 1
    url = f"http://127.0.0.1:{port}/"
    global LAUNCHER_URL
    LAUNCHER_URL = url
    print(f"Fuse launcher running at {url}  (close this window to quit)")
    print("If your browser does not open by itself, open this address in it:  " + url)
    if UPDATES_ENABLED:
        threading.Thread(target=_update_loop, daemon=True).start()
        threading.Thread(target=_net_loop, daemon=True).start()
    threading.Timer(0.6, lambda: open_browser(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs.values():
            if p.poll() is None:
                kill_tree(p)


if __name__ == "__main__":
    if FROZEN:
        import multiprocessing
        frozen_setup()
        multiprocessing.freeze_support()  # needed by the nesting tool's worker processes
        if len(sys.argv) > 2 and sys.argv[1] == "--run-script":
            run_script(sys.argv[2], sys.argv[3:])
        else:
            try:
                main()
            except Exception:  # noqa: BLE001
                log_launcher_crash()
                raise
    elif len(sys.argv) > 2 and sys.argv[1] == "--run-tool":
        run_tool_wrapper(sys.argv[2])
    elif len(sys.argv) > 2 and sys.argv[1] == "--embed-script":
        install_embed()
        import runpy
        _sp = os.path.abspath(sys.argv[2])
        os.chdir(os.path.dirname(_sp))
        sys.path.insert(0, os.path.dirname(_sp))
        sys.argv = [_sp] + sys.argv[3:]
        runpy.run_path(_sp, run_name="__main__")
    else:
        main()
