#!/usr/bin/env python3
"""Copies the Fuse tools from ../tools into app/tools and writes app/tools.json.

The GitHub Pages workflow runs this on every push, so the Chromebook app always has
the same tool code as the Windows and Mac programs. Run it yourself only to test
locally:   python3 build_app.py

Tile names, icons, descriptions and the standard order come from ../launcher_config.json,
the same file the Windows/Mac/Chromebook-Linux launcher reads, so every version shows
the same tiles. Tools that are only a page (no server-side work) are saved as plain
pages and need no Python."""
import hashlib
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "tools")
APP = os.path.join(HERE, "app")
sys.path.insert(0, os.path.join(APP, "py"))

# Browser-only details for each tool folder in ../tools:
#   folder -> (id, script, pyodide packages, extra pure wheels, static page?)
# Name, icon and description are NOT set here: they come from launcher_config.json.
TOOLS = {
    "Bom Cut Sheets": ("saw-cut", "bom_web.py", ["pillow", "openpyxl", "reportlab"], ["xlrd", "pdfplumber", "pdfminer.six"], False),
    "Sheet NestingTool": ("sheet-nesting", "nest_tool.py", ["numpy", "scipy", "pillow", "matplotlib", "openpyxl"], [], False),
    "DXF to RADAN SYM": ("dxf-to-sym", "dxf_to_radan_sym.py", [], [], False),
    "Radan Sym to DXF": ("sym-to-dxf", "sym_to_dxf.py", [], [], False),
    "Weekly Production Report": ("weekly-report", "make_open_order_report.py", ["openpyxl"], ["xlrd"], False),
    "Sheet Gauge Chart": ("gauge-chart", "gauge_chart.py", [], [], True),
    "Drill Chart": ("drill-chart", "drill_chart.py", [], [], True),
    "PDF to DXF": ("pdf-to-dxf", "pdf_to_dxf.py", ["matplotlib"], ["pdfplumber", "pdfminer.six"], False),
    "Bus Bar Nester": ("bus-bar", "bus_bar_nester.py", [], [], True),
    "Nest Report": ("nest-report", "nest_report.py", ["matplotlib"], [], False),
    "Partial Packing List": ("packing-list", "partial_packing_list.py", ["reportlab", "pillow"], [], False),
}
# The desktop STEP Viewer uses CadQuery, which cannot run in a browser. The Chromebook
# app has its own viewer page (step_viewer.html) built on a browser 3D engine.
STEP_FOLDER = "STP Viewer"
EXTS = {".py", ".html", ".json", ".png", ".jpg", ".txt", ".csv", ".xlsx"}


def howto_name(folder):
    """Same rule as the launcher: the .txt next to the script whose name has how / read me."""
    for n in sorted(os.listdir(folder)):
        low = n.lower()
        if low.endswith(".txt") and ("how" in low or "read me" in low or "readme" in low):
            return n
    return None


def read_version():
    with open(os.path.join(ROOT, "version.txt"), encoding="utf-8-sig") as f:
        return f.read().strip()


def main():
    import fusehost
    cfg = json.load(open(os.path.join(ROOT, "launcher_config.json"), encoding="utf-8-sig"))
    shutil.rmtree(os.path.join(APP, "tools"), ignore_errors=True)
    out, digest = [], hashlib.sha256()
    for tool in cfg["tools"]:
        base = {"name": tool["name"], "icon": tool.get("icon", ""), "description": tool.get("description", "")}
        if tool.get("url"):
            tid = re.sub(r"[^a-z0-9]+", "-", tool["name"].lower()).strip("-")
            tid = {"qc-sheet-builder": "qc-sheets"}.get(tid, tid)   # id used before, keeps saved layouts
            out.append(dict(base, id=tid, type="link", href=tool["url"]))
            continue
        folder = os.path.basename(os.path.dirname(tool["path"]))
        src = os.path.join(SRC, folder)
        if folder == STEP_FOLDER:
            dst = os.path.join(APP, "tools", "step-viewer")
            os.makedirs(dst)
            ent = dict(base, id="step-viewer", type="page", href="step_viewer.html")
            h = howto_name(src)
            if h:
                shutil.copy(os.path.join(src, h), dst)
                ent["howto"] = "tools/step-viewer/" + h
            out.append(ent)
            continue
        if folder not in TOOLS:
            sys.exit("launcher_config.json has a tool the Chromebook app does not know: %r.\n"
                     "Add its folder to TOOLS in build_app.py." % folder)
        tid, script, pk, wh, static = TOOLS[folder]
        dst = os.path.join(APP, "tools", tid)
        os.makedirs(dst)
        files = []
        for fn in sorted(os.listdir(src)):
            if os.path.splitext(fn)[1].lower() in EXTS and os.path.isfile(os.path.join(src, fn)):
                shutil.copy(os.path.join(src, fn), dst)
                files.append(fn)
                digest.update(fn.encode() + open(os.path.join(src, fn), "rb").read())
        ent = dict(base, id=tid, dir=tid, script=script)
        h = howto_name(src)
        if h:
            ent["howto"] = "tools/%s/%s" % (tid, h)
        if static:
            fusehost.load(os.path.abspath(src), script)
            st, _h, body = fusehost.request("GET", "/")
            assert st == 200, tid
            open(os.path.join(dst, "page.html"), "wb").write(body)
            ent.update(type="page", page="tools/%s/page.html" % tid, href="view.html?tool=" + tid)
        else:
            json.dump(files, open(os.path.join(dst, "files.json"), "w"))
            ent.update(type="python", href="run.html?tool=" + tid, pyodide=pk, wheels=wh)
        out.append(ent)
    json.dump(out, open(os.path.join(APP, "tools.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)

    # Same version number as the desktop programs. The short code changes whenever any
    # tool changes, so installed Chromebooks pick up the new files even without a new version.
    ver = read_version()
    sw = os.path.join(APP, "sw.js")
    text = open(sw, encoding="utf-8").read()
    digest.update(re.sub(r'const VERSION = "[^"]*";', "", text).encode())
    for name in ("index.html", "run.html", "view.html", "step_viewer.html", "howto.js", "style.css",
                 "worker.js", "inject.js", "step_viewer.js", os.path.join("py", "fusehost.py")):
        digest.update(open(os.path.join(APP, name), "rb").read())
    build = "%s-%s" % (ver, digest.hexdigest()[:8])
    json.dump({"version": ver, "build": build}, open(os.path.join(APP, "version.json"), "w"))
    text = re.sub(r'const VERSION = "[^"]*";', 'const VERSION = "%s";' % build, text, count=1)
    open(sw, "w", encoding="utf-8").write(text)
    print("Wrote %d tiles, version %s" % (len(out), build))


if __name__ == "__main__":
    main()
