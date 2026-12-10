#!/usr/bin/env python3
"""
bom_cutsheets.py - BOM / cut list  ->  nested saw-cut sheets (PDF + PNG) and Excel cut list.

Input (one file):
  .pdf              BOM parts-list drawing. Read by Claude (needs an Anthropic API key).
  .xlsx / .xls      Cut-list workbook. Every tab is read (no API key needed). Tabs may be this
                    tool's own layout (N / M / K / LT / RT / S rows, then "P" rows of
                    length / qty / label) or any table with a Length column and a Qty column.
  .csv              Same as one workbook tab.
  .json             A saved extraction (see --save-extraction) - re-run without calling the API.

Output (written to --out, default: current folder):
  <job>_cut_sheets.pdf        landscape cut sheets, one diagram per unique cutting layout
  <job>_cut_sheets.png        same pages as images (_page1.png, _page2.png ... if several)
  <job>_cut_list.xlsx         one tab per material shape + OTHER COMPONENTS + NEEDS REVIEW tabs

Examples:
  python bom_cutsheets.py A1068_BOM.pdf --qty 5
  python bom_cutsheets.py cut_list.xlsx --formats pdf,png
  python bom_cutsheets.py job.pdf --stock 288 --override "Alum:S=300,K=0.125"

Install:
  pip install reportlab pillow openpyxl xlrd anthropic
  (xlrd is only needed for old .xls files, anthropic only for PDF input.)
  For PDF input set ANTHROPIC_API_KEY (or use --api-key).
"""
import argparse
import base64
import csv
import io
import json
import os
import re
import sys
from datetime import datetime

DEFAULTS = {"K": 0.093, "LT": 0.125, "RT": 0.125, "S": 240.0}
DEFAULT_MODEL = "claude-sonnet-4-6"

# --------------------------------------------------------------------------
# Shape parsing (same rules as the web tool)
# --------------------------------------------------------------------------

SHAPE_KEYWORDS = ["ANGLE", "GRATING", "REBAR", "THREADED ROD", "TGP ROD", "ROD", "CHANNEL", "SQ BAR", "SQ TUBE",
                  "REC TUBE", "RND TUBE", "TUBE", "PIPE", "RND BAR", "W-BEAM", "BEAM", "FLAT BAR", "PL"]
NUM_RE = re.compile(r"\d+\s+\d+/\d+|\d+(?:\.\d+)?(?:/\d+)?")
# mixed numbers written 1-1/2 (round bar / tube / TGP rod sizes)
NUM_MIX_RE = re.compile(r"\d+-\d+/\d+|\d+\s+\d+/\d+|\d+(?:\.\d+)?(?:/\d+)?")


def frac_to_float(tok):
    tok = tok.strip()
    if re.fullmatch(r"\d+\s+\d+/\d+", tok):
        whole, frac = tok.split()
        n, d = frac.split("/")
        return float(whole) + float(n) / float(d)
    if "/" in tok:
        n, d = tok.split("/")
        return float(n) / float(d)
    return float(tok)


def fmt(v):
    """45.0 -> '45', 21.5 -> '21.5', 0.093 -> '0.093'"""
    if isinstance(v, str):
        return v
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s or "0"


def dimension_portion(material):
    return re.split(r",?\s*(?:steel|aluminum|stainless)", material, flags=re.I)[0]


def alloy_portion(material):
    m = re.search(r"(steel|aluminum|stainless)", material, flags=re.I)
    if not m:
        return None
    return re.sub(r"\s+", " ", material[m.start():].replace(",", " ")).strip()


def alloy_tag(alloy):
    if not alloy:
        return ""
    a = re.sub(r"^Aluminum\b", "Alum", alloy, flags=re.I)
    a = re.sub(r"^Stainless Steel\b", "SS", a, flags=re.I)
    return " - " + a


def alloy_material_label(base, alloy):
    if not alloy:
        return base
    if re.search("aluminum", alloy, re.I):
        return f"Aluminum {base}"
    if re.search("stainless", alloy, re.I):
        return f"Stainless {base}"
    if re.search("steel", alloy, re.I):
        return f"Carbon {base}"
    return f"{alloy} {base}"


def _thickness_and_sizes(dims):
    nums = NUM_RE.findall(dims)
    if not nums:
        return None
    vals = [(t, frac_to_float(t)) for t in nums]
    th = vals[0]
    for v in vals[1:]:                      # same tie-break as the web tool's reduce()
        th = th if th[1] < v[1] else v
    th_idx = vals.index(th)
    sizes = sorted((v for i, v in enumerate(vals) if i != th_idx), key=lambda v: v[1])
    return th[0], [s[0] for s in sizes]


def canonicalize(material):
    """material text -> {'kw','name','M'} or None if not a recognised cut shape."""
    # some drawings print the shape name with no space (FLATBAR) or abbreviated (FB)
    material = re.sub(r"^\s*(?:FLAT\s?BAR|FB)(?=[\s,])", "FLAT BAR", material, flags=re.I)
    # the text layer can run words together: RNDBAR, RNDTUBE, TGPROD
    material = re.sub(r"^\s*RND\s?BAR(?=[\s,])", "RND BAR", material, flags=re.I)
    material = re.sub(r"^\s*RND\s?TUBE(?=[\s,])", "RND TUBE", material, flags=re.I)
    material = re.sub(r"^\s*TGP\s?ROD(?=[\s,])", "TGP ROD", material, flags=re.I)
    material = re.sub(r"^\s*SQ\s?BAR(?=[\s,])", "SQ BAR", material, flags=re.I)
    # size printed first:  1/2" SQ BAR, Steel  ->  SQ BAR, 1/2", Steel
    material = re.sub(r'^\s*([\d./ -]+?)\s*["\u201d]\s*SQ\s?BAR\b[\s,]*', r'SQ BAR, \1", ', material, flags=re.I)
    material = re.sub(r"^\s*W\s?[- ]?\s?BEAM(?=[\s,])", "W-BEAM", material, flags=re.I)
    upper = material.upper()
    kw = next((k for k in SHAPE_KEYWORDS if upper.startswith(k)), None)
    if not kw:
        return None
    dims = dimension_portion(material)
    alloy = alloy_portion(material)
    tag = alloy_tag(alloy)

    if kw in ("ANGLE", "PL", "SQ TUBE", "FLAT BAR"):
        ts = _thickness_and_sizes(dims)
        if not ts:
            return None
        label = {"ANGLE": "Angle", "PL": "Plate", "SQ TUBE": "Sq Tube", "FLAT BAR": "Flat Bar"}[kw]
        gauge = re.search(r"(\d+)\s*Ga", dims, flags=re.I)
        if gauge:                                   # 1.5" x 14Ga: keep the gauge, do not read 14 as inches
            sz = NUM_RE.findall(re.sub(r"\d+\s*Ga\.?", " ", dims, flags=re.I))
            return {"kw": kw, "name": f"{label} " + " x ".join(sz) + f" x {gauge.group(1)}Ga" + tag,
                    "M": alloy_material_label(label, alloy)}
        th, sizes = ts
        if kw == "SQ TUBE" and re.search(r"wall", dims, flags=re.I):   # 3"x1/4"Wall
            return {"kw": kw, "name": f"{label} " + " x ".join(sizes) + f" x {th} Wall" + tag,
                    "M": alloy_material_label(label, alloy)}
        return {"kw": kw, "name": f"{label} {th} x " + " x ".join(sizes) + tag,
                "M": alloy_material_label(label, alloy)}
    if kw == "REC TUBE":
        raw = re.sub(r"\s+", " ", re.sub(r"^REC TUBE[\s,]*", "", dims.strip(), flags=re.I)).strip(" ,.")
        return {"kw": kw, "name": f"Rec Tube {raw}" + tag, "M": alloy_material_label("Rec Tube", alloy)}
    if kw == "GRATING":
        return {"kw": kw, "name": "Bar Grating " + " x ".join(NUM_RE.findall(dims)) + tag,
                "M": alloy_material_label("Bar Grating", alloy)}
    if kw == "REBAR":
        m = re.search(r"#(\d+)", material)
        name = f"Rebar #{m.group(1)}" if m else f"Rebar {material}"
        return {"kw": kw, "name": name, "M": name}
    if kw == "THREADED ROD":
        parts = material.split(",")
        desig = parts[1].strip() if len(parts) > 1 else material
        return {"kw": kw, "name": f"Threaded Rod {desig}" + tag, "M": alloy_material_label("Threaded Rod", alloy)}
    if kw == "SQ BAR":
        return {"kw": kw, "name": "Sq Bar " + " x ".join(NUM_MIX_RE.findall(dims)[:1]) + tag,
                "M": alloy_material_label("Sq Bar", alloy)}
    if kw == "ROD":
        rtag = tag
        if not alloy:                               # ROD, 1", PVC  -> keep the material that was printed
            extra = [x.strip() for x in material.split(",")[2:] if x.strip()]
            if extra:
                rtag = " - " + " ".join(extra)
        return {"kw": kw, "name": "Rod " + " x ".join(NUM_MIX_RE.findall(dims)) + rtag,
                "M": alloy_material_label("Rod", alloy) if alloy else "Rod" + (rtag.replace(" - ", " ", 1) if rtag else "")}
    if kw == "TGP ROD":
        return {"kw": kw, "name": "TGP Rod " + " x ".join(NUM_MIX_RE.findall(dims)) + " Dia" + tag,
                "M": alloy_material_label("TGP Rod", alloy)}
    if kw == "RND BAR":
        return {"kw": kw, "name": "Rnd Bar " + " x ".join(NUM_MIX_RE.findall(dims)) + " Dia" + tag,
                "M": alloy_material_label("Rnd Bar", alloy)}
    if kw == "RND TUBE":
        gauge = re.search(r"(\d+)\s*Ga", dims, flags=re.I)
        od = NUM_MIX_RE.findall(re.sub(r"^RND TUBE", "", dims, flags=re.I).split("Ga")[0] if gauge else
                                re.sub(r"^RND TUBE", "", dims, flags=re.I))
        od = [x for x in od if not (gauge and x == gauge.group(1))]
        name = "Rnd Tube " + " x ".join(od[:2]) + (f" x {gauge.group(1)}Ga" if gauge else "")
        return {"kw": kw, "name": name + tag, "M": alloy_material_label("Rnd Tube", alloy)}
    if kw in ("BEAM", "W-BEAM", "CHANNEL"):
        label = {"BEAM": "Beam", "W-BEAM": "W-Beam", "CHANNEL": "Channel"}[kw]
        parts = material.split(",")
        desig = parts[1].strip() if len(parts) > 1 else material
        return {"kw": kw, "name": f"{label} {desig}" + tag, "M": alloy_material_label(label, alloy)}
    name = re.sub(r"\s+", " ", material.replace(",", "")).strip()
    return {"kw": kw, "name": name, "M": name}


def generic_shape(material):
    """Fallback for a CUT row whose shape has no keyword: group by the BOM text as printed."""
    name = re.sub(r"\s+", " ", re.sub(r"\s*,\s*", " ", str(material))).strip(" ,.")
    if name.isupper():
        name = name.title()
    return {"kw": "?", "name": name, "M": name, "generic": True}


def build_groups(items, defaults=None):
    """Group raw items into per-shape tabs. Anything that can't be nested (unknown shape,
    no usable length) goes to review_rows so nothing is silently dropped."""
    defaults = dict(DEFAULTS, **(defaults or {}))
    groups, review = {}, []
    for it in items:
        shape = None if it.get("_review") else (it.get("_shape") or canonicalize(it.get("material") or ""))
        length = it.get("length")
        ok_len = isinstance(length, (int, float)) and length == length and length > 0
        if (not shape and ok_len and not it.get("_review")
                and str(it.get("category") or "CUT").strip().upper() == "CUT"
                and str(it.get("material") or "").strip()):
            shape = generic_shape(it["material"])      # unknown shape on a CUT row: still nest it
        if not shape or not ok_len:
            review.append(it)
            continue
        if shape["name"] not in groups:
            groups[shape["name"]] = {"name": shape["name"], "M": shape["M"], "generic": bool(shape.get("generic")),
                                     "settings": {**defaults, **shape.get("settings", {})}, "items": []}
        groups[shape["name"]]["items"].append(it)
    return groups, review


# --------------------------------------------------------------------------
# 1-D nesting: best-fit-decreasing + consolidation pass
# --------------------------------------------------------------------------

def _best_fit(pieces, bars, K):
    for p in pieces:
        best, best_left = None, float("inf")
        for b in bars:
            left = b["remaining"] - (p["length"] + K)
            if left >= -1e-9 and left < best_left:
                best, best_left = b, left
        if best is None:
            return p
        best["pieces"].append(p)
        best["remaining"] = best_left
    return None


def consolidate_bars(bars, K):
    improved = True
    while improved and len(bars) > 1:
        improved = False
        for target in sorted(bars, key=lambda b: -b["remaining"]):
            others = [{"pieces": list(b["pieces"]), "remaining": b["remaining"]} for b in bars if b is not target]
            to_place = sorted(target["pieces"], key=lambda p: -p["length"])
            if _best_fit(to_place, others, K) is None:
                bars, improved = others, True
                break
    return bars


def _pack(pieces, usable, K):
    """Best-fit-decreasing into bars of one usable length, then merge bars where possible."""
    bars = []
    for p in sorted(pieces, key=lambda p: -p["length"]):
        if _best_fit([p], bars, K) is not None:
            bars.append({"pieces": [p], "remaining": usable - (p["length"] + K)})
    return consolidate_bars(bars, K)


def stock_order(stocks):
    """Prioritized stocks first (shortest to longest), then the others (longest first)."""
    first = sorted((x for x in stocks if x.get("prio")), key=lambda x: x["S"])
    rest = sorted((x for x in stocks if not x.get("prio")), key=lambda x: -x["S"])
    return first + rest


def nest_shape(items, s):
    """s = {K, LT, RT, S}  or  {K, LT, RT, stocks:[{S, qty (None = as many as needed), prio}]}."""
    K, LT, RT = s["K"], s["LT"], s["RT"]
    stocks = s.get("stocks") or [{"S": s["S"], "qty": None, "prio": False}]
    pieces = []
    for it in items:
        for _ in range(max(1, int(round(it.get("qty") or 1)))):
            pieces.append({"length": float(it["length"]), "label": it.get("part_number") or ""})
    left = sorted(pieces, key=lambda p: -p["length"])
    bars = []
    for st in stock_order(stocks):
        if not left:
            break
        usable = st["S"] - LT - RT
        fit = [p for p in left if p["length"] <= usable + 1e-9]
        if not fit or st.get("qty") == 0:
            continue
        got = _pack(fit, usable, K)
        cap = st.get("qty")
        if cap is not None and len(got) > cap:
            got = sorted(got, key=lambda b: b["remaining"])[:cap]     # keep the fullest bars
        for b in got:
            b["S"] = st["S"]
        used = {id(p) for b in got for p in b["pieces"]}
        left = [p for p in left if id(p) not in used]
        bars += got
    cut = sum(p["length"] for b in bars for p in b["pieces"])
    stock = sum(b["S"] for b in bars)
    return {"bars": bars, "oversized": left, "usable": max(x["S"] for x in stocks) - LT - RT, "bars_needed": len(bars),
            "total_cut_length": cut, "total_stock_length": stock,
            "total_drop": sum(max(0.0, b["remaining"]) for b in bars),
            "yield_pct": (cut / stock * 100) if stock > 0 else 0.0}


def stock_mix(result, s):
    """'240" x 3' or '120" x 2, 240" x 1' - the bars this layout set needs."""
    cnt = {}
    for b in result["bars"]:
        k = b.get("S") or s["S"]
        cnt[k] = cnt.get(k, 0) + 1
    if not cnt:
        return f'{fmt(s["S"])}" x 0'
    return ", ".join(f'{fmt(k)}" x {v}' for k, v in sorted(cnt.items()))


def letter_for_index(i):
    s, i = "", i + 1
    while i > 0:
        i, rem = divmod(i - 1, 26)
        s = chr(65 + rem) + s
    return s


def group_into_layouts(bars):
    out, index = [], {}
    for b in bars:
        sig = ",".join(f"{p['length']}|{p['label']}" for p in b["pieces"]) + f"#{b['remaining']:.4f}#{b.get('S')}"
        if sig not in index:
            index[sig] = {"pieces": b["pieces"], "remaining": b["remaining"], "S": b.get("S"), "count": 0}
            out.append(index[sig])
        index[sig]["count"] += 1
    return out


def itemize_layout(layout):
    d = {}
    for p in layout["pieces"]:
        k = (p["label"], p["length"])
        d.setdefault(k, {"label": p["label"], "length": p["length"], "qty": 0})["qty"] += 1
    return list(d.values())


def _natural(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s or "")]


def shape_item_summary(bars):
    d = {}
    for b in bars:
        for p in b["pieces"]:
            k = (p["label"], p["length"])
            d.setdefault(k, {"label": p["label"], "length": p["length"], "qty": 0})["qty"] += 1
    return sorted(d.values(), key=lambda r: _natural(r["label"]))


PALETTE = [(203, 229, 242), (235, 214, 196), (214, 235, 214), (235, 214, 235), (242, 229, 203),
           (214, 224, 235), (235, 203, 214), (214, 235, 224), (229, 214, 235), (235, 224, 203),
           (203, 235, 229), (224, 214, 203)]


def color_map_for_shape(bars):
    m = {}
    for b in bars:
        for p in b["pieces"]:
            k = p["label"] or "(no label)"
            if k not in m:
                m[k] = PALETTE[len(m) % len(PALETTE)]
    return m


# --------------------------------------------------------------------------
# Input readers
# --------------------------------------------------------------------------

def cell_num(v):
    if isinstance(v, bool):
        return float("nan")
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        t = v.strip().replace('"', "").replace("\u201d", "").replace("\u2033", "")
        if not t:
            return float("nan")
        try:
            if re.fullmatch(r"\d+\s+\d+/\d+|\d+/\d+", t):
                return frac_to_float(t)
            return float(t)
        except ValueError:
            return float("nan")
    return float("nan")


def _isnan(x):
    return x != x


def _s(v):
    return "" if v is None else str(v).strip()


def read_sheets_items(sheets, filename):
    """sheets: [(tab_name, rows)] -> {'job_id','items','notes'} (same rules as the web tool)."""
    items, notes = [], []
    job = os.path.splitext(os.path.basename(filename))[0]
    job = re.sub(r"[_ -]*cut[_ -]?list$", "", job, flags=re.I)

    for tab, rows in sheets:
        rows = [["" if c is None else c for c in r] for r in rows]
        if tab.strip().lower() == "needs review":
            hdr = [_s(h).lower() for h in (rows[0] if rows else [])]
            col = lambda n: hdr.index(n) if n in hdr else -1
            get = lambda r, n: r[col(n)] if col(n) != -1 and col(n) < len(r) else ""
            for r in rows[1:]:
                if all(c == "" for c in r):
                    continue
                ln = cell_num(get(r, "length"))
                q = cell_num(get(r, "qty"))
                items.append({"_review": True, "category": _s(get(r, "category")) or None,
                              "part_number": _s(get(r, "part number")) or None,
                              "material": _s(get(r, "material (as listed)")) or None,
                              "length": None if _isnan(ln) else ln,
                              "qty": 1 if _isnan(q) or q < 1 else q,
                              "description": _s(get(r, "description")) or None})
            continue

        p_rows = [r for r in rows if r and _s(r[0]) == "P"]
        if p_rows:                                   # this tool's own layout
            meta = {}
            for r in rows:
                k = _s(r[0]) if r else ""
                if k in ("N", "M", "K", "LT", "RT", "S") and len(r) > 1:
                    meta[k] = r[1]
            settings = {k: cell_num(meta[k]) for k in ("K", "LT", "RT", "S")
                        if k in meta and not _isnan(cell_num(meta[k]))}
            name = _s(meta.get("N")) or tab.strip()
            shape = {"name": name, "M": _s(meta.get("M")) or name, "kw": "SHEET", "settings": settings}
            for r in p_rows:
                r = list(r) + [""] * 4
                ln, q = cell_num(r[1]), cell_num(r[2])
                items.append({"_shape": shape, "category": "CUT", "part_number": _s(r[3]) or None,
                              "material": name, "length": None if _isnan(ln) else ln,
                              "qty": 1 if _isnan(q) or q < 1 else int(round(q)), "description": None})
            continue

        hdr_i = len_c = qty_c = lbl_c = -1             # generic table with Length + Qty columns
        for i, r in enumerate(rows[:15]):
            h = [_s(c).lower() for c in r]
            lc = next((j for j, c in enumerate(h) if re.match(r"^(cut\s*)?length\b", c) or c == "len"), -1)
            qc = next((j for j, c in enumerate(h) if re.match(r"^(qty|quantity|count|pcs|pieces)\b", c)), -1)
            if lc != -1 and qc != -1:
                hdr_i, len_c, qty_c = i, lc, qc
                lbl_c = next((j for j, c in enumerate(h) if re.search(r"(label|part\s*(number|no|#)?|mark|mk|item)", c)), -1)
                break
        if hdr_i == -1:
            notes.append(f'Skipped tab "{tab}" (no cut-list rows found)')
            continue
        shape = {"name": tab.strip(), "M": tab.strip(), "kw": "SHEET", "settings": {}}
        for r in rows[hdr_i + 1:]:
            r = list(r) + [""] * (max(len_c, qty_c, lbl_c) + 1 - len(r))
            ln, q = cell_num(r[len_c]), cell_num(r[qty_c])
            if _isnan(ln) and _isnan(q):
                continue
            items.append({"_shape": shape, "category": "CUT",
                          "part_number": (_s(r[lbl_c]) or None) if lbl_c != -1 else None,
                          "material": shape["name"], "length": None if _isnan(ln) else ln,
                          "qty": 1 if _isnan(q) or q < 1 else int(round(q)), "description": None})
    return {"job_id": job, "items": items, "notes": notes}


def read_xlsx(path):
    try:
        import openpyxl
    except ImportError:
        sys.exit("Reading .xlsx needs openpyxl:  pip install openpyxl")
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    return [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]


def read_xls(path):
    try:
        import xlrd
    except ImportError:
        sys.exit("Reading old .xls files needs xlrd:  pip install xlrd   (or save the file as .xlsx)")
    book = xlrd.open_workbook(path)
    return [(sh.name, [sh.row_values(i) for i in range(sh.nrows)]) for sh in book.sheets()]


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    return [(os.path.splitext(os.path.basename(path))[0], rows)]


EXTRACTION_PROMPT = r"""You are reading a fabrication shop's BOM parts-list PDF (a structural drawing with an itemized bill of materials table).

Extract every row of the BOM PARTS LIST table into JSON. For each row capture:
- item: the item number
- category: the CATEGORY column exactly as printed if one exists (e.g. CUT, PLATE, SHEET, FASTENER, HARDWARE). If the table has no category column at all, use null -- do not guess a category.
- qty: quantity, as a number
- part_number: the part identifier for this row. Tables label this differently -- use whichever of "PART NUMBER" or "MK"/"MARK" the table actually has.
- material: the MATERIAL column exactly as printed, including quotes/fractions
- length: the LENGTH column in inches as a number, or null if that row has no length value
- description: the DESCRIPTION column if the table has one. If not, but there's a REMARKS column, use that instead. Otherwise null.

This PDF may contain multiple pages, each with its own separate BOM table for a different sub-assembly (e.g. one page per handrail or stair-rail section). It may also have more than one BOM table block on a single page (a table that continues past the bottom of the sheet and picks back up in a second block). Extract every row from every BOM table in the document, on every page, into ONE combined items array -- don't stop after the first table or the first block.

Also extract job_id: use the first page's title block (fields like "Drawing Number", "Project No", or similar) to identify the overall job/project, NOT a single page's own assembly mark and NOT the PDF filename.

Material and description text in these tables is full of literal inch-mark quote characters ("), e.g. ANGLE, 1.5"SQ x 3/16" or SUPPORT ANGLE, 60 9/16". Every one of those quote characters MUST be escaped as \" inside the JSON string values, or the JSON will be invalid. Double-check every string field for unescaped quotes before responding.

Respond with ONLY minified JSON, no markdown fences, no commentary, in this exact shape:
{"job_id":"...","items":[{"item":1,"category":"CUT","qty":2,"part_number":"...","material":"...","length":70.0,"description":"..."}]}"""



def _frac(digits):
    """'14'->'1/4', '316'->'3/16', '38'->'3/8' (standard fractions only), else None."""
    d = digits.replace(" ", "")
    for i in range(1, len(d)):
        n, den = d[:i], d[i:]
        if den.isdigit() and n.isdigit() and int(den) in (2, 4, 8, 16, 32) and 0 < int(n) < int(den):
            return f"{n}/{den}"
    return None


def _fix_fraction(mat):
    """The drawing's text layer drops the '/' in stacked fractions (1/4 -> '14' or '1 4').
    Restore it only where the result is a standard fraction."""
    def lead(m):   # thickness right after the shape name:  ANGLE, 14"x3SQ
        f = _frac(m.group(2) + (m.group(3) or ""))
        return m.group(1) + f if f else m.group(0)
    mat = re.sub(r'((?:ANGLE|CHANNEL|BEAM|PL|PLATE|TUBE|BAR)[A-Za-z ]*,\s*)(\d)\s?(\d{1,2})?(?=["\u201d]\s*x)', lead, mat, flags=re.I)
    def spaced(m):  # 1-1 2"  /  x1 4"  /  x3 16"
        f = _frac(m.group(1) + m.group(2))
        return f if f else m.group(0)
    mat = re.sub(r'(?:(?<=[x\-])|(?<=[x\-] ))(\d)\s(\d{1,2})(?=["\u201d])', spaced, mat)
    def tight(m):   # x316"
        f = _frac(m.group(1))
        return f if f else m.group(0)
    mat = re.sub(r'(?<=x)(\d{3})(?=["\u201d])', tight, mat)
    def dashed(m):   # 1-12"  ->  1-1/2"    2-716"  ->  2-7/16"
        f = _frac(m.group(2))
        return m.group(1) + f if f else m.group(0)
    mat = re.sub(r'(?<![\d/])(\d+-)(\d{2,3})(?=["\u201d])', dashed, mat)
    def lastthick(m):   # ANGLE,3"x3"x14"  ->  thickness 1/4   (third size on angle / tube is always a fraction)
        f = _frac(m.group(2))
        return m.group(1) + f if f else m.group(0)
    mat = re.sub(r'((?:ANGLE|[A-Z ]*TUBE),\s*[\d.]+["\u201d]\s*x\s*[\d.]+["\u201d]\s*x\s*)(\d{2})(?=["\u201d])', lastthick, mat, flags=re.I)
    def sqthick(m):   # ANGLE,2"SQx14"  ->  thickness 1/4
        f = _frac(m.group(1))
        return f if f else m.group(0)
    mat = re.sub(r'(?<=SQx)(\d{2})(?=["\u201d])', sqthick, mat, flags=re.I)
    return mat


def extract_bom_local(path):
    """No-AI reader for digital (text-layer) BOM PDFs. Reads CUT rows (nested) and every other
    row (plate, hardware, fasteners...) which is listed as an OTHER COMPONENT, not nested."""
    try:
        import pdfplumber
    except ImportError:
        return None
    rows, seen = [], set()
    cut_re = re.compile(r'(?<!\d)(\d{1,3})\s+CUT\s+(\d+)\s+(\S+)\s+(.+?)\s+(\d+(?:\.\d+)?)\s*in\b\s*(.*?)(?=\s+\d+(?:\.\d+)?\s*(?:lb|kg)|$)')
    cut_nounit_re = re.compile(r'(?<!\d)(\d{1,3})\s+CUT\s+(\d+)\s+(\S+)\s+(.+?)\s+(\d+\.\d{2,3})\s+(.*?)(?=\s+\d+(?:\.\d+)?\s*(?:lb|kg)|$)')
    oth_re = re.compile(r'(?<!\d)(\d{1,3})\s+([A-Z][A-Z/&-]{2,14})\s+(\d+)\s+(\S+)\s+(.+?)(?=\s+\d+(?:\.\d+)?\s*(?:lb\w*|kg)\b|\s+\d{1,3}\s+[A-Z]{3,14}\s+\d+\s+\S+\s|$)')
    with pdfplumber.open(path) as pdf:
        for pg in pdf.pages:
            for line in (pg.extract_text() or "").splitlines():
                hits = list(cut_re.finditer(line))
                if not hits and re.search(r'(?<!\d)\d{1,3}\s+CUT\s+\d+\s', line):
                    # some rows print the length with no "in" (e.g. 107.00)
                    hits = list(cut_nounit_re.finditer(line))
                for m in hits:
                    item, qty, pn, mat, ln, desc = m.groups()
                    key = (int(item), pn)
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append({"item": int(item), "category": "CUT", "qty": int(qty), "part_number": pn,
                                 "material": _fix_fraction(mat.strip()), "length": float(ln),
                                 "description": re.sub(r"\s+(?:[A-H])$", "", desc.strip())})
                for m in oth_re.finditer(line):
                    item, cat, qty, pn, rest = m.groups()
                    if cat in ("ITEM", "CATEGORY", "QTY", "MASS"):
                        continue
                    key = (int(item), pn)
                    if key in seen:
                        continue
                    seen.add(key)
                    rest = re.sub(r"\s+[A-H]$", "", rest.strip())
                    if cat in ("PLATE", "SHEET"):   # stacked thickness fraction lost its slash: 12"Steel -> 1/2"Steel
                        rest = re.sub(r'^(\d{2,3})(?=["\u201d]\s*Steel)', lambda m: _frac(m.group(1)) or m.group(1), rest)
                    rows.append({"item": int(item), "category": cat, "qty": int(qty), "part_number": pn,
                                 "material": rest, "length": None, "description": ""})
    if not any(r["category"] == "CUT" for r in rows):
        return None
    rows.sort(key=lambda r: r["item"])
    return {"job_id": "", "items": rows, "notes": ["Read with the built-in (no-AI) reader: CUT rows are nested; "
            "plate, hardware and other rows are listed under OTHER COMPONENTS. Check material names "
            "against the drawing (the PDF text drops some fraction marks)."]}


def extract_bom_pdf(path, api_key, model):
    if not api_key:
        local = extract_bom_local(path)
        if local:
            print('No API key - reading the PDF text directly (built-in reader).')
            return local
        try:
            import pdfplumber
            with pdfplumber.open(path) as _pdf:
                _txt = " ".join((pg.extract_text() or "") for pg in _pdf.pages)
            if re.search(r"\bITEM\b", _txt) and re.search(r"\bCAT(?:EGORY|\.)", _txt) and re.search(r"\bQTY\b", _txt):
                sys.exit("This BOM has no CUT rows (only sheet, plate and hardware), so there is nothing to nest.")
        except ImportError:
            pass
        sys.exit("Reading a PDF needs an Anthropic API key. Set ANTHROPIC_API_KEY or pass --api-key.\n"
                 "(Spreadsheet input - .xlsx/.xls/.csv - does not need a key.)")
    try:
        import anthropic
    except ImportError:
        sys.exit("Reading a PDF needs the anthropic package:  pip install anthropic")
    with open(path, "rb") as f:
        b64 = base64.standard_b64encode(f.read()).decode()
    print(f"Reading {os.path.basename(path)} with Claude ({model}) ...")
    client = anthropic.Anthropic(api_key=api_key)
    msg = client.messages.create(
        model=model, max_tokens=16000,
        messages=[{"role": "user", "content": [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}},
            {"type": "text", "text": EXTRACTION_PROMPT}]}])
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    if msg.stop_reason == "max_tokens":
        sys.exit("Extraction was cut off at the token limit (too many rows). Raw text:\n" + text[:2000])
    try:
        return json.loads(re.sub(r"```json|```", "", text).strip())
    except json.JSONDecodeError as e:
        sys.exit(f"Could not parse the extraction as JSON ({e}). Raw text:\n{text[:2000]}")


def load_input(path, args):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        data = extract_bom_pdf(path, args.api_key or os.environ.get("ANTHROPIC_API_KEY"), args.model)
        data.setdefault("notes", [])
        if not data.get("job_id"):
            data["job_id"] = os.path.splitext(os.path.basename(path))[0]
        if args.save_extraction:
            with open(args.save_extraction, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            print(f"Saved extraction to {args.save_extraction} (re-run on it with no API call)")
        return data
    if ext == ".json":
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("notes", [])
        data.setdefault("job_id", os.path.splitext(os.path.basename(path))[0])
        return data
    if ext in (".xlsx", ".xlsm"):
        return read_sheets_items(read_xlsx(path), path)
    if ext == ".xls":
        return read_sheets_items(read_xls(path), path)
    if ext == ".csv":
        return read_sheets_items(read_csv(path), path)
    sys.exit(f"Unsupported input type '{ext}'. Use .pdf, .xlsx, .xls, .csv or .json")


# --------------------------------------------------------------------------
# Drawing backends (top-left origin, points; page is 792 x 612 landscape letter)
# --------------------------------------------------------------------------

PAGE_W, PAGE_H = 792.0, 612.0


class PdfCanvas:
    def __init__(self, path):
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        self._sw = pdfmetrics.stringWidth
        self.c = canvas.Canvas(path, pagesize=(PAGE_W, PAGE_H))
        self.path = path
        self.family, self.bold, self.size = "helvetica", False, 10
        self.tcol = self.dcol = self.fcol = (0, 0, 0)
        self.lw, self.dash = 1.0, None
        self.pages = 1
        self._apply()

    def _font(self):
        base = "Courier" if self.family == "courier" else "Helvetica"
        return base + ("-Bold" if self.bold else "")

    def _apply(self):
        self.c.setFont(self._font(), self.size)
        self.c.setLineWidth(self.lw)
        self.c.setDash(self.dash) if self.dash else self.c.setDash()

    def set_font(self, family="helvetica", bold=False, size=10):
        self.family, self.bold, self.size = family, bold, size
        self.c.setFont(self._font(), size)

    def set_text_color(self, rgb): self.tcol = rgb
    def set_draw_color(self, rgb): self.dcol = rgb
    def set_fill_color(self, rgb): self.fcol = rgb

    def set_line_width(self, w):
        self.lw = w
        self.c.setLineWidth(w)

    def set_dash(self, pattern):
        self.dash = pattern
        self.c.setDash(pattern) if pattern else self.c.setDash()

    def text(self, s, x, y, align="left"):
        self.c.setFillColorRGB(*(v / 255 for v in self.tcol))
        (self.c.drawCentredString if align == "center" else self.c.drawString)(x, PAGE_H - y, s)

    def line(self, x1, y1, x2, y2):
        self.c.setStrokeColorRGB(*(v / 255 for v in self.dcol))
        self.c.line(x1, PAGE_H - y1, x2, PAGE_H - y2)

    def rect(self, x, y, w, h, fill=False, stroke=False):
        self.c.setFillColorRGB(*(v / 255 for v in self.fcol))
        self.c.setStrokeColorRGB(*(v / 255 for v in self.dcol))
        self.c.rect(x, PAGE_H - y - h, w, h, stroke=1 if stroke else 0, fill=1 if fill else 0)

    def text_width(self, s):
        return self._sw(s, self._font(), self.size)

    def add_page(self):
        self.c.showPage()
        self.pages += 1
        self._apply()

    def save(self):
        self.c.save()
        return [self.path]


class PngCanvas:
    SCALE = 2.5          # pixels per point -> 1980 x 1530 px pages

    FONT_FILES = {
        ("helvetica", False): ["arial.ttf", "Arial.ttf", "Helvetica.ttc", "LiberationSans-Regular.ttf", "DejaVuSans.ttf"],
        ("helvetica", True): ["arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"],
        ("courier", False): ["cour.ttf", "Courier New.ttf", "LiberationMono-Regular.ttf", "DejaVuSansMono.ttf"],
        ("courier", True): ["courbd.ttf", "Courier New Bold.ttf", "LiberationMono-Bold.ttf", "DejaVuSansMono-Bold.ttf"],
    }
    FONT_DIRS = ["C:/Windows/Fonts", "/Library/Fonts", "/System/Library/Fonts", "/System/Library/Fonts/Supplemental",
                 "/usr/share/fonts/truetype/liberation", "/usr/share/fonts/truetype/dejavu",
                 "/usr/share/fonts/liberation", os.path.expanduser("~/.fonts")]

    def __init__(self, basepath):
        from PIL import Image, ImageDraw, ImageFont
        self.Image, self.ImageDraw, self.ImageFont = Image, ImageDraw, ImageFont
        self.base = basepath
        self.imgs = []
        self._fonts = {}
        self.family, self.bold, self.size = "helvetica", False, 10
        self.tcol = self.dcol = self.fcol = (0, 0, 0)
        self.lw, self.dash = 1.0, None
        self.add_page(first=True)

    def _find(self, family, bold):
        for fname in self.FONT_FILES[(family, bold)]:
            for d in self.FONT_DIRS:
                p = os.path.join(d, fname)
                if os.path.exists(p):
                    return p
        return None

    def _font(self):
        key = (self.family, self.bold, self.size)
        if key not in self._fonts:
            px = max(1, round(self.size * self.SCALE))
            p = self._find(self.family, self.bold)
            try:
                f = self.ImageFont.truetype(p, px) if p else self.ImageFont.load_default(size=px)
            except Exception:
                f = self.ImageFont.load_default()
            self._fonts[key] = f
        return self._fonts[key]

    def add_page(self, first=False):
        im = self.Image.new("RGB", (round(PAGE_W * self.SCALE), round(PAGE_H * self.SCALE)), "white")
        self.imgs.append(im)
        self.d = self.ImageDraw.Draw(im)

    def set_font(self, family="helvetica", bold=False, size=10):
        self.family, self.bold, self.size = family, bold, size

    def set_text_color(self, rgb): self.tcol = rgb
    def set_draw_color(self, rgb): self.dcol = rgb
    def set_fill_color(self, rgb): self.fcol = rgb
    def set_line_width(self, w): self.lw = w
    def set_dash(self, pattern): self.dash = pattern

    def _px(self, v): return v * self.SCALE

    def text(self, s, x, y, align="left"):
        self.d.text((self._px(x), self._px(y)), s, font=self._font(), fill=self.tcol,
                    anchor="ms" if align == "center" else "ls")

    def text_width(self, s):
        return self._font().getlength(s) / self.SCALE

    def _segment(self, x1, y1, x2, y2):
        w = max(1, round(self._px(self.lw)))
        if not self.dash:
            self.d.line([self._px(x1), self._px(y1), self._px(x2), self._px(y2)], fill=self.dcol, width=w)
            return
        import math
        length = math.hypot(x2 - x1, y2 - y1)
        if length == 0:
            return
        ux, uy = (x2 - x1) / length, (y2 - y1) / length
        pos, i = 0.0, 0
        while pos < length:
            seg = self.dash[i % len(self.dash)]
            if i % 2 == 0:
                e = min(length, pos + seg)
                self.d.line([self._px(x1 + ux * pos), self._px(y1 + uy * pos),
                             self._px(x1 + ux * e), self._px(y1 + uy * e)], fill=self.dcol, width=w)
            pos += seg
            i += 1

    def line(self, x1, y1, x2, y2):
        self._segment(x1, y1, x2, y2)

    def rect(self, x, y, w, h, fill=False, stroke=False):
        if fill:
            self.d.rectangle([self._px(x), self._px(y), self._px(x + w), self._px(y + h)], fill=self.fcol)
        if stroke:
            for a in ((x, y, x + w, y), (x + w, y, x + w, y + h), (x + w, y + h, x, y + h), (x, y + h, x, y)):
                self._segment(*a)

    def save(self):
        if len(self.imgs) == 1:
            paths = [self.base + ".png"]
        else:
            paths = [f"{self.base}_page{i + 1}.png" for i in range(len(self.imgs))]
        for im, p in zip(self.imgs, paths):
            im.save(p, dpi=(PAGE_W * self.SCALE / 11.0, PAGE_H * self.SCALE / 8.5))
        return paths


# --------------------------------------------------------------------------
# Cut-sheet layout (shared by PDF and PNG)
# --------------------------------------------------------------------------

def draw_bar_diagram(cv, x, y, width, height, layout, settings, cmap):
    scale = width / (layout.get("S") or settings["S"])
    cur = x
    cv.set_line_width(0.6)
    cv.set_draw_color((160, 160, 160))
    lt_w = settings["LT"] * scale
    if lt_w > 0.6:
        cv.set_fill_color((230, 230, 230))
        cv.rect(cur, y, lt_w, height, fill=True, stroke=True)
    cur += lt_w

    cv.set_draw_color((120, 150, 170))
    for p in layout["pieces"]:
        w = p["length"] * scale
        cv.set_fill_color(cmap.get(p["label"] or "(no label)", PALETTE[0]))
        cv.rect(cur, y, w, height, fill=True, stroke=True)
        if w >= 20:
            show_label = w >= 38 and p["label"]
            cv.set_font("helvetica", True, 7)
            cv.set_text_color((25, 25, 25))
            cv.text(f'{fmt(p["length"])}"', cur + w / 2, y + (height / 2 - 1 if show_label else height / 2 + 2.5), "center")
            if show_label:
                lbl = p["label"]
                max_chars = max(3, int(w // 3.1))
                if len(lbl) > max_chars:
                    lbl = lbl[:max_chars - 1] + "\u2026"
                cv.set_font("helvetica", False, 5.5)
                cv.set_text_color((80, 80, 80))
                cv.text(lbl, cur + w / 2, y + height / 2 + 8, "center")
        cur += w

    drop_w = max(0.0, layout["remaining"]) * scale
    if drop_w > 0.6:
        cv.set_draw_color((190, 190, 190))
        cv.set_dash([2, 1.5])
        cv.rect(cur, y, drop_w, height, stroke=True)
        cv.set_dash(None)
    cur += drop_w

    rt_w = settings["RT"] * scale
    if rt_w > 0.6:
        cv.set_fill_color((230, 230, 230))
        cv.set_draw_color((160, 160, 160))
        cv.rect(cur, y, rt_w, height, fill=True, stroke=True)

    cv.set_draw_color((90, 90, 90))
    cv.set_line_width(1)
    cv.rect(x, y, width, height, stroke=True)


def render_cut_sheets(cv, job_id, tabs, review_rows):
    mx = 48.0
    content_w = PAGE_W - mx * 2
    st = {"y": 56.0, "page": 1, "ctx": None}

    def footer():
        """Job name left, 'Page n of N' right, on every page."""
        keep = (cv.family, cv.bold, cv.size, cv.tcol, cv.dcol, cv.lw)
        total = getattr(cv, "total", None)
        txt = f"Page {st['page']}" + (f" of {total}" if total else "")
        cv.set_draw_color((200, 200, 200))
        cv.set_line_width(0.5)
        cv.line(mx, PAGE_H - 40, PAGE_W - mx, PAGE_H - 40)
        cv.set_font("helvetica", False, 9)
        cv.set_text_color((110, 110, 110))
        cv.text(f"Cut Sheets \u2014 {job_id or 'Job'}", mx, PAGE_H - 26)
        cv.set_font("helvetica", True, 10)
        cv.text(txt, PAGE_W - mx - cv.text_width(txt), PAGE_H - 26)
        cv.set_font(keep[0], keep[1], keep[2])
        cv.set_text_color(keep[3])
        cv.set_draw_color(keep[4])
        cv.set_line_width(keep[5])

    def new_page(continued=True):
        footer()
        cv.add_page()
        st["page"] += 1
        st["y"] = 56.0
        ctx = st["ctx"] if continued else None
        if ctx:                         # repeat the section header, marked (continued)
            cv.set_font("helvetica", True, ctx["size"])
            cv.set_text_color(ctx["color"])
            cv.text(f'{ctx["title"]} (continued)', mx, st["y"])
            st["y"] += ctx["size"] + 8

    def need(h):
        if st["y"] + h > PAGE_H - 48:
            new_page()

    def line(text, size=10, bold=False, color=(40, 40, 40), family="helvetica"):
        need(size + 6)
        cv.set_font(family, bold, size)
        cv.set_text_color(color)
        cv.text(text, mx, st["y"])
        st["y"] += size + 6

    def rule():
        need(10)
        cv.set_draw_color((200, 200, 200))
        cv.set_line_width(1)
        cv.line(mx, st["y"], PAGE_W - mx, st["y"])
        st["y"] += 12

    def shape_separator():
        st["y"] += 10
        need(18)
        cv.set_draw_color((40, 40, 40))
        cv.set_line_width(2)
        cv.line(mx, st["y"], PAGE_W - mx, st["y"])
        cv.set_line_width(1)
        st["y"] += 26

    def wrap(text, maxw):
        out, cur = [], ""
        for word in re.split(r"(\s+)", text):
            test = cur + word
            if cur and cv.text_width(test) > maxw:
                out.append(cur.rstrip())
                cur = word.lstrip()
            else:
                cur = test
        if cur:
            out.append(cur)
        return out

    cv.set_font("helvetica", True, 16)
    cv.set_text_color((20, 20, 20))
    cv.text(f"Cut Sheets \u2014 {job_id or 'Job'}", mx, st["y"])
    st["y"] += 20
    line(f"Generated {datetime.now().strftime('%m/%d/%Y, %I:%M:%S %p')}", 9, color=(130, 130, 130))
    rule()

    for ti, tab in enumerate(tabs):
        if ti > 0:                      # every size starts on its own page
            st["ctx"] = None
            new_page(continued=False)
        r, s = tab["result"], tab["settings"]
        layouts = group_into_layouts(r["bars"])
        total_parts = sum(len(b["pieces"]) for b in r["bars"])
        summary = shape_item_summary(r["bars"])
        n_cols = 3 if len(summary) > 10 else (2 if len(summary) > 4 else 1)
        n_rows = -(-len(summary) // n_cols) if summary else 0

        need(min(110 + 30 + n_rows * 11 + 120, PAGE_H - 120))
        line(tab["name"], 13, True, (10, 10, 10))
        line(f"Material: {tab['M']}", 9.5, color=(90, 90, 90))
        st["ctx"] = {"title": tab["name"], "size": 13, "color": (10, 10, 10)}
        if tab.get("generic"):
            line("NOTE: shape not in the reader's list - named from the BOM text. Check the stock length before cutting.",
                 9, True, (200, 120, 30))
        st["y"] += 2
        st["y"] += 2
        line(f'Required stock: {stock_mix(r, s)}', 12, True, (0, 0, 0))     # stands out: own line, bigger, bold
        line(f'Kerf: {fmt(s["K"])}"     Trim: LT {fmt(s["LT"])}" / RT {fmt(s["RT"])}"', 9, color=(70, 70, 70))
        line(f'Total parts length: {r["total_cut_length"]:.1f}" ({total_parts} pcs)     '
             f'Used stock: {r["total_stock_length"]:.1f}" ({r["yield_pct"]:.1f}% yield)', 9, color=(70, 70, 70))
        line(f"Cutting layouts: {len(layouts)}     Total cuts: {total_parts}", 9, color=(70, 70, 70))
        if r["oversized"]:
            over = ", ".join(f'{fmt(p["length"])}"' + (f' ({p["label"]})' if p["label"] else "") for p in r["oversized"])
            why = ("Not nested - longer than the usable stock length, or the available stock quantity ran out"
                   if s.get("stocks") else "Exceeds usable stock length, not nested - needs longer stock or a splice")
            line(f"WARNING: {why}: {over}", 9, color=(200, 120, 30))
        st["y"] += 6

        if summary:
            need(30)
            line(f"Part numbers cut ({len(summary)} distinct, {total_parts} pcs):", 9, True, (10, 10, 10))
            need(n_rows * 11 + 10)
            cv.set_font("courier", False, 8.5)
            cv.set_text_color((50, 50, 50))
            col_w = content_w / n_cols
            for row in range(n_rows):
                for col in range(n_cols):
                    idx = col * n_rows + row
                    if idx < len(summary):
                        it = summary[idx]
                        cv.text(f'{it["qty"]:>3}x  {fmt(it["length"])}"  {it["label"] or "(no label)"}',
                                mx + col * col_w, st["y"] + row * 11)
            st["y"] += n_rows * 11 + 10

        cmap = color_map_for_shape(r["bars"])
        for idx, lay in enumerate(layouts):
            items = sorted(itemize_layout(lay), key=lambda i: -i["length"])
            txt = "   \u00b7   ".join(f'{i["qty"]}x {fmt(i["length"])}"' + (f' ({i["label"]})' if i["label"] else "") for i in items)
            cv.set_font("courier", False, 8)
            lines = wrap(txt, content_w)
            diagram_h = 34
            need(16 + 8 + diagram_h + 8 + len(lines) * 9.5 + 6 + 12 + 16)

            cv.set_font("helvetica", True, 10.5)
            cv.set_text_color((15, 15, 15))
            cv.text(f"Layout {letter_for_index(idx)}", mx, st["y"])
            cv.set_font("helvetica", False, 9)
            cv.set_text_color((90, 90, 90))
            cv.text(f'Repetition {lay["count"]}x     Stock length {fmt(lay.get("S") or s["S"])}"', mx + 70, st["y"])
            st["y"] += 14

            top_s = max([b.get("S") or s["S"] for b in r["bars"]] or [s["S"]])
            draw_bar_diagram(cv, mx, st["y"], content_w * (lay.get("S") or s["S"]) / top_s, diagram_h, lay, s, cmap)
            st["y"] += diagram_h + 10

            cv.set_font("courier", False, 8)
            cv.set_text_color((60, 60, 60))
            for l in lines:
                cv.text(l, mx, st["y"])
                st["y"] += 9.5
            st["y"] += 4

            cuts = len(lay["pieces"])
            cv.set_font("helvetica", False, 8.5)
            cv.set_text_color((30, 90, 50))
            cv.text(f'Cuts: {cuts}     Waste (kerf): {cuts * s["K"]:.3f}"     Remnant: {max(0.0, lay["remaining"]):.3f}"     '
                    f'Left trim: {fmt(s["LT"])}"     Right trim: {fmt(s["RT"])}"', mx, st["y"])
            st["y"] += 18
        if ti == len(tabs) - 1:
            shape_separator()

    other, review_rows = split_review(review_rows)
    if other:
        st["ctx"] = None
        need(60)
        line("OTHER COMPONENTS \u2014 not cut to length, not nested (qty includes the assembly multiplier)", 12, True, (50, 80, 130))
        st["y"] += 2
        cats = []
        for r in other:
            c = str(r.get("category")).upper()
            if c not in cats:
                cats.append(c)
        for c in cats:
            need(30)
            line(f"{c}", 9.5, True, (60, 60, 60))
            st["ctx"] = {"title": c, "size": 9.5, "color": (60, 60, 60)}
            for r in other:
                if str(r.get("category")).upper() != c:
                    continue
                need(13)
                txt = " ".join(x for x in (str(r.get("material") or ""), str(r.get("description") or "")) if x)
                line(f'{fmt(r.get("qty")) if r.get("qty") is not None else "-":>5} x  {str(r.get("part_number") or "?"):<22} {txt}'[:140],
                     8.5, color=(90, 90, 90), family="courier")
            st["y"] += 4
        st["ctx"] = None
        shape_separator()
    if review_rows:
        need(40)
        line("NEEDS REVIEW \u2014 not a recognized cut shape or no usable length, not nested", 12, True, (180, 60, 50))
        st["ctx"] = {"title": "NEEDS REVIEW", "size": 12, "color": (180, 60, 50)}
        st["y"] += 2
        for r in review_rows:
            need(14)
            ln = r.get("length")
            line(f'{r.get("category") or "?"} | {r.get("part_number") or "?"} | {r.get("material") or "?"} | '
                 f'len {fmt(ln) if isinstance(ln, (int, float)) else "-"} | qty {fmt(r.get("qty")) if r.get("qty") is not None else "-"}',
                 8.5, color=(120, 120, 120), family="courier")
    footer()


def _count_pages(make_canvas, job, tabs, review):
    """Dry-run the layout to learn the page count (for 'Page n of N')."""
    cv = make_canvas()
    render_cut_sheets(cv, job, tabs, review)
    return getattr(cv, "pages", None) or len(getattr(cv, "imgs", [])) or None


# --------------------------------------------------------------------------
# Excel cut list
# --------------------------------------------------------------------------

def split_review(review_rows):
    """(other_components, needs_review): rows with a non-CUT category are components, not problems."""
    other, bad = [], []
    for r in review_rows or []:
        cat = str(r.get("category") or "").strip().upper()
        (other if cat and cat != "CUT" else bad).append(r)
    return other, bad


def sheet_name(name, used):
    n = re.sub(r"[\\/?*\[\]:]", "-", name)[:31]
    base, k = n, 2
    while n.lower() in used:
        suffix = f" ({k})"
        n = base[:31 - len(suffix)] + suffix
        k += 1
    used.add(n.lower())
    return n


def write_xlsx(path, job_id, groups, review_rows):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        sys.exit("Writing .xlsx needs openpyxl:  pip install openpyxl")
    wb = Workbook()
    wb.remove(wb.active)
    used = set()
    blue, bold = Font(color="0000FF", italic=True), Font(bold=True)
    for g in groups.values():
        ws = wb.create_sheet(sheet_name(g["name"], used))
        s = g["settings"]
        rows = [("N", g["name"]), ("M", g["M"]),
                ("K", s["K"], "<- default; adjust if cutting process differs"),
                ("LT", s["LT"]), ("RT", s["RT"]),
                ("S", s["S"], "<- default stock length; adjust if this job uses different stock"),
                ("@", "Length ", "Quantity", "Label")]
        for r in rows:
            ws.append(list(r))
        for it in g["items"]:
            row = ["P", it["length"], it["qty"], it.get("part_number")]
            if it.get("category") and str(it["category"]).upper() != "CUT":
                row.append(f"(source category: {it['category']}, not CUT)")
            ws.append(row)
        for r in range(1, 8):
            ws.cell(r, 1).font = bold
        for r in (3, 6):
            ws.cell(r, 3).font = blue
        ws.column_dimensions["A"].width = 6
        ws.column_dimensions["B"].width = 30
        ws.column_dimensions["C"].width = 14
        ws.column_dimensions["D"].width = 18
    other, review_rows = split_review(review_rows)
    if other:
        ws = wb.create_sheet("OTHER COMPONENTS")
        ws.append(["Job", "Category", "Qty", "Part Number", "Material / Description (as listed)"])
        for r in sorted(other, key=lambda x: (str(x.get("category")).upper(), x.get("item") or 0)):
            ws.append([job_id, r.get("category"), r.get("qty"), r.get("part_number"),
                       " ".join(x for x in (str(r.get("material") or ""), str(r.get("description") or "")) if x)])
        for c in ws[1]:
            c.font = bold
        for col, w in zip("ABCDE", (14, 14, 8, 24, 70)):
            ws.column_dimensions[col].width = w
    if review_rows:
        ws = wb.create_sheet("NEEDS REVIEW")
        ws.append(["Job", "Category", "Part Number", "Material (as listed)", "Length", "Qty", "Description"])
        for r in review_rows:
            ws.append([job_id, r.get("category"), r.get("part_number"), r.get("material"),
                       r.get("length"), r.get("qty"), r.get("description")])
        for c in ws[1]:
            c.font = bold
        for col, w in zip("ABCDEFG", (14, 12, 16, 40, 10, 8, 40)):
            ws.column_dimensions[col].width = w
    if not wb.worksheets:
        wb.create_sheet("EMPTY")
    wb.save(path)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def parse_override(text):
    """'Alum:S=300,K=0.125' -> ('alum', {'S':300.0,'K':0.125})"""
    pat, _, kv = text.rpartition(":")
    if not pat or not kv:
        sys.exit(f'Bad --override "{text}". Use  "name part:S=300,K=0.125"')
    out = {}
    for pair in kv.split(","):
        k, _, v = pair.partition("=")
        k = k.strip().upper()
        if k not in ("K", "LT", "RT", "S"):
            sys.exit(f'Bad --override key "{k}" (use K, LT, RT, S)')
        out[k] = float(v)
    return pat.strip().lower(), out


def main(argv=None):
    ap = argparse.ArgumentParser(description="BOM / cut list -> nested saw-cut sheets (PDF, PNG) and Excel cut list.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("Examples:")[1].split("Install:")[0])
    ap.add_argument("input", help=".pdf (BOM drawing), .xlsx/.xls/.csv (cut list), or .json (saved extraction)")
    ap.add_argument("-o", "--out", default=".", help="output folder (default: current folder)")
    ap.add_argument("--formats", default="pdf,png,xlsx", help="comma list of pdf,png,xlsx (default: all three)")
    ap.add_argument("--qty", type=int, default=1, help="assembly quantity - multiplies every quantity (default 1)")
    ap.add_argument("--stock", type=float, help=f"default stock length in inches (default {fmt(DEFAULTS['S'])})")
    ap.add_argument("--kerf", type=float, help=f"default saw kerf K (default {DEFAULTS['K']})")
    ap.add_argument("--lt", type=float, help=f"default left trim (default {DEFAULTS['LT']})")
    ap.add_argument("--rt", type=float, help=f"default right trim (default {DEFAULTS['RT']})")
    ap.add_argument("--override", action="append", default=[], metavar="NAME:S=300,K=0.1",
                    help="per-shape settings for every shape whose name contains NAME (repeatable)")
    ap.add_argument("--exact", action="append", default=[], help=argparse.SUPPRESS)  # "Exact tab name|S=300,K=0.1" (used by the web page)
    ap.add_argument("--job", help="job name for output files (default: from the drawing / file name)")
    ap.add_argument("--api-key", help="Anthropic API key for PDF input (or set ANTHROPIC_API_KEY)")
    ap.add_argument("--model", default=os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODEL), help=f"model for PDF input (default {DEFAULT_MODEL})")
    ap.add_argument("--save-extraction", metavar="FILE.json", help="save the extracted BOM so you can re-run without the API")
    args = ap.parse_args(argv)

    formats = {f.strip().lower() for f in args.formats.split(",") if f.strip()}
    bad = formats - {"pdf", "png", "xlsx"}
    if bad:
        sys.exit(f"Unknown format(s): {', '.join(sorted(bad))} (use pdf, png, xlsx)")
    if not os.path.isfile(args.input):
        sys.exit(f"File not found: {args.input}")
    os.makedirs(args.out, exist_ok=True)

    data = load_input(args.input, args)
    items = data["items"]
    if not items:
        sys.exit("No rows found in the input.")
    qty = max(1, args.qty)
    items = [dict(i, qty=(i.get("qty") or 1) * qty) for i in items]

    defaults = {k: v for k, v in (("S", args.stock), ("K", args.kerf), ("LT", args.lt), ("RT", args.rt)) if v is not None}
    groups, review = build_groups(items, defaults)
    for text in args.override:
        pat, vals = parse_override(text)
        hit = [g for g in groups.values() if pat in g["name"].lower()]
        if not hit:
            print(f'Note: --override "{text}" matched no shape')
        for g in hit:
            g["settings"].update(vals)
    for text in args.exact:
        gname, _, kv = text.rpartition("|")
        if gname in groups:
            for pair in kv.split(","):
                k, _, v = pair.partition("=")
                if k.strip().upper() in ("K", "LT", "RT", "S") and v.strip():
                    groups[gname]["settings"][k.strip().upper()] = float(v)
    if not groups:
        sys.exit("No nestable cut rows found (every row went to NEEDS REVIEW).")

    tabs = [{"name": g["name"], "M": g["M"], "generic": g.get("generic"), "settings": g["settings"], "result": nest_shape(g["items"], g["settings"])}
            for g in groups.values()]

    job = args.job or data.get("job_id") or os.path.splitext(os.path.basename(args.input))[0]
    safe = re.sub(r'[\\/:*?"<>|\s]+', "_", str(job)).strip("_") or "structural"
    base = os.path.join(args.out, f"{safe}_cut_sheets")
    written = []

    if "pdf" in formats:
        try:
            cv = PdfCanvas(base + ".pdf")
        except ImportError:
            sys.exit("PDF output needs reportlab:  pip install reportlab")
        cv.total = _count_pages(lambda: PdfCanvas(io.BytesIO()), job, tabs, review)
        render_cut_sheets(cv, job, tabs, review)
        written += cv.save()
    if "png" in formats:
        try:
            cv = PngCanvas(base)
        except ImportError:
            sys.exit("PNG output needs Pillow:  pip install pillow")
        cv.total = _count_pages(lambda: PngCanvas(base), job, tabs, review)
        render_cut_sheets(cv, job, tabs, review)
        written += cv.save()
    if "xlsx" in formats:
        path = os.path.join(args.out, f"{safe}_cut_list.xlsx")
        write_xlsx(path, job, groups, review)
        written.append(path)

    # ---- console summary ----
    print(f"\nJob: {job}" + (f"   (x{qty} assemblies)" if qty > 1 else ""))
    tot_bars = tot_over = 0
    for t in tabs:
        r = t["result"]
        tot_bars += r["bars_needed"]
        tot_over += len(r["oversized"])
        flag = f"   ** {len(r['oversized'])} oversized piece(s) not nested **" if r["oversized"] else ""
        print(f"  {t['name']:<42} {r['bars_needed']:>3} bar(s){(': ' + stock_mix(r, t['settings'])) if t['settings'].get('stocks') else ' of ' + fmt(t['settings']['S']) + chr(34)}   {r['yield_pct']:5.1f}% yield{flag}")
    print(f"  Total: {tot_bars} stock bars")
    other_rows, bad_rows = split_review(review)
    if other_rows:
        print(f"  {len(other_rows)} other component row(s) (plate / hardware / fasteners...) listed under OTHER COMPONENTS, not nested")
    if bad_rows:
        print(f"  {len(bad_rows)} row(s) need review (unknown shape / no length) - listed in the outputs, not nested")
    for n in data.get("notes", []):
        print("  Note:", n)
    print("\nWrote:")
    for p in written:
        print("  ", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
