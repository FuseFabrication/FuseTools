#!/usr/bin/env python3
"""
Open Order Report builder (Fuse Fabrication)

Takes the JobBOSS2 "Production Summary - Detail Report" export (.xls or .xlsx)
and writes a formatted  "Open Order Report <DDMonYYYY>.xlsm"  next to it
(example: Open Order Report 19Oct2026.xlsm).

Usage
    python make_open_order_report.py
        Opens a drag-and-drop page in your browser. Drop the JobBOSS2
        "Production Summary - Detail Report" export on it and the finished
        "Open Order Report <DDMonYYYY>.xlsm" downloads (example: 19Oct2026).
        Press Ctrl+C in the command window when you're done.

    Command-line mode (no browser):
    python make_open_order_report.py "path/to/Production Summary - Detail Report.xls"
    python make_open_order_report.py --latest        # newest export in cwd / script folder / ~/Downloads
    python make_open_order_report.py export.xls --out "C:/Reports"

Requirements
    Python 3.8+ and openpyxl           pip install openpyxl
    To read the old .xls format, ONE of:
        xlrd                           pip install xlrd
        LibreOffice installed (the script converts the file for you)

Output columns
    Job Number | Date Entered | Customer | Part Number | Qty | Due Date |
    Current Work Center | Description | Comments

Rules baked in
    * Part Number = the leading all-caps / numeric words of the Part Number cell;
      Description starts at the first word containing a lowercase letter.
    * The page-header rows JobBOSS2 repeats through the export are skipped.
    * FUSE EQUIP. and FUSE DEPT'S customers are grouped at the bottom.
    * Formatting (blue header, borders, work-center colors, red / yellow due-date
      colors, wrap off on Description) comes from the embedded template, so it
      matches the drag-and-drop tool exactly.
"""
import argparse
import atexit
import base64
import glob
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from copy import copy
from datetime import datetime, timedelta

try:
    import openpyxl
    import openpyxl.worksheet.properties
    from openpyxl.styles import Alignment
except ImportError:
    sys.exit("This script needs openpyxl.  Install it with:  pip install openpyxl")

# Styled template (header row, row styles, conditional-formatting rules, macros).
SKELETON_B64 = """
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
"""

# Source columns in the Production Summary export (1-based: B=2, I=9, ...)
SRC = {
    "job": 2,         # B  Job No
    "customer": 9,    # I  Customer
    "part_desc": 12,  # L  Part Number (+ description in the same cell)
    "due": 15,        # O  Due Date
    "qty": 18,        # R  Open quantity
    "entered": 20,    # T  Entered date
    "work_cntr": 41,  # AO Current Work Cntr
}
# Labels JobBOSS2 prints in the header row; checked so a changed layout fails loudly.
EXPECTED_HEADERS = {
    2: "Job No", 9: "Customer", 12: "Part Number", 15: "Due Date",
    18: "Open", 20: "Entered", 41: "Work Cntr",
}

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def date_code(d):
    """19Oct2026 style."""
    return "%02d%s%d" % (d.day, MONTHS[d.month - 1], d.year)


# ---------------------------------------------------------------- reading ----

_cleanup_dirs = []
atexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in _cleanup_dirs])


def convert_with_libreoffice(path):
    """Convert .xls to .xlsx with LibreOffice. Returns the new path or None."""
    candidates = [shutil.which("soffice"), shutil.which("libreoffice"),
                  r"C:\Program Files\LibreOffice\program\soffice.exe",
                  r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
                  "/Applications/LibreOffice.app/Contents/MacOS/soffice"]
    exe = next((c for c in candidates if c and os.path.exists(c)), None)
    if not exe:
        return None
    outdir = tempfile.mkdtemp(prefix="ooreport_")
    _cleanup_dirs.append(outdir)
    try:
        subprocess.run([exe, "--headless", "--convert-to", "xlsx", "--outdir", outdir, path],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=180)
    except Exception:
        return None
    out = os.path.join(outdir, os.path.splitext(os.path.basename(path))[0] + ".xlsx")
    return out if os.path.exists(out) else None


def load_grid(path):
    """Return the first sheet as a list of rows (lists of cell values)."""
    if path.lower().endswith(".xls"):
        try:
            import xlrd
        except ImportError:
            xlrd = None
        if xlrd is not None:
            sh = xlrd.open_workbook(path).sheet_by_index(0)
            return [[None if v == "" else v for v in sh.row_values(r)] for r in range(sh.nrows)]
        converted = convert_with_libreoffice(path)
        if converted is None:
            sys.exit("Can't read .xls files yet. Either run  pip install xlrd  or install "
                     "LibreOffice, or open the export in Excel and save it as .xlsx.")
        path = converted
    ws = openpyxl.load_workbook(path, data_only=True).worksheets[0]
    return [list(r) for r in ws.iter_rows(values_only=True)]


def get(row, col):
    return row[col - 1] if len(row) >= col else None


def find_header_row(grid):
    for i, row in enumerate(grid[:30]):
        if str(get(row, 2) or "").strip() == "Job No":
            return i
    sys.exit("Couldn't find the 'Job No' header row - is this the Production Summary - "
             "Detail Report export?")


def check_layout(header):
    problems = []
    for col, label in EXPECTED_HEADERS.items():
        found = str(get(header, col) or "").strip()
        if found != label:
            problems.append("column %d: expected '%s', found '%s'" % (col, label, found))
    if problems:
        sys.exit("The export's column layout has changed, so the script stopped instead of "
                 "writing wrong data:\n  " + "\n  ".join(problems))


# ------------------------------------------------------------ transforming ----

def split_part_desc(raw):
    raw = "" if raw is None else str(raw)
    for m in re.finditer(r"\S+", raw):
        if re.search(r"[a-z]", m.group()):
            return raw[:m.start()].rstrip(), raw[m.start():]
    return raw.strip(), ""


def parse_date(v, warnings):
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v
    if isinstance(v, (int, float)):
        return datetime(1899, 12, 30) + timedelta(days=float(v))
    try:
        return datetime.strptime(str(v).strip(), "%m/%d/%Y")
    except ValueError:
        warnings.append("unreadable date: %r" % (v,))
        return str(v)


def clean_qty(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def is_fuse(customer):
    c = str(customer or "").upper()
    return "FUSE EQUIP" in c or "FUSE DEPT" in c


def build_rows(grid):
    h = find_header_row(grid)
    check_layout(grid[h])
    rows, warnings = [], []
    for row in grid[h + 1:]:
        job = get(row, SRC["job"])
        if job is None or str(job).strip() in ("", "Job No"):   # blank / repeated page header
            continue
        part, desc = split_part_desc(get(row, SRC["part_desc"]))
        work = get(row, SRC["work_cntr"])
        rows.append({
            "job": str(job).strip(),
            "entered": parse_date(get(row, SRC["entered"]), warnings),
            "customer": get(row, SRC["customer"]),
            "part": part,
            "qty": clean_qty(get(row, SRC["qty"])),
            "due": parse_date(get(row, SRC["due"]), warnings),
            "work": work if work else "null",
            "desc": desc or None,
            "comments": " ",    # a space (not a truly blank cell) so a long Description is clipped at its column instead of spilling across extra printed pages
        })
    normal = [r for r in rows if not is_fuse(r["customer"])]
    fuse = [r for r in rows if is_fuse(r["customer"])]
    return normal + fuse, len(fuse), warnings


# ----------------------------------------------------------------- writing ----

def write_report(rows, out_path):
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode("".join(SKELETON_B64.split()))),
                                keep_vba=True)
    ws = wb["MyData"]
    cols = range(1, 10)
    tmpl = {c: {"font": copy(ws.cell(2, c).font), "fill": copy(ws.cell(2, c).fill),
                "border": copy(ws.cell(2, c).border), "align": copy(ws.cell(2, c).alignment),
                "fmt": ws.cell(2, c).number_format} for c in cols}
    for i, r in enumerate(rows, start=2):
        values = [r["job"], r["entered"], r["customer"], r["part"], r["qty"],
                  r["due"], r["work"], r["desc"], r["comments"]]
        for c, v in zip(cols, values):
            cell = ws.cell(i, c, v)
            t = tmpl[c]
            cell.font, cell.fill, cell.border = copy(t["font"]), copy(t["fill"]), copy(t["border"])
            cell.number_format = t["fmt"]
            if c == 8:   # Description: word wrap off
                cell.alignment = Alignment(wrap_text=False, vertical=t["align"].vertical,
                                           horizontal=t["align"].horizontal)
            else:
                cell.alignment = copy(t["align"])
    # Template fixes for the Date Entered column in position B:
    #  - Qty (E) was defined as spanning E:F and overlapped the Due Date (F) width.
    ws.column_dimensions["E"].min = 5
    ws.column_dimensions["E"].max = 5
    #  - the "fuse" customer highlight must look at the Customer column (C), not Date Entered (B).
    for cf in ws.conditional_formatting:
        for rule in cf.rules:
            if rule.formula and 'SEARCH("fuse",B1)' in rule.formula[0]:
                rule.formula = [rule.formula[0].replace("B1", "C1")]
    # Print: every column on one page wide (as many pages tall as needed), tabloid landscape.
    ws.sheet_properties.pageSetUpPr = openpyxl.worksheet.properties.PageSetupProperties(fitToPage=True)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    wb.save(out_path)


# -------------------------------------------------------------------- main ----

def find_input(arg):
    if arg:
        if not os.path.isfile(arg):
            sys.exit("File not found: " + arg)
        return arg
    here = os.path.dirname(os.path.abspath(__file__))
    folders = [os.getcwd(), here, os.path.join(os.path.expanduser("~"), "Downloads")]
    found = set()
    for f in folders:
        for pat in ("Production*Summary*.xls", "Production*Summary*.xlsx"):
            found.update(p for p in glob.glob(os.path.join(f, pat))
                         if not os.path.basename(p).startswith("~$"))
    if not found:
        sys.exit("No 'Production Summary' export found in the current folder, the script's "
                 "folder, or Downloads. Pass the file path as an argument.")
    return max(found, key=os.path.getmtime)


# ---------------------------------------------------- browser drag-and-drop ----

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Weekly Production Report</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font-family: -apple-system, Segoe UI, Roboto, sans-serif; background:#f3f4f6;
         margin:0; padding:40px 16px; color:#111827; }
  .card { max-width:620px; margin:0 auto; background:#fff; border-radius:12px;
          padding:28px; box-shadow:0 1px 4px rgba(0,0,0,.12); }
  h1 { margin:0 0 4px; font-size:22px; }
  .sub { margin:0 0 20px; color:#6b7280; font-size:14px; }
  #drop { border:2px dashed #9ca3af; border-radius:10px; padding:48px 16px;
          text-align:center; cursor:pointer; transition:.15s; }
  #drop.drag { border-color:#3b82f6; background:#eff6ff; }
  #drop .big { font-size:34px; }
  #drop .lbl { font-weight:600; margin-top:6px; }
  #drop .hint { font-size:12px; color:#9ca3af; margin-top:4px; }
  #msg { margin-top:18px; font-size:14px; white-space:pre-wrap; }
  .ok { color:#047857; } .err { color:#b91c1c; }
  a.btn { display:inline-block; margin-top:10px; background:#1f4e9c; color:#fff;
          padding:10px 18px; border-radius:8px; text-decoration:none; font-weight:600; }
</style></head><body>
<div class="card">
  <h1>Weekly Production Report</h1>
  <p class="sub">Drop the JobBOSS2 &ldquo;Production Summary - Detail Report&rdquo; export below.</p>
  <div id="drop">
    <div class="big">&#128196;</div>
    <div class="lbl">Drag &amp; drop the export here</div>
    <div class="hint">or click to choose the file (.xls or .xlsx)</div>
  </div>
  <input type="file" id="file" accept=".xls,.xlsx" hidden>
  <div id="msg"></div>
</div>
<script>
const drop = document.getElementById('drop'), file = document.getElementById('file'),
      msg = document.getElementById('msg');
drop.onclick = () => file.click();
file.onchange = () => file.files[0] && send(file.files[0]);
['dragenter','dragover'].forEach(e => drop.addEventListener(e, ev => {ev.preventDefault(); drop.classList.add('drag');}));
['dragleave','drop'].forEach(e => drop.addEventListener(e, ev => {ev.preventDefault(); drop.classList.remove('drag');}));
drop.addEventListener('drop', ev => { const f = ev.dataTransfer.files[0]; if (f) send(f); });
window.addEventListener('dragover', e => e.preventDefault());
window.addEventListener('drop', e => e.preventDefault());

async function send(f) {
  msg.className = ''; msg.textContent = 'Working on ' + f.name + ' ...';
  try {
    const r = await fetch('/convert', { method:'POST',
      headers: {'X-Filename': encodeURIComponent(f.name)}, body: f });
    if (!r.ok) { msg.className = 'err'; msg.textContent = await r.text(); return; }
    const jobs = r.headers.get('X-Jobs'), fuse = r.headers.get('X-Fuse'),
          name = decodeURIComponent(r.headers.get('X-Out-Name'));
    const blob = await r.blob(), url = URL.createObjectURL(blob);
    const a = document.createElement('a'); a.href = url; a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    msg.className = 'ok';
    msg.innerHTML = 'Done: ' + jobs + ' jobs (' + fuse + ' Fuse Equip / Fuse Dept\\'s at the bottom).<br>' +
      'Downloaded <b>' + name + '</b>.<br><a class="btn" href="' + url + '" download="' + name +
      '">Download again</a>';
  } catch (e) { msg.className = 'err'; msg.textContent = 'Could not reach the script: ' + e; }
}
</script></body></html>
"""


def convert_bytes(data, filename):
    """Run the whole pipeline on uploaded bytes. Returns (xlsm_bytes, out_name, n_jobs, n_fuse)."""
    ext = ".xlsx" if filename.lower().endswith(".xlsx") else ".xls"
    tmpdir = tempfile.mkdtemp(prefix="ooreport_up_")
    _cleanup_dirs.append(tmpdir)
    src = os.path.join(tmpdir, "upload" + ext)
    with open(src, "wb") as fh:
        fh.write(data)
    rows, n_fuse, _warn = build_rows(load_grid(src))
    if not rows:
        sys.exit("No job rows found in that file.")
    out_name = "Open Order Report %s.xlsm" % date_code(datetime.now())
    out_path = os.path.join(tmpdir, out_name)
    write_report(rows, out_path)
    with open(out_path, "rb") as fh:
        return fh.read(), out_name, len(rows), n_fuse


def serve(port=8765, open_browser=True):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import quote, unquote

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="text/plain; charset=utf-8", headers=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, PAGE, "text/html; charset=utf-8")
            else:
                self._send(404, "Not found")

        def do_POST(self):
            if self.path != "/convert":
                return self._send(404, "Not found")
            try:
                n = int(self.headers.get("Content-Length", 0))
                data = self.rfile.read(n)
                name = unquote(self.headers.get("X-Filename", "upload.xls"))
                out, out_name, jobs, fuse = convert_bytes(data, name)
            except SystemExit as e:
                return self._send(400, str(e.code))
            except Exception as e:   # unreadable / wrong file type
                return self._send(400, "Couldn't read that file (%s). Is it the Production "
                                       "Summary - Detail Report export?" % e)
            self._send(200, out, "application/vnd.ms-excel.sheet.macroEnabled.12",
                       {"X-Jobs": str(jobs), "X-Fuse": str(fuse),
                        "X-Out-Name": quote(out_name),
                        "Access-Control-Expose-Headers": "X-Jobs, X-Fuse, X-Out-Name"})

    # Windows lets a second server silently share a busy port unless reuse is off,
    # which made a new tool open the one already running. Off = skip busy ports.
    HTTPServer.allow_reuse_address = False
    server = None
    for p in range(port, port + 20):
        try:
            server = HTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if server is None:
        sys.exit("Couldn't start the local page (no free port). Close other copies and retry.")
    url = "http://127.0.0.1:%d/" % port
    print("Weekly Production Report is open at", url)
    print("Drop the export onto the page. Press Ctrl+C here when you're done.")
    if open_browser:
        import threading
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nClosed.")


# -------------------------------------------------------------------- main ----

def run_cli(args):
    src = find_input(args.input)
    print("Reading", src)
    rows, n_fuse, warnings = build_rows(load_grid(src))
    if not rows:
        sys.exit("No job rows found in that file.")

    out_dir = args.out or os.path.dirname(os.path.abspath(src))
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "Open Order Report %s.xlsm" % date_code(datetime.now()))
    try:
        write_report(rows, out_path)
    except PermissionError:
        sys.exit("Couldn't write %s - is it open in Excel? Close it and run again." % out_path)

    print("Wrote %s" % out_path)
    print("  %d jobs (%d Fuse Equip / Fuse Dept's grouped at the bottom)" % (len(rows), n_fuse))
    for w in sorted(set(warnings)):
        print("  warning:", w)


def main():
    ap = argparse.ArgumentParser(description="Build the formatted Open Order Report. "
                                 "With no arguments it opens a drag-and-drop page in your browser.")
    ap.add_argument("input", nargs="?", help="skip the browser page and convert this file directly")
    ap.add_argument("--latest", action="store_true",
                    help="skip the browser page; convert the newest Production Summary export found")
    ap.add_argument("--out", help="folder for the finished report (command-line mode only)")
    ap.add_argument("--port", type=int, default=8765, help="local port for the browser page")
    ap.add_argument("--no-browser", action="store_true", help="don't auto-open the browser")
    args = ap.parse_args()

    if args.input or args.latest:
        run_cli(args)
    else:
        serve(args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
