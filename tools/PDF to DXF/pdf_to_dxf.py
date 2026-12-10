#!/usr/bin/env python3
"""
PDF flat-pattern -> DXF

Reads vector drawing PDFs (exported from Inventor: "SHEET/PLATE PART & FLAT PATTERN" pages) and writes
one DXF per flat pattern, at true size in inches.

    (no arguments: opens a drop page in the browser)
    python pdf_to_dxf.py  drawing.pdf  [more.pdf ...]  [-o OUTPUT_FOLDER]  [--preview]

  * Each part is drawn at its own scale on the sheet. The scale is worked out by matching the
    part's drawn size to the dimension numbers printed next to it.
  * Layers:  CUT  = outline and holes/slots      BEND = bend lines
  * Dimension lines, arrow heads, the title block and the "BENT" side views are left out.
  * File names come from the part-number label under/next to each part (e.g. A1045-S004.dxf).
  * --preview also writes a PNG of each part (needs matplotlib) so you can check the result.

Needs:  pip install pdfplumber        (matplotlib only for --preview)
Scanned / photographed PDFs will not work: the PDF must contain real lines and arcs.
"""
import argparse
import collections
import math
import os
import re
import sys

try:
    import pdfplumber
except ImportError:
    sys.exit("This script needs pdfplumber.  Install it with:  pip install pdfplumber")

TOL = 0.6            # pt: endpoints closer than this are treated as joined
BEZ_STEPS = 10       # line segments per curve piece in the DXF
MIN_HOLE = 0.25   # inches: smaller circles are tapped-hole marks and are left out (--min-hole)

LABEL_RE = re.compile(r'^[A-Z0-9]+(?:[-_.][A-Z0-9]+)*-[A-Z]{0,2}\d{2,4}[A-Z]?$')


# ------------------------------------------------------------------ geometry --

def bez(p0, p1, p2, p3, n=BEZ_STEPS):
    out = []
    for i in range(1, n + 1):
        t = i / n
        a, b, c, d = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
                    a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]))
    return out


def path_to_points(path):
    pts, cur, start = [], None, None
    for seg in path:
        op = seg[0]
        if op == 'm':
            cur = start = seg[1]
            pts.append(cur)
        elif op == 'l':
            cur = seg[1]
            pts.append(cur)
        elif op == 'c':
            pts += bez(cur, seg[1], seg[2], seg[3])
            cur = seg[3]
        elif op == 'h' and start is not None:
            pts.append(start)
            cur = start
    return pts


def collect(page):
    """Stroked pieces (list of point lists) and arrow-head polygons."""
    strokes, arrows = [], []
    for o in page.lines + page.curves + page.rects:
        if o["object_type"] == "rect":
            pl = [(o["x0"], o["top"]), (o["x1"], o["top"]), (o["x1"], o["bottom"]),
                  (o["x0"], o["bottom"]), (o["x0"], o["top"])]
        else:
            path = o.get("path")
            if not path:
                continue
            pl = path_to_points(path)
        if len(pl) < 2:
            continue
        if o["object_type"] == "curve" and o.get("fill"):
            arrows.append(pl)                       # filled shapes = arrow heads
        else:
            strokes.append(pl)
    return strokes, arrows


class Dsu:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[a] = b


def link_pieces(strokes):
    """Union pieces whose end points meet. Returns components (lists of stroke indexes)."""
    d = Dsu(len(strokes))
    grid = {}
    for i, pl in enumerate(strokes):
        for (x, y) in (pl[0], pl[-1]):
            k = (round(x / TOL), round(y / TOL))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for j in grid.get((k[0] + dx, k[1] + dy), []):
                        d.union(i, j)
            grid.setdefault(k, []).append(i)
    comps = collections.defaultdict(list)
    for i in range(len(strokes)):
        comps[d.find(i)].append(i)
    return list(comps.values())


def bbox_of(strokes, idx):
    xs = [x for i in idx for x, _ in strokes[i]]
    ys = [y for i in idx for _, y in strokes[i]]
    return min(xs), min(ys), max(xs), max(ys)


def inside(a, b, m=0.6):
    return a[0] >= b[0] - m and a[2] <= b[2] + m and a[1] >= b[1] - m and a[3] <= b[3] + m


def area(b):
    return (b[2] - b[0]) * (b[3] - b[1])


def node_key(p):
    return (round(p[0] / TOL), round(p[1] / TOL))


def prune_leaves(strokes, idx):
    """Peel off open-ended pieces (bend dashes, stray lines). Returns (kept, removed)."""
    kept = set(idx)
    while True:
        deg = collections.Counter()
        for i in kept:
            deg[node_key(strokes[i][0])] += 1
            deg[node_key(strokes[i][-1])] += 1
        # merge neighbouring grid cells so a joint that straddles a cell border still counts
        def d_at(p):
            k = node_key(p)
            return sum(deg.get((k[0] + dx, k[1] + dy), 0) for dx in (-1, 0, 1) for dy in (-1, 0, 1))
        leaf = [i for i in kept
                if (d_at(strokes[i][0]) <= 1 or d_at(strokes[i][-1]) <= 1)
                and len(strokes[i]) < 12]                     # long curved pieces are real cut edges (arcs), keep them
        if not leaf:
            break
        kept -= set(leaf)
    return sorted(kept), sorted(set(idx) - kept)


def near_arrow(strokes, idx, arrows, r=2.0):
    pts = [p for i in idx for p in (strokes[i][0], strokes[i][-1])]
    for a in arrows:
        for ax, ay in a:
            for px, py in pts:
                if abs(ax - px) <= r and abs(ay - py) <= r:
                    return True
    return False


# ---------------------------------------------------------------- text / scale --

_FRAC_DEN = (2, 4, 8, 16, 32, 64)


def fraction_values(text):
    """Inch values a dimension word could mean. Stacked fractions come out of the PDF with the digits run
    together (9 1/4 -> '914', 22 1/32 -> '22132', 13/32 -> '1332'), so try every whole/numerator/denominator split."""
    vals = []
    m = re.fullmatch(r'(?:(\d+)[ -])?(\d+)/(\d+)', text)
    if m:
        d = int(m.group(3))
        if d in _FRAC_DEN:
            if m.group(1):                                  # '9 1/4'
                n = int(m.group(2))
                if 0 < n < d:
                    vals.append(int(m.group(1)) + n / d)
            else:                                           # '329/32' = 3 29/32 or 32 9/32 or 29/32
                digits = m.group(2)
                for nl in (1, 2, 3):
                    if nl > len(digits):
                        continue
                    n, whole = int(digits[-nl:]), digits[:-nl]
                    if 0 < n < d and (not whole or whole[0] != '0'):
                        vals.append(int(whole or 0) + n / d)
        return vals
    if re.fullmatch(r'\d{3,7}', text):
        for dl in (1, 2):
            d = int(text[-dl:])
            if d not in _FRAC_DEN or len(text) <= dl:
                continue
            rest = text[:-dl]
            for nl in (1, 2):
                if nl > len(rest):
                    continue
                n = int(rest[-nl:])
                whole = rest[:-nl]
                if 0 < n < d and (not whole or whole[0] != '0'):
                    vals.append(int(whole or 0) + n / d)
    return vals


def number_words(page):
    out = []
    for w in page.extract_words():
        t = w['text']
        pos = ((w['x0'] + w['x1']) / 2, (w['top'] + w['bottom']) / 2)
        if re.fullmatch(r'\d+\.\d{1,3}', t):
            v = float(t)
            if v > 0:
                out.append((v,) + pos)
        elif re.fullmatch(r'\d{1,3}', t):
            if float(t) > 0:
                out.append((float(t),) + pos)             # whole-inch dimension such as 3 or 12
            for v in fraction_values(t):
                out.append((v,) + pos)
        else:
            for v in fraction_values(t):
                out.append((v,) + pos)
    return out


def resolve_scale(w, h, bb, nums, reach=95):
    near = {v for v, x, y in nums
            if bb[0] - reach <= x <= bb[2] + reach and bb[1] - reach <= y <= bb[3] + reach}
    for a in sorted(near, reverse=True):
        s = w / a
        if s < 2 or s > 150:
            continue
        for b in near:
            if abs(h / s - b) <= max(0.012 * b, 0.011):
                resolve_scale.last = (a, b)                   # the printed length and width that matched
                return s
    return None


def resolve_scale_loose(w, h, bb, nums, reach=95):
    """Fallback for bent parts whose second dimension is not the flat pattern's full height:
    use the largest dimension number beside the shape as its overall width/length."""
    near = {v for v, x, y in nums
            if bb[0] - reach <= x <= bb[2] + reach and bb[1] - reach <= y <= bb[3] + reach}
    if not near:
        return None
    a = max(near)
    s = max(w, h) / a
    if s < 2 or s > 150:
        return None
    short = min(w, h) / s
    if any(abs(short - b) <= 0.15 * b for b in near):    # the short side should be near a printed number
        return s
    return None


def rect_dist(bb, x, y):
    dx = max(bb[0] - x, 0, x - bb[2])
    dy = max(bb[1] - y, 0, y - bb[3])
    return math.hypot(dx, dy)


# ------------------------------------------------------------------ DXF writer --

def dxf_write(path, polylines_by_layer, circles_by_layer):
    out = []
    add = out.append
    add("0\nSECTION\n2\nHEADER\n9\n$ACADVER\n1\nAC1009\n9\n$INSUNITS\n70\n1\n0\nENDSEC")
    layers = sorted(set(polylines_by_layer) | set(circles_by_layer))
    add("0\nSECTION\n2\nTABLES\n0\nTABLE\n2\nLAYER\n70\n%d" % len(layers))
    colors = {"CUT": 7, "BEND": 1}
    for L in layers:
        add("0\nLAYER\n2\n%s\n70\n0\n62\n%d\n6\nCONTINUOUS" % (L, colors.get(L, 7)))
    add("0\nENDTAB\n0\nENDSEC")
    add("0\nSECTION\n2\nENTITIES")
    for L, pls in polylines_by_layer.items():
        for pl, closed in pls:
            if len(pl) == 2 and not closed:
                (x1, y1), (x2, y2) = pl
                add("0\nLINE\n8\n%s\n10\n%.5f\n20\n%.5f\n30\n0.0\n11\n%.5f\n21\n%.5f\n31\n0.0" % (L, x1, y1, x2, y2))
                continue
            add("0\nPOLYLINE\n8\n%s\n66\n1\n70\n%d" % (L, 1 if closed else 0))
            for x, y in pl:
                add("0\nVERTEX\n8\n%s\n10\n%.5f\n20\n%.5f\n30\n0.0" % (L, x, y))
            add("0\nSEQEND\n8\n%s" % L)
    for L, cs in circles_by_layer.items():
        for cx, cy, r in cs:
            add("0\nCIRCLE\n8\n%s\n10\n%.5f\n20\n%.5f\n30\n0.0\n40\n%.5f" % (L, cx, cy, r))
    add("0\nENDSEC\n0\nEOF")
    with open(path, "w", encoding="ascii") as f:
        f.write("\n".join(out) + "\n")


def chain_points(strokes, idx):
    """Order the pieces of one closed loop into one point list."""
    pieces = [list(strokes[i]) for i in idx]
    if not pieces:
        return [], False
    loop = pieces.pop(0)
    while pieces:
        end = loop[-1]
        best, flip, bd = None, False, 1e9
        for k, p in enumerate(pieces):
            for f, q in ((False, p[0]), (True, p[-1])):
                dd = math.hypot(q[0] - end[0], q[1] - end[1])
                if dd < bd:
                    best, flip, bd = k, f, dd
        if bd > TOL * 3:
            break
        p = pieces.pop(best)
        if flip:
            p = p[::-1]
        loop += p[1:]
    closed = math.hypot(loop[0][0] - loop[-1][0], loop[0][1] - loop[-1][1]) <= TOL * 3
    return loop, closed


def as_circle(pts, closed):
    if not closed or len(pts) < 12:
        return None
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    rs = [math.hypot(p[0] - cx, p[1] - cy) for p in pts]
    r = sum(rs) / len(rs)
    if r > 0 and max(abs(x - r) for x in rs) / r < 0.01:
        return cx, cy, r
    return None


# ---------------------------------------------------------------------- main --

def point_in_poly(pt, poly):
    x, y = pt
    inside_ = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-12) + x1:
            inside_ = not inside_
    return inside_


def is_text_underline(pl, words):
    """True for a horizontal line sitting just under a printed word (an underline)."""
    if len(pl) != 2 or abs(pl[0][1] - pl[1][1]) > 0.6:
        return False
    y = (pl[0][1] + pl[1][1]) / 2
    x0, x1 = min(pl[0][0], pl[1][0]), max(pl[0][0], pl[1][0])
    for w in words:
        if w['x0'] - 5 <= x0 and x1 <= w['x1'] + 5 and w['bottom'] - 2 <= y <= w['bottom'] + 5:
            return True
    return False


def process_page(page, pdf_name, pno, outdir, preview, log):
    strokes, arrows = collect(page)
    comps = link_pieces(strokes)
    boxes = [bbox_of(strokes, c) for c in comps]
    H = page.height
    bent = [(w['x0'], w['top'], w['x1'], w['bottom']) for w in page.extract_words() if w['text'].upper() == 'BENT']
    nums = number_words(page)
    words = page.extract_words()
    try:                                                   # widely spaced text splits into single letters
        words = words + page.extract_words(x_tolerance=9, y_tolerance=2)
    except Exception:
        pass
    # a part label is the underlined part number; ignore the drawing number in the title block
    labels = [((w['x0'] + w['x1']) / 2, (w['top'] + w['bottom']) / 2, w['text']) for w in words
              if LABEL_RE.match(w['text']) and re.search(r'\d{3}', w['text'])
              and not ((w['x0'] + w['x1']) / 2 > page.width * 0.62 and (w['top'] + w['bottom']) / 2 > H * 0.84)]

    seen_l, uniq = set(), []                               # same label found by both word passes
    for l in labels:
        k = (l[2], round(l[0] / 6), round(l[1] / 6))
        if k not in seen_l:
            seen_l.add(k)
            uniq.append(l)
    labels = uniq

    cand = []
    for ci, bb in enumerate(boxes):
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        if min(w, h) < 8 or max(w, h) < 40 or w > page.width * 0.9:
            continue
        if bb[0] > page.width * 0.6 and bb[1] > H * 0.84:
            continue                                     # title block
        dmin = min([rect_dist(bb, (b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in bent] or [1e9])
        if dmin < 40 or (dmin < 75 and max(w, h) < 90):   # near a 'BENT' caption; small bits count from further away
            continue                                     # "BENT" side / edge view
        cand.append(ci)
    parts = [ci for ci in cand
             if not any(o != ci and inside(boxes[ci], boxes[o]) and area(boxes[o]) > area(boxes[ci]) for o in cand)]

    made, unresolved = [], []
    resolved = []
    scales = {}
    for ci in sorted(parts, key=lambda c: (boxes[c][1], boxes[c][0])):
        bb = boxes[ci]
        s = resolve_scale(bb[2] - bb[0], bb[3] - bb[1], bb, nums)
        if s is not None:
            _a, _b = resolve_scale.last
            scales[ci] = ((bb[2] - bb[0]) / _a, (bb[3] - bb[1]) / _b)     # snap each side to its printed dimension
        if s is None:
            kept0, _rm = prune_leaves(strokes, comps[ci])      # size from the cleaned-up outline, not the raw
            pts0, _c0 = chain_points(strokes, kept0) if kept0 else ([], False)   # shape (leaders/arrows attached)
            if pts0:
                bb2 = (min(p[0] for p in pts0), min(p[1] for p in pts0), max(p[0] for p in pts0), max(p[1] for p in pts0))
                s = resolve_scale_loose(bb2[2] - bb2[0], bb2[3] - bb2[1], bb, nums)
                if s is not None:
                    boxes[ci] = bb2
                    bb = bb2
            if s is not None:
                log("  page %d  note: shape at x=%.0f y=%.0f sized from its overall dimension only (bent part?) - check it" % (pno, bb[0], bb[1]))
        if s is None:
            if bb[1] < H * 0.78:
                unresolved.append(bb)
            continue
        resolved.append((ci, s))
    # give each label to the closest part (closest pairs first)
    pairs = sorted((rect_dist(boxes[ci], lx, ly), ci, li)
                   for ci, _ in resolved for li, (lx, ly, _t) in enumerate(labels))
    label_of, taken = {}, set()
    for d, ci, li in pairs:
        if d < 260 and ci not in label_of and li not in taken:
            label_of[ci] = li
            taken.add(li)
    for ci, s in resolved:
        bb = boxes[ci]
        if label_of and ci not in label_of:
            log("  page %d  note: unlabeled shape at x=%.0f y=%.0f (%.1f x %.1f in) left out - extra view, not a part"
                % (pno, bb[0], bb[1], (bb[2] - bb[0]) / s, (bb[3] - bb[1]) / s))
            continue
        # which pieces belong to this part: its own loop(s) + everything inside it that is not a dimension
        outline_kept, outline_removed = prune_leaves(strokes, comps[ci])
        cut_groups = [outline_kept] if outline_kept else []
        bend_idx = list(outline_removed)
        for oc, ob in enumerate(boxes):
            if oc == ci or not inside(ob, bb):
                continue
            if near_arrow(strokes, comps[oc], arrows):
                continue                                  # dimension line
            kept, removed = prune_leaves(strokes, comps[oc])
            if kept:
                cut_groups.append(kept)
            bend_idx += removed
        # the outline group may hold several loops; keep as one entity set
        poly = collections.defaultdict(list)
        circ = collections.defaultdict(list)
        X0, Y1 = bb[0], bb[3]
        sx, sy = scales.get(ci, (s, s))

        def conv(pts):
            return [((x - X0) / sx, (Y1 - y) / sy) for x, y in pts]
        hole_centres, skipped_small = [], 0
        for g in cut_groups:
            pts, closed = chain_points(strokes, g)
            if not pts:
                continue
            gx0, gx1 = min(p[0] for p in pts), max(p[0] for p in pts)
            gy0, gy1 = min(p[1] for p in pts), max(p[1] for p in pts)
            if g is not outline_kept and closed and max(gx1 - gx0, gy1 - gy0) / s < MIN_HOLE:
                skipped_small += 1                        # tapped-hole mark / tiny circle: not cut in the DXF
                hole_centres.append(((gx0 + gx1) / 2, (gy0 + gy1) / 2))
                continue
            if (g is not outline_kept and closed and max(gx1 - gx0, gy1 - gy0) / s < 3.0
                    and abs((gx1 - gx0) - (gy1 - gy0)) < 0.12 * max(gx1 - gx0, gy1 - gy0)):
                hole_centres.append(((gx0 + gx1) / 2, (gy0 + gy1) / 2))
            c = as_circle(pts, closed)
            if c:
                cx, cy, r = c
                circ["CUT"].append(((cx - X0) / sx, (Y1 - cy) / sy, r / ((sx + sy) / 2)))
            else:
                poly["CUT"].append((conv(pts), closed))
        outline_pts, _oc = chain_points(strokes, outline_kept) if outline_kept else ([], False)
        for i in bend_idx:
            pl = strokes[i]
            if outline_pts and not point_in_poly(((pl[0][0] + pl[-1][0]) / 2, (pl[0][1] + pl[-1][1]) / 2), outline_pts):
                continue                                  # outside the part (dimension extension line)
            if is_text_underline(pl, words):
                continue                                  # underline of a label, not a bend
            mx, my = (pl[0][0] + pl[-1][0]) / 2, (pl[0][1] + pl[-1][1]) / 2
            ln = math.hypot(pl[0][0] - pl[-1][0], pl[0][1] - pl[-1][1]) / s
            if ln < 2.0 and any(math.hypot(mx - hx, my - hy) / s < 1.3 for hx, hy in hole_centres):
                continue                                  # centre mark of a hole, not a bend
            if len(pl) == 2 and math.hypot(pl[0][0] - pl[1][0], pl[0][1] - pl[1][1]) > 4:
                poly["BEND"].append((conv(pl), False))
        # name + material
        cx_, cy_ = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        best = None
        if ci in label_of:
            lx, ly, txt = labels[label_of[ci]]
            best = (0, lx, ly, txt)
        name = best[3] if best else "page%d_part%d_NO_LABEL" % (pno, len(made) + 1)
        material = ""
        if best:
            try:
                crop = page.crop((max(0, best[1] - 140), max(0, best[2] - 8), min(page.width, best[1] + 180), min(H, best[2] + 70)))
                m = re.search(r'MATERIAL:\s*([^\n]+)', crop.extract_text() or "")
                material = re.sub(r'^(\d) (\d)"', r'\1/\2"', m.group(1).strip()) if m else ""
            except Exception:
                pass
        wi, hi = (bb[2] - bb[0]) / sx, (bb[3] - bb[1]) / sy
        fname = re.sub(r'[^A-Za-z0-9._-]+', '_', name) + ".dxf"
        path = os.path.join(outdir, fname)
        k = 2
        while os.path.exists(path):
            path = os.path.join(outdir, re.sub(r'[^A-Za-z0-9._-]+', '_', name) + "_%d.dxf" % k)
            k += 1
        dxf_write(path, poly, circ)
        nbend = len(poly.get("BEND", []))
        if skipped_small:
            log("  page %d  note: %s left out %d small hole mark(s) under %.2f in (tapped holes?)" % (pno, name, skipped_small, MIN_HOLE))
        nholes = len(poly.get("CUT", [])) + len(circ.get("CUT", [])) - 1
        log("  page %d  %-14s %7.3f x %7.3f in  holes/slots: %-3d bend segments: %-3d %s -> %s"
            % (pno, name, wi, hi, nholes, nbend, material, os.path.basename(path)))
        made.append((path, poly, circ, name))
        if preview:
            write_preview(path[:-4] + ".png", poly, circ, name, wi, hi)
    for bb in unresolved:
        log("  page %d  WARNING: a shape at x=%.0f y=%.0f (%.0f x %.0f pt) was skipped - could not match its size to a dimension"
            % (pno, bb[0], bb[1], bb[2] - bb[0], bb[3] - bb[1]))
    return made


def write_preview(png, poly, circ, name, wi, hi):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    fig, ax = plt.subplots(figsize=(10, max(1.5, 10 * hi / max(wi, 0.1) + 0.8)))
    for L, pls in poly.items():
        for pl, closed in pls:
            xs, ys = zip(*pl)
            ax.plot(xs, ys, color="red" if L == "BEND" else "black", lw=1, ls="--" if L == "BEND" else "-")
    for L, cs in circ.items():
        for cx, cy, r in cs:
            ax.add_patch(plt.Circle((cx, cy), r, fill=False, color="black", lw=1))
    ax.set_aspect("equal")
    ax.set_title("%s   %.3f x %.3f in" % (name, wi, hi))
    fig.savefig(png, dpi=90, bbox_inches="tight")
    plt.close(fig)


def cli_main(argv):
    ap = argparse.ArgumentParser(description="Vector PDF flat patterns -> DXF")
    ap.add_argument("pdfs", nargs="+")
    ap.add_argument("-o", "--out", default=None, help="output folder (default: <pdf name>_dxf next to each PDF)")
    ap.add_argument("--min-hole", type=float, default=0.25, help="leave out holes smaller than this many inches across (tapped-hole marks); 0 keeps all")
    ap.add_argument("--preview", action="store_true", help="also write a PNG preview of each part")
    a = ap.parse_args(argv)
    global MIN_HOLE
    MIN_HOLE = a.min_hole
    total = 0
    for pdf_path in a.pdfs:
        base = os.path.splitext(os.path.basename(pdf_path))[0]
        outdir = a.out or os.path.join(os.path.dirname(os.path.abspath(pdf_path)), base + "_dxf")
        os.makedirs(outdir, exist_ok=True)
        print("Reading", pdf_path)
        with pdfplumber.open(pdf_path) as pdf:
            for pno, page in enumerate(pdf.pages, 1):
                total += len(process_page(page, base, pno, outdir, a.preview, print))
        print("  DXF files written to", outdir)
    print("Done: %d part(s)." % total)


def convert_pdf(pdf_path, base, outdir):
    """Convert one PDF for the web page. Returns (files, log lines)."""
    os.makedirs(outdir, exist_ok=True)
    lines = []
    files = []
    with pdfplumber.open(pdf_path) as pdf:
        for pno, page in enumerate(pdf.pages, 1):
            try:
                made = process_page(page, base, pno, outdir, False, lines.append)
            except Exception as e:  # noqa: BLE001
                lines.append("  page %d  ERROR: %s" % (pno, e))
                continue
            for m in made:
                files.append(os.path.basename(m[0]))
    return files, lines


TITLE = "PDF to DXF"

PAGE = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PDF to DXF</title>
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
<h1>PDF to DXF</h1><p class="sub">Drop a drawing PDF with flat patterns. You get one true-size DXF per part (layers CUT and BEND).</p>
<div class="card"><div id="drop">Drop a PDF here, or click to choose one<input id="f" type="file" accept=".pdf,application/pdf" style="display:none"></div></div>
<div class="card" id="out" style="display:none"></div>
<p class="mut">Works on vector PDFs (exported from CAD), not scans or photos. Tapped-hole marks under 1/4 inch are left out. Check each DXF before cutting.</p>
</main><script>
const $=s=>document.getElementById(s),esc=x=>String(x).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const d=$('drop'),f=$('f');
d.onclick=()=>f.click();f.onchange=()=>f.files[0]&&go(f.files[0]);
d.ondragover=e=>{e.preventDefault();d.classList.add('over')};d.ondragleave=()=>d.classList.remove('over');
d.ondrop=e=>{e.preventDefault();d.classList.remove('over');e.dataTransfer.files[0]&&go(e.dataTransfer.files[0])};
async function go(file){
  const o=$('out');o.style.display='block';o.innerHTML='Reading '+esc(file.name)+' ... this can take a minute for big drawings.';
  try{const r=await fetch('/api/convert?name='+encodeURIComponent(file.name),{method:'POST',body:file});
    const j=await r.json();
    if(!j.ok){o.innerHTML='<b>Could not read this PDF.</b><pre>'+esc(j.message||'')+'</pre>';return;}
    let h='<b>'+j.files.length+' part'+(j.files.length==1?'':'s')+' written</b>';
    if(j.files.length){h+=' &nbsp; <a class="b" href="/zip/'+j.run+'">Download all (zip)</a> &nbsp; <button onclick="openFolder('+j.run+')">Open folder</button>';
      h+='<p class="mut">Saved in: '+esc(j.folder)+'</p><table>'+j.files.map(n=>'<tr><td>'+esc(n)+'</td><td><a class="l" href="/dl/'+j.run+'/'+encodeURIComponent(n)+'">Download</a></td></tr>').join('')+'</table>';}
    else h+='<p>No flat patterns were found. See the notes below.</p>';
    h+='<p class="mut">Notes</p><pre>'+esc(j.log.join('\n'))+'</pre>';o.innerHTML=h;
  }catch(e){o.innerHTML='Something went wrong: '+esc(e);}
  f.value='';}
function openFolder(r){fetch('/api/open/'+r,{method:'POST'});}
</script></body></html>'''

RUNS = {}


def main():
    import io
    import json
    import socket
    import subprocess
    import tempfile
    import threading
    import time
    import urllib.parse
    import webbrowser
    import zipfile
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    argv = sys.argv[1:]
    if argv:
        cli_main(argv)
        return 0

    root = os.path.join(os.path.expanduser("~"), "Documents", "Fuse Tools", "PDF to DXF")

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
                        self._send(200, fh.read(), "application/dxf",
                                   {"Content-Disposition": 'attachment; filename="%s"' % name})
                    return
            if parts[0] == "zip" and len(parts) == 2 and parts[1].isdigit() and int(parts[1]) in RUNS:
                d = RUNS[int(parts[1])]
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                    for n in sorted(os.listdir(d)):
                        if n.lower().endswith(".dxf"):
                            z.write(os.path.join(d, n), n)
                self._send(200, buf.getvalue(), "application/zip",
                           {"Content-Disposition": 'attachment; filename="%s.zip"' % os.path.basename(d)})
                return
            self._send(404, b"")

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            parts = u.path.strip("/").split("/")
            if u.path == "/api/convert":
                try:
                    q = urllib.parse.parse_qs(u.query)
                    name = os.path.basename(q.get("name", ["drawing.pdf"])[0])
                    base = re.sub(r'[\\/:*?"<>|]+', "_", os.path.splitext(name)[0]) or "drawing"
                    n = int(self.headers.get("Content-Length", "0"))
                    data = self.rfile.read(n)
                    tmp = os.path.join(tempfile.gettempdir(), "fuse_pdf_%d.pdf" % int(time.time() * 1000))
                    with open(tmp, "wb") as fh:
                        fh.write(data)
                    run = int(time.time() * 1000) % 10**9
                    outdir = os.path.join(root, base + "_dxf")
                    try:
                        files, lines = convert_pdf(tmp, base, outdir)
                    finally:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                    RUNS[run] = outdir
                    self._send(200, json.dumps({"ok": True, "run": run, "folder": outdir,
                                                "files": files, "log": lines}))
                except Exception as e:  # noqa: BLE001
                    self._send(200, json.dumps({"ok": False, "message": str(e)}))
                return
            if len(parts) == 3 and parts[:2] == ["api", "open"] and parts[2].isdigit() and int(parts[2]) in RUNS:
                d = RUNS[int(parts[2])]
                try:
                    if os.name == "nt":
                        os.startfile(d)  # noqa: S606
                    elif sys.platform == "darwin":
                        subprocess.Popen(["open", d])
                    else:
                        subprocess.Popen(["xdg-open", d])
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
