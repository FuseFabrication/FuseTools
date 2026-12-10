#!/usr/bin/env python3
"""
Radan Job Report - RADAN project (.rpd) + nests (.drg) -> PDF

Drop one or more RADAN nest files (.drg). You get one PDF with a page per nest:
  * header: nest name, material, thickness, sheet size, sheets, utilization, strategy
  * details: cut time (per sheet and all sheets), sheet weight, free area, machine,
             parts on sheet, status, last modified, and the part list with quantities
  * the nest drawing, true to the layout in the file

    (no arguments: opens a drop page in the browser)
    python nest_report.py  P1.drg  P3.drg ...  [-o OUTPUT.pdf]

Reads the .drg files directly (they are XML). Nothing is changed or written back.
Nests with no parts on them are skipped and listed in the notes.
Needs matplotlib (already part of Fuse Tools).
"""
import collections
import math
import os
import re
import struct
import sys
import textwrap
import xml.etree.ElementTree as ET

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import Arc

TITLE = "Radan Job Report"


# ----------------------------------------------------------------- reading --
def dec(s):
    """RADAN number: IEEE double written as ASCII chars (value = ord(c) - 48), '' = 0."""
    if not s:
        return 0.0
    v = [ord(c) - 48 for c in s] + [0, 0]
    exp = v[0] | ((v[1] & 31) << 6)
    sign = (v[2] >> 5) & 1
    m, nb = v[2] & 15, 4
    for c in v[3:]:
        m = (m << 6) | (c & 63)
        nb += 6
    m = m << (52 - nb) if nb <= 52 else m >> (nb - 52)
    return struct.unpack(">d", struct.pack(">Q", (sign << 63) | (exp << 52) | m))[0]


def read_drg(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    m = re.search(r'<RadanFile[^>]*extension="ddc"[^>]*>\s*<!\[CDATA\[(.*?)\]\]>', text, re.S)
    if not m:
        raise ValueError("No RADAN nest data found - is this a RADAN .drg file?")
    head = text.split("<Thumbnail")[0]

    def attr(name):
        a = re.search(r'name="%s"[^>]*?value="([^"]*)"' % re.escape(name), head)
        return a.group(1).replace("&amp;", "&") if a else None

    info = {k: attr(k) for k in ["File name", "Material", "Thickness", "Sheet X", "Sheet Y",
                                 "Number of sheets", "Sheet utilisation", "Free area", "Cycle time",
                                 "Sheet weight ", "Strategy", "Machine", "Modified",
                                 "Workflow status", "Drawing units"]}
    sheet, parts, cur = [], [], None
    for ln in m.group(1).splitlines():
        t = ln[:2]
        if t == "E,":
            mm = re.search(r"\$/layout/MC/mc2/(.+)$", ln)
            cur = {"name": mm.group(1), "ents": []} if mm else None
            if cur:
                parts.append(cur)
        elif t == "G," and "/sheet" not in ln:
            f = ln.split(",")
            if len(f) > 10:
                n = [dec(x) for x in f[10].split(".")] + [0.0] * 6
                sheet.append(n[:4])
        elif t in ("O,", "P,") and cur is not None:
            f = ln.split(",")
            nf = [x for x in f if x.endswith("$") and "." in x]
            if nf:
                n = [dec(x) for x in nf[0].rstrip("$").split(".")] + [0.0] * 8
                cur["ents"].append((t[0], f[5], f[6], n[5:11], f[8] if len(f) > 8 else ""))
    parts = [p for p in parts if p["ents"]]
    return info, sheet, parts


# ----------------------------------------------------------------- drawing --
def base_name(s):
    return re.sub(r"-\d+$", "", s)


def fnum(s, d=0.0):
    try:
        return float(s)
    except (TypeError, ValueError):
        return d


def lead_ins(ents):
    """Indices of cut lines that are lead-ins: short, one free end, other end on a contour."""
    segs = []
    for i, (t, a, b, n, *_) in enumerate(ents):
        if a != "1":
            continue
        x, y, dx, dy, cx, cy = n[:6]
        if t == "O":
            segs.append((i, "L", (x, y), (x + dx, y + dy), None))
        else:
            if abs(dx) < 1e-9 and abs(dy) < 1e-9:
                segs.append((i, "C", (x, y), (x, y), (x + cx, y + cy, math.hypot(cx, cy))))
            else:
                segs.append((i, "A", (x, y), (x + dx, y + dy), (x + cx, y + cy, math.hypot(cx, cy))))
    pts = [(sg[0], p) for sg in segs for p in (sg[2], sg[3])]
    tol = 0.012
    out = set()

    def near_pt(p, skip):
        return any(j != skip and math.hypot(p[0] - q[0], p[1] - q[1]) <= tol for j, q in pts)

    def on_curve(p, skip):
        for j, k, a, b, c in segs:
            if j == skip:
                continue
            if k == "L":
                vx, vy = b[0] - a[0], b[1] - a[1]
                L2 = vx * vx + vy * vy
                if L2 < 1e-12:
                    continue
                u = max(0.0, min(1.0, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / L2))
                if math.hypot(p[0] - a[0] - u * vx, p[1] - a[1] - u * vy) <= tol:
                    return True
            elif abs(math.hypot(p[0] - c[0], p[1] - c[1]) - c[2]) <= tol:
                return True
        return False

    for i, k, a, b, c in segs:
        if k != "L" or math.hypot(b[0] - a[0], b[1] - a[1]) > 0.3:
            continue
        fa, fb = not near_pt(a, i), not near_pt(b, i)
        if fa == fb:
            continue
        other = b if fa else a
        if near_pt(other, i) or on_curve(other, i):
            out.add(i)
    return out


def draw_page(pdf, info, sheet, parts, fallback_name):
    fname = info.get("File name") or fallback_name
    first, _, rest = fname.partition(" ")
    ns = int(fnum(info.get("Number of sheets"), 1)) or 1
    ct = fnum(info.get("Cycle time"))
    fig = plt.figure(figsize=(17, 11))
    fig.text(.03, .955, "Nest " + first + ("  -  " + rest if rest else ""), fontsize=20, weight="bold")
    fig.text(.03, .925, "%s   %s in   |   Sheet %s x %s in   |   %d sheet%s   |   Utilization %s%%   |   Strategy %s" % (
        info.get("Material") or "-", info.get("Thickness") or "-", info.get("Sheet X") or "-",
        info.get("Sheet Y") or "-", ns, "s" if ns > 1 else "", info.get("Sheet utilisation") or "-",
        info.get("Strategy") or "-"), fontsize=12)
    ax = fig.add_axes([.02, .02, .96, .64])
    xs, ys = [], []
    for x, y, dx, dy in sheet:
        xs += [x, x + dx]
        ys += [y, y + dy]
    if not xs:
        sx, sy = fnum(info.get("Sheet X"), 96), fnum(info.get("Sheet Y"), 48)
        xs, ys = [0, sx], [0, sy]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    ax.add_patch(plt.Rectangle((x0, y0), x1 - x0, y1 - y0, fc="#f4f4f4", ec="k", lw=1.5))
    warns = []
    cols = plt.cm.tab20.colors
    names = sorted({base_name(p["name"]) for p in parts})
    cm = {k: cols[i % 20] for i, k in enumerate(names)}
    for p in parts:
        c = cm[base_name(p["name"])]
        ax_, ay_ = [], []
        leads = lead_ins(p["ents"])
        for ei, (t, a, b, nn, big) in enumerate(p["ents"]):
            x, y, dx, dy, cx, cy = nn[:6]
            mark = (a != "1")
            col, lw = ("#999999", .4) if mark else ("#999999", .6) if ei in leads else (c, 1.0)
            if ei in leads:
                mark = True
                if t == "O":
                    bad = [(px, py) for px, py in ((x, y), (x + dx, y + dy))
                           if px < x0 - 0.001 or px > x1 + 0.001 or py < y0 - 0.001 or py > y1 + 0.001]
                    if bad:
                        col, lw = "#d00000", 1.6
                        warns.append(p["name"])
                        ax.add_patch(plt.Circle(bad[0], 1.2, fill=False, ec="#d00000", lw=1.4))
            if t == "O":
                ax.plot([x, x + dx], [y, y + dy], color=col, lw=lw)
            else:
                ex, ey = x + dx, y + dy
                ccx, ccy = x + cx, y + cy
                r = math.hypot(cx, cy)
                if abs(dx) < 1e-9 and abs(dy) < 1e-9:
                    ax.add_patch(plt.Circle((ccx, ccy), r, fill=False, ec=col, lw=lw))
                else:
                    a0 = math.degrees(math.atan2(y - ccy, x - ccx))
                    a1 = math.degrees(math.atan2(ey - ccy, ex - ccx))
                    # Which way round? Normally the shorter way. An exact half circle fits both ways, so
                    # for those the nest file's own flag decides: 1 = counter-clockwise, 2 = clockwise.
                    sweep = (a1 - a0) % 360
                    if abs(sweep - 180) < 0.01 and b in ("1", "2"):
                        th = (a0, a1) if b == "1" else (a1, a0)
                    else:
                        th = (a1, a0) if (a0 - a1) % 360 <= 180 else (a0, a1)
                    ax.add_patch(Arc((ccx, ccy), 2 * r, 2 * r, theta1=th[0], theta2=th[1], ec=col, lw=lw))
            if not mark:
                ax_ += [x, x + dx]
                ay_ += [y, y + dy]
        if ax_:
            w, h = max(ax_) - min(ax_), max(ay_) - min(ay_)
            if min(w, h) > 1.2:
                ax.text((min(ax_) + max(ax_)) / 2, (min(ay_) + max(ay_)) / 2, p["name"], fontsize=5,
                        ha="center", va="center", rotation=90 if h > w * 1.5 else 0)
    ax.set_xlim(x0 - 1, x1 + 1)
    ax.set_ylim(y0 - 1, y1 + 1)
    ax.set_aspect("equal")
    ax.axis("off")
    cnt = collections.Counter(base_name(p["name"]) for p in parts)
    rows = [("Cut time (per sheet)", "%.2f min" % ct if ct else "-"),
            ("Cut time (all sheets)", "%.2f min" % (ct * ns) if ct else "-"),
            ("Sheet weight", "%.1f lb" % fnum(info.get("Sheet weight ")) if info.get("Sheet weight ") else "-"),
            ("Free area", "%.1f" % fnum(info.get("Free area")) if info.get("Free area") else "-"),
            ("Machine", (info.get("Machine") or "-").split(": ", 1)[-1]),
            ("Parts on sheet", str(len(parts))),
            ("Status", info.get("Workflow status") or "-"),
            ("Last modified", (info.get("Modified") or "")[:16].replace("T", " ") or "-")]
    y = .895
    for k, v in rows:
        fig.text(.03, y, k, fontsize=11, color="#555555")
        fig.text(.17, y, v, fontsize=11, weight="bold")
        y -= .0215
    fig.text(.45, .895, "Parts on this sheet (qty per sheet)", fontsize=12, weight="bold")
    items = sorted(cnt.items())
    per = 8
    ncol = max(1, -(-len(items) // per))
    cw = min(.2, .53 / ncol)
    for i, (k, v) in enumerate(items):
        col, row = i // per, i % per
        yy = .895 - (row + 1) * .0215
        fig.patches.append(plt.Rectangle((.45 + col * cw, yy + .0015), .011, .0145,
                                         transform=fig.transFigure, fc=cm[k], ec="none"))
        fig.text(.466 + col * cw, yy, "%s  x%d" % (k, v), fontsize=11, va="bottom")
    if warns:
        uw = sorted(set(warns))
        shown = ", ".join(uw[:6]) + (" ..." if len(uw) > 6 else "")
        fig.text(.03, .690, "WARNING: %d lead-in%s outside the sheet (circled in red) - %s" % (
            len(warns), "s" if len(warns) > 1 else "", shown), fontsize=18, weight="bold", color="#d00000",
            bbox=dict(boxstyle="square,pad=0.3", fc="#ffeaea", ec="#d00000", lw=1.5))
    pdf.savefig(fig)
    plt.close(fig)
    return warns


# ------------------------------------------------------------------ job report --
LOW_UTIL = 40.0
RT = "{http://www.radan.com/ns/project}"
GREEN, RED, AMBER = "#1a7f37", "#d00000", "#b35900"


def read_rpd(path):
    root = ET.parse(path).getroot()

    def tx(e, n):
        c = e.find(RT + n)
        return (c.text or "").strip() if c is not None and c.text else ""

    job = tx(root, "JobName") or os.path.splitext(os.path.basename(path))[0]
    parts = {}
    for p in root.iter(RT + "Part"):
        sym = tx(p, "Symbol").replace("\\", "/").rstrip("/").split("/")
        name = re.sub(r"\.sym$", "", sym[-1], flags=re.I)
        d = parts.setdefault(name, {"name": name, "job": sym[-2] if len(sym) > 1 else "", "req": 0,
                                    "made": 0, "mat": tx(p, "Material"), "th": tx(p, "Thickness")})
        d["req"] += int(fnum(tx(p, "Number")))
        d["made"] += int(fnum(tx(p, "Made")))
    sheets = []
    for s in root.iter(RT + "Sheet"):
        sheets.append({"mat": tx(s, "Material"), "th": tx(s, "Thickness"), "x": tx(s, "SheetX"),
                       "y": tx(s, "SheetY"), "avail": int(fnum(tx(s, "NumAvailable"))),
                       "used": int(fnum(tx(s, "Used")))})
    nests = [tx(n, "FileName") for n in root.iter(RT + "Nest") if tx(n, "FileName")]
    return {"job": job, "parts": parts, "sheets": sheets, "nests": nests}


def sheet_bounds(info, sheet):
    xs, ys = [], []
    for x, y, dx, dy in sheet:
        xs += [x, x + dx]
        ys += [y, y + dy]
    if not xs:
        xs, ys = [0, fnum(info.get("Sheet X"), 96)], [0, fnum(info.get("Sheet Y"), 48)]
    return min(xs), max(xs), min(ys), max(ys)


def lead_warns(info, sheet, parts):
    x0, x1, y0, y1 = sheet_bounds(info, sheet)
    out = []
    for p in parts:
        for ei in lead_ins(p["ents"]):
            t, a, b, nn, _big = p["ents"][ei]
            if t != "O":
                continue
            x, y, dx, dy = nn[:4]
            if any(px < x0 - 0.001 or px > x1 + 0.001 or py < y0 - 0.001 or py > y1 + 0.001
                   for px, py in ((x, y), (x + dx, y + dy))):
                out.append(p["name"])
    return out


def _lst(names, n=4):
    return ", ".join(names[:n]) + (" ..." if len(names) > n else "")


def _size(x, y):
    return "%g x %g" % (fnum(x), fnum(y))


def job_analysis(rpd, items):
    rp = rpd["parts"]
    nested = collections.Counter()
    for it in items:
        for p in it["parts"]:
            nested[base_name(p["name"])] += it["ns"]
    checks = []
    total = sum(v["req"] for v in rp.values())
    bad = ["%s (required %d, made %d)" % (n, v["req"], v["made"]) for n, v in rp.items() if v["made"] != v["req"]]
    checks.append((False, "Project: %d part%s not made as required - %s" % (len(bad), "" if len(bad) == 1 else "s", _lst(bad)))
                  if bad else (True, "Project: all %d parts made as required (%d of %d pieces)" % (len(rp), total, total)))
    bad = ["%s (required %d, on drawings %d)" % (n, v["req"], nested.get(n, 0))
           for n, v in rp.items() if nested.get(n, 0) != v["req"]]
    bad += ["%s (on drawings, not in project)" % n for n in nested if n not in rp]
    checks.append((False, "Nest drawings: %d part count%s differ from the project - %s" % (len(bad), "" if len(bad) == 1 else "s", _lst(bad)))
                  if bad else (True, "Nest drawings: every part count matches the project (sheets x parts per sheet)"))
    orig = {n.lower(): n for n in rpd["nests"]}
    rpd_files = set(orig)
    got = {it["key"] for it in items}
    missing, extra = sorted(rpd_files - got), sorted(got - rpd_files)
    if missing:
        checks.append((False, "Nests: %d in the project have no .drg file given - %s" % (len(missing), _lst([orig[m] for m in missing]))))
    elif extra:
        checks.append((False, "Nests: %d .drg file%s not in the project - %s" % (len(extra), "" if len(extra) == 1 else "s", _lst(extra))))
    else:
        checks.append((True, "Nests: the project lists %d and all %d .drg files were found (%s)" % (
            len(rpd_files), len(items), ", ".join(it["short"] for it in items))))
    bad, limit = [], []
    for s in rpd["sheets"]:
        if s["used"] > 0 and s["avail"] < 9999:
            lab = "%s x %s %s" % (_size(s["x"], s["y"]), s["th"], s["mat"])
            if s["used"] > s["avail"]:
                bad.append("%s: used %d of %d" % (lab, s["used"], s["avail"]))
            elif s["used"] == s["avail"]:
                limit.append("%s x %s: %d of %d used" % (_size(s["x"], s["y"]), s["th"], s["used"], s["avail"]))
    dused = collections.Counter()
    for it in items:
        dused[(it["info"].get("Material"), round(fnum(it["info"].get("Thickness")), 4),
               _size(it["info"].get("Sheet X"), it["info"].get("Sheet Y")))] += it["ns"]
    rused = collections.Counter()
    for s in rpd["sheets"]:
        if s["used"] > 0:
            rused[(s["mat"], round(fnum(s["th"]), 4), _size(s["x"], s["y"]))] += s["used"]
    for k in sorted(set(dused) | set(rused), key=str):
        if dused[k] != rused[k]:
            bad.append("%s x %s %s: drawings use %d sheet(s), project says %d" % (k[2], k[1], k[0], dused[k], rused[k]))
    checks.append((False, "Sheet stock: %s" % _lst(bad)) if bad else
                  (True, "Sheet stock: none used beyond what is available" + (" (%s)" % _lst(limit) if limit else "")))
    bad = []
    for it in items:
        for p in it["parts"]:
            r = rp.get(base_name(p["name"]))
            if r and (r["mat"] != it["info"].get("Material") or abs(fnum(r["th"]) - fnum(it["info"].get("Thickness"))) > 1e-6):
                bad.append("%s on %s" % (r["name"], it["short"]))
    bad = sorted(set(bad))
    checks.append((False, "Material and thickness differ from the parts on: %s" % _lst(bad)) if bad else
                  (True, "Material and thickness on every nest match the parts on it"))
    wn = ["%s (%d)" % (it["short"], len(it["warns"])) for it in items if it["warns"]]
    checks.append((False, "Lead-ins outside the sheet: %s" % _lst(wn)) if wn else (True, "Lead-ins: none outside the sheet"))
    low = ["%s %.1f%%" % (it["short"], it["util"]) for it in items if it["util"] < LOW_UTIL]
    if low:
        checks.append((None, "Low utilization (under %d%%): %s" % (LOW_UTIL, ", ".join(low))))
    nc = [it["short"] for it in items if not it["ct"]]
    if nc:
        checks.append((None, "No cut time in the file for: %s" % ", ".join(nc)))
    return checks, nested


class _Pg:
    def __init__(self, pdf, job):
        self.pdf, self.job, self.n, self.fig = pdf, job, 0, None
        self.new()

    def new(self):
        if self.fig is not None:
            self.pdf.savefig(self.fig)
            plt.close(self.fig)
        self.fig = plt.figure(figsize=(8.5, 11))
        self.n += 1
        if self.n > 1:
            self.fig.text(.06, .962, "Job %s (continued)" % self.job, fontsize=12, weight="bold")
            self.y = .93
        else:
            self.y = .962

    def t(self, x, y, s, **k):
        self.fig.text(x, y, s, **k)

    def need(self, h):
        if self.y - h < .04:
            self.new()

    def close(self):
        self.pdf.savefig(self.fig)
        plt.close(self.fig)


def job_report(pdf, rpd, items, checks, nested):
    job = rpd["job"]
    mats = {it["info"].get("Material") for it in items} | {v["mat"] for v in rpd["parts"].values()}
    show_mat = len(mats) > 1
    jobs = {v["job"] for v in rpd["parts"].values() if v["job"]}
    show_job = len(jobs) > 1
    rp = rpd["parts"]
    pieces = sum(v["req"] for v in rp.values())
    tot_ct = sum(it["ct"] for it in items)
    tot_sh = sum(it["ns"] for it in items)
    machine = next(((it["info"].get("Machine") or "").split(": ", 1)[-1] for it in items if it["info"].get("Machine")), "")
    pg = _Pg(pdf, job)
    pg.t(.06, .962, "Job " + job, fontsize=17, weight="bold")
    pg.t(.06, .942, "Radan Job Report", fontsize=11, color="#555555")
    matline = "%d materials" % len(mats) if show_mat else (next(iter(mats)) if mats else "-")
    pg.t(.06, .918, "%s   |   %d parts, %d pieces   |   %d nests, %d sheets" % (matline, len(rp), pieces, len(items), tot_sh), fontsize=9)
    if tot_ct:
        pg.t(.06, .902, "Cut time %.0f min (%dh %02dm)%s" % (tot_ct, tot_ct // 60, round(tot_ct % 60),
                                                              "   |   " + machine if machine else ""), fontsize=9)
    pg.y = .872
    pg.t(.06, pg.y, "Checks", fontsize=11, weight="bold")
    pg.y -= .022
    for ok, txt in checks:
        sym, col = ("OK", GREEN) if ok else (("NOTE", AMBER) if ok is None else ("FAIL", RED))
        for i, ln in enumerate(textwrap.wrap(txt, 92)):
            pg.need(.0165)
            if i == 0:
                pg.t(.06, pg.y, sym, fontsize=8.5, weight="bold", color=col)
            pg.t(.115, pg.y, ln, fontsize=8.5, color=(RED if ok is False else "k"))
            pg.y -= .0165
    # ---- nests
    pg.y -= .012
    pg.need(.08)
    pg.t(.06, pg.y, "Nests", fontsize=11, weight="bold")
    pg.y -= .021
    if show_mat:
        hdr, xs = ["Nest", "Material", "Thick.", "Sheet (in)", "Sheets", "Util.", "Cut time", "Weight"], [.06, .12, .30, .38, .48, .56, .66, .80]
    else:
        hdr, xs = ["Nest", "Sheet (in)", "Thick.", "Sheets", "Parts", "Util.", "Cut time", "Weight"], [.06, .14, .30, .40, .50, .60, .71, .85]
    for x, h in zip(xs, hdr):
        pg.t(x, pg.y, h, fontsize=8, color="#555555", weight="bold")
    ui = 5
    for it in items:
        pg.need(.0165)
        pg.y -= .0165
        i = it["info"]
        size = _size(i.get("Sheet X"), i.get("Sheet Y"))
        if show_mat:
            vals = [it["short"], i.get("Material") or "", i.get("Thickness") or "", size, str(it["ns"]), "%.1f%%" % it["util"],
                    ("%.2f min" % it["ct"]) if it["ct"] else "-", "%.0f lb" % it["wt"]]
        else:
            vals = [it["short"], size, i.get("Thickness") or "", str(it["ns"]), str(len(it["parts"])), "%.1f%%" % it["util"],
                    ("%.2f min" % it["ct"]) if it["ct"] else "-", "%.0f lb" % it["wt"]]
        for k, (x, v) in enumerate(zip(xs, vals)):
            pg.t(x, pg.y, v, fontsize=8.5, weight="bold" if k in (0, ui) else "normal",
                 color=(AMBER if (k == ui and it["util"] < LOW_UTIL) else "k"))
    pg.need(.03)
    pg.y -= .0185
    pg.t(.06, pg.y, "Total", fontsize=8.5, weight="bold")
    pg.t(xs[4] if show_mat else xs[3], pg.y, str(tot_sh), fontsize=8.5, weight="bold")
    pg.t(xs[6], pg.y, ("%.2f min" % tot_ct) if tot_ct else "-", fontsize=8.5, weight="bold")
    pg.t(xs[7], pg.y, "%.0f lb" % sum(it["wt"] for it in items), fontsize=8.5, weight="bold")
    pg.t(.06, pg.y - .0135, "Cut time and weight are for all sheets of the nest.", fontsize=7, color="#777777")
    pg.y -= .032
    # ---- material order
    pg.need(.09)
    pg.t(.06, pg.y, "Material order", fontsize=11, weight="bold")
    pg.y -= .021
    mx = [.06, .30, .44, .58, .70, .80]
    for x, h in zip(mx, ["Material", "Thick.", "Sheet (in)", "Sheets", "Avail.", "Weight"]):
        pg.t(x, pg.y, h, fontsize=8, color="#555555", weight="bold")
    order = collections.OrderedDict()
    for it in items:
        i = it["info"]
        k = (i.get("Material") or "", i.get("Thickness") or "", _size(i.get("Sheet X"), i.get("Sheet Y")))
        d = order.setdefault(k, [0, 0.0])
        d[0] += it["ns"]
        d[1] += it["wt"]
    last = None
    for k in sorted(order, key=lambda k: (k[0], fnum(k[1]), k[2])):
        pg.need(.0165)
        pg.y -= .0165
        av = "any"
        for s in rpd["sheets"]:
            if s["mat"] == k[0] and abs(fnum(s["th"]) - fnum(k[1])) < 1e-6 and _size(s["x"], s["y"]) == k[2] and s["avail"] < 9999:
                av = str(s["avail"])
        vals = [k[0] if k[0] != last else "", k[1], k[2], str(order[k][0]), av, "%.0f lb" % order[k][1]]
        last = k[0]
        for j, (x, v) in enumerate(zip(mx, vals)):
            pg.t(x, pg.y, v, fontsize=8.5, weight="bold" if j in (0, 3) else "normal")
    pg.y -= .022

    def group(title, keyf, label):
        pg.need(.09)
        pg.t(.06, pg.y, title, fontsize=11, weight="bold")
        pg.y -= .021
        gx = [.06, .30, .44, .60, .76]
        heads = [label, "Parts", "Pieces"] + (["Cut time", "Weight"] if keyf is _by_mat else [])
        for x, h in zip(gx, heads):
            pg.t(x, pg.y, h, fontsize=8, color="#555555", weight="bold")
        keys = sorted({keyf(v) for v in rp.values()})
        for kk in keys:
            ps = [v for v in rp.values() if keyf(v) == kk]
            nm = {v["name"] for v in ps}
            ct = wt = 0.0
            for it in items:
                if keyf is _by_mat:
                    if it["info"].get("Material") == kk:
                        ct += it["ct"]
                        wt += it["wt"]
            pg.need(.0165)
            pg.y -= .0165
            vals = [kk, str(len(ps)), str(sum(v["req"] for v in ps)),
                    ("%.1f min" % ct) if keyf is _by_mat and ct else "", ("%.0f lb" % wt) if keyf is _by_mat and wt else ""]
            for j, (x, v) in enumerate(zip(gx, vals[:len(heads)])):
                pg.t(x, pg.y, v, fontsize=8.5, weight="bold" if j == 0 else "normal")
        pg.y -= .022

    def _by_mat(v):
        return v["mat"]

    def _by_job(v):
        return v["job"]
    if show_mat:
        group("By material", _by_mat, "Material")
    if show_job:
        group("By job", _by_job, "Job")
    # ---- parts
    ps = sorted(rp.values(), key=lambda v: (v["job"], v["name"]))
    ncol = 1 if show_mat else 2
    pg.need(.1)
    pg.t(.06, pg.y, "Parts: required vs nested", fontsize=11, weight="bold")
    pg.y -= .021
    i = 0
    first = True
    while i < len(ps):
        cap = int((pg.y - .04 - .018) / .0148)
        if cap < 4:
            pg.new()
            continue
        chunk = ps[i:i + cap * ncol]
        half = (len(chunk) + ncol - 1) // ncol
        cols = [chunk[c * half:(c + 1) * half] for c in range(ncol)]
        for c, rows in enumerate(cols):
            if not rows:
                continue
            x = .06 + c * .46
            yy = pg.y
            if show_mat:
                offs, hs = [0, .18, .30, .48, .56, .64, .74], ["Part", "Job", "Material", "Thick.", "Req.", "Nested", ""]
            else:
                offs, hs = [0, .19, .28, .35, .40], ["Part", "Job", "Req.", "Nested", ""]
            for xo, h in zip(offs, hs):
                pg.t(x + xo, yy, h, fontsize=8, color="#555555", weight="bold")
            for v in rows:
                yy -= .0148
                n = nested.get(v["name"], 0)
                ok = n == v["req"]
                vals = ([v["name"], v["job"], v["mat"], v["th"], str(v["req"]), str(n)] if show_mat
                        else [v["name"], v["job"], str(v["req"]), str(n)])
                for j, (xo, s) in enumerate(zip(offs, vals)):
                    pg.t(x + xo, yy, s, fontsize=8, weight="bold" if j == len(vals) - 1 else "normal")
                pg.t(x + offs[len(vals)], yy, "OK" if ok else ("SHORT" if n < v["req"] else "OVER"), fontsize=8, weight="bold", color=GREEN if ok else RED)
        i += len(chunk)
        pg.y -= (half + 1) * .0148
        if i < len(ps):
            pg.new()
    pg.t(.06, .02, "Nest pages follow.", fontsize=8, color="#555555")
    pg.close()
    return checks


def natural(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def make_report(paths, out_pdf):
    """Returns (nests, notes, checks, job). With an .rpd the PDF starts with the job page."""
    items, notes = [], []
    rpd = None
    for p in paths:
        fb = os.path.splitext(os.path.basename(p))[0]
        if p.lower().endswith(".rpd"):
            try:
                if rpd is not None:
                    notes.append("%s: a second .rpd was given - only the first is used." % os.path.basename(p))
                else:
                    rpd = read_rpd(p)
            except Exception as e:  # noqa: BLE001
                notes.append("%s: could not read the project file (%s)" % (os.path.basename(p), e))
            continue
        try:
            info, sheet, parts = read_drg(p)
        except Exception as e:  # noqa: BLE001
            notes.append("%s: could not read (%s)" % (os.path.basename(p), e))
            continue
        name = info.get("File name") or fb
        if not parts:
            notes.append("%s: no parts on this nest - skipped." % name)
            continue
        if (info.get("Drawing units") or "in").lower() not in ("in", "inch", "inches"):
            notes.append("%s: drawing units are %s, not inches - sizes on the page may be mislabeled." % (
                name, info.get("Drawing units")))
        ns = int(fnum(info.get("Number of sheets"), 1)) or 1
        ct = fnum(info.get("Cycle time"))
        items.append({"name": name, "short": name.split(" ")[0], "key": (name + ".drg").lower(), "info": info,
                      "sheet": sheet, "parts": parts, "fb": fb, "ns": ns, "ct": ct * ns,
                      "wt": fnum(info.get("Sheet weight ")) * ns, "util": fnum(info.get("Sheet utilisation")),
                      "warns": lead_warns(info, sheet, parts)})
    if not items:
        raise ValueError("No nests with parts were found in the files.")
    items.sort(key=lambda it: natural(it["name"]))
    os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
    checks, nests = [], []
    with PdfPages(out_pdf) as pdf:
        if rpd is not None:
            checks, nested = job_analysis(rpd, items)
            job_report(pdf, rpd, items, checks, nested)
        for it in items:
            w = draw_page(pdf, it["info"], it["sheet"], it["parts"], it["fb"])
            nests.append({"name": it["name"], "parts": len(it["parts"]), "sheets": it["ns"],
                          "util": it["info"].get("Sheet utilisation") or "", "cycle": fnum(it["info"].get("Cycle time")),
                          "total": round(it["ct"], 2), "outside": len(w)})
            if w:
                notes.append("WARNING %s: %d lead-in%s outside the sheet (%s)." % (
                    it["name"], len(w), "s" if len(w) > 1 else "", ", ".join(sorted(set(w))[:6])))
    return nests, notes, [{"ok": c[0], "text": c[1]} for c in checks], (rpd["job"] if rpd else "")


def job_name(names):
    """Common text after the nest number, e.g. '8156-01 & 8156-02'."""
    rests = {n.partition(" ")[2] for n in names}
    return rests.pop() if len(rests) == 1 and rests != {""} else ""


def pdf_name(nests, job=""):
    if job:
        s = "Job Report " + job
    else:
        s = ("Nests " + job_name([n["name"] for n in nests])).strip()
    return re.sub(r'[\\/:*?"<>|]+', "_", s) + ".pdf"


def cli_main(argv):
    out, files, i = None, [], 0
    while i < len(argv):
        if argv[i] in ("-o", "--output") and i + 1 < len(argv):
            out = argv[i + 1]
            i += 2
        else:
            files.append(argv[i])
            i += 1
    if not files:
        print("No .drg or .rpd files given.")
        return 1
    out = out or os.path.join(os.path.dirname(os.path.abspath(files[0])), "Job Report.pdf")
    nests, notes, checks, job = make_report(files, out)
    for c in checks:
        print("%s  %s" % ({True: "OK  ", None: "NOTE", False: "FAIL"}[c["ok"]], c["text"]))
    for n in nests:
        print("%s  %d parts  %s sheet(s)  cut %.2f min%s" % (n["name"], n["parts"], n["sheets"], n["total"],
              "  ** %d LEAD-IN(S) OUTSIDE SHEET **" % n["outside"] if n["outside"] else ""))
    for n in notes:
        print("Note:", n)
    print("Wrote", out)
    return 0


# --------------------------------------------------------------------- web --
PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Radan Job Report</title>
<style>
:root{--bg:#0f1419;--card:#1a212b;--ink:#e8edf2;--mut:#8b98a8;--line:#2c3745;--acc:#e8590c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 "Segoe UI",system-ui,sans-serif}
main{max-width:900px;margin:0 auto;padding:24px 16px 60px}h1{font-size:24px;margin:0 0 2px}.sub{color:var(--mut);margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:14px}
#drop{border:2px dashed var(--line);border-radius:12px;padding:40px 16px;text-align:center;color:var(--mut);cursor:pointer}
#drop.over{border-color:var(--acc);color:var(--ink)}
button,a.b{background:var(--acc);color:#fff;border:0;border-radius:8px;padding:8px 16px;font:600 14px inherit;font-family:inherit;cursor:pointer;text-decoration:none;display:inline-block}
a.l{color:var(--acc)}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:6px 10px;border-bottom:1px solid var(--line)}
pre{white-space:pre-wrap;font:13px/1.5 Consolas,monospace;color:var(--mut);margin:0}.mut{color:var(--mut)}
</style></head><body><main>
<h1>Radan Job Report</h1><p class="sub">Drop the RADAN project file (.rpd) and the nest files (.drg) of a job. You get one PDF: a job page that checks the nests against the project, then a page per nest with the drawing, cut time, weight and part list.</p>
<div class="card"><div id="drop">Drop the .rpd and .drg files here, or click to choose them<input id="f" type="file" multiple accept=".drg,.rpd" style="display:none"></div></div>
<div class="card" id="out" style="display:none"></div>
<p class="mut">Drop the .rpd and the nests together, or one after the other from different folders: they are kept (and the report is made again with everything) until you press Start over. Without an .rpd you still get the nest pages. Nests with no parts are skipped. Cut times come from RADAN, so a nest that was never time-estimated shows a dash.</p>
</main><script>
const $=s=>document.getElementById(s),esc=x=>String(x).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const d=$('drop'),f=$('f');
d.onclick=()=>f.click();f.onchange=()=>f.files.length&&go([...f.files]);
d.ondragover=e=>{e.preventDefault();d.classList.add('over')};d.ondragleave=()=>d.classList.remove('over');
d.ondrop=e=>{e.preventDefault();d.classList.remove('over');e.dataTransfer.files.length&&go([...e.dataTransfer.files])};
const held=new Map();
function heldLine(){
  const all=[...held.values()],r=all.filter(x=>/\.rpd$/i.test(x.name)).length,n=all.length-r;
  return '<p class="mut" style="margin:0 0 10px">Held for the report: <b>'+(r?'the project (.rpd)':'no project (.rpd) yet')+'</b> and <b>'+n+' nest'+(n==1?'':'s')+'</b>. Drop more files to add to them. &nbsp; <button onclick="startOver()">Start over</button></p>';}
function startOver(){held.clear();$('out').style.display='none';$('out').innerHTML='';f.value='';}
async function go(files){
  const o=$('out');o.style.display='block';
  files=files.filter(x=>/\.(drg|rpd)$/i.test(x.name));
  if(!files.length){o.innerHTML='Those are not .drg or .rpd files.';return;}
  for(const x of files){
    if(/\.rpd$/i.test(x.name))for(const [k,v] of [...held])if(/\.rpd$/i.test(k))held.delete(k);
    held.set(x.name,x);}
  if(![...held.keys()].some(k=>/\.drg$/i.test(k))){
    o.innerHTML=heldLine()+'<p>The project is loaded. Now drop the .drg nest files, from any folder.</p>';f.value='';return;}
  const send=[...held.values()];
  o.innerHTML=heldLine()+'Reading '+send.length+' file'+(send.length==1?'':'s')+' and drawing the nests ... this can take a minute.';
  try{
    const sid=Date.now()%1000000000;
    for(const x of send){await fetch('/api/add?sid='+sid+'&name='+encodeURIComponent(x.name),{method:'POST',body:x});}
    const r=await fetch('/api/make?sid='+sid,{method:'POST'});const j=await r.json();
    if(!j.ok){o.innerHTML=heldLine()+'<b>Could not make the report.</b><pre>'+esc(j.message||'')+'</pre>';return;}
    let h=heldLine()+'<b>'+(j.job?'Job '+esc(j.job)+': ':'')+j.nests.length+' nest'+(j.nests.length==1?'':'s')+' in the PDF</b> &nbsp; <a class="b" href="/dl/'+j.run+'/'+encodeURIComponent(j.file)+'">Download PDF</a> &nbsp; <button onclick="openFolder('+j.run+')">Open folder</button>';
    if(j.checks&&j.checks.length)h+='<div style="margin:10px 0 4px">'+j.checks.map(c=>'<div style="color:'+(c.ok===false?'#ff5252':c.ok===null?'#f0a030':'#4cc26a')+'"><b>'+(c.ok===false?'FAIL':c.ok===null?'NOTE':'OK')+'</b> &nbsp;'+esc(c.text)+'</div>').join('')+'</div>';
    const bad=j.nests.filter(n=>n.outside);if(bad.length)h+='<p style="color:#ff5252;font-weight:800;font-size:19px">WARNING: lead-ins outside the sheet on '+bad.map(n=>esc(n.name)).join(', ')+'. They are circled in red in the PDF.</p>';
    h+='<p class="mut">Saved in: '+esc(j.folder)+'</p><table><tr><th>Nest</th><th>Parts</th><th>Sheets</th><th>Utilization</th><th>Cut time (all sheets)</th><th>Lead-ins outside sheet</th></tr>'+
      j.nests.map(n=>'<tr><td>'+esc(n.name)+'</td><td>'+n.parts+'</td><td>'+n.sheets+'</td><td>'+esc(n.util)+(n.util?' %':'')+'</td><td>'+(n.cycle?n.total+' min':'-')+'</td><td'+(n.outside?' style="color:#ff5252;font-weight:700"':'')+'>'+(n.outside?'WARNING: '+n.outside:'none')+'</td></tr>').join('')+'</table>';
    if(j.notes.length)h+='<p class="mut">Notes</p><pre>'+esc(j.notes.join('\n'))+'</pre>';
    o.innerHTML=h;
  }catch(e){o.innerHTML='Something went wrong: '+esc(e);}
  f.value='';}
function openFolder(r){fetch('/api/open/'+r,{method:'POST'});}
</script></body></html>'''

RUNS = {}
SESS = {}


def main():
    import json
    import shutil
    import socket  # noqa: F401
    import subprocess
    import tempfile
    import threading
    import time
    import urllib.parse
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    argv = sys.argv[1:]
    if argv:
        return cli_main(argv)

    root = os.path.join(os.path.expanduser("~"), "Documents", "Fuse Tools", "Nest Report")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json", extra=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            p = urllib.parse.urlparse(self.path).path
            if p in ("/", "/index.html"):
                self._send(200, PAGE, "text/html; charset=utf-8")
                return
            parts = p.strip("/").split("/")
            if parts[0] == "dl" and len(parts) == 3 and parts[1].isdigit() and int(parts[1]) in RUNS:
                name = os.path.basename(urllib.parse.unquote(parts[2]))
                fp = os.path.join(RUNS[int(parts[1])], name)
                if os.path.isfile(fp):
                    with open(fp, "rb") as fh:
                        self._send(200, fh.read(), "application/pdf",
                                   {"Content-Disposition": 'attachment; filename="%s"' % name})
                    return
            self._send(404, b"")

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            parts = u.path.strip("/").split("/")
            if u.path == "/api/add":
                try:
                    sid = q.get("sid", ["0"])[0]
                    name = os.path.basename(q.get("name", ["nest.drg"])[0])
                    n = int(self.headers.get("Content-Length", "0"))
                    data = self.rfile.read(n)
                    d = SESS.setdefault(sid, tempfile.mkdtemp(prefix="fuse_nest_"))
                    with open(os.path.join(d, name), "wb") as fh:
                        fh.write(data)
                    self._send(200, b"{}")
                except Exception as e:  # noqa: BLE001
                    self._send(200, json.dumps({"ok": False, "message": str(e)}))
                return
            if u.path == "/api/make":
                sid = q.get("sid", ["0"])[0]
                d = SESS.pop(sid, None)
                try:
                    if not d:
                        raise ValueError("No files were received.")
                    files = [os.path.join(d, x) for x in os.listdir(d)]
                    tmp_pdf = os.path.join(d, "_out.pdf")
                    nests, notes, checks, job = make_report(files, tmp_pdf)
                    run = int(time.time() * 1000) % 10**9
                    os.makedirs(root, exist_ok=True)
                    fn = pdf_name(nests, job)
                    shutil.copyfile(tmp_pdf, os.path.join(root, fn))
                    RUNS[run] = root
                    self._send(200, json.dumps({"ok": True, "run": run, "folder": root, "file": fn,
                                                "nests": nests, "notes": notes, "checks": checks, "job": job}))
                except Exception as e:  # noqa: BLE001
                    self._send(200, json.dumps({"ok": False, "message": str(e)}))
                finally:
                    if d:
                        shutil.rmtree(d, ignore_errors=True)
                return
            if len(parts) == 3 and parts[:2] == ["api", "open"] and parts[2].isdigit() and int(parts[2]) in RUNS:
                try:
                    if os.name == "nt":
                        os.startfile(RUNS[int(parts[2])])  # noqa: S606
                    elif sys.platform == "darwin":
                        subprocess.Popen(["open", RUNS[int(parts[2])]])
                    else:
                        subprocess.Popen(["xdg-open", RUNS[int(parts[2])]])
                except Exception:  # noqa: BLE001
                    pass
                self._send(200, b"{}")
                return
            self._send(404, b"")

    srv = None
    for port in range(8780, 8880):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if srv is None:
        raise RuntimeError("No free port found")
    url = "http://127.0.0.1:%d/" % port
    print(TITLE + " running at " + url, flush=True)
    threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
