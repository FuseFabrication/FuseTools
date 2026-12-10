#!/usr/bin/env python3
"""
Sheet Metal Nesting Tool  (single file)
Run:  python nest_tool.py     -> opens the tool in your web browser.
Needs: numpy scipy pillow matplotlib openpyxl   (START_NESTER.bat installs these for you)
Reads LINE/ARC/CIRCLE/LWPOLYLINE DXFs; writes one nested DXF per sheet, PNG previews and an Excel report.
"""
"""Pure-Python/numpy DXF nester (LINE/ARC/CIRCLE only). No shapely/ezdxf needed."""
import math, os, json, re
VERSION = '2.2'
LEAD, SMALL = 0.25, 0.5   # lead-in length and center-pierce threshold (in); set per run
import numpy as np
from PIL import Image, ImageDraw
from scipy.signal import fftconvolve
from scipy.ndimage import binary_dilation

CELL = 0.125          # grid resolution (in)
SS = 8                # supersample per cell
GAP = 0.5
MARGIN = 0.5
SLACK = 0.2           # extra cells of conservatism in dilation (0.025")
SHEETS = [(48, 96), (48, 120), (48, 144), (60, 96), (60, 120), (60, 144), (72, 96), (72, 120), (72, 144)]

# ---------------------------------------------------------------- DXF read
UNIT_TO_IN = {0: 1.0, 1: 1.0, 2: 12.0, 4: 1 / 25.4, 5: 1 / 2.54, 6: 1 / 0.0254}
SKIP = {'TEXT', 'MTEXT', 'DIMENSION', 'POINT', 'ATTDEF', 'ATTRIB', 'INSERT_SKIP', 'VERTEX', 'SEQEND'}

def _bulge_arc(p0, p1, b):
    """LWPOLYLINE bulge segment -> ('ARC', center, r, a0, a1) CCW."""
    th = 4 * math.atan(b)
    d = math.dist(p0, p1)
    r = d / (2 * math.sin(abs(th) / 2))
    mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
    h = r * math.cos(abs(th) / 2)
    ux, uy = (p1[0] - p0[0]) / d, (p1[1] - p0[1]) / d
    sgn = 1 if b > 0 else -1
    cx, cy = mx - sgn * uy * h, my + sgn * ux * h
    a0 = math.degrees(math.atan2(p0[1] - cy, p0[0] - cx)) % 360
    a1 = math.degrees(math.atan2(p1[1] - cy, p1[0] - cx)) % 360
    return ('ARC', (cx, cy), r, a0, a1) if b > 0 else ('ARC', (cx, cy), r, a1, a0)

IGNORE_LAYER = re.compile(r'bend|center|hidden|dim|symbol|text|note|construct|defpoint|hatch|phantom|title|border|annot|tangent|viewport', re.I)

def _ellipse_pts(e):
    """Tessellate a DXF ELLIPSE (full or elliptical arc) to a polyline."""
    cx, cy = e.get(10, 0.0), e.get(20, 0.0)
    mx, my = e.get(11, 1.0), e.get(21, 0.0)
    ratio = e.get(40, 1.0)
    t0, t1 = e.get(41, 0.0), e.get(42, 2 * math.pi)
    sgn = -1.0 if e.get(230, 1.0) < 0 else 1.0
    if t1 <= t0: t1 += 2 * math.pi
    a = math.hypot(mx, my); r = max(a, a * ratio, 1e-6)
    step = 2 * math.acos(max(0.0, 1 - 0.004 / r)) if r > 0.004 else 0.5
    n = max(16, int(math.ceil((t1 - t0) / max(step, 1e-3))))
    pts = []
    for k in range(n + 1):
        t = t0 + (t1 - t0) * k / n
        c, s_ = math.cos(t), math.sin(t)
        pts.append((cx + c * mx + s_ * ratio * (-my) * sgn, cy + c * my + s_ * ratio * mx * sgn))
    return pts

def _spline_pts(e):
    """Tessellate a DXF SPLINE (B-spline / NURBS, or fit-point spline) to a polyline."""
    from scipy.interpolate import BSpline, make_interp_spline
    deg = int(e.get(71, 3))
    cx, cy = e.get('cx', []), e.get('cy', [])
    closed = int(e.get(70, 0)) & 1
    kn = e.get('kn', [])
    if len(cx) >= deg + 1 and len(kn) == len(cx) + deg + 1:
        c = np.column_stack([cx, cy]); w = np.array(e.get('wt', []) or [])
        if len(w) == len(c) and not np.allclose(w, w[0]):
            h = BSpline(np.array(kn), np.column_stack([c * w[:, None], w]), deg)
            rough = int(np.clip(np.sum(np.hypot(*np.diff(c, axis=0).T)) / 0.02, 48, 6000))
            t = np.linspace(kn[deg], kn[-deg - 1], rough); v = h(t); pts = v[:, :2] / v[:, 2:3]
        else:
            sp = BSpline(np.array(kn), c, deg)
            rough = int(np.clip(np.sum(np.hypot(*np.diff(c, axis=0).T)) / 0.02, 48, 6000))
            t = np.linspace(kn[deg], kn[-deg - 1], rough); pts = sp(t)
    elif len(e.get('fx', [])) >= 2:
        f = np.column_stack([e['fx'], e['fy']])
        k = min(3, len(f) - 1)
        d = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(f, axis=0).T))])
        sp = make_interp_spline(d, f, k=k)
        t = np.linspace(0, d[-1], int(np.clip(d[-1] / 0.02, 48, 6000))); pts = sp(t)
    else:
        raise ValueError('SPLINE without usable control or fit points')
    dense = [tuple(p) for p in pts]
    pts = [dense[0]]
    for q in dense[1:-1]:
        if math.dist(q, pts[-1]) >= 0.01: pts.append(q)
    if math.dist(dense[-1], pts[-1]) < 0.004 and len(pts) > 1: pts[-1] = dense[-1]
    else: pts.append(dense[-1])
    if closed and math.dist(pts[0], pts[-1]) > 1e-9: pts.append(pts[0])
    return pts

def read_dxf(path):
    """Reads LINE / ARC / CIRCLE / LWPOLYLINE (with bulges) from a DXF. Returns (entities_in_inches, notes)."""
    with open(path, 'r', errors='ignore') as f:
        lines = [l.rstrip('\r\n') for l in f]
    pairs = []
    for i in range(0, len(lines) - 1, 2):
        try: pairs.append((int(lines[i].strip()), lines[i + 1].strip()))
        except ValueError: pass
    unit = 1
    for n, (code, val) in enumerate(pairs):
        if code == 9 and val == '$INSUNITS' and n + 1 < len(pairs):
            try: unit = int(float(pairs[n + 1][1]))
            except ValueError: pass
            break
    sc = UNIT_TO_IN.get(unit, 1.0)
    ents, cur, inent = [], None, False
    for code, val in pairs:
        if code == 0:
            if cur is not None: ents.append(cur); cur = None
            if val == 'ENDSEC': inent = False
            elif inent: cur = {'type': val, 'v': []}
        elif code == 2 and val == 'ENTITIES':
            inent = True
        elif cur is not None:
            if cur['type'] == 'LWPOLYLINE' and code in (10, 20, 42):
                x = float(val)
                if code == 10: cur['v'].append([x, 0.0, 0.0])
                elif code == 20 and cur['v']: cur['v'][-1][1] = x
                elif code == 42 and cur['v']: cur['v'][-1][2] = x
            elif code == 8:
                cur.setdefault('layer', val)
            elif cur['type'] == 'SPLINE' and code in (10, 20, 11, 21, 40, 41):
                cur.setdefault({10: 'cx', 20: 'cy', 11: 'fx', 21: 'fy', 40: 'kn', 41: 'wt'}[code], []).append(float(val))
            elif code in (10, 11, 20, 21, 40, 41, 42, 50, 51, 70, 71, 230):
                cur.setdefault(code, float(val))
    if cur is not None: ents.append(cur)
    out, notes = [], set()
    S = lambda p: (p[0] * sc, p[1] * sc)
    skipped = {}
    for e in ents:
        t = e['type']
        if t in ('LINE', 'ARC', 'CIRCLE', 'LWPOLYLINE', 'SPLINE', 'ELLIPSE') and IGNORE_LAYER.search(e.get('layer', '')):
            skipped[e.get('layer', '')] = skipped.get(e.get('layer', ''), 0) + 1
            continue
        if t == 'ELLIPSE':
            pts = _ellipse_pts(e)
            for a_, b_ in zip(pts[:-1], pts[1:]):
                if math.dist(a_, b_) > 1e-9: out.append(('LINE', S(a_), S(b_)))
            continue
        if t == 'SPLINE':
            pts = _spline_pts(e)
            for a_, b_ in zip(pts[:-1], pts[1:]):
                if math.dist(a_, b_) > 1e-9: out.append(('LINE', S(a_), S(b_)))
            continue
        if t == 'LINE': out.append(('LINE', S((e[10], e[20])), S((e[11], e[21]))))
        elif t == 'ARC': out.append(('ARC', S((e[10], e[20])), e[40] * sc, e[50], e[51]))
        elif t == 'CIRCLE': out.append(('CIRCLE', S((e[10], e[20])), e[40] * sc))
        elif t == 'LWPOLYLINE':
            v = e['v']; closed = int(e.get(70, 0)) & 1
            n = len(v)
            for q in range(n if closed else n - 1):
                p0, p1, b = v[q][:2], v[(q + 1) % n][:2], v[q][2]
                if math.dist(p0, p1) < 1e-9: continue
                if abs(b) < 1e-9: out.append(('LINE', S(p0), S(p1)))
                else:
                    a = _bulge_arc(p0, p1, b)
                    out.append(('ARC', S(a[1]), a[2] * sc, a[3], a[4]))
        elif t in SKIP: notes.add('ignored ' + t)
        else:
            raise ValueError('unsupported entity %s (explode/convert to lines, arcs and circles first)' % t)
    for lay, n_ in skipped.items(): notes.add('ignored layer "%s" (%d items: bend lines / notes are not cut)' % (lay, n_))
    return out, sorted(notes)

def arc_pts(c, r, a0, a1, tol=0.005):
    sweep = (a1 - a0) % 360.0
    if sweep == 0: sweep = 360.0
    step = math.degrees(2 * math.acos(max(0.0, 1 - tol / r))) if r > tol else 30
    n = max(2, int(math.ceil(sweep / step)))
    return [(c[0] + r * math.cos(math.radians(a0 + sweep * k / n)),
             c[1] + r * math.sin(math.radians(a0 + sweep * k / n))) for k in range(n + 1)]

def seg_pts(e):
    if e[0] == 'LINE':
        return [e[1], e[2]]
    if e[0] == 'ARC':
        return arc_pts(e[1], e[2], e[3], e[4])
    if e[0] == 'CIRCLE':
        p = arc_pts(e[1], e[2], 0, 360)
        return p

def poly_area(p):
    a = 0.0
    for i in range(len(p)):
        x0, y0 = p[i]; x1, y1 = p[(i + 1) % len(p)]
        a += x0 * y1 - x1 * y0
    return a / 2

def build_loops(ents, tol=6e-3):
    circles = [e for e in ents if e[0] == 'CIRCLE']
    segs = [e for e in ents if e[0] != 'CIRCLE']
    used = [False] * len(segs)
    pts = [seg_pts(e) for e in segs]
    loops = []
    for s in range(len(segs)):
        if used[s]: continue
        used[s] = True
        chain = list(pts[s])
        start = chain[0]
        for _ in range(len(segs) + 2):
            end = chain[-1]
            if math.dist(end, start) < tol and len(chain) > 2:
                break
            found = False
            for k in range(len(segs)):
                if used[k]: continue
                p = pts[k]
                if math.dist(p[0], end) < tol:
                    chain += p[1:]; used[k] = True; found = True; break
                if math.dist(p[-1], end) < tol:
                    chain += p[::-1][1:]; used[k] = True; found = True; break
            if not found: break
        if math.dist(chain[-1], chain[0]) >= tol:
            raise ValueError('open contour')
        loops.append(chain[:-1])
    for c in circles:
        loops.append(seg_pts(c)[:-1])
    return loops

def build_loops_graph(ents, tol=0.06):
    """Fallback for messy contours (overlapping/duplicate lines, tiny gaps, slits):
    traces the outer boundary of each connected piece through a planar graph."""
    circles = [e for e in ents if e[0] == 'CIRCLE']
    segs = [seg_pts(e) for e in ents if e[0] != 'CIRCLE']
    nodes = []
    def node(p):
        for i, n in enumerate(nodes):
            if abs(n[0] - p[0]) < tol and abs(n[1] - p[1]) < tol and math.dist(n, p) < tol: return i
        nodes.append(p); return len(nodes) - 1
    edges, seen = [], set()
    for p in segs:
        a, b = node(p[0]), node(p[-1])
        if a == b: continue
        k = (min(a, b), max(a, b))
        if k in seen: continue          # duplicate / overlapping edge between the same two points
        seen.add(k); edges.append((a, b, p))
    hes = []   # half-edges: (u, v, pts)
    for a, b, p in edges:
        hes.append((a, b, p)); hes.append((b, a, p[::-1]))
    out = {}
    for i, (u, v, p) in enumerate(hes):
        q = next((x for x in p[1:] if math.dist(x, p[0]) > 1e-9), p[-1])
        out.setdefault(u, []).append((math.atan2(q[1] - p[1][1] if False else q[1] - p[0][1], q[0] - p[0][0]), i))
    for u in out: out[u].sort()
    pos = {u: {i: k for k, (ang, i) in enumerate(l)} for u, l in out.items()}
    used = [False] * len(hes)
    faces = []
    for h0 in range(len(hes)):
        if used[h0]: continue
        h, poly = h0, []
        while not used[h]:
            used[h] = True
            u, v, p = hes[h]
            poly += p[:-1]
            twin = h ^ 1
            lst = out[v]; k = pos[v][twin]
            h = lst[k - 1][1]
        if len(poly) >= 3: faces.append((poly, u))
    # components via union-find on nodes
    par = list(range(len(nodes)))
    def find(x):
        while par[x] != x: par[x] = par[par[x]]; x = par[x]
        return x
    for a, b, _ in edges: par[find(a)] = find(b)
    best = {}
    for poly, u in faces:
        ar = poly_area(poly)
        c = find(hes[[i for i, h in enumerate(hes) if h[0] == u][0]][0]) if False else find(u)
        if c not in best or ar < best[c][0]: best[c] = (ar, poly)
    loops = []
    for c, (ar, poly) in best.items():
        loops.append(poly[::-1])
    for c in circles: loops.append(seg_pts(c)[:-1])
    return loops


# =====================================================================
#  Pierce-time table (edit here if your machine's numbers change)
#  rows: (min thickness mm, max thickness mm, fastest seconds, slowest seconds)
# =====================================================================
PIERCE_TABLE = {
    'carbon steel':    {'gas': 'O2', 'rows': [(2, 6, 0.0, 0.2), (12, 15, 0.5, 1.0), (20, 25, 1.0, 2.0), (30, 40, 2.0, 3.0)]},
    'stainless steel': {'gas': 'N2', 'rows': [(2, 6, 0.0, 0.3), (12, 20, 1.0, 2.0), (25, 30, 2.0, 3.5)]},
    'aluminum':        {'gas': 'N2', 'rows': [(3, 10, 0.5, 1.5), (15, 20, 1.5, 3.0)]},
    'copper':          {'gas': 'O2', 'rows': [(2, 5, 0.2, 0.5), (6, 10, 1.0, 2.0), (12, 1e9, 2.5, 4.0)]},
}
# sheet gauge -> inches (carbon: Manufacturers' Standard; stainless: nominal stainless; aluminum/copper: Brown & Sharpe)
GAUGE_IN = {
    'carbon steel':    {7: .1793, 8: .1644, 9: .1495, 10: .1345, 11: .1196, 12: .1046, 13: .0897, 14: .0747, 15: .0673, 16: .0598, 18: .0478, 20: .0359, 22: .0299, 24: .0239, 26: .0179, 28: .0149},
    'stainless steel': {7: .1875, 8: .1719, 10: .1406, 11: .1250, 12: .1094, 13: .0937, 14: .0781, 16: .0625, 18: .0500, 20: .0375, 22: .0312, 24: .0250, 26: .0188, 28: .0156},
    'aluminum':        {6: .1620, 7: .1443, 8: .1285, 9: .1144, 10: .1019, 11: .0907, 12: .0808, 14: .0641, 16: .0508, 18: .0403, 20: .0320, 22: .0253, 24: .0201},
}
GAUGE_IN['copper'] = GAUGE_IN['aluminum']
GAUGE_IN['brass'] = GAUGE_IN['aluminum']
GAUGE_IN['galvanized'] = GAUGE_IN['carbon steel']


# =====================================================================
#  Machine feedrate table - Mazak Optiplex Fiber III 8000 W, "Feedrate Estimates" Aug 2019
#  rows: (thickness in, feed low IPM, feed high IPM, pierce s, nozzle, pressure MPa, gas usage SCFH)
# =====================================================================
MACHINE = {
 ('carbon steel', 'O2'): [(.036,400,430,.01,'1.2 PN',.55,100),(.048,330,370,.03,'1.2 PN',.60,185),(.060,320,360,.10,'1.2 PN',.60,185),(.075,260,290,.10,'1.2 PN',.75,300),(.090,220,245,.10,'1.2 PN',.80,360),(.105,185,200,.10,'1.5 PN',.70,295),(.120,155,175,.10,'1.5 PN',.70,295),(.135,150,175,.10,'1.2 PW',.07,30),(.160,145,165,.10,'1.2 PW',.07,30),(.188,140,155,.10,'1.2 PW',.07,30),(.250,117,127,.15,'1.2 PW',.06,25),(.312,98,108,.20,'1.2 PW',.07,25),(.375,90,100,.20,'1.2 PN',.06,25),(.500,72,80,.20,'1.2 PN',.06,25),(.625,56,62,.25,'1.2 PN',.06,25),(.750,50,55,.25,'1.2 PN',.09,35),(1.0,35,40,.30,'1.2 PN',.09,35)],
 ('carbon steel', 'N2'): [(.036,3000,3150,.01,'2.0 PN',1.20,1110),(.048,2900,3150,.01,'2.0 PN',1.20,1110),(.060,2300,2600,.01,'2.0 PN',1.40,1340),(.075,1750,1950,.01,'2.0 PN',1.40,1340),(.090,1500,1650,.01,'2.0 PN',1.40,1340),(.105,1250,1450,.01,'2.0 PN',1.60,1570),(.120,1050,1150,.10,'3.0 PN',1.20,1990),(.135,900,1000,.10,'3.0 PN',1.30,2035),(.160,675,750,.10,'3.0 PN',1.50,2450),(.188,640,710,.10,'7.5 PW',.90,3125),(.250,380,420,.10,'7.5 PW',.90,3125),(.312,250,280,.20,'7.5 PW',1.00,3310),(.375,145,155,.20,'5.0 PN',1.10,2520)],
 ('carbon steel', 'AIR'): [(.036,2800,3150,.01,'2.0 PN',1.20,1110),(.048,2800,3150,.01,'2.0 PN',1.20,1110),(.060,2300,2700,.01,'2.0 PN',1.40,1340),(.075,1700,1900,.01,'2.0 PN',1.40,1340),(.090,1550,1700,.01,'2.0 PN',1.40,1340),(.105,1400,1550,.10,'2.0 PN',1.30,1225),(.120,950,1050,.10,'3.0 PN',1.30,2035),(.135,850,950,.10,'3.0 PN',1.50,2450),(.160,650,725,.10,'3.0 PN',1.70,2725),(.188,550,600,.10,'4.0 PN',1.80,3640),(.250,350,385,.10,'4.0 PN',1.30,3735),(.312,220,235,.10,'5.0 PN',1.10,3775)],
 ('galvanized', 'N2'): [(.036,1650,1850,.01,'2.0 PN',1.20,1110),(.048,1650,1850,.01,'2.0 PN',1.20,1110),(.060,1250,1400,.10,'2.0 PN',1.20,1110),(.100,1150,1350,.10,'3.0 PN',1.30,2570),(.120,1050,1200,.10,'3.0 PN',1.40,2700),(.160,660,720,.10,'3.0 PN',1.80,2570)],
 ('galvanized', 'AIR'): [(.036,2500,2850,.01,'2.0 PN',1.20,1110),(.048,1950,2150,.01,'2.0 PN',1.20,1110),(.060,1550,1700,.10,'2.0 PN',1.40,1315),(.100,1250,1400,.10,'3.0 PN',1.30,1200),(.120,1050,1200,.10,'3.0 PN',1.40,1315),(.160,660,720,.10,'3.0 PN',1.80,2875)],
 ('brass', 'N2'): [(.040,2350,3600,.05,'2.0 PN',1.20,1110),(.060,2100,2300,.10,'2.0 PN',1.20,1110),(.120,820,920,.10,'3.0 PN',1.00,1700),(.250,205,230,.10,'3.0 PN',1.50,2450),(.380,86,96,.20,'4.0 PN',1.80,3640),(.500,40,44,.20,'5.0 PW',2.00,3985)],
 ('copper', 'O2'): [(.040,2200,2400,.10,'2.0 PN',.80,650),(.080,1200,1300,.10,'3.0 PN',.60,1080),(.120,650,720,.10,'3.0 PN',.60,1080),(.180,350,380,.10,'3.0 PN',.70,1205),(.250,200,220,.20,'4.0 PN',.60,1030),(.320,73,80,.20,'4.0 PN',.60,1030),(.380,47,52,.30,'4.0 PN',.60,1030),(.500,29,32,1.00,'5.0 PN',.60,1500)],
 ('stainless steel', 'N2'): [(.036,3000,3150,.01,'2.0 PN',1.10,1000),(.048,2800,3100,.01,'2.0 PN',1.10,1000),(.060,2450,2700,.01,'2.0 PN',1.10,1000),(.075,1850,2150,.01,'2.0 PN',1.40,1340),(.090,1550,1750,.01,'2.0 PN',1.60,1570),(.120,1150,1300,.10,'3.0 PN',1.10,1845),(.135,950,1100,.10,'3.5 PN',1.20,2325),(.160,700,775,.10,'3.5 PN',1.20,2325),(.188,550,625,.10,'3.5 PN',1.20,2325),(.250,235,260,.20,'4.0 PN',1.20,2510),(.312,185,205,.20,'4.0 PN',1.20,2510),(.375,130,145,.20,'4.0 PN',1.30,2780),(.500,76,84,.50,'5.5 PW 2.0',1.80,3580),(.625,33,37,.70,'5.5 PW 2.0',1.80,3580),(.750,19,21,1.00,'5.5 PW 2.0',1.80,3580),(1.0,11,12,3.50,'7.5 PW',1.80,5100)],
 ('stainless steel', 'AIR'): [(.036,2800,3150,.01,'2.0 PW',1.00,860),(.048,2800,3150,.01,'2.0 PW',1.20,1050),(.060,2450,2650,.01,'2.0 PW',1.20,1050),(.075,1850,2050,.01,'2.0 PN',1.40,1340),(.090,1350,1500,.10,'3.0 PN',1.30,2035),(.120,1150,1300,.10,'3.0 PN',1.50,2450),(.135,950,1050,.10,'4.0 PN',1.30,2780),(.160,800,875,.10,'4.0 PN',1.30,2780),(.188,650,725,.10,'4.0 PN',1.30,2780),(.250,370,410,.20,'4.0 PN',1.40,2885),(.375,160,175,.20,'5.0 PN',1.20,2200),(.500,106,116,.50,'5.5 PW 2.0',1.20,2380),(.625,60,68,1.00,'7.5 PW',1.20,3420),(.750,45,50,1.50,'7.5 PW',1.40,3980),(1.0,11,12,1.60,'9.5 PW',1.60,5180)],
}
GAS_NAME = {'O2': 'Oxygen', 'N2': 'Nitrogen', 'AIR': 'HP Air'}
# Shop calibration, applied behind the scenes (not shown in the interface):
PIERCE_MULT = 2.0          # pierce time = table x 2 (all materials except copper)
COPPER_PIERCE_MULT = 3.0   # copper pierce = original copper table x 3
COPPER_FACTOR = 1 / 3      # copper feed = one third of the chart average
# Other materials run at the LOWEST feedrate listed for the thickness. Compressed air is not used here.
OTHER_FEED_FACTOR = 1 / 6  # all materials except copper cut at this fraction of the lowest listed feedrate
PURGE_S = 8.0              # gas purge at the start of every program (one program per sheet), seconds
STEEL_N2_MAX_IN = 0.375    # mild steel: nitrogen up to 3/8 in, oxygen thicker

def machine_basis(cat, mm):
    """Feedrate/pierce/gas data for the Mazak table, or None if this material is not in it."""
    t = mm / 25.4
    opts = [g for (c, g) in MACHINE if c == cat and g != 'AIR']
    if not opts: return None
    if cat == 'carbon steel': gas = 'N2' if t <= STEEL_N2_MAX_IN + 0.002 else 'O2'
    else: gas = opts[0]
    rows = MACHINE[(cat, gas)]; notes = []
    avg = [(r[0], (r[1] + r[2]) / 2, r[3], r[1]) for r in rows]      # thickness, avg feed, pierce, lowest feed
    if t <= avg[0][0] + 1e-9:
        f, p, fl = avg[0][1], avg[0][2], avg[0][3]
        if t < avg[0][0] - 1e-9: notes.append('thinner than the table (%.3f in); thinnest row used' % avg[0][0])
        nxt = rows[0]
    elif t > avg[-1][0] + 1e-9:
        f, p, fl = avg[-1][1], avg[-1][2], avg[-1][3]; notes.append('thicker than the table (%.3f in); thickest row used' % avg[-1][0]); nxt = rows[-1]
    else:
        for (t0, f0, p0, l0), (t1, f1, p1, l1) in zip(avg, avg[1:]):
            if t0 - 1e-9 <= t <= t1 + 1e-9:
                k = (t - t0) / (t1 - t0); f = f0 + (f1 - f0) * k; p = p0 + (p1 - p0) * k; fl = l0 + (l1 - l0) * k; break
        nxt = next(r for r in rows if r[0] >= t - 1e-9)
        if abs(nxt[0] - t) > 0.0015: notes.append('between table rows - feed and pierce interpolated; nozzle, pressure and gas from the next thicker row')
    if cat == 'copper':
        feed, boost = f * COPPER_FACTOR, 0.0
    else: feed, boost = fl * OTHER_FEED_FACTOR, 0.0
    return {'gas': gas, 'gas_name': GAS_NAME[gas], 'feed_avg': f, 'feed': feed, 'boost': boost, 'pierce': p,
            'nozzle': nxt[4], 'mpa': nxt[5], 'bar': nxt[5] * 10, 'psi': nxt[5] * 145.0377, 'scfh': nxt[6], 'notes': notes}

def material_category(txt):
    t = ' ' + txt.lower() + ' '
    if re.search(r'stainless|\b(ss|sst|inox)\b|\b(201|301|304|304l|309|310|316|316l|321|409|410|430|17-4|2205)\b', t): return 'stainless steel'
    if re.search(r'alum|\bal\b|\b(1100|2024|3003|5005|5052|5083|6061|6063|7075)\b', t): return 'aluminum'
    if re.search(r'copper|\bcu\b|\b(c101|c110|c10100|c11000)\b', t): return 'copper'
    if re.search(r'brass|\b(c260|c270|c360|c280)\b', t): return 'brass'
    if re.search(r'galv|\bg90\b|\bg60\b|a653|a924|\bgi\b|zinc', t): return 'galvanized'
    if re.search(r'steel|carbon|mild|galv|\bg90\b|a653|a1011|a1008|a36|a572|a516|a283|a514|a500|\bcrs?\b|\bhrp?o?\b|ss400|s235|s275|s355|\b10(08|10|18|20|45)\b|\bar\d{3}\b|hardox', t): return 'carbon steel'
    return None

def parse_thickness_mm(txt, cat):
    t = txt.lower().replace('"', ' in ').replace('\u201d', ' in ').replace('\u2033', ' in ').strip()
    m = re.search(r'(\d+(?:\.\d+)?)\s*mm\b', t)
    if m: return float(m.group(1))
    m = re.search(r'(\d+)\s*(?:ga|gauge|g)\b', t) or re.fullmatch(r'\s*(\d{1,2})\s*', t) and None
    if m:
        tbl = GAUGE_IN.get(cat or 'carbon steel', GAUGE_IN['carbon steel'])
        g = int(m.group(1))
        return tbl[g] * 25.4 if g in tbl else None
    m = re.search(r'(\d+)\s*[- ]\s*(\d+)\s*/\s*(\d+)', t)
    if m: return (int(m.group(1)) + int(m.group(2)) / int(m.group(3))) * 25.4
    m = re.search(r'(\d+)\s*/\s*(\d+)', t)
    if m and int(m.group(2)): return int(m.group(1)) / int(m.group(2)) * 25.4
    m = re.search(r'(\d*\.\d+|\d+)\s*(?:in|inch|inches)\b', t)
    if m: return float(m.group(1)) * 25.4
    m = re.fullmatch(r'\s*(\d*\.\d+)\s*', t)          # bare decimal below 1 -> inches
    if m and float(m.group(1)) < 1: return float(m.group(1)) * 25.4
    return None

def pierce_time_per(cat, mm):
    """(low s, high s, note) per pierce for a thickness, interpolating the gaps between table rows."""
    rows = PIERCE_TABLE[cat]['rows']
    if mm < rows[0][0]: return rows[0][2], rows[0][3], 'thinner than the table range (%g mm); thinnest row used' % rows[0][0]
    for k, (a, b, lo, hi) in enumerate(rows):
        if a - 1e-9 <= mm <= b + 1e-9: return lo, hi, ''
        if k + 1 < len(rows) and b < mm < rows[k + 1][0]:
            a2, b2, lo2, hi2 = rows[k + 1]; f = (mm - b) / (a2 - b)
            return lo + (lo2 - lo) * f, hi + (hi2 - hi) * f, 'between table rows - interpolated'
    return rows[-1][2], rows[-1][3], 'thicker than the table range (%g mm); thickest row used' % rows[-1][1]


# Cutting speed table: (thickness mm, slowest m/min, fastest m/min). The midpoint is used, interpolated by thickness.
SPEED_TABLE = {
    'carbon steel':    [(1, 40.0, 50.0), (3, 4.0, 5.5), (6, 2.5, 3.2), (12, 1.6, 2.2), (20, 1.0, 1.4), (25, 0.8, 1.0), (35, 0.4, 0.6)],
    'stainless steel': [(1, 40.0, 55.0), (3, 12.0, 16.0), (6, 4.5, 6.0), (10, 2.2, 3.2), (16, 1.2, 1.6), (22.5, 0.6, 0.9)],
    'aluminum':        [(2, 28.0, 38.0), (5, 8.0, 11.0), (10, 3.0, 4.5), (16, 1.2, 1.8), (22.5, 0.5, 0.8)],
    'copper':          [(2, 12.0, 16.0), (5, 4.0, 5.5), (8, 1.8, 2.5), (12, 0.8, 1.2)],
}

def cut_speed(cat, mm):
    """lowest listed cutting speed in m/min, linearly interpolated between table thicknesses."""
    rows = [(t, min(a, b)) for t, a, b in SPEED_TABLE[cat]]   # lowest speed of each range
    if mm <= rows[0][0]: return rows[0][1], ('' if mm >= rows[0][0] - 1e-9 else 'thinner than speed table; thinnest row used')
    for (t0, v0), (t1, v1) in zip(rows, rows[1:]):
        if t0 <= mm <= t1: return v0 + (v1 - v0) * (mm - t0) / (t1 - t0), ''
    return rows[-1][1], 'thicker than speed table (%g mm); thickest row used' % SPEED_TABLE[cat][-1][0]

def pierce_basis(material, thickness):
    cat = material_category(material)
    if not cat: return {'ok': False, 'note': 'material "%s" not recognized (use e.g. A36, A1011, 304, 5052, copper, brass, galvanized)' % material}
    mm = parse_thickness_mm(thickness, cat)
    if mm is None: return {'ok': False, 'category': cat, 'note': 'thickness "%s" not recognized (use e.g. 11ga, 1/4, 0.25, 6mm)' % thickness}
    mb = machine_basis(cat, mm)
    if mb:
        plo = phi = mb['pierce']; pn = list(mb['notes'])
        if cat == 'copper':
            plo, phi, pnote = pierce_time_per('copper', mm)
            if pnote: pn.append(pnote)
            plo, phi = plo * COPPER_PIERCE_MULT, phi * COPPER_PIERCE_MULT
        else: plo, phi = plo * PIERCE_MULT, phi * PIERCE_MULT
        return {'ok': True, 'source': 'machine', 'category': cat, 'gas': mb['gas_name'], 'mm': mm, 'low': plo, 'high': phi, 'mid': (plo + phi) / 2,
                'note': '; '.join(pn), 'speed': mb['feed'] * 0.0254, 'speed_note': '', 'feed': mb['feed'], 'feed_avg': mb['feed_avg'], 'boost': mb['boost'],
                'nozzle': mb['nozzle'], 'mpa': mb['mpa'], 'bar': mb['bar'], 'psi': mb['psi'], 'scfh': mb['scfh']}
    lo, hi, note = pierce_time_per(cat, mm)
    v, vn = cut_speed(cat, mm)
    lo, hi = lo * PIERCE_MULT, hi * PIERCE_MULT
    return {'ok': True, 'source': 'earlier table', 'category': cat, 'gas': PIERCE_TABLE[cat]['gas'], 'mm': mm, 'low': lo, 'high': hi, 'mid': (lo + hi) / 2, 'note': note,
            'speed': v * OTHER_FEED_FACTOR, 'speed_note': vn, 'feed': v * OTHER_FEED_FACTOR / 0.0254, 'feed_avg': v / 0.0254, 'boost': 0.0, 'nozzle': '', 'mpa': None, 'bar': None, 'psi': None, 'scfh': None}

class Part:
    def __init__(self, name, path):
        self.name = name
        self.ents, self.notes = read_dxf(path)
        try:
            loops = build_loops(self.ents)
        except ValueError:
            loops = build_loops_graph(self.ents)
            circ = [e for e in self.ents if e[0] == 'CIRCLE']
            lines = []
            for lp in sorted(loops, key=lambda l: -abs(poly_area(l)))[:len([l for l in loops]) - len(circ)]:
                lines += [('LINE', lp[i], lp[(i + 1) % len(lp)]) for i in range(len(lp)) if math.dist(lp[i], lp[(i + 1) % len(lp)]) > 1e-9]
            self.ents = lines + circ
            self.notes = list(self.notes) + ['contour needed repair (overlapping/duplicate lines, tiny gaps) - outline was rebuilt from short line segments; please check this DXF']
        loops.sort(key=lambda l: -abs(poly_area(l)))
        self.outer = loops[0]
        self.holes = loops[1:]
        self.gross = abs(poly_area(self.outer))
        self.net = self.gross - sum(abs(poly_area(h)) for h in self.holes)
        self._rot = {}

    def cutstats(self, lead=None, small=None):
        """(cut length in, lead-in length in, pierces, center-pierced features). Cut length is the exact
        length of every line/arc/circle. Each closed contour is one pierce with a lead-in of `lead`;
        holes smaller than `small` are pierced at their center and cut outward (lead-in = center to edge)."""
        lead = LEAD if lead is None else lead; small = SMALL if small is None else small
        cut = 0.0
        for e in self.ents:
            if e[0] == 'LINE': cut += math.dist(e[1], e[2])
            elif e[0] == 'ARC': cut += e[2] * math.radians((e[4] - e[3]) % 360 or 360)
            else: cut += 2 * math.pi * e[2]
        leads, centre = lead, 0
        for h in self.holes:
            xs = [p[0] for p in h]; ys = [p[1] for p in h]
            w, hh = max(xs) - min(xs), max(ys) - min(ys)
            if max(w, hh) < small: leads += min(w, hh) / 2; centre += 1
            else: leads += lead
        return cut, leads, 1 + len(self.holes), centre

    def rotated(self, k):
        """returns dict for rotation k*90: polygon lists local (bbox min at 0,0), w,h, shift"""
        if k in self._rot: return self._rot[k]
        th = k * 90
        c, s = round(math.cos(math.radians(th))), round(math.sin(math.radians(th)))
        rot = lambda p: (p[0] * c - p[1] * s, p[0] * s + p[1] * c)
        outer = [rot(p) for p in self.outer]
        xs = [p[0] for p in outer]; ys = [p[1] for p in outer]
        mnx, mny = min(xs), min(ys)
        sh = lambda p: (p[0] - mnx, p[1] - mny)
        outer = [sh(p) for p in outer]
        holes = [[sh(rot(p)) for p in h] for h in self.holes]
        w, h = max(p[0] for p in outer), max(p[1] for p in outer)
        mask, off = rasterize(outer, holes, w, h)
        d = dict(outer=outer, holes=holes, w=w, h=h, mask=mask, off=off, th=th, shift=(-mnx, -mny))
        self._rot[k] = d
        return d

    def unique_rots(self):
        res, seen = [], []
        for k in ROTS:
            m = self.rotated(k)['mask']
            if any(m.shape == o.shape and np.array_equal(m, o) for o in seen):
                continue
            seen.append(m); res.append(k)
        return res

def rasterize(outer, holes, w, h):
    nx, ny = int(math.ceil(w / CELL - 1e-9)), int(math.ceil(h / CELL - 1e-9))
    nx, ny = max(nx, 1), max(ny, 1)
    scale = SS / CELL
    img = Image.new('L', (nx * SS + 2, ny * SS + 2), 0)
    d = ImageDraw.Draw(img)
    # y flipped irrelevant as long as we flip back consistently
    tp = lambda p: (p[0] * scale + 1, p[1] * scale + 1)
    d.polygon([tp(p) for p in outer], fill=1, outline=1)
    d.line([tp(p) for p in outer + [outer[0]]], fill=1, width=1)
    for hp in holes:
        d.polygon([tp(p) for p in hp], fill=0)
        d.line([tp(p) for p in hp + [hp[0]]], fill=1, width=1)
    a = np.array(img, dtype=np.uint8)
    full = np.zeros(((ny + 2) * SS, (nx + 2) * SS), np.uint8)
    full[SS - 1:SS - 1 + a.shape[0], SS - 1:SS - 1 + a.shape[1]] = a
    cells = full.reshape(ny + 2, SS, nx + 2, SS).max(axis=(1, 3)).astype(bool)
    ys, xs = np.where(cells)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    return cells[y0:y1 + 1, x0:x1 + 1], (int(y0 - 1), int(x0 - 1))

ROTS = (0, 1, 2, 3)
R = SE = BORDER = None
def configure(gap=0.5, margin=0.5, rots='all'):
    global GAP, MARGIN, R, SE, BORDER, ROTS
    GAP, MARGIN = float(gap), float(margin)
    ROTS = {'all': (0, 1, 2, 3), '180': (0, 2), 'none': (0,)}[rots]
    R = int(math.ceil(GAP / CELL)) + 2
    n = 2 * R + 1
    SE = np.zeros((n, n), bool)
    lim = GAP / CELL + SLACK
    for dx in range(-R, R + 1):
        for dy in range(-R, R + 1):
            if math.hypot(max(abs(dx) - 1, 0), max(abs(dy) - 1, 0)) < lim:
                SE[dy + R, dx + R] = True
    BORDER = int(math.ceil(MARGIN / CELL - 1e-9))
configure()

class Sheet:
    def __init__(self, W, L):
        self.W, self.L = W, L
        self.H = int(round(W / CELL)); self.Wc = int(round(L / CELL))
        self.occ = np.zeros((self.H, self.Wc), bool)
        if BORDER > 0:
            self.occ[:BORDER, :] = True; self.occ[-BORDER:, :] = True
            self.occ[:, :BORDER] = True; self.occ[:, -BORDER:] = True
        self.placed = []     # (part, rot, ox, oy) in cells
        self.failed = set()

    def find(self, mask, mode):
        h, w = mask.shape
        if h > self.H or w > self.Wc: return None
        ov = fftconvolve(self.occ.astype(np.float32), mask[::-1, ::-1].astype(np.float32), mode='valid')
        valid = ov < 0.5
        if not valid.any(): return None
        if mode == 'left':
            j = int(np.argmax(valid.any(axis=0))); i = int(np.argmax(valid[:, j]))
        else:
            i = int(np.argmax(valid.any(axis=1))); j = int(np.argmax(valid[i, :]))
        return i, j

    def place(self, part, k, i, j):
        m = part.rotated(k)['mask']; h, w = m.shape
        y0, y1 = max(i - R, 0), min(i + h + R, self.H)
        x0, x1 = max(j - R, 0), min(j + w + R, self.Wc)
        pad = np.zeros((h + 2 * R, w + 2 * R), bool)
        pad[R:R + h, R:R + w] = m
        dil = binary_dilation(pad, structure=SE)
        sub = dil[y0 - (i - R):y1 - (i - R), x0 - (j - R):x1 - (j - R)]
        self.occ[y0:y1, x0:x1] |= sub
        self.placed.append((part, k, i, j))

def nest(parts_qty, W, L, mode='left', order='area'):
    """parts_qty: list of (Part, qty). Returns list of Sheet."""
    inst = []
    for p, q in parts_qty:
        inst += [p] * q
    if order == 'area':
        inst.sort(key=lambda p: -(p.rotated(0)['w'] * p.rotated(0)['h']))
    elif callable(order):
        inst = order(inst)
    sheets = []
    for p in inst:
        done = False
        for sh in sheets:
            if (p.name) in sh.failed: continue
            best = None
            for k in p.unique_rots():
                m = p.rotated(k)['mask']
                r = sh.find(m, mode)
                if r is None: continue
                i, j = r
                key = (j + m.shape[1], i) if mode == 'left' else (i + m.shape[0], j)
                if best is None or key < best[0]: best = (key, k, i, j)
            if best is None:
                sh.failed.add(p.name); continue
            sh.place(p, best[1], best[2], best[3]); done = True; break
        if not done:
            sh = Sheet(W, L)
            best = None
            for k in p.unique_rots():
                m = p.rotated(k)['mask']
                r = sh.find(m, mode)
                if r is None: continue
                key = (r[1] + m.shape[1], r[0]) if mode == 'left' else (r[0] + m.shape[0], r[1])
                if best is None or key < best[0]: best = (key, k, r[0], r[1])
            if best is None:
                return None   # part cannot fit on this sheet size at all
            sh.place(p, best[1], best[2], best[3]); sheets.append(sh)
    return sheets

# ---------------------------------------------------------------- output
def part_geometry(part, k, i, j):
    """returns list of polygons (outer, holes) in sheet inches"""
    r = part.rotated(k)
    ox, oy = (j - r['off'][1]) * CELL, (i - r['off'][0]) * CELL
    sh = lambda poly: [(x + ox, y + oy) for x, y in poly]
    return sh(r['outer']), [sh(h) for h in r['holes']]

def transform_entities(part, k, i, j):
    r = part.rotated(k)
    th = r['th']; c, s = round(math.cos(math.radians(th))), round(math.sin(math.radians(th)))
    sx, sy = r['shift']; ox, oy = (j - r['off'][1]) * CELL, (i - r['off'][0]) * CELL
    def tp(p):
        x, y = p[0] * c - p[1] * s, p[0] * s + p[1] * c
        return (x + sx + ox, y + sy + oy)
    out = []
    for e in part.ents:
        if e[0] == 'LINE': out.append(('LINE', tp(e[1]), tp(e[2])))
        elif e[0] == 'ARC': out.append(('ARC', tp(e[1]), e[2], (e[3] + th) % 360, (e[4] + th) % 360))
        else: out.append(('CIRCLE', tp(e[1]), e[2]))
    return out

def write_dxf(path, sheet_wl, items, title=''):
    """items: list of (name, entities); sheet_wl=(W,L) -> rectangle on SHEET layer."""
    W, L = sheet_wl
    o = []
    a = lambda c, v: o.extend([str(c), str(v)])
    a(0, 'SECTION'); a(2, 'HEADER'); a(9, '$ACADVER'); a(1, 'AC1009')
    a(9, '$INSUNITS'); a(70, 1); a(0, 'ENDSEC')
    a(0, 'SECTION'); a(2, 'TABLES')
    a(0, 'TABLE'); a(2, 'LTYPE'); a(70, 1)
    a(0, 'LTYPE'); a(2, 'CONTINUOUS'); a(70, 0); a(3, 'Solid line'); a(72, 65); a(73, 0); a(40, 0.0)
    a(0, 'ENDTAB')
    layers = [('0', 7), ('CUT', 7), ('SHEET', 5), ('LABELS', 3)]
    a(0, 'TABLE'); a(2, 'LAYER'); a(70, len(layers))
    for n, col in layers:
        a(0, 'LAYER'); a(2, n); a(70, 0); a(62, col); a(6, 'CONTINUOUS')
    a(0, 'ENDTAB'); a(0, 'ENDSEC')
    a(0, 'SECTION'); a(2, 'ENTITIES')
    f = lambda v: '%.6f' % v
    def line(layer, p, q):
        a(0, 'LINE'); a(8, layer); a(10, f(p[0])); a(20, f(p[1])); a(30, 0); a(11, f(q[0])); a(21, f(q[1])); a(31, 0)
    rect = [(0, 0), (L, 0), (L, W), (0, W)]
    for n in range(4): line('SHEET', rect[n], rect[(n + 1) % 4])
    for name, ents, label_xy in items:
        for e in ents:
            if e[0] == 'LINE': line('CUT', e[1], e[2])
            elif e[0] == 'ARC':
                a(0, 'ARC'); a(8, 'CUT'); a(10, f(e[1][0])); a(20, f(e[1][1])); a(30, 0); a(40, f(e[2])); a(50, f(e[3])); a(51, f(e[4]))
            else:
                a(0, 'CIRCLE'); a(8, 'CUT'); a(10, f(e[1][0])); a(20, f(e[1][1])); a(30, 0); a(40, f(e[2]))
        a(0, 'TEXT'); a(8, 'LABELS'); a(10, f(label_xy[0])); a(20, f(label_xy[1])); a(30, 0); a(40, 0.75); a(1, name)
    a(0, 'ENDSEC'); a(0, 'EOF')
    with open(path, 'w') as fh:
        fh.write('\n'.join(o) + '\n')

# ---------------------------------------------------------------- verify
def verify(sheet, tol=0.02):
    from scipy.spatial import cKDTree
    geos = []
    for (p, k, i, j) in sheet.placed:
        outer, holes = part_geometry(p, k, i, j)
        pts = []
        for poly in [outer] + holes:
            n = len(poly)
            for a in range(n):
                x0, y0 = poly[a]; x1, y1 = poly[(a + 1) % n]
                L = math.hypot(x1 - x0, y1 - y0); m = max(1, int(L / 0.02))
                for t in range(m):
                    pts.append((x0 + (x1 - x0) * t / m, y0 + (y1 - y0) * t / m))
        pts = np.array(pts)
        geos.append((pts, p.name))
    min_gap, min_edge = 1e9, 1e9
    for pts, _ in geos:
        min_edge = min(min_edge, pts[:, 0].min(), pts[:, 1].min(), sheet.L - pts[:, 0].max(), sheet.W - pts[:, 1].max())
    trees = [cKDTree(g[0]) for g in geos]
    for a in range(len(geos)):
        pa = geos[a][0]
        la, ha = pa.min(0) - GAP - 1, pa.max(0) + GAP + 1
        for b in range(a + 1, len(geos)):
            pb = geos[b][0]
            if (pb.max(0) < la).any() or (pb.min(0) > ha).any(): continue
            d, _ = trees[b].query(pa)
            min_gap = min(min_gap, d.min())
    return min_gap, min_edge

# =====================================================================
#  Orchestration: group by material/thickness, search sheet sizes, write results
# =====================================================================
import threading, json, time, zipfile, webbrowser, random, traceback, re, sys, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
from multiprocessing import Pool, cpu_count, freeze_support

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'nest_output')
UPLOADS = os.path.join(OUT, '_uploads')
DEFAULT_SIZES = SHEETS

_PC = {}
def _get_part(name, path):
    k = (name, path, os.path.getmtime(path))
    if k not in _PC: _PC[k] = Part(name, path)
    return _PC[k]

def _orderer(kind, seed):
    rnd = random.Random(seed)
    def f(inst):
        def base(p):
            r = p.rotated(0)
            return {'area': r['w'] * r['h'], 'maxdim': max(r['w'], r['h']), 'net': p.net}[kind]
        noise = {p.name: 1.0 for p in inst}
        if seed:
            for n in noise: noise[n] = 1 + 0.35 * (rnd.random() - 0.5)
        return sorted(inst, key=lambda p: -base(p) * noise[p.name])
    return f

def _job(a):
    W, L, mode, kind, seed, specs, gap, margin, rots = a
    configure(gap, margin, rots)
    pq = [(_get_part(n, p), q) for n, p, q in specs]
    sh = nest(pq, W, L, mode, order=_orderer(kind, seed))
    if sh is None: return a[:5], None, None
    return a[:5], len(sh), [[(p.name, k, i, j) for (p, k, i, j) in s.placed] for s in sh]

def fits_size(part, W, L, margin):
    for k in ROTS:
        r = part.rotated(k)
        if r['w'] <= L - 2 * margin + 1e-9 and r['h'] <= W - 2 * margin + 1e-9:
            return True
    return False

def solve_group(specs, parts, sizes, gap, margin, rots, effort, pool, log, mixed=True):
    comparison, runs = [], {}
    feasible = []
    for (W, L) in sizes:
        bad = [p.name for p in parts if not fits_size(p, W, L, margin)]
        if bad:
            comparison.append({'W': W, 'L': L, 'sheets': None, 'note': 'does not fit: ' + ', '.join(bad)})
        else:
            feasible.append((W, L))
    if not feasible:
        raise ValueError('No selected sheet size can hold every part in this group.')
    def run(jobs, label):
        done = 0
        for key, n, lay in pool.imap_unordered(_job, jobs):
            done += 1
            W, L = key[0], key[1]
            if n is not None:
                cur = runs.get((W, L))
                if cur is None or n < cur[0]: runs[(W, L)] = (n, lay)
            log('  %s %d/%d  (%dx%d %s -> %s sheets)' % (label, done, len(jobs), W, L, key[2], n))
    jobs = [(W, L, m, 'net', 0, specs, gap, margin, rots) for (W, L) in feasible for m in ('left', 'bottom')]
    run(jobs, 'first pass')
    if effort != 'quick':
        mn = min(v[0] for v in runs.values())
        seeds = {'standard': (0, 1), 'thorough': (0, 1, 2, 3, 4, 5)}[effort]
        cand = [s for s in feasible if s in runs and runs[s][0] <= mn + 1 and (s[0] * s[1] * runs[s][0]) <= 1.25 * min(a[0] * a[1] * runs[a][0] for a in runs)]
        jobs = [(W, L, m, k, sd, specs, gap, margin, rots) for (W, L) in cand for m in ('left', 'bottom')
                for k in ('area', 'maxdim', 'net') for sd in seeds if not (k == 'net' and sd == 0)]
        log('refining %d candidate sheet size(s)...' % len(cand))
        run(jobs, 'refine')
    for (W, L) in feasible:
        if (W, L) in runs: comparison.append({'W': W, 'L': L, 'sheets': runs[(W, L)][0], 'note': ''})
    comparison.sort(key=lambda c: (c['sheets'] is None, c['sheets'] or 0, c['W'] * c['L']))
    best = min(runs, key=lambda s: (runs[s][0], s[0] * s[1]))
    plan = [(best[0], best[1], lst) for lst in runs[best][1]]
    if mixed:
        plan = improve_mixed(runs, feasible, parts, specs, sizes, gap, margin, rots, effort, pool, log, plan)
    return plan, comparison

def _extent(lst, pbn):
    mx = my = 0.0
    for n, k, i, j in lst:
        r = pbn[n].rotated(k)
        mx = max(mx, (j - r['off'][1]) * CELL + r['w']); my = max(my, (i - r['off'][0]) * CELL + r['h'])
    return mx, my

def _shrink(W, L, lst, pbn, sizes, margin):
    mx, my = _extent(lst, pbn); best = (W, L)
    for (w2, l2) in sizes:
        if w2 * l2 < best[0] * best[1] and mx + margin <= l2 + 1e-9 and my + margin <= w2 + 1e-9:
            best = (w2, l2)
    return best

def improve_mixed(runs, feasible, parts, specs, sizes, gap, margin, rots, effort, pool, log, base_plan):
    """Mixed sheet sizes inside one group: shrink sheets that have spare room, and re-nest the emptiest
    sheets' parts onto a smaller sheet size when that buys less total sheet area."""
    pbn = {p.name: p for p in parts}; path = {n: p for n, p, q in specs}
    kmax = {'quick': 2, 'standard': 3, 'thorough': 4}[effort]
    nmain = {'quick': 1, 'standard': 2, 'thorough': 3}[effort]
    def shrunk(plan):
        return [(*_shrink(W, L, lst, pbn, sizes, margin), lst) for W, L, lst in plan]
    def area(plan): return sum(W * L for W, L, _ in plan)
    best = shrunk(base_plan); best_key = (area(best), len(best))
    log('  mixed sizes: single-size plan %d sheets, %s in2 (after trimming spare sheet area)' % (len(best), format(int(area(best)), ',')))
    cache = {}
    mains = sorted(runs, key=lambda s: (runs[s][0] * s[0] * s[1], runs[s][0]))[:nmain]
    for (W, L) in mains:
        lay = runs[(W, L)][1]; N = len(lay)
        order = sorted(range(N), key=lambda i: sum(pbn[n].net for n, _, _, _ in lay[i]))
        for k in range(1, min(kmax, N) + 1):
            tail = set(order[:k])
            keep = [(W, L, lay[i]) for i in range(N) if i not in tail]
            cnt = {}
            for i in tail:
                for n, _, _, _ in lay[i]: cnt[n] = cnt.get(n, 0) + 1
            tkey = tuple(sorted(cnt.items()))
            if tkey not in cache:
                tspecs = [(n, path[n], q) for n, q in tkey]
                tparts = [pbn[n] for n, _ in tkey]
                tsz = [z for z in sizes if all(fits_size(p, z[0], z[1], margin) for p in tparts)]
                jobs = [(z[0], z[1], m, kd, 0, tspecs, gap, margin, rots) for z in tsz for m in ('left', 'bottom') for kd in ('net', 'area')]
                res = {}
                for key, n, lay2 in pool.imap_unordered(_job, jobs):
                    if n is None: continue
                    z = (key[0], key[1])
                    if z not in res or n < res[z][0]: res[z] = (n, lay2)
                cands = []
                for z, (n, lay2) in res.items():
                    cands.append(shrunk([(z[0], z[1], l) for l in lay2]))
                cache[tkey] = min(cands, key=lambda p: (area(p), len(p))) if cands else None
            tp = cache[tkey]
            if tp is None: continue
            plan = shrunk(keep) + tp
            key = (area(plan), len(plan))
            log('  mixed sizes: %dx%d x%d kept + %d sheet(s) re-nested -> %s in2' % (W, L, N - k, len(tp), format(int(area(plan)), ',')))
            if key < best_key: best, best_key = plan, key
    best.sort(key=lambda t: (-t[0] * t[1], -sum(pbn[n].net for n, _, _, _ in t[2])))
    return best

def draw_sheet(sheet, names, fn, title):
    import matplotlib; matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.path import Path
    from matplotlib.patches import PathPatch, Rectangle
    PAL = ['#4e79a7', '#f28e2b', '#e15759', '#76b7b2', '#59a14f', '#edc948', '#b07aa1', '#ff9da7', '#9c755f', '#bab0ac']
    W, L = sheet.W, sheet.L
    fig, ax = plt.subplots(figsize=(14, 14 * W / L + 0.9))
    ax.add_patch(Rectangle((0, 0), L, W, fill=False, ec='k', lw=1.5))
    ax.add_patch(Rectangle((MARGIN, MARGIN), L - 2 * MARGIN, W - 2 * MARGIN, fill=False, ec='gray', ls='--', lw=0.6))
    for (p, k, i, j) in sheet.placed:
        outer, holes = part_geometry(p, k, i, j)
        verts, codes = [], []
        for poly in [outer] + holes:
            verts += poly + [poly[0]]; codes += [Path.MOVETO] + [Path.LINETO] * (len(poly) - 1) + [Path.CLOSEPOLY]
        ax.add_patch(PathPatch(Path(verts, codes), fc=PAL[names.index(p.name) % len(PAL)], ec='k', lw=0.4, alpha=0.85))
        xs = [q[0] for q in outer]; ys = [q[1] for q in outer]
        ax.text((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, p.name, ha='center', va='center', fontsize=6)
    ax.set_xlim(-1, L + 1); ax.set_ylim(-1, W + 1); ax.set_aspect('equal'); ax.set_title(title, fontsize=10)
    fig.tight_layout(); fig.savefig(fn, dpi=80); plt.close(fig)

def safe(s):
    return re.sub(r'[^A-Za-z0-9._-]+', '_', s).strip('_') or 'x'

def write_group_outputs(gdir, gkey, plan, parts_by_name, relroot):
    os.makedirs(gdir, exist_ok=True)
    names = sorted(parts_by_name)
    sheets_out = []
    for si, (W, L, lst) in enumerate(plan, 1):
        A = W * L
        sh = Sheet(W, L)
        for n, k, i, j in lst: sh.place(parts_by_name[n], k, i, j)
        mg, me = verify(sh)
        items, cnt, net = [], {}, 0.0
        for (p, k, i, j) in sh.placed:
            ents = transform_entities(p, k, i, j); outer, _ = part_geometry(p, k, i, j)
            xs = [q[0] for q in outer]; ys = [q[1] for q in outer]
            items.append((p.name, ents, (min(xs) + 0.5, (min(ys) + max(ys)) / 2)))
            cnt[p.name] = cnt.get(p.name, 0) + 1; net += p.net
        base = '%s_sheet%02d_%dx%d' % (safe('_'.join(gkey)), si, W, L)
        write_dxf(os.path.join(gdir, base + '.dxf'), (W, L), items)
        draw_sheet(sh, names, os.path.join(gdir, base + '.png'),
                   '%s - sheet %d of %d - %dx%d in - %d parts - %.1f%% utilization' % (' '.join(gkey), si, len(plan), W, L, len(sh.placed), 100 * net / A))
        rel = lambda ext: (relroot + '/' + base + ext).replace('\\', '/')
        cut = lead_ = pz = 0.0
        for (p, k, i, j) in sh.placed:
            c_, l_, z_, _ = p.cutstats(); cut += c_; lead_ += l_; pz += z_
        sheets_out.append({'n': si, 'W': W, 'L': L, 'cut': cut, 'lead': lead_, 'pierces': int(pz), 'parts': len(sh.placed), 'counts': cnt, 'net': net, 'util': net / A,
                           'scrap': A - net, 'min_gap': mg, 'min_edge': me, 'png': rel('.png'), 'dxf': rel('.dxf')})
    return sheets_out

def write_excel(path, results, cfg, skipped=()):
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
    except ImportError:
        return False
    wb = openpyxl.Workbook()
    hdr_font = Font(bold=True, color='FFFFFF'); hdr_fill = PatternFill('solid', fgColor='305496')
    def header(ws, row, vals):
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=row, column=c, value=v); cell.font = hdr_font; cell.fill = hdr_fill
            cell.alignment = Alignment(horizontal='center', wrap_text=True)
    ws = wb.active; ws.title = 'Summary'
    header(ws, 1, ['Material', 'Thickness', 'Pieces', 'Sheet size (in)', 'Sheets', 'Sheet area (in2)', 'Net part area (in2)', 'Utilization', 'Scrap (in2)', 'Pierces', 'Cut length (in)', 'Lead-ins (in)', 'Total cutting incl. lead-ins (in)', 'Total cutting incl. lead-ins (mm)', 'Pierce time low (s)', 'Pierce time est. (s)', 'Pierce time high (s)', 'Cutting time (min)', 'Total time incl. 8 s gas purge per sheet (min)'])
    r = 2
    for g in results:
        A = g['total_area']; net = sum(s['net'] for s in g['sheets'])
        ws.append([g['material'], g['thickness'], g['pieces'], g['label'], len(g['sheets']), A, round(net, 1), net / A, round(A - net, 1),
                   g['pierce_total'], round(g['cut_total'], 1), round(g['lead_total'], 1), round(g['cut_total'] + g['lead_total'], 1), round((g['cut_total'] + g['lead_total']) * 25.4)] + [(round(g['pt_total'][k], 1) if g['pt_total'][k] is not None else 'n/a') for k in ('low', 'mid', 'high')] + [(round(g['ct_total'] / 60, 1) if g['ct_total'] is not None else 'n/a'), (round(g['tt_total'] / 60, 1) if g['tt_total'] is not None else 'n/a')])
        ws.cell(row=ws.max_row, column=8).number_format = '0.0%'
    ws2 = wb.create_sheet('Sheets')
    header(ws2, 1, ['Material', 'Thickness', 'Sheet #', 'Size (in)', 'Parts', 'Net part area (in2)', 'Utilization', 'Scrap (in2)', 'Min part gap (in)', 'Min edge (in)', 'DXF file', 'Pierces', 'Cut length (in)', 'Lead-ins (in)', 'Total cutting incl. lead-ins (in)', 'Total cutting incl. lead-ins (mm)', 'Pierce time low (s)', 'Pierce time est. (s)', 'Pierce time high (s)', 'Cutting time (min)', 'Total time incl. 8 s gas purge per sheet (min)'])
    for g in results:
        for s in g['sheets']:
            ws2.append([g['material'], g['thickness'], s['n'], '%dx%d' % (s['W'], s['L']), s['parts'], round(s['net'], 1), s['util'], round(s['scrap'], 1),
                        round(s['min_gap'], 3), round(s['min_edge'], 3), os.path.basename(s['dxf']),
                        s['pierces'], round(s['cut'], 1), round(s['lead'], 1), round(s['cut'] + s['lead'], 1), round((s['cut'] + s['lead']) * 25.4)] + [(round(s['pt_' + k], 1) if s['pt_' + k] is not None else 'n/a') for k in ('low', 'mid', 'high')] + [(round(s['ct'] / 60, 1) if s['ct'] is not None else 'n/a'), (round(s['tt'] / 60, 1) if s['tt'] is not None else 'n/a')])
            ws2.cell(row=ws2.max_row, column=7).number_format = '0.0%'
    ws.append(['TOTAL', '', sum(g['pieces'] for g in results), '', sum(len(g['sheets']) for g in results), sum(g['total_area'] for g in results), '', '', '',
               sum(g['pierce_total'] for g in results), round(sum(g['cut_total'] for g in results), 1), round(sum(g['lead_total'] for g in results), 1),
               round(sum(g['cut_total'] + g['lead_total'] for g in results), 1), round(sum(g['cut_total'] + g['lead_total'] for g in results) * 25.4)] + [round(sum((g['pt_total'][k] or 0) for g in results), 1) for k in ('low', 'mid', 'high')] + [round(sum((g['ct_total'] or 0) for g in results) / 60, 1), round(sum((g['tt_total'] or 0) for g in results) / 60, 1)])
    for c in ws[ws.max_row]: c.font = Font(bold=True)
    ws.append([]); ws.append(['Cutting assumptions: 1 pierce per closed contour; lead-in %.3f in per pierce; features smaller than %.3f in are pierced at their center (lead-in = center to edge). No lead-out, rapid travel or common-line cutting included.' % (cfg.get('lead', 0.25), cfg.get('small', 0.5))])
    wsc = wb.create_sheet('Cutting by part')
    header(wsc, 1, ['Material', 'Thickness', 'Part', 'Qty', 'Pierces / part', 'Center-pierced holes / part', 'Cut length / part (in)', 'Lead-ins / part (in)', 'Total / part (in)', 'Total all qty (in)', 'Total all qty (mm)', 'Total pierces', 'Pierce time est. all qty (s)', 'Cutting time all qty (min)'])
    for g in results:
        for pc in g['part_cut']:
            tp = pc['cut'] + pc['lead']
            wsc.append([g['material'], g['thickness'], pc['name'], pc['qty'], pc['pierces'], pc['center'], round(pc['cut'], 2), round(pc['lead'], 2), round(tp, 2),
                        round(tp * pc['qty'], 1), round(tp * pc['qty'] * 25.4), pc['pierces'] * pc['qty'],
                        (round(pc['pt_mid'] * pc['qty'], 1) if pc['pt_mid'] is not None else 'n/a'),
                        (round(pc['ct'] * pc['qty'] / 60, 2) if pc['ct'] is not None else 'n/a')])
    wsb = wb.create_sheet('Machine data used')
    header(wsb, 1, ['Material', 'Thickness', 'Category', 'Assist gas', 'Thickness (mm)', 'Thickness (in)', 'Nozzle', 'Gas pressure (MPa)', 'Gas pressure (bar)', 'Gas pressure (psi)', 'Gas usage (SCFH)',
                    'Feed used (IPM)', 'Feed used (m/min)', 'Pierce time (s)', 'Pierces', 'Cutting time (min)', 'Assist gas used while cutting (cu ft)', 'Source / note'])
    for g in results:
        pb = g['pierce_basis']
        if pb['ok']:
            wsb.append([g['material'], g['thickness'], pb['category'], pb['gas'], round(pb['mm'], 2), round(pb['mm'] / 25.4, 3), pb['nozzle'] or 'n/a',
                        round(pb['mpa'], 2) if pb['mpa'] is not None else 'n/a', round(pb['bar'], 1) if pb['bar'] is not None else 'n/a', round(pb['psi']) if pb['psi'] is not None else 'n/a',
                        pb['scfh'] if pb['scfh'] else 'n/a', round(pb['feed']), round(pb['speed'], 2), round(pb['mid'], 2), g['pierce_total'],
                        round(g['ct_total'] / 60, 2), round(g['gas_cf'], 1) if g.get('gas_cf') is not None else 'n/a',
                        '; '.join(x for x in (pb['source'], pb['note']) if x)])
        else:
            wsb.append([g['material'], g['thickness'], pb.get('category', '')] + [''] * 11 + [g['pierce_total'], '', '', 'NOT ESTIMATED: ' + pb['note']])
    wsb.append([]); wsb.append(['Machine data: Mazak Optiplex Fiber III 8000 W feedrate estimates (Aug 2019), adjusted to this shop. Between table rows, feed and pierce time are interpolated; nozzle, pressure and gas come from the next thicker row. Cutting time = (cut length + lead-ins) / feed used. Aluminum is not in the Mazak table and uses the earlier pierce/speed tables. Total time adds an 8 s gas purge for each sheet (program). Excludes rapids, corner slowdown and load/unload.'])
    ws3 = wb.create_sheet('Parts per sheet')
    row = 1
    for g in results:
        ws3.cell(row=row, column=1, value='%s %s - %s' % (g['material'], g['thickness'], g['label'])).font = Font(bold=True)
        row += 1
        header(ws3, row, ['Part'] + ['Sheet %d' % s['n'] for s in g['sheets']] + ['Total']); row += 1
        for n in g['part_names']:
            vals = [s['counts'].get(n, 0) for s in g['sheets']]
            ws3.append([n] + vals + [sum(vals)]); row += 1
        row += 1; ws3.append([])
    ws4 = wb.create_sheet('Size comparison')
    header(ws4, 1, ['Material', 'Thickness', 'Sheet size (in)', 'Sheets needed', 'Total sheet area (in2)', 'Utilization', 'Note'])
    for g in results:
        net = sum(s['net'] for s in g['sheets'])
        if g['mixed']:
            ws4.append([g['material'], g['thickness'], g['label'], len(g['sheets']), g['total_area'], net / g['total_area'], 'SELECTED (mixed sizes)'])
            ws4.cell(row=ws4.max_row, column=6).number_format = '0.0%'
        for c in g['comparison']:
            if c['sheets']:
                A = c['W'] * c['L'] * c['sheets']
                ws4.append([g['material'], g['thickness'], '%dx%d' % (c['W'], c['L']), c['sheets'], A, net / A, 'SELECTED' if (not g['mixed'] and g['label'].startswith('%dx%d (' % (c['W'], c['L']))) else ''])
                ws4.cell(row=ws4.max_row, column=6).number_format = '0.0%'
            else:
                ws4.append([g['material'], g['thickness'], '%dx%d' % (c['W'], c['L']), 'n/a', '', '', c['note']])
    if skipped:
        ws5 = wb.create_sheet('NOT NESTED')
        header(ws5, 1, ['Material', 'Thickness', 'Part', 'Qty', 'Part size (in)', 'Status', 'Details'])
        for k in skipped:
            ws5.append([k['material'], k['thickness'], k['name'], k['qty'], k['size'], 'TOO LARGE' if k['kind'] == 'too_large' else 'UNREADABLE', k['reason']])
            for c in ws5[ws5.max_row]: c.fill = PatternFill('solid', fgColor='F8D7DA')
    ws.append([]); ws.append(['Assemblies to build (part quantities are per assembly x this)', cfg.get('assemblies', 1)]); ws.append(['Nesting tool version', VERSION])
    for w in wb.worksheets:
        for col in w.columns:
            w.column_dimensions[col[0].column_letter].width = max(12, min(40, max(len(str(c.value or '')) for c in col) + 2))
    wb.save(path)
    return True

def run_job(cfg, log, progress):
    global LEAD, SMALL
    LEAD, SMALL = float(cfg.get('lead', 0.25)), float(cfg.get('small', 0.5))
    configure(cfg['gap'], cfg['margin'], cfg['rots'])
    stamp = time.strftime('%Y-%m-%d_%H%M%S')
    outdir = os.path.join(OUT, stamp); os.makedirs(outdir, exist_ok=True)
    groups = {}
    for p in cfg['parts']:
        if int(p['qty']) <= 0: continue
        groups.setdefault((p['material'].strip() or 'Material', p['thickness'].strip() or 'thk'), []).append(p)
    if not groups: raise ValueError('Nothing to nest: set a quantity above 0.')
    sizes = [tuple(sorted(s)) for s in cfg['sizes']]
    results, skipped = [], []
    asm = max(1, int(cfg.get('assemblies', 1) or 1))
    if asm > 1: log('Build quantity: %d assemblies - part quantities are multiplied by %d' % (asm, asm))
    with Pool(max(1, min(cpu_count(), 8))) as pool:
        for gi, (gkey, plist) in enumerate(groups.items(), 1):
            log('=== Group %d/%d: %s %s (%d part numbers, %d pieces) ===' % (gi, len(groups), gkey[0], gkey[1], len(plist), sum(int(p['qty']) * asm for p in plist)))
            progress('Nesting %s %s (%d of %d)...' % (gkey[0], gkey[1], gi, len(groups)))
            specs, parts = [], []
            for p in plist:
                q = int(p['qty']) * asm
                try:
                    part = Part(p['name'], p['path'])
                except Exception as ex:
                    skipped.append({'material': gkey[0], 'thickness': gkey[1], 'name': p['name'], 'qty': q, 'kind': 'unreadable',
                                    'size': '', 'reason': 'Could not read DXF: %s' % ex})
                    log('  !! %s skipped: could not read (%s)' % (p['name'], ex)); continue
                if any(fits_size(part, W_, L_, cfg['margin']) for (W_, L_) in sizes):
                    specs.append((p['name'], p['path'], q)); parts.append(part)
                else:
                    r0 = part.rotated(0); lo, hi = sorted((r0['w'], r0['h']))
                    m2 = 2 * cfg['margin']
                    if cfg['rots'] == 'all': need = '%.2f x %.2f' % (lo + m2, hi + m2)
                    else: need = '%.2f x %.2f' % (r0['h'] + m2, r0['w'] + m2)
                    big = max(sizes, key=lambda z: z[0] * z[1])
                    skipped.append({'material': gkey[0], 'thickness': gkey[1], 'name': p['name'], 'qty': q, 'kind': 'too_large',
                                    'size': '%.2f x %.2f' % (r0['w'], r0['h']),
                                    'reason': 'TOO LARGE - part is %.2f x %.2f in; needs a sheet of at least %s in (width x length, including %.2f in margins). Largest selected sheet is %d x %d in.' % (r0['w'], r0['h'], need, cfg['margin'], big[0], big[1])})
                    log('  !! %s (x%d) is TOO LARGE for the selected sheets - not nested' % (p['name'], q))
            if not parts:
                log('-> nothing in this group could be nested')
                continue
            pbn = {p.name: p for p in parts}
            plan, comp = solve_group(specs, parts, sizes, cfg['gap'], cfg['margin'], cfg['rots'], cfg['effort'], pool, log, cfg.get('mixed', True))
            lab = {}
            for W_, L_, _ in plan: lab[(W_, L_)] = lab.get((W_, L_), 0) + 1
            label = ' + '.join('%dx%d (%d)' % (w, l, n) for (w, l), n in sorted(lab.items(), key=lambda t: -t[0][0] * t[0][1]))
            log('-> best: %s' % label)
            gname = safe('_'.join(gkey))
            gdir = os.path.join(outdir, gname)
            sheets = write_group_outputs(gdir, gkey, plan, pbn, stamp + '/' + gname)
            placed = sum(s_['parts'] for s_ in sheets)
            expected = sum(q for _, _, q in specs)
            if placed != expected: raise RuntimeError('Internal check failed: %d of %d parts placed' % (placed, expected))
            total_area = sum(s_['W'] * s_['L'] for s_ in sheets)
            pb = pierce_basis(gkey[0], gkey[1])
            for s_ in sheets:
                for kk in ('low', 'mid', 'high'):
                    s_['pt_' + kk] = s_['pierces'] * pb[kk] if pb['ok'] else None
                s_['ct'] = (s_['cut'] + s_['lead']) * 0.0254 / pb['speed'] * 60 if pb['ok'] else None
                s_['tt'] = s_['ct'] + s_['pt_mid'] + PURGE_S if pb['ok'] else None
                s_['gas_cf'] = (pb['scfh'] * s_['ct'] / 3600) if pb['ok'] and pb['scfh'] else None
            if pb['ok']: log('  machine data: %s, %.2f mm, %s gas; pierce %.2f s; feed %.0f IPM; %s' % (pb['category'], pb['mm'], pb['gas'], pb['mid'], pb['feed'], ('%.2f bar / %.0f psi, %d SCFH, nozzle %s' % (pb['bar'], pb['psi'], pb['scfh'], pb['nozzle'])) if pb['scfh'] else 'no gas data in table'))
            else: log('  pierce time not estimated: ' + pb['note'])
            pc = []
            for n_, pth_, q_ in specs:
                c_, l_, z_, cp_ = pbn[n_].cutstats()
                pc.append({'name': n_, 'qty': q_, 'cut': c_, 'lead': l_, 'pierces': z_, 'center': cp_, 'pt_mid': (z_ * pb['mid']) if pb['ok'] else None, 'ct': ((c_ + l_) * 0.0254 / pb['speed'] * 60) if pb['ok'] else None})
            results.append({'pierce_basis': pb, 'gas_cf': (sum(s_['gas_cf'] for s_ in sheets) if pb['ok'] and pb['scfh'] else None), 'ct_total': (sum(s_['ct'] for s_ in sheets) if pb['ok'] else None), 'tt_total': (sum(s_['tt'] for s_ in sheets) if pb['ok'] else None), 'pt_total': {kk: (sum(s_['pierces'] for s_ in sheets) * pb[kk] if pb['ok'] else None) for kk in ('low', 'mid', 'high')},
                            'part_cut': pc, 'cut_total': sum(s_['cut'] for s_ in sheets), 'lead_total': sum(s_['lead'] for s_ in sheets),
                            'pierce_total': sum(s_['pierces'] for s_ in sheets),
                            'material': gkey[0], 'thickness': gkey[1], 'label': label, 'mixed': len(lab) > 1, 'pieces': expected, 'sheets': sheets,
                            'total_area': total_area, 'comparison': comp, 'part_names': sorted(pbn), 'net_total': sum(s_['net'] for s_ in sheets)})
    progress('Writing report...')
    xl = os.path.join(outdir, 'Nesting_Report.xlsx')
    has_xl = write_excel(xl, results, dict(cfg, assemblies=asm), skipped)
    zpath = os.path.join(outdir, 'All_Results.zip')
    with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(outdir):
            for f in files:
                if f != 'All_Results.zip': z.write(os.path.join(root, f), os.path.relpath(os.path.join(root, f), outdir))
    return {'folder': outdir, 'stamp': stamp, 'groups': results, 'skipped': skipped, 'version': VERSION, 'lead': LEAD, 'small': SMALL,
            'ct_total': sum((g_['ct_total'] or 0) for g_ in results), 'tt_total': sum((g_['tt_total'] or 0) for g_ in results),
            'pt_mid': sum((g_['pt_total']['mid'] or 0) for g_ in results), 'pt_low': sum((g_['pt_total']['low'] or 0) for g_ in results), 'pt_high': sum((g_['pt_total']['high'] or 0) for g_ in results),
            'cut_in': sum(g_['cut_total'] + g_['lead_total'] for g_ in results), 'pierces': sum(g_['pierce_total'] for g_ in results), 'assemblies': asm,
            'excel': (stamp + '/Nesting_Report.xlsx') if has_xl else None, 'zip': stamp + '/All_Results.zip'}

# =====================================================================
#  Local web interface
# =====================================================================
STATE = {'running': False, 'log': [], 'progress': '', 'result': None, 'error': None}
LOCK = threading.Lock()

def _log(msg):
    with LOCK: STATE['log'].append(msg)

def _progress(msg):
    with LOCK: STATE['progress'] = msg

def _worker(cfg):
    try:
        res = run_job(cfg, _log, _progress)
        with LOCK: STATE['result'] = res
    except Exception as e:
        _log(traceback.format_exc())
        with LOCK: STATE['error'] = str(e)
    finally:
        with LOCK: STATE['running'] = False

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype='application/json'):
        if isinstance(body, (dict, list)): body = json.dumps(body).encode()
        elif isinstance(body, str): body = body.encode()
        self.send_response(code); self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == '/':
            return self._send(200, PAGE.replace('@@VERSION@@', VERSION), 'text/html; charset=utf-8')
        if u.path == '/status':
            with LOCK:
                since = int(parse_qs(u.query).get('since', ['0'])[0])
                return self._send(200, {'running': STATE['running'], 'log': STATE['log'][since:], 'n': len(STATE['log']),
                                        'progress': STATE['progress'], 'result': STATE['result'], 'error': STATE['error']})
        if u.path.startswith('/out/'):
            rel = unquote(u.path[5:])
            full = os.path.realpath(os.path.join(OUT, rel))
            if not full.startswith(os.path.realpath(OUT) + os.sep) or not os.path.isfile(full):
                return self._send(404, {'error': 'not found'})
            ext = os.path.splitext(full)[1].lower()
            ct = {'.png': 'image/png', '.zip': 'application/zip', '.xlsx': 'application/octet-stream', '.dxf': 'application/octet-stream'}.get(ext, 'application/octet-stream')
            with open(full, 'rb') as f: data = f.read()
            self.send_response(200); self.send_header('Content-Type', ct); self.send_header('Content-Length', str(len(data)))
            if ext != '.png': self.send_header('Content-Disposition', 'attachment; filename="%s"' % os.path.basename(full))
            self.end_headers(); self.wfile.write(data); return
        self._send(404, {'error': 'not found'})
    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get('Content-Length', 0)); body = self.rfile.read(n)
        if u.path == '/upload':
            name = os.path.basename(unquote(parse_qs(u.query).get('name', ['part.dxf'])[0]))
            stem = safe(os.path.splitext(name)[0])
            os.makedirs(UPLOADS, exist_ok=True)
            path = os.path.join(UPLOADS, stem + '.dxf')
            with open(path, 'wb') as f: f.write(body)
            try:
                configure(0.5, 0.5, 'all')
                p = Part(stem, path); r = p.rotated(0)
                return self._send(200, {'name': stem, 'path': path, 'w': round(r['w'], 3), 'h': round(r['h'], 3), 'net': round(p.net, 1),
                                        'holes': len(p.holes), 'notes': p.notes})
            except Exception as e:
                return self._send(200, {'name': stem, 'error': str(e)})
        if u.path == '/run':
            with LOCK:
                if STATE['running']: return self._send(409, {'error': 'already running'})
                STATE.update(running=True, log=[], progress='Starting...', result=None, error=None)
            cfg = json.loads(body)
            threading.Thread(target=_worker, args=(cfg,), daemon=True).start()
            return self._send(200, {'ok': True})
        self._send(404, {'error': 'not found'})

def main():
    freeze_support()
    port = 8765
    while True:
        try:
            srv = ThreadingHTTPServer(('127.0.0.1', port), Handler); break
        except OSError:
            port += 1
    url = 'http://127.0.0.1:%d/' % port
    print('Sheet Metal Nesting Tool running at', url)
    print('Leave this window open while you use the tool. Close it (or press Ctrl+C) to quit.')
    try: webbrowser.open(url)
    except Exception: pass
    try: srv.serve_forever()
    except KeyboardInterrupt: pass

PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sheet Metal Nesting Tool</title>
<style>
:root{--bg:#f4f6f8;--card:#fff;--ink:#1c2733;--mut:#5d6b7a;--line:#d9e0e7;--acc:#1f5fbf;--acc2:#e8f0fc;--ok:#1b7f3b;--err:#b3261e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,Segoe UI,Arial,sans-serif}
header{background:#14263b;color:#fff;padding:14px 24px}header h1{margin:0;font-size:20px}header small{color:#b8c7d9}
main{max-width:1100px;margin:0 auto;padding:18px 16px 60px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin-bottom:16px}
h2{margin:0 0 10px;font-size:16px}.step{display:inline-block;background:var(--acc);color:#fff;border-radius:50%;width:24px;height:24px;text-align:center;line-height:24px;font-size:13px;margin-right:8px}
#drop{border:2px dashed #9db4d3;border-radius:10px;padding:22px;text-align:center;color:var(--mut);background:var(--acc2);cursor:pointer}
#drop.over{background:#d5e5fb}
table{width:100%;border-collapse:collapse;margin-top:12px}th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;font-size:14px}
th{color:var(--mut);font-weight:600;font-size:12px;text-transform:uppercase}
input[type=text],input[type=number],select{padding:6px 8px;border:1px solid #b9c4d0;border-radius:6px;font:inherit;width:100%}
td input[type=number]{width:80px}
button{font:inherit;border:1px solid #b9c4d0;background:#fff;border-radius:6px;padding:7px 14px;cursor:pointer}
button.primary{background:var(--acc);color:#fff;border-color:var(--acc);font-weight:600;padding:10px 22px}
button:disabled{opacity:.5;cursor:default}
.row{display:flex;gap:16px;flex-wrap:wrap}.row>div{flex:1;min-width:170px}
label{display:block;font-size:13px;color:var(--mut);margin-bottom:3px}
.sizes label{display:inline-flex;align-items:center;gap:5px;margin:0 14px 6px 0;color:var(--ink);font-size:14px}
.err{color:var(--err)}.ok{color:var(--ok)}.mut{color:var(--mut)}
#log{background:#101820;color:#c8e6c9;font:12px/1.4 Consolas,monospace;padding:10px;border-radius:8px;max-height:190px;overflow:auto;white-space:pre-wrap}
.sheet img{width:100%;border:1px solid var(--line);border-radius:6px}
.sheet{margin:12px 0 20px}.sheet h4{margin:0 0 6px;font-size:14px}
.pill{display:inline-block;background:var(--acc2);color:var(--acc);border-radius:20px;padding:2px 10px;font-size:13px;margin-right:6px}
a.btn{display:inline-block;background:var(--acc);color:#fff;text-decoration:none;padding:8px 16px;border-radius:6px;margin:0 8px 8px 0;font-weight:600}
a.btn.alt{background:#fff;color:var(--acc);border:1px solid var(--acc)}
.cmp td.sel{font-weight:700;color:var(--ok)}
tr.bad td{background:#fdecea}.warn{background:#fdecea;border:1px solid #e8b4af;color:#7a1f18}.warn h2{color:#7a1f18}</style></head><body>
<header><h1>Sheet Metal Nesting Tool <small style="font-size:13px;font-weight:400">v@@VERSION@@</small></h1><small>Load DXFs, set quantity / material / thickness, get nested DXFs per sheet and a utilization report</small></header>
<main>
<div class="card"><h2><span class="step">1</span>Add your DXF files</h2>
<div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:12px"><label style="margin:0;color:var(--ink);font-size:14px"><b>Number of assemblies to build</b></label><input id="asm" type="number" min="1" step="1" value="1" style="width:90px"><span class="mut">Quantities below are <b>per assembly</b> &mdash; they are multiplied by this number.</span></div>
<div id="drop">Drag DXF files here, or click to choose files<input id="file" type="file" accept=".dxf,.DXF" multiple hidden></div>
<table id="tbl" hidden><thead><tr><th>Part</th><th>Size (in)</th><th>Qty per assy</th><th>Total</th><th>Material</th><th>Thickness</th><th></th></tr></thead><tbody></tbody></table>
<p id="fillrow" hidden><button id="fill">Copy first row's material &amp; thickness to all rows</button></p>
<datalist id="mats"><option>A1011</option><option>A36</option><option>A572 Gr50</option><option>304 SS</option><option>316 SS</option><option>5052 Al</option><option>6061 Al</option><option>Galvanized</option></datalist>
<datalist id="thks"><option>24ga</option><option>22ga</option><option>20ga</option><option>18ga</option><option>16ga</option><option>14ga</option><option>12ga</option><option>11ga</option><option>10ga</option><option>3/16</option><option>1/4</option><option>3/8</option><option>1/2</option></datalist>
</div>
<div class="card"><h2><span class="step">2</span>Settings</h2>
<div class="row">
<div><label>Edge margin (in)</label><input id="margin" type="number" step="0.0625" min="0" value="0.5"></div>
<div><label>Part-to-part gap (in)</label><input id="gap" type="number" step="0.0625" min="0.125" value="0.5"></div>
<div><label>Part rotation</label><select id="rots"><option value="all">Any 90&deg; (0/90/180/270)</option><option value="180">0&deg; and 180&deg; only (grain direction)</option><option value="none">No rotation</option></select></div>
<div><label>Lead-in length (in)</label><input id="lead" type="number" step="0.0625" min="0" value="0.25"></div>
<div><label>Center-pierce features smaller than (in)</label><input id="small" type="number" step="0.0625" min="0" value="0.5"></div>
<div><label>Search effort</label><select id="effort"><option value="quick">Quick (seconds)</option><option value="standard" selected>Standard (a few minutes)</option><option value="thorough">Thorough (longest, best result)</option></select></div>
</div>
<p style="margin:14px 0 6px"><label>Sheet sizes to try (inches, width x length)</label></p>
<div class="sizes" id="sizes"></div>
<div style="margin-top:6px"><input id="custom" type="text" placeholder="Add custom size, e.g. 60x180" style="max-width:240px"> <button id="addsize">Add</button></div>
<p style="margin:10px 0 4px"><label style="color:var(--ink);font-size:14px"><input type="checkbox" id="mixed" checked> Allow mixed sheet sizes within a material/thickness group when it uses less steel (e.g. full 72x144 sheets plus a smaller sheet for the leftovers)</label></p><p class="mut" style="margin-bottom:0">Each material/thickness group gets its own best sheet size. Best fit = least total sheet area, then fewest sheets.</p>
</div>
<div class="card"><h2><span class="step">3</span>Nest</h2>
<button id="run" class="primary" disabled>Run nesting</button> <span id="prog" class="mut"></span>
<pre id="log" hidden></pre></div>
<div id="results"></div>
</main>
<script>
const DEF=[[48,96],[48,120],[48,144],[60,96],[60,120],[60,144],[72,96],[72,120],[72,144]];
let parts=[], sizes=DEF.map(s=>({s,on:true}));
const $=id=>document.getElementById(id);
function renderSizes(){$('sizes').innerHTML=sizes.map((z,i)=>`<label><input type="checkbox" ${z.on?'checked':''} data-i="${i}">${z.s[0]} x ${z.s[1]}</label>`).join('');
 document.querySelectorAll('#sizes input').forEach(c=>c.onchange=()=>{sizes[c.dataset.i].on=c.checked;renderParts()})}
renderSizes();
$('addsize').onclick=()=>{const m=$('custom').value.match(/(\d+(\.\d+)?)\s*[xX*]\s*(\d+(\.\d+)?)/);if(!m)return alert('Enter a size like 60x180');
 sizes.push({s:[+m[1],+m[3]],on:true});$('custom').value='';renderSizes()};
function fitsAny(p){const m=+$('margin').value||0,r=$('rots').value;
 return sizes.filter(z=>z.on).some(z=>{const W=z.s[0],L=z.s[1];
  if(r==='all')return Math.min(p.w,p.h)+2*m<=W+1e-9&&Math.max(p.w,p.h)+2*m<=L+1e-9||Math.max(p.w,p.h)+2*m<=W+1e-9&&Math.min(p.w,p.h)+2*m<=L+1e-9;
  return p.w+2*m<=L+1e-9&&p.h+2*m<=W+1e-9})}
const asmN=()=>Math.max(1,Math.floor(+$('asm').value)||1);
const tot=p=>(Math.max(0,Math.floor(+p.qty)||0)*asmN());
function updTotals(){document.querySelectorAll('#tbl td.tot').forEach((td,k)=>{const rows=parts.filter(p=>!p.error);if(rows[k])td.innerHTML='<b>'+tot(rows[k])+'</b>'})}
function renderParts(){const tb=document.querySelector('#tbl tbody');
 $('tbl').hidden=!parts.length;$('fillrow').hidden=parts.length<2;
 tb.innerHTML=parts.map((p,i)=>p.error?`<tr><td>${p.name}</td><td colspan="5" class="err">${p.error}</td><td><button data-rm="${i}">Remove</button></td></tr>`:
 `<tr class="${fitsAny(p)?'':'bad'}"><td>${p.name}${fitsAny(p)?'':'<br><small class="err"><b>Too large for the selected sheet sizes - will be skipped</b></small>'}${p.notes&&p.notes.length?'<br><small class="mut">'+p.notes.join('<br>')+'</small>':''}</td><td>${p.w} x ${p.h}${p.holes?' <span class="mut">('+p.holes+' holes)</span>':''}</td>
 <td><input type="number" min="0" value="${p.qty}" data-f="qty" data-i="${i}"></td><td class="tot"><b>${tot(p)}</b></td>
 <td><input type="text" list="mats" value="${p.material}" data-f="material" data-i="${i}" placeholder="e.g. A1011"></td>
 <td><input type="text" list="thks" value="${p.thickness}" data-f="thickness" data-i="${i}" placeholder="e.g. 11ga"></td>
 <td><button data-rm="${i}">Remove</button></td></tr>`).join('');
 tb.querySelectorAll('input').forEach(e=>e.oninput=()=>{parts[e.dataset.i][e.dataset.f]=e.value;updTotals();check()});
 tb.querySelectorAll('button[data-rm]').forEach(b=>b.onclick=()=>{parts.splice(b.dataset.rm,1);renderParts();check()});check()}
function check(){$('run').disabled=!parts.some(p=>!p.error&&+p.qty>0&&p.material.trim()&&p.thickness.trim())}
$('asm').oninput=updTotals;$('margin').onchange=renderParts;$('rots').onchange=renderParts;
$('fill').onclick=()=>{const f=parts.find(p=>!p.error);if(!f)return;parts.forEach(p=>{p.material=f.material;p.thickness=f.thickness});renderParts()};
async function addFiles(files){for(const f of files){
 if(!/\.dxf$/i.test(f.name)){continue}
 const r=await fetch('/upload?name='+encodeURIComponent(f.name),{method:'POST',body:await f.arrayBuffer()});const j=await r.json();
 parts=parts.filter(p=>p.name!==j.name);parts.push(Object.assign({qty:1,material:'',thickness:''},j))}
 parts.sort((a,b)=>a.name.localeCompare(b.name));renderParts()}
$('drop').onclick=()=>$('file').click();$('file').onchange=e=>{addFiles([...e.target.files]);e.target.value=''};
['dragover','dragenter'].forEach(ev=>$('drop').addEventListener(ev,e=>{e.preventDefault();$('drop').classList.add('over')}));
['dragleave','drop'].forEach(ev=>$('drop').addEventListener(ev,e=>{e.preventDefault();$('drop').classList.remove('over')}));
$('drop').addEventListener('drop',e=>addFiles([...e.dataTransfer.files]));
let timer=null,since=0;
$('run').onclick=async()=>{
 const cfg={parts:parts.filter(p=>!p.error&&+p.qty>0).map(p=>({name:p.name,path:p.path,qty:+p.qty,material:p.material,thickness:p.thickness})),
  margin:+$('margin').value,gap:+$('gap').value,rots:$('rots').value,lead:+$('lead').value,small:+$('small').value,effort:$('effort').value,assemblies:asmN(),mixed:$('mixed').checked,sizes:sizes.filter(z=>z.on).map(z=>z.s)};
 if(!cfg.sizes.length)return alert('Pick at least one sheet size.');
 if(cfg.parts.some(p=>!p.material.trim()||!p.thickness.trim()))return alert('Fill in material and thickness for every part with a quantity.');
 $('results').innerHTML='';$('log').textContent='';$('log').hidden=false;since=0;$('run').disabled=true;
 const r=await fetch('/run',{method:'POST',body:JSON.stringify(cfg)});if(!r.ok){alert('Already running');return}
 timer=setInterval(poll,1000)};
async function poll(){const j=await (await fetch('/status?since='+since)).json();since=j.n;
 if(j.log.length){const l=$('log');l.textContent+=j.log.join('\n')+'\n';l.scrollTop=l.scrollHeight}
 $('prog').textContent=j.running?j.progress:'';
 if(!j.running){clearInterval(timer);check();
  if(j.error){$('prog').innerHTML='<span class="err">Error: '+j.error+'</span>'}
  else if(j.result){$('prog').innerHTML='<span class="ok">Done.</span>'+((j.result.skipped||[]).length?' <span class="err">'+j.result.skipped.length+' part number(s) could not be nested - see the red box.</span>':'');showResult(j.result)}}}
const secs=x=>x==null?'n/a':(x<120?x.toFixed(1)+' s':Math.floor(x/60)+' min '+Math.round(x%60)+' s');
const mins=x=>x==null?'n/a':(x<90?x.toFixed(1)+' s':(x/60).toFixed(1)+' min');
const pct=x=>(100*x).toFixed(1)+'%',n0=x=>Math.round(x).toLocaleString();
function showResult(R){let h='';if(R.skipped&&R.skipped.length){h+=`<div class="card warn"><h2>Not nested (${R.skipped.length} part number${R.skipped.length>1?'s':''})</h2><table><thead><tr><th>Part</th><th>Material</th><th>Qty</th><th>Size (in)</th><th>Why</th></tr></thead><tbody>`+R.skipped.map(k=>`<tr><td>${k.name}</td><td>${k.material} ${k.thickness}</td><td>${k.qty}</td><td>${k.size}</td><td>${k.reason}</td></tr>`).join('')+'</tbody></table></div>'}
 h+=`<div class="card"><h2>Results</h2>
 <a class="btn" href="/out/${R.zip}">Download everything (.zip)</a>${R.excel?`<a class="btn alt" href="/out/${R.excel}">Excel report</a>`:''}
 <p><b>Total cutting:</b> ${n0(R.cut_in)} in (${n0(R.cut_in*25.4)} mm) &nbsp;&middot;&nbsp; <b>Total pierces:</b> ${n0(R.pierces)} &nbsp;&middot;&nbsp; <b>Est. pierce time:</b> ${secs(R.pt_mid)} <span class="mut">${R.pt_low!==R.pt_high?'('+secs(R.pt_low)+' &ndash; '+secs(R.pt_high)+')':''}</span> &nbsp;&middot;&nbsp; <b>Est. cutting time:</b> ${mins(R.ct_total)} &nbsp;&middot;&nbsp; <b>Total incl. gas purge:</b> ${mins(R.tt_total)} <span class="mut">&nbsp;(includes ${R.lead} in lead-in per pierce; features under ${R.small} in pierced at center)</span></p><p class="mut">Also saved on your computer in: ${R.folder}</p></div>`;
 for(const g of R.groups){const tot=g.total_area;
  h+=`<div class="card"><h2>${g.material} ${g.thickness} &mdash; ${g.label} in sheets</h2>
  <span class="pill">${g.sheets.length} sheets</span><span class="pill">${g.pieces} pieces${R.assemblies>1?' ('+R.assemblies+' assemblies)':''}</span><span class="pill">${pct(g.net_total/tot)} utilization</span><span class="pill">${n0(tot-g.net_total)} in&sup2; scrap</span><span class="pill">${n0(g.cut_total+g.lead_total)} in cutting (${n0((g.cut_total+g.lead_total)*25.4)} mm)</span><span class="pill">${n0(g.pierce_total)} pierces</span>${g.pierce_basis.ok?`<span class="pill">cutting &asymp; ${mins(g.ct_total)}</span><span class="pill">pierce time &asymp; ${secs(g.pt_total.mid)}${g.pt_total.low!==g.pt_total.high?' ('+secs(g.pt_total.low)+' &ndash; '+secs(g.pt_total.high)+')':''}</span>`:''}
  <p class="mut" style="margin:8px 0 0">${g.pierce_basis.ok?`Machine data: ${g.pierce_basis.category}, ${g.pierce_basis.mm.toFixed(2)} mm (${(g.pierce_basis.mm/25.4).toFixed(3)} in), ${g.pierce_basis.gas}${g.pierce_basis.nozzle?', nozzle <b>'+g.pierce_basis.nozzle+'</b>':''}${g.pierce_basis.scfh?', '+g.pierce_basis.bar.toFixed(1)+' bar / '+Math.round(g.pierce_basis.psi)+' psi ('+g.pierce_basis.mpa.toFixed(2)+' MPa), '+n0(g.pierce_basis.scfh)+' SCFH'+(g.gas_cf!=null?' &asymp; '+g.gas_cf.toFixed(1)+' cu ft while cutting':''):''}. Pierce ${g.pierce_basis.mid.toFixed(2)} s each; feed ${Math.round(g.pierce_basis.feed)} IPM (${g.pierce_basis.speed.toFixed(2)} m/min)${g.pierce_basis.note?' - '+g.pierce_basis.note:''}${g.pierce_basis.source!=='machine'?' <i>('+g.pierce_basis.source+')</i>':''}`:'<span class="err">Time not estimated: '+g.pierce_basis.note+'</span>'}</p>${g.mixed?'<span class="pill">mixed sheet sizes</span>':''}
  <table class="cmp"><thead><tr><th>Sheet plan</th><th>Sheets</th><th>Total sheet area (in&sup2;)</th><th>Utilization</th></tr></thead><tbody>`+
  (g.mixed?`<tr><td class="sel">${g.label} (selected, mixed)</td><td>${g.sheets.length}</td><td>${n0(tot)}</td><td>${pct(g.net_total/tot)}</td></tr>`:'')+
  g.comparison.map(c=>{const sel=!g.mixed&&g.label.startsWith(c.W+'x'+c.L+' (');return c.sheets?`<tr><td class="${sel?'sel':''}">All ${c.W} x ${c.L}${sel?' (selected)':''}</td><td>${c.sheets}</td><td>${n0(c.W*c.L*c.sheets)}</td><td>${pct(g.net_total/(c.W*c.L*c.sheets))}</td></tr>`:
   `<tr><td>All ${c.W} x ${c.L}</td><td colspan="3" class="mut">${c.note}</td></tr>`}).join('')+`</tbody></table>`;
  for(const s of g.sheets){h+=`<div class="sheet"><h4>Sheet ${s.n} &mdash; ${s.W} x ${s.L} in, ${s.parts} parts, ${pct(s.util)} utilization, ${n0(s.cut+s.lead)} in cutting, ${n0(s.pierces)} pierces${s.pt_mid!=null?', pierce time &asymp; '+secs(s.pt_mid)+', cutting &asymp; '+mins(s.ct)+', total &asymp; '+mins(s.tt):''} &nbsp; <a href="/out/${s.dxf}">DXF</a></h4><img src="/out/${s.png}" loading="lazy"></div>`}
  h+='</div>'}
 $('results').innerHTML=h;window.scrollTo({top:$('results').offsetTop-10,behavior:'smooth'})}
</script></body></html>
'''

if __name__ == '__main__':
    main()
