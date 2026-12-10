#!/usr/bin/env python3
"""Quick check that every Fuse Tools tile starts and serves its page.

1. Start Fuse Tools first (open the app, or run:  python3 fuse_launcher.py ).
2. Run:   python3 smoke_test.py            (standard library only)
          python3 smoke_test.py --only "Drill"      (just tiles whose name contains Drill)

For each tile that runs a local tool it starts the tool through the launcher, waits for
the tool's page address, fetches the page, then stops the tool again. Web-link tiles
(QC Sheet Builder) are skipped - check those by hand. Exit code 0 = all passed.

Pages that only open after you drop a file are only checked for "page loads", with one
exception: the STEP Viewer is sent a real STEP file (selftest_box.step, made by the build, or
your own with --step FILE) and must send back a mesh. The checklist in MAC BUILD AND TEST.txt
covers the rest of the real work.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8800"
STEP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selftest_box.step")  # made by the build


def call(path, method="GET", timeout=10):
    req = urllib.request.Request(BASE + path, method=method, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read()


def jget(path, method="GET"):
    return json.loads(call(path, method)[1].decode("utf-8"))


def log_tail(idx, n=12):
    try:
        text = call("/api/log/%d" % idx)[1].decode("utf-8", "replace").strip().splitlines()
        return "\n".join("      | " + ln for ln in text[-n:])
    except Exception as e:  # noqa: BLE001
        return "      (no log: %s)" % e


def step_mesh_check(url, path):
    """Send a real STEP file to the STEP Viewer and make sure a mesh comes back."""
    req = urllib.request.Request(url + "api/mesh", data=open(path, "rb").read(), method="POST",
                                 headers={"X-Filename": os.path.basename(path)})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error", str(e))
        except Exception:  # noqa: BLE001
            msg = str(e)
        return False, msg
    except (urllib.error.URLError, OSError, ValueError) as e:
        return False, str(e)
    n = d.get("stats", {}).get("triangles", 0)
    return (n > 0, "%d triangles" % n if n else "no mesh came back")


def check(idx, tool, wait, step_file=None):
    if tool.get("url"):
        return "SKIP", "web link - check by hand"
    res = jget("/api/launch/%d" % idx, "POST")
    if not res.get("ok"):
        return "FAIL", res.get("message", "did not start")
    url = ""
    t0 = time.time()
    alive = True
    while time.time() - t0 < wait:
        time.sleep(0.5)
        u = jget("/api/url/%d" % idx)
        url, alive = u.get("url", ""), u.get("alive", False)
        if url:
            break
        if not alive and time.time() - t0 > 2:
            break
    if not url:
        why = "stopped before giving a page address" if not alive else "no page address after %ds" % wait
        return "FAIL", why + "\n" + log_tail(idx)
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            body = r.read(200000).decode("utf-8", "replace").lower()
            ok = r.status == 200 and "<html" in body
        if ok and step_file and "step" in tool.get("name", "").lower():
            good, note = step_mesh_check(url, step_file)
            if not good:
                return "FAIL", "page loads but CadQuery could not mesh the test STEP file: %s\n%s" % (note, log_tail(idx))
            return "PASS", "%s  (+ real STEP file meshed: %s)" % (url, note)
    except (urllib.error.URLError, OSError) as e:
        return "FAIL", "page did not load (%s)\n%s" % (e, log_tail(idx))
    finally:
        try:
            jget("/api/stop/%d" % idx, "POST")
        except Exception:  # noqa: BLE001
            pass
    return ("PASS", url) if ok else ("FAIL", "page at %s was not HTML" % url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="only tiles whose name contains this text")
    ap.add_argument("--step", default=STEP_FILE if os.path.isfile(STEP_FILE) else None,
                    help="a .step file to send to the STEP Viewer (default: selftest_box.step if the build made one)")
    ap.add_argument("--wait", type=int, default=90,
                    help="seconds to wait for each tool (first run from source installs libraries)")
    args = ap.parse_args()
    try:
        cfg = jget("/api/config")
    except Exception as e:  # noqa: BLE001
        print("Fuse Tools is not running at %s (%s). Start it first." % (BASE, e))
        return 2
    print("Fuse Tools version %s\n" % cfg.get("version", "?"))
    failed = 0
    for i, tool in enumerate(cfg.get("tools", [])):
        name = tool.get("name", "tile %d" % i)
        if args.only and args.only.lower() not in name.lower():
            continue
        status, note = check(i, tool, args.wait, args.step)
        failed += status == "FAIL"
        print("%-5s %-26s %s" % (status, name, note))
    print("\n%s" % ("ALL OK" if not failed else "%d tile(s) failed" % failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
