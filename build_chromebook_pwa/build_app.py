#!/usr/bin/env python3
"""Copies the Fuse tools from ../tools into app/tools and writes app/tools.json.
Run this whenever a tool changes:   python3 build_app.py
Tools that are only a page (no server-side work) are saved as plain pages and need no Python."""
import json, os, shutil, sys
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "tools")
APP = os.path.join(HERE, "app")
sys.path.insert(0, os.path.join(APP, "py"))

# id, name, icon, description, source folder, script, pyodide packages, extra pure wheels, static?
TOOLS = [
  ("saw-cut", "Saw Cut Nest Sheets", "📄", "Drop a BOM PDF, get nested saw-cut sheets.", "Bom Cut Sheets", "bom_web.py",
     ["pillow", "openpyxl", "reportlab"], ["xlrd", "pdfplumber", "pdfminer.six"], False),
  ("sheet-nesting", "Sheet Nesting", "🧩", "Nest DXF parts onto stock sheets.", "Sheet NestingTool", "nest_tool.py",
     ["numpy", "scipy", "pillow", "matplotlib", "openpyxl"], [], False),
  ("dxf-to-sym", "DXF to RADAN SYM", "🔁", "Convert DXF files to RADAN .sym.", "DXF to RADAN SYM", "dxf_to_radan_sym.py", [], [], False),
  ("sym-to-dxf", "RADAN SYM to DXF", "🔄", "Convert RADAN .sym files to DXF.", "Radan Sym to DXF", "sym_to_dxf.py", [], [], False),
  ("weekly-report", "Weekly Production Report", "📊", "Make the weekly open-order report from JobBOSS2 exports.", "Weekly Production Report", "make_open_order_report.py",
     ["openpyxl"], ["xlrd"], False),
  ("gauge-chart", "Sheet Gauge Chart", "📏", "Sheet gauge thickness chart.", "Sheet Gauge Chart", "gauge_chart.py", [], [], True),
  ("drill-chart", "Drill Chart", "🔩", "Drill size chart: metric, inch, letter, number, fraction.", "Drill Chart", "drill_chart.py", [], [], True),
  ("pdf-to-dxf", "PDF to DXF", "📐", "Build DXF flat patterns from vector drawing PDFs.", "PDF to DXF", "pdf_to_dxf.py",
     ["matplotlib"], ["pdfplumber", "pdfminer.six"], False),
  ("bus-bar", "Bus Bar Nester", "⚡", "Common-line nested DXFs for copper bus bar stock.", "Bus Bar Nester", "bus_bar_nester.py", [], [], True),
  ("nest-report", "Radan Job Report", "🗂", "Check a .rpd job and make a PDF of .drg nests.", "Nest Report", "nest_report.py", ["matplotlib"], [], False),
  ("packing-list", "Partial Packing List", "📦", "Make a partial packing list PDF.", "Partial Packing List", "partial_packing_list.py", ["reportlab", "pillow"], [], False),
]
EXTS = {".py", ".html", ".json", ".png", ".jpg", ".txt", ".csv", ".xlsx"}


def main():
    import fusehost
    out = [{"id": "step-viewer", "name": "STEP Viewer", "icon": "🧊", "description": "Open a .step / .stp file and view it shaded in 3D.", "type": "page", "href": "step_viewer.html"}]
    shutil.rmtree(os.path.join(APP, "tools"), ignore_errors=True)
    for tid, name, icon, desc, folder, script, pk, wh, static in TOOLS:
        src = os.path.join(SRC, folder); dst = os.path.join(APP, "tools", tid)
        os.makedirs(dst)
        files = []
        for fn in sorted(os.listdir(src)):
            if os.path.splitext(fn)[1].lower() in EXTS and os.path.isfile(os.path.join(src, fn)):
                shutil.copy(os.path.join(src, fn), dst); files.append(fn)
        ent = {"id": tid, "name": name, "icon": icon, "description": desc, "dir": tid, "script": script}
        if static:
            fusehost.load(os.path.abspath(src), script)
            st, h, body = fusehost.request("GET", "/")
            assert st == 200, tid
            open(os.path.join(dst, "page.html"), "wb").write(body)
            ent.update(type="page", page="tools/%s/page.html" % tid, href="view.html?tool=" + tid)
        else:
            json.dump(files, open(os.path.join(dst, "files.json"), "w"))
            ent.update(type="python", href="run.html?tool=" + tid, pyodide=pk, wheels=wh)
        out.append(ent)
    out.append({"id": "qc-sheets", "name": "QC Sheet Builder", "icon": "✅", "description": "Build QC check sheets from blueprints (Claude sign-in required).", "type": "link", "href": "https://claude.ai/artifact/6Y4WDM1CfyEPsyFuN1j5Hb"})
    json.dump(out, open(os.path.join(APP, "tools.json"), "w"), indent=1, ensure_ascii=False)
    print("Wrote", len(out), "tiles")


if __name__ == "__main__":
    main()
