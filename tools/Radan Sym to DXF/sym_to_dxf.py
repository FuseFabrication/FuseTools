#!/usr/bin/env python3
"""
Sym to DXF - RADAN .sym converter and pre-flight checker (Fuse Fabrication)

Double-click "Start Sym to DXF.bat" (or run:  py sym_to_dxf.py  [folder])
A page opens in your browser with two tabs:
  Parts        - every .sym file in the chosen folder, drawn, with geometry checks,
                 and a button that saves DXFs into a "DXF from RADAN" subfolder.
  Order check  - drop in the order / cut list (.csv or .xlsx) and every part is
                 checked against it: missing files, material, thickness, geometry.

Uses only Python's standard library - nothing to pip install.
Close the black console window (or press Ctrl+C in it) to stop.

RADAN number encoding (DDC block): each value is an IEEE-754 double written as
ASCII chars (value = ord(c) - 48), values separated by '.', empty = 0.
  char1 = exponent bits 0-5, char2 (low 5 bits) = exponent bits 6-10,
  char3: bit5 = sign, low 4 bits = top 4 mantissa bits; then 6 mantissa bits/char.
Records: G = line [x, y, dx, dy]; H = arc [x, y, dx, dy, dcx, dcy, ...]
(start, delta to end, delta to centre; end delta 0,0 = full circle;
field 10 == '1' -> CCW, blank -> CW). Field 9 = pen: 1 = cut, others = marking.
"""
import base64, csv, io, json, math, os, queue, re, socket, struct, subprocess, sys
import threading, time, webbrowser, zipfile
import xml.etree.ElementTree as ET
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.2"
OUT_SUBFOLDER = "DXF from RADAN"
TOL = 0.001          # inch - endpoint matching tolerance for open-contour checks

# ----------------------------------------------------------------------------- decoding
def dec(s):
    if not s:
        return 0.0
    v = [ord(c) - 48 for c in s] + [0, 0]
    exp = v[0] | ((v[1] & 31) << 6)
    sign = (v[2] >> 5) & 1
    m, nb = v[2] & 15, 4
    for c in v[3:]:
        m = (m << 6) | (c & 63); nb += 6
    m = m << (52 - nb) if nb <= 52 else m >> (nb - 52)
    bits = (sign << 63) | (exp << 52) | m
    return struct.unpack('>d', struct.pack('>Q', bits))[0]

def _attr(text, name):
    m = re.search(r'<Attr\b[^>]*\bname="%s"[^>]*?\bvalue="([^"]*)"' % re.escape(name), text)
    return m.group(1) if m else ""

def read_sym(path):
    with open(path, encoding='utf-8', errors='replace') as f:
        return parse_sym(f.read(), os.path.basename(path))

def parse_sym(text, filename):
    m = re.search(r'<RadanFile[^>]*extension="ddc"[^>]*>\s*<!\[CDATA\[(.*?)\]\]>', text, re.S)
    if not m:
        raise ValueError("No RADAN geometry found - is this a RADAN part (.sym) file?")
    ents = []
    for line in m.group(1).splitlines():
        if len(line) < 2 or line[1] != ',' or line[0] not in 'GH':
            continue
        f = line.split(',')
        if len(f) < 11:
            continue
        n = [dec(x) for x in f[10].split('.')] + [0.0] * 6
        pen = f[8] or '1'
        x, y, dx, dy = n[0], n[1], n[2], n[3]
        if line[0] == 'G':
            ents.append({'k': 'line', 'pen': pen, 'a': (x, y), 'b': (x + dx, y + dy)})
            continue
        cx, cy = x + n[4], y + n[5]
        r = math.hypot(n[4], n[5])
        if abs(dx) < 1e-12 and abs(dy) < 1e-12:
            ents.append({'k': 'circle', 'pen': pen, 'c': (cx, cy), 'r': r})
            continue
        a_s = math.atan2(y - cy, x - cx); a_e = math.atan2(y + dy - cy, x + dx - cx)
        if f[9] == '1':
            ents.append({'k': 'arc', 'pen': pen, 'c': (cx, cy), 'r': r, 'a0': a_s, 'a1': a_e})
        else:
            ents.append({'k': 'arc', 'pen': pen, 'c': (cx, cy), 'r': r, 'a0': a_e, 'a1': a_s})
    loops = re.search(r'name="Number of Loops" value="(\d+)"', text)
    def num(s):
        try: return float(s)
        except ValueError: return None
    return {
        'name': os.path.splitext(filename)[0],
        'file': filename,
        'ents': ents,
        'material': _attr(text, "Material"),
        'thickness': num(_attr(text, "Thickness")),
        'tunits': _attr(text, "Thickness units") or "in",
        'units': _attr(text, "Geometry units") or "in",
        'perim': num(_attr(text, "Perimeter")),
        'loops': int(loops.group(1)) if loops else None,
    }

# ----------------------------------------------------------------------------- geometry
def sweep(e):
    s = e['a1'] - e['a0']
    while s <= 0: s += 2 * math.pi
    return s

def ends(e):
    if e['k'] == 'line': return e['a'], e['b']
    c, r = e['c'], e['r']
    return ((c[0] + r * math.cos(e['a0']), c[1] + r * math.sin(e['a0'])),
            (c[0] + r * math.cos(e['a1']), c[1] + r * math.sin(e['a1'])))

def length(e):
    if e['k'] == 'line': return math.dist(e['a'], e['b'])
    if e['k'] == 'circle': return 2 * math.pi * e['r']
    return sweep(e) * e['r']

def sample(e, per_half_turn=16):
    if e['k'] == 'line': return [e['a'], e['b']]
    s = 2 * math.pi if e['k'] == 'circle' else sweep(e)
    a0 = 0.0 if e['k'] == 'circle' else e['a0']
    k = max(8, int(math.ceil(per_half_turn * s / math.pi)))
    c, r = e['c'], e['r']
    return [(c[0] + r * math.cos(a0 + s * i / k), c[1] + r * math.sin(a0 + s * i / k)) for i in range(k + 1)]

class Nodes:
    """Clusters points that lie within TOL of each other."""
    def __init__(self, tol):
        self.tol, self.grid, self.pts = tol, {}, []
    def get(self, p):
        gx, gy = int(math.floor(p[0] / self.tol)), int(math.floor(p[1] / self.tol))
        for ix in (gx - 1, gx, gx + 1):
            for iy in (gy - 1, gy, gy + 1):
                for idx in self.grid.get((ix, iy), ()):
                    if math.dist(self.pts[idx], p) <= self.tol:
                        return idx
        self.pts.append(p); self.grid.setdefault((gx, gy), []).append(len(self.pts) - 1)
        return len(self.pts) - 1

def analyse(part):
    ents = part['ents']
    cut = [e for e in ents if e['pen'] == '1']
    issues = []
    xs, ys = [], []
    for e in ents:
        for p in sample(e, 8):
            xs.append(p[0]); ys.append(p[1])
    if not xs:
        xs, ys = [0.0], [0.0]
    bbox = (min(xs), min(ys), max(xs), max(ys))
    cut_len = sum(length(e) for e in cut)
    counts = {'line': 0, 'arc': 0, 'circle': 0}
    for e in ents: counts[e['k']] += 1

    if not cut:
        issues.append(('error', "No cut geometry (pen 1) in this file."))
    # --- open contours, loops
    nodes = Nodes(TOL)
    deg, parent = {}, {}
    def find(a):
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]; a = parent[a]
        return a
    comps_extra = []   # circles are their own loops
    for e in cut:
        if e['k'] == 'circle':
            comps_extra.append(e); continue
        a, b = ends(e)
        ia, ib = nodes.get(a), nodes.get(b)
        deg[ia] = deg.get(ia, 0) + 1; deg[ib] = deg.get(ib, 0) + 1
        parent[find(ia)] = find(ib)
    open_nodes = [nodes.pts[i] for i, d in deg.items() if d % 2]
    if open_nodes:
        where = ", ".join("(%.3f, %.3f)" % p for p in open_nodes[:3])
        issues.append(('error', "Contour doesn't close cleanly: %d loose or overlapping end%s near %s%s." % (
            len(open_nodes), "s" if len(open_nodes) != 1 else "", where, " ..." if len(open_nodes) > 3 else "")))
    groups = {}
    for e in cut:
        if e['k'] == 'circle': continue
        groups.setdefault(find(nodes.get(ends(e)[0])), []).append(e)
    loops = []
    for g in groups.values():
        pts = [p for e in g for p in sample(e, 8)]
        loops.append((min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)))
    for c in comps_extra:
        loops.append((c['c'][0] - c['r'], c['c'][1] - c['r'], c['c'][0] + c['r'], c['c'][1] + c['r']))
    n_loops = len(loops)
    if part['loops'] is not None and cut and n_loops != part['loops']:
        issues.append(('warn', "Found %d closed loops but RADAN recorded %d." % (n_loops, part['loops'])))
    # --- cut length vs RADAN perimeter
    if part['perim'] and cut:
        diff = abs(cut_len - part['perim'])
        if diff > max(0.001, part['perim'] * 1e-5):
            issues.append(('warn', "Cut length %.3f differs from RADAN's %.3f by %.4f." % (cut_len, part['perim'], diff)))
    # --- tiny and duplicate entities
    tiny = [e for e in cut if length(e) < 0.002]
    if tiny:
        issues.append(('warn', "%d tiny segment%s shorter than 0.002 in." % (len(tiny), "s" if len(tiny) > 1 else "")))
    seen, dups = set(), 0
    for e in cut:
        if e['k'] == 'line':
            a, b = sorted([tuple(round(v, 4) for v in e['a']), tuple(round(v, 4) for v in e['b'])])
            key = ('l', a, b)
        elif e['k'] == 'circle':
            key = ('c', round(e['c'][0], 4), round(e['c'][1], 4), round(e['r'], 4))
        else:
            key = ('a', round(e['c'][0], 4), round(e['c'][1], 4), round(e['r'], 4),
                   tuple(sorted(tuple(round(v, 4) for v in p) for p in ends(e))))
        if key in seen: dups += 1
        seen.add(key)
    if dups:
        issues.append(('warn', "%d duplicate (overlapping) entit%s - would be cut twice." % (dups, "ies" if dups > 1 else "y")))
    # --- features smaller than material thickness
    t = part['thickness']
    if t and len(loops) > 1:
        outer = max(loops, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        small = [b for b in loops if b is not outer and max(b[2] - b[0], b[3] - b[1]) < t - 1e-6]
        if small:
            issues.append(('warn', "%d hole%s smaller than the %.3f material thickness." % (
                len(small), "s" if len(small) > 1 else "", t)))
    if not part['material']:
        issues.append(('warn', "No material set in RADAN."))
    if not t:
        issues.append(('warn', "No thickness set in RADAN."))
    part.update(bbox=bbox, cut_len=cut_len, counts=counts, n_loops=n_loops, issues=issues)
    return part

# ----------------------------------------------------------------------------- DXF
def write_dxf(part, path, include_mark=True, to_origin=False):
    ox, oy = (-part['bbox'][0], -part['bbox'][1]) if to_origin else (0.0, 0.0)
    X = lambda v: "%.6f" % (v + ox); Y = lambda v: "%.6f" % (v + oy)
    A = lambda a: "%.6f" % (math.degrees(a) % 360)
    L = ["0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4" if part['units'] == "mm" else "1",
         "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
    for e in part['ents']:
        if not include_mark and e['pen'] != '1':
            continue
        lay = "CUT" if e['pen'] == '1' else "PEN" + e['pen']
        if e['k'] == 'line':
            L += ["0", "LINE", "8", lay, "10", X(e['a'][0]), "20", Y(e['a'][1]), "30", "0",
                  "11", X(e['b'][0]), "21", Y(e['b'][1]), "31", "0"]
        elif e['k'] == 'circle':
            L += ["0", "CIRCLE", "8", lay, "10", X(e['c'][0]), "20", Y(e['c'][1]), "30", "0", "40", "%.6f" % e['r']]
        else:
            L += ["0", "ARC", "8", lay, "10", X(e['c'][0]), "20", Y(e['c'][1]), "30", "0", "40", "%.6f" % e['r'],
                  "50", A(e['a0']), "51", A(e['a1'])]
    L += ["0", "ENDSEC", "0", "EOF"]
    with open(path, "w", newline="\r\n") as f:
        f.write("\n".join(L) + "\n")

# ----------------------------------------------------------------------------- order lists
def read_xlsx(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    shared = []
    if 'xl/sharedStrings.xml' in z.namelist():
        for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', ns):
            shared.append("".join(t.text or "" for t in si.iter('{%s}t' % ns['m'])))
    wb = ET.fromstring(z.read('xl/workbook.xml'))
    rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
    relmap = {r.get('Id'): r.get('Target') for r in rels}
    sheets = []
    for s in wb.find('m:sheets', ns):
        rid = s.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
        tgt = relmap.get(rid, '')
        tgt = tgt.lstrip('/') if tgt.startswith('/') else 'xl/' + tgt
        sheets.append(tgt)
    def col(ref):
        n = 0
        for ch in re.match(r'[A-Z]+', ref).group(0): n = n * 26 + ord(ch) - 64
        return n - 1
    out = []
    for sh in sheets:
        rows = []
        for row in ET.fromstring(z.read(sh)).iter('{%s}row' % ns['m']):
            vals = {}
            for c in row.findall('m:c', ns):
                t, v = c.get('t'), c.find('m:v', ns)
                if t == 's' and v is not None: val = shared[int(v.text)]
                elif t == 'inlineStr': val = "".join(x.text or "" for x in c.iter('{%s}t' % ns['m']))
                else: val = v.text if v is not None else ""
                vals[col(c.get('r'))] = val
            if vals:
                rows.append([vals.get(i, "") for i in range(max(vals) + 1)])
        out.append(rows)
    return out

def read_table(name, data):
    if name.lower().endswith(('.xlsx', '.xlsm')):
        return read_xlsx(data)
    for enc in ('utf-8-sig', 'cp1252'):
        try: text = data.decode(enc); break
        except UnicodeDecodeError: continue
    try: dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t")
    except csv.Error: dialect = csv.excel
    return [list(csv.reader(io.StringIO(text), dialect))]

HEAD = {
    'part': ['part', 'part number', 'part no', 'part #', 'pn', 'name', 'part name', 'dwg', 'drawing', 'file', 'item', 'piece mark', 'mark'],
    'qty': ['qty', 'quantity', 'qty req', 'count', 'pcs', 'quantity required', 'req'],
    'material': ['material', 'matl', 'mat', 'grade', 'material type', 'alloy'],
    'thickness': ['thickness', 'thk', 'thick', 'gauge', 'ga', 'gage', 'thk (in)', 'thickness (in)'],
}
def _norm_head(s): return re.sub(r'[^a-z0-9#() ]', '', str(s).lower()).strip()

def find_columns(sheets):
    best = None
    for rows in sheets:
        for ri, row in enumerate(rows[:15]):
            heads = [_norm_head(c) for c in row]
            cols = {}
            for key, names in HEAD.items():
                for ci, h in enumerate(heads):
                    if h in names or any(h.startswith(n + ' ') for n in names):
                        cols.setdefault(key, ci)
            if 'part' in cols and len(cols) >= 2 and (best is None or len(cols) > len(best[2])):
                best = (rows, ri, cols)
    return best

GAUGE = {7: .1793, 8: .1644, 9: .1495, 10: .1345, 11: .1196, 12: .1046, 13: .0897, 14: .0747,
         15: .0673, 16: .0598, 18: .0478, 20: .0359, 22: .0299, 24: .0239}
def parse_thickness(s):
    """Returns (inches, tolerance) or (None, None)."""
    s = str(s).strip().lower().replace('"', '').replace('in.', '').replace('inch', '').replace('in', '')
    if not s: return None, None
    g = re.match(r'^(\d+)\s*(ga|gauge|gage|g)$', s)
    if g and int(g.group(1)) in GAUGE: return GAUGE[int(g.group(1))], 0.012
    mm = re.match(r'^([\d.]+)\s*mm$', s)
    if mm: return float(mm.group(1)) / 25.4, 0.002
    s = re.sub(r'\b(pl|plate|thk|thick)\b', '', s).strip()
    mixed = re.match(r'^(\d+)[\s-]+(\d+)\s*/\s*(\d+)$', s)
    if mixed: return int(mixed.group(1)) + int(mixed.group(2)) / int(mixed.group(3)), 0.002
    fr = re.match(r'^(\d+)\s*/\s*(\d+)$', s)
    if fr: return int(fr.group(1)) / int(fr.group(2)), 0.002
    try: return float(s), 0.002
    except ValueError: return None, None

def norm_name(s):
    s = os.path.splitext(str(s).strip())[0] if str(s).lower().endswith(('.sym', '.dxf', '.dwg')) else str(s).strip()
    return re.sub(r'\s+', ' ', s.replace('_', ' ')).lower()

def norm_mat(s): return re.findall(r'[a-z0-9]+', str(s).lower())

def check_order(parts, order_name, data):
    sheets = read_table(order_name, data)
    found = find_columns(sheets)
    if not found:
        raise ValueError("Couldn't find a header row with a part/name column plus quantity, material or thickness. "
                         "Add headers like Part, Qty, Material, Thickness to the first row.")
    rows, hr, cols = found
    by_name = {norm_name(p['name']): p for p in parts}
    used, results = set(), []
    for row in rows[hr + 1:]:
        get = lambda k: (row[cols[k]] if k in cols and cols[k] < len(row) else "")
        pname = str(get('part')).strip()
        if not pname: continue
        n = norm_name(pname)
        p = by_name.get(n)
        if not p:
            cands = [q for k, q in by_name.items() if k.endswith(n) or k.endswith(" " + n)]
            p = cands[0] if len(cands) == 1 else None
        res = {'part': pname, 'qty': str(get('qty')).strip(), 'o_mat': str(get('material')).strip(),
               'o_thk': str(get('thickness')).strip(), 'file': p['file'] if p else "",
               's_mat': p['material'] if p else "", 's_thk': p['thickness'] if p else None, 'notes': [], 'status': 'ok'}
        def flag(level, text):
            res['notes'].append(text)
            if level == 'error' or res['status'] == 'ok': res['status'] = level
        if not p:
            flag('error', "No .sym file for this part in the folder.")
        else:
            used.add(p['file'])
            if res['o_mat']:
                om, sm = norm_mat(res['o_mat']), norm_mat(p['material'])
                if om != sm:
                    if om and all(t in sm for t in om): flag('warn', "Material names differ but look compatible.")
                    else: flag('error', "Material mismatch: order says %s, RADAN says %s." % (res['o_mat'], p['material'] or "nothing"))
            if res['o_thk']:
                ot, tol = parse_thickness(res['o_thk'])
                if ot is None: flag('warn', "Couldn't read the order thickness '%s'." % res['o_thk'])
                elif p['thickness'] is None: flag('error', "No thickness set in RADAN.")
                elif abs(ot - p['thickness']) > tol:
                    flag('error', "Thickness mismatch: order says %s (%.4f), RADAN says %.4f." % (res['o_thk'], ot, p['thickness']))
            if res['qty']:
                try:
                    if float(res['qty']) <= 0: flag('warn', "Quantity is zero.")
                except ValueError: flag('warn', "Quantity '%s' isn't a number." % res['qty'])
            for lvl, text in p['issues']:
                if lvl in ('error', 'warn'): flag(lvl, text)
        results.append(res)
    for p in parts:
        if p['file'] not in used:
            results.append({'part': p['name'], 'qty': "", 'o_mat': "", 'o_thk': "", 'file': p['file'],
                            's_mat': p['material'], 's_thk': p['thickness'], 'status': 'warn',
                            'notes': ["In the folder but not on the order list."]})
    return {'name': order_name, 'columns': {k: rows[hr][v] for k, v in cols.items()}, 'rows': results}

# ----------------------------------------------------------------------------- app state
class App:
    def __init__(self):
        self.lock = threading.Lock()
        self.folder, self.parts, self.errors, self.order, self.order_src = "", [], [], None, None
    def out_base(self):
        """Folder mode: the job folder. Drag-and-drop mode: Documents\\Sym to DXF."""
        if self.folder: return self.folder
        docs = os.path.join(os.path.expanduser("~"), "Documents")
        return os.path.join(docs if os.path.isdir(docs) else os.path.expanduser("~"), "Sym to DXF")
    def recheck(self):
        if self.order_src:
            try: self.order = check_order(self.parts, *self.order_src)
            except Exception: self.order = None
    def add_files(self, files):
        new, errors = [], []
        for fn, text in files:
            try: new.append(analyse(parse_sym(text, fn)))
            except Exception as ex: errors.append("%s: %s" % (fn, ex))
        with self.lock:
            if self.folder:            # switching from folder mode to drag-and-drop
                self.parts, self.errors = [], []
            self.folder = ""
            names = {p['file'].lower() for p in new}
            self.parts = sorted([p for p in self.parts if p['file'].lower() not in names] + new, key=lambda p: p['file'].lower())
            self.errors = errors
            self.recheck()
        return len(new)
    def clear(self):
        with self.lock:
            self.folder, self.parts, self.errors = "", [], []
            self.recheck()
    def scan(self, folder):
        folder = os.path.abspath(os.path.expanduser(folder.strip().strip('"')))
        if not os.path.isdir(folder):
            raise ValueError("That folder doesn't exist: %s" % folder)
        parts, errors = [], []
        for fn in sorted(os.listdir(folder), key=str.lower):
            if fn.lower().endswith('.sym'):
                try: parts.append(analyse(read_sym(os.path.join(folder, fn))))
                except Exception as ex: errors.append("%s: %s" % (fn, ex))
        with self.lock:
            self.folder, self.parts, self.errors = folder, parts, errors
            self.recheck()
    def state(self):
        with self.lock:
            return {'version': VERSION, 'folder': self.folder, 'errors': self.errors, 'order': self.order,
                    'out': os.path.join(self.out_base(), OUT_SUBFOLDER),
                    'parts': [{
                        'name': p['name'], 'file': p['file'], 'material': p['material'],
                        'thickness': p['thickness'], 'tunits': p['tunits'], 'units': p['units'],
                        'perim': p['perim'], 'loops': p['loops'], 'n_loops': p['n_loops'],
                        'cut': round(p['cut_len'], 4), 'bbox': p['bbox'], 'counts': p['counts'],
                        'issues': p['issues'],
                        'paths': [{'pen': e['pen'], 'pts': [[round(x, 5), round(y, 5)] for x, y in sample(e)]}
                                  for e in p['ents']],
                    } for p in self.parts]}

APP = App()
DIALOGS, DIALOG_RESULTS = queue.Queue(), queue.Queue()

def ask_main_thread(kind):
    DIALOGS.put(kind)
    return DIALOG_RESULTS.get()

def open_in_explorer(path):
    try:
        if sys.platform.startswith('win'): os.startfile(path)
        elif sys.platform == 'darwin': subprocess.Popen(['open', path])
        else: subprocess.Popen(['xdg-open', path])
    except Exception:
        pass

# ----------------------------------------------------------------------------- web server
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode('utf-8')
        self.send_response(code); self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(data)))
        self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        if self.path in ("/", "/index.html"): return self._send(200, PAGE, "text/html")
        if self.path == "/api/state": return self._send(200, APP.state())
        self._send(404, {'error': 'not found'})
    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        try: body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError: body = {}
        try:
            if self.path == "/api/folder":
                path = body.get('path') or ""
                if body.get('dialog'):
                    path = ask_main_thread('folder')
                    if path is None: return self._send(200, {'ok': False, 'message': "The folder picker isn't available. Paste the folder path into the box instead."})
                    if not path: return self._send(200, {'ok': False, 'message': ""})
                APP.scan(path)
                return self._send(200, {'ok': True, 'state': APP.state()})
            if self.path == "/api/add-files":
                files = [(f['name'], base64.b64decode(f['data']).decode('utf-8', 'replace')) for f in body.get('files', [])]
                n = APP.add_files(files)
                return self._send(200, {'ok': True, 'added': n, 'state': APP.state()})
            if self.path == "/api/clear":
                APP.clear()
                return self._send(200, {'ok': True, 'state': APP.state()})
            if self.path == "/api/rescan":
                if APP.folder: APP.scan(APP.folder)
                return self._send(200, {'ok': True, 'state': APP.state()})
            if self.path == "/api/order":
                name, data = body['name'], base64.b64decode(body['data'])
                order = check_order(APP.parts, name, data)
                with APP.lock: APP.order, APP.order_src = order, (name, data)
                return self._send(200, {'ok': True, 'state': APP.state()})
            if self.path == "/api/order-clear":
                with APP.lock: APP.order, APP.order_src = None, None
                return self._send(200, {'ok': True, 'state': APP.state()})
            if self.path == "/api/convert":
                if not APP.parts: raise ValueError("Drop some .sym files in first.")
                out = os.path.join(APP.out_base(), OUT_SUBFOLDER); os.makedirs(out, exist_ok=True)
                names = set(body.get('files') or [p['file'] for p in APP.parts])
                done = []
                for p in APP.parts:
                    if p['file'] in names:
                        write_dxf(p, os.path.join(out, p['name'] + ".dxf"), body.get('mark', True), body.get('origin', False))
                        done.append(p['name'] + ".dxf")
                return self._send(200, {'ok': True, 'dir': out, 'written': done})
            if self.path == "/api/report":
                if not APP.order: raise ValueError("Load an order list first.")
                fn = "Pre-flight check %s.csv" % time.strftime("%Y-%m-%d %H%M")
                os.makedirs(APP.out_base(), exist_ok=True)
                path = os.path.join(APP.out_base(), fn)
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(["Status", "Part", "Qty", "Order material", "RADAN material", "Order thickness", "RADAN thickness", "File", "Notes"])
                    for r in APP.order['rows']:
                        w.writerow([r['status'].upper(), r['part'], r['qty'], r['o_mat'], r['s_mat'], r['o_thk'],
                                    "" if r['s_thk'] is None else r['s_thk'], r['file'], " | ".join(r['notes'])])
                return self._send(200, {'ok': True, 'path': path})
            if self.path == "/api/open":
                target = APP.out_base() if body.get('which') != 'out' else os.path.join(APP.out_base(), OUT_SUBFOLDER)
                if target and os.path.isdir(target): open_in_explorer(target)
                return self._send(200, {'ok': True})
            self._send(404, {'error': 'not found'})
        except Exception as ex:
            self._send(200, {'ok': False, 'message': str(ex)})

def free_port(start=8765):
    for p in range(start, start + 50):
        with socket.socket() as s:
            try: s.bind(("127.0.0.1", p)); return p
            except OSError: continue
    return 0

def main():
    start = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__))
    try:
        if any(f.lower().endswith('.sym') for f in os.listdir(start)) or len(sys.argv) > 1:
            APP.scan(start)
    except Exception as ex:
        print("Couldn't open", start, "-", ex)
    port = free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/" % port
    print("Sym to DXF %s is running at %s" % (VERSION, url))
    print("Keep this window open while you use it. Close it (or press Ctrl+C) to stop.")
    webbrowser.open(url)
    tk_root = None
    try:
        while True:
            try: kind = DIALOGS.get(timeout=0.5)
            except queue.Empty: continue
            try:
                if tk_root is None:
                    import tkinter as tk
                    from tkinter import filedialog
                    tk_root = tk.Tk(); tk_root.withdraw()
                tk_root.attributes('-topmost', True); tk_root.lift(); tk_root.update()
                from tkinter import filedialog
                res = filedialog.askdirectory(parent=tk_root, title="Choose the folder with your .sym files",
                                              initialdir=APP.folder or os.path.expanduser("~"))
                DIALOG_RESULTS.put(res or "")
            except Exception:
                DIALOG_RESULTS.put(None)
    except KeyboardInterrupt:
        print("Stopped.")
        srv.shutdown()

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sym to DXF</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;500;600&display=swap">
<style>
:root{
  color-scheme:light;
  --bg:#F3F5F6; --surface:#FFFFFF; --ink:#18222B; --muted:#5B6874; --line:#D3DAE0;
  --accent:#0B6A86; --accent-ink:#FFFFFF; --mark:#C2410C;
  --ok:#1F7A45; --ok-bg:#E3F3E9; --warn:#9A5B00; --warn-bg:#FBEFD9; --bad:#A4262C; --bad-bg:#FBE4E5;
  --sans:"IBM Plex Sans",system-ui,-apple-system,"Segoe UI",sans-serif;
  --mono:"IBM Plex Mono",ui-monospace,Consolas,monospace;
}
@media (prefers-color-scheme:dark){:root{
  color-scheme:dark;
  --bg:#11171C; --surface:#182129; --ink:#E3E9EE; --muted:#93A1AD; --line:#2B3842;
  --accent:#4DB3D1; --accent-ink:#0B1A20; --mark:#F0894A;
  --ok:#6FD39A; --ok-bg:#16301F; --warn:#F2B35A; --warn-bg:#33270F; --bad:#F2878C; --bad-bg:#3A1A1C;
}}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--ink);font:15px/1.5 var(--sans);margin:0}
.wrap{max-width:1080px;margin:0 auto;padding-inline:20px;padding-block:24px 48px;display:flex;flex-direction:column;gap:18px}
h1{font-size:24px;font-weight:600;margin:0;letter-spacing:-.01em}
h1 small{font:500 13px var(--mono);color:var(--muted);margin-left:8px}
.dropzone{border:2px dashed var(--line);border-radius:12px;background:var(--surface);padding:26px 20px;display:flex;flex-direction:column;align-items:center;gap:8px;text-align:center;transition:border-color .15s,background .15s}
.dropzone strong{font-size:17px}
.dropzone span{color:var(--muted);font-size:13.5px}
body.dragging .dropzone{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 8%,var(--surface))}
.folder{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:10px 16px}
.folder[open]{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding-bottom:14px}
.folder summary{cursor:pointer;color:var(--muted);font-size:14px;width:100%}
.outdir{font-size:12.5px;color:var(--muted);overflow-wrap:anywhere}
.folder label{font-size:13px;color:var(--muted);width:100%}
.folder input{flex:1 1 320px;min-width:0;font:14px var(--mono);padding:8px 10px;border:1px solid var(--line);border-radius:7px;background:var(--bg);color:var(--ink)}
button{font:500 14px var(--sans);border-radius:7px;padding:8px 14px;cursor:pointer;border:1px solid var(--line);background:var(--surface);color:var(--ink)}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink)}
button:disabled{opacity:.45;cursor:not-allowed}
button:focus-visible,input:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--line)}
.tab{border:0;border-bottom:2px solid transparent;border-radius:0;background:none;padding:8px 14px;color:var(--muted);font-weight:500}
.tab[aria-selected="true"]{color:var(--ink);border-bottom-color:var(--accent)}
.tab .count{font:500 12px var(--mono);margin-left:6px;padding:0 6px;border-radius:999px;background:var(--line);color:var(--ink)}
.bar{display:flex;flex-wrap:wrap;align-items:center;gap:10px 18px;justify-content:space-between}
.opts{display:flex;flex-wrap:wrap;gap:8px 18px;color:var(--muted);font-size:14px}
.opts label{display:flex;align-items:center;gap:7px;cursor:pointer}
.actions{display:flex;flex-wrap:wrap;gap:8px}
.status{font-size:13.5px;min-height:1.3em;color:var(--muted)}
.status.err{color:var(--bad)}
.summary{display:flex;flex-wrap:wrap;gap:8px}
.list{display:flex;flex-direction:column;gap:12px}
.part{background:var(--surface);border:1px solid var(--line);border-radius:10px;display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);overflow:hidden}
.part canvas{width:100%;height:220px;display:block;align-self:center}
.info{border-left:1px solid var(--line);padding:14px 18px;display:flex;flex-direction:column;gap:9px;min-width:0}
.info h2{font-size:16px;font-weight:600;margin:0;overflow-wrap:anywhere}
dl{display:grid;grid-template-columns:auto 1fr;gap:2px 14px;margin:0;font-size:13.5px}
dt{color:var(--muted)}
dd{margin:0;font-family:var(--mono);font-size:13px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.pill{display:inline-flex;align-items:flex-start;gap:7px;font-size:12.5px;font-weight:500;border-radius:8px;padding:3px 10px;max-width:100%;line-height:1.4}
.pill::before{content:"";flex:none;width:7px;height:7px;border-radius:50%;background:currentColor;margin-top:5px}
.pill.ok{color:var(--ok);background:var(--ok-bg)} .pill.warn{color:var(--warn);background:var(--warn-bg)} .pill.error{color:var(--bad);background:var(--bad-bg)}
.issues{display:flex;flex-direction:column;gap:5px;align-items:flex-start}
.drop{border:1.5px dashed var(--line);border-radius:10px;background:var(--surface);padding:22px;text-align:center;color:var(--muted);transition:border-color .15s}
.drop.over{border-color:var(--accent)}
.drop strong{color:var(--ink)}
.tablewrap{overflow-x:auto;background:var(--surface);border:1px solid var(--line);border-radius:10px}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;letter-spacing:.04em;text-transform:uppercase;color:var(--muted);font-weight:500;white-space:nowrap}
td.num,td.mono{font-family:var(--mono);font-size:13px;font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:0}
td .st{display:inline-block;font:600 11.5px var(--mono);letter-spacing:.05em;padding:2px 8px;border-radius:5px}
.st.ok{color:var(--ok);background:var(--ok-bg)} .st.warn{color:var(--warn);background:var(--warn-bg)} .st.error{color:var(--bad);background:var(--bad-bg)}
td ul{margin:0;padding-left:16px}
.empty{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:28px;text-align:center;color:var(--muted)}
.diff{color:var(--bad);font-weight:600}
@media (max-width:720px){.part{grid-template-columns:1fr}.part canvas{height:190px}.info{border-left:0;border-top:1px solid var(--line)}}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body>
<div class="wrap">
  <h1>Sym to DXF <small id="ver"></small></h1>

  <div class="dropzone" id="mainDrop">
    <strong>Drop .sym files or a whole job folder here</strong>
    <span>The order or cut list (.csv or .xlsx) can go in the same drop. You can drop anywhere on this page.</span>
    <div class="actions"><button id="pickSym">Choose files</button><button id="clearParts">Clear parts</button></div>
    <input id="symFiles" type="file" multiple accept=".sym,.csv,.xlsx,.xlsm" hidden>
  </div>

  <details class="folder" id="folderBox">
    <summary>Or open a folder by its path</summary>
    <label for="path">Folder with .sym files</label>
    <input id="path" type="text" placeholder="Paste a folder path, e.g. \\server\Fuse Fab Shared Documents\Radan\Jobs\1234" autocomplete="off" spellcheck="false">
    <button id="openPath">Open</button>
    <button id="browse">Browse…</button>
    <button id="rescan">Refresh</button>
    <button id="explore">Show in Explorer</button>
  </details>

  <div class="tabs" role="tablist">
    <button class="tab" role="tab" id="tabParts" aria-selected="true">Parts <span class="count" id="nParts">0</span></button>
    <button class="tab" role="tab" id="tabCheck" aria-selected="false">Order check <span class="count" id="nIssues">–</span></button>
  </div>
  <div class="status" id="status" role="status"></div>

  <section id="paneParts">
    <div class="bar" style="margin-bottom:12px">
      <div class="opts">
        <label><input type="checkbox" id="optMark" checked> Include marking / text</label>
        <label><input type="checkbox" id="optOrigin"> Move lower-left corner to 0,0</label>
      </div>
      <div class="actions" style="flex-direction:column;align-items:flex-end;gap:4px"><button id="convert" class="primary">Save DXFs for all parts</button><span class="outdir" id="outdir"></span></div>
    </div>
    <div class="list" id="list"></div>
  </section>

  <section id="paneCheck" hidden>
    <div class="drop" id="drop">
      <p style="margin:0 0 10px"><strong>Drop the order or cut list here</strong> (.csv or .xlsx), or</p>
      <button id="pickOrder">Choose file</button>
      <input id="orderFile" type="file" accept=".csv,.xlsx,.xlsm,.txt" hidden>
      <p style="margin:10px 0 0;font-size:13px">Needs a header row with a part name column, plus any of Qty, Material, Thickness. Part names are matched to .sym file names.</p>
    </div>
    <div id="checkOut" style="display:flex;flex-direction:column;gap:12px;margin-top:14px"></div>
  </section>
</div>

<script>
(() => {
"use strict";
const $ = id => document.getElementById(id);
let S = {parts:[], order:null, folder:""};
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = (v,d=3) => (v===null||v===undefined||!Number.isFinite(+v)) ? "–" : (+v).toFixed(d);
function setStatus(msg, err){ $("status").textContent = msg||""; $("status").className = "status"+(err?" err":""); }

async function api(path, body){
  try{
    const r = await fetch(path, {method: body===undefined?"GET":"POST", headers:{"Content-Type":"application/json"}, body: body===undefined?undefined:JSON.stringify(body)});
    return await r.json();
  }catch(e){ setStatus("Lost contact with Sym to DXF. Is the black window still open? Start it again if you closed it.", true); return {ok:false}; }
}
function apply(state){ if(!state) return; S = state; render(); }

/* ---------- drawing ---------- */
function css(n){ return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }
function draw(cv, p){
  const dpr = window.devicePixelRatio||1, w = cv.clientWidth, h = cv.clientHeight;
  cv.width = Math.round(w*dpr); cv.height = Math.round(h*dpr);
  const ctx = cv.getContext("2d"); ctx.setTransform(dpr,0,0,dpr,0,0);
  const [x0,y0,x1,y1] = p.bbox, pad = 16, sw = Math.max(x1-x0,1e-6), sh = Math.max(y1-y0,1e-6);
  const s = Math.min((w-2*pad)/sw, (h-2*pad)/sh), ox = (w-sw*s)/2, oy = (h-sh*s)/2;
  const show = $("optMark").checked, ink = css("--ink"), mark = css("--mark");
  ctx.lineWidth = 1.2; ctx.lineJoin = "round";
  for(const path of p.paths){
    if(!show && path.pen!=="1") continue;
    ctx.strokeStyle = path.pen==="1" ? ink : mark; ctx.beginPath();
    path.pts.forEach((q,i) => { const X = ox+(q[0]-x0)*s, Y = h-(oy+(q[1]-y0)*s); i?ctx.lineTo(X,Y):ctx.moveTo(X,Y); });
    ctx.stroke();
  }
}

/* ---------- render ---------- */
function render(){
  $("path").value = S.folder || $("path").value;
  $("outdir").textContent = S.parts.length ? "Saves to " + S.out : "";
  $("ver").textContent = S.version ? "v"+S.version : "";
  $("nParts").textContent = S.parts.length;
  const list = $("list"); list.replaceChildren();
  if(!S.folder){
    if(!S.parts.length) list.innerHTML = `<div class="empty">No parts yet. Drag RADAN .sym files or a job folder onto this page.</div>`;
  } else if(!S.parts.length){
    list.innerHTML = `<div class="empty">No .sym files in this folder.</div>`;
  }
  for(const p of S.parts){
    const card = document.createElement("article"); card.className = "part";
    const cv = document.createElement("canvas"); cv.setAttribute("aria-label", "Drawing of "+p.name);
    const info = document.createElement("div"); info.className = "info";
    const w = p.bbox[2]-p.bbox[0], h = p.bbox[3]-p.bbox[1], u = esc(p.units);
    const issues = p.issues.length
      ? p.issues.map(([lvl,t]) => `<span class="pill ${lvl}">${esc(t)}</span>`).join("")
      : `<span class="pill ok">Geometry checks passed${p.perim ? " · matches RADAN cut length" : ""}</span>`;
    const hasMark = p.paths.some(x => x.pen!=="1");
    info.innerHTML = `<h2>${esc(p.name)}</h2>
      <div class="issues">${issues}</div>
      <dl>
        <dt>Material</dt><dd>${esc(p.material||"–")}${p.thickness!=null?` · ${fmt(p.thickness,4)} ${esc(p.tunits)}`:""}</dd>
        <dt>Size</dt><dd>${fmt(w)} × ${fmt(h)} ${u}</dd>
        <dt>Cut length</dt><dd>${fmt(p.cut)} ${u}</dd>
        <dt>Loops</dt><dd>${p.n_loops}${p.loops!=null&&p.loops!==p.n_loops?` (RADAN: ${p.loops})`:""}</dd>
        <dt>Entities</dt><dd>${p.counts.line} lines · ${p.counts.arc} arcs · ${p.counts.circle} circles${hasMark?` · <span style="color:var(--mark)">marking</span>`:""}</dd>
      </dl>
      <div><button data-f="${esc(p.file)}">Save this DXF</button></div>`;
    info.querySelector("button").onclick = () => convert([p.file]);
    card.append(cv, info); list.append(card);
    requestAnimationFrame(() => draw(cv, p));
  }
  for(const e of (S.errors||[])){ const d = document.createElement("div"); d.className="pill error"; d.textContent = "Couldn't read "+e; list.prepend(d); }
  $("convert").disabled = !S.parts.length;
  renderCheck();
}

function renderCheck(){
  const out = $("checkOut"); out.replaceChildren();
  const o = S.order;
  if(!o){ $("nIssues").textContent = "–"; return; }
  const n = {ok:0,warn:0,error:0}; o.rows.forEach(r => n[r.status]++);
  $("nIssues").textContent = n.error + n.warn;
  const cols = Object.entries(o.columns).map(([k,v]) => `${k} = “${esc(v)}”`).join(", ");
  const head = document.createElement("div"); head.className = "bar";
  head.innerHTML = `<div class="summary">
      <span class="pill error">${n.error} problem${n.error===1?"":"s"}</span>
      <span class="pill warn">${n.warn} to review</span>
      <span class="pill ok">${n.ok} OK</span></div>
    <div class="actions"><button id="saveReport">Save report (.csv)</button><button id="clearOrder">Remove list</button></div>`;
  out.append(head);
  const note = document.createElement("div"); note.className = "status";
  note.textContent = `${o.name} · columns used: ${cols}`;
  out.append(note);
  const order = {error:0,warn:1,ok:2};
  const rows = [...o.rows].sort((a,b) => order[a.status]-order[b.status]);
  const tw = document.createElement("div"); tw.className = "tablewrap";
  tw.innerHTML = `<table><thead><tr><th>Status</th><th>Part</th><th>Qty</th><th>Material (order / RADAN)</th><th>Thickness (order / RADAN)</th><th>Notes</th></tr></thead><tbody>${
    rows.map(r => `<tr>
      <td><span class="st ${r.status}">${r.status==="error"?"FIX":r.status==="warn"?"CHECK":"OK"}</span></td>
      <td>${esc(r.part)}${r.file&&r.file.replace(/\.sym$/i,"")!==r.part?`<br><span style="color:var(--muted);font-size:12px">${esc(r.file)}</span>`:""}</td>
      <td class="num">${esc(r.qty||"–")}</td>
      <td>${esc(r.o_mat||"–")} / ${esc(r.s_mat||"–")}</td>
      <td class="mono">${esc(r.o_thk||"–")} / ${r.s_thk==null?"–":fmt(r.s_thk,4)}</td>
      <td>${r.notes.length?`<ul>${r.notes.map(t=>`<li>${esc(t)}</li>`).join("")}</ul>`:""}</td></tr>`).join("")
  }</tbody></table>`;
  out.append(tw);
  $("saveReport").onclick = async () => { const r = await api("/api/report",{}); r.ok ? setStatus("Saved "+r.path) : setStatus(r.message, true); };
  $("clearOrder").onclick = async () => { const r = await api("/api/order-clear",{}); apply(r.state); setStatus(""); };
}

/* ---------- actions ---------- */
async function convert(files){
  setStatus("Saving DXFs…");
  const r = await api("/api/convert", {files, mark:$("optMark").checked, origin:$("optOrigin").checked});
  if(r.ok){
    setStatus(`Saved ${r.written.length} DXF${r.written.length===1?"":"s"} to ${r.dir}`);
    api("/api/open", {which:"out"});
  } else setStatus(r.message, true);
}
async function openFolder(dialog){
  setStatus(dialog ? "A folder picker opened. It may be behind this browser window." : "Reading folder…");
  const r = await api("/api/folder", dialog ? {dialog:true} : {path:$("path").value});
  if(r.ok){ apply(r.state); setStatus(`Loaded ${S.parts.length} part${S.parts.length===1?"":"s"} from ${S.folder}`); }
  else setStatus(r.message || "", !!r.message);
}
async function loadOrder(file){
  const buf = new Uint8Array(await file.arrayBuffer());
  let bin = ""; for(let i=0;i<buf.length;i+=8192) bin += String.fromCharCode(...buf.subarray(i,i+8192));
  setStatus("Checking…");
  const r = await api("/api/order", {name:file.name, data:btoa(bin)});
  if(r.ok){ apply(r.state); setStatus("Checked against "+file.name); } else setStatus(r.message, true);
}
function selectTab(which){
  const parts = which==="parts";
  $("tabParts").setAttribute("aria-selected", parts); $("tabCheck").setAttribute("aria-selected", !parts);
  $("paneParts").hidden = !parts; $("paneCheck").hidden = parts;
  if(parts) render();
}
$("tabParts").onclick = () => selectTab("parts");
$("tabCheck").onclick = () => selectTab("check");
$("browse").onclick = () => openFolder(true);
$("openPath").onclick = () => openFolder(false);
$("path").addEventListener("keydown", e => { if(e.key==="Enter") openFolder(false); });
$("rescan").onclick = async () => { const r = await api("/api/rescan",{}); apply(r.state); setStatus("Refreshed."); };
$("explore").onclick = () => api("/api/open", {which:"folder"});
$("convert").onclick = () => convert(null);
$("optMark").onchange = render;
/* ---------- drag and drop ---------- */
const isOrder = n => /\.(csv|xlsx|xlsm|txt)$/i.test(n), isSym = n => /\.sym$/i.test(n);
function readEntry(entry, out){
  return new Promise(resolve => {
    if(entry.isFile){ entry.file(f => { out.push(f); resolve(); }, () => resolve()); return; }
    if(!entry.isDirectory){ resolve(); return; }
    const reader = entry.createReader(), all = [];
    const batch = () => reader.readEntries(async ents => {
      if(!ents.length){ for(const e of all) await readEntry(e, out); resolve(); return; }
      all.push(...ents); batch();
    }, () => resolve());
    batch();
  });
}
async function filesFromDrop(dt){
  const entries = [...(dt.items||[])].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  if(!entries.length) return [...dt.files];
  const out = []; for(const e of entries) await readEntry(e, out); return out;
}
async function handleFiles(files){
  const syms = files.filter(f => isSym(f.name)), orders = files.filter(f => isOrder(f.name));
  if(!syms.length && !orders.length){ setStatus("Those weren't .sym, .csv or .xlsx files.", true); return; }
  if(syms.length){
    setStatus(`Reading ${syms.length} part file${syms.length===1?"":"s"}…`);
    const payload = [];
    for(const f of syms){
      const buf = new Uint8Array(await f.arrayBuffer());
      let bin = ""; for(let i=0;i<buf.length;i+=8192) bin += String.fromCharCode(...buf.subarray(i,i+8192));
      payload.push({name:f.name, data:btoa(bin)});
    }
    const r = await api("/api/add-files", {files:payload});
    if(!r.ok){ setStatus(r.message, true); return; }
    apply(r.state);
    setStatus(`Added ${r.added} part${r.added===1?"":"s"}. ${S.parts.length} in the list.`);
  }
  if(orders.length){ await loadOrder(orders[0]); if(!syms.length) selectTab("check"); }
}
let dragDepth = 0;
addEventListener("dragenter", e => { e.preventDefault(); dragDepth++; document.body.classList.add("dragging"); });
addEventListener("dragover", e => e.preventDefault());
addEventListener("dragleave", e => { if(--dragDepth<=0){ dragDepth=0; document.body.classList.remove("dragging"); } });
addEventListener("drop", async e => {
  e.preventDefault(); dragDepth = 0; document.body.classList.remove("dragging");
  if(e.target.closest && e.target.closest("#drop")) return;   // order-list box handles its own drop
  handleFiles(await filesFromDrop(e.dataTransfer));
});
$("pickSym").onclick = () => $("symFiles").click();
$("symFiles").onchange = e => { handleFiles([...e.target.files]); e.target.value=""; };
$("clearParts").onclick = async () => { const r = await api("/api/clear",{}); apply(r.state); setStatus("Cleared."); };
$("pickOrder").onclick = () => $("orderFile").click();
$("orderFile").onchange = e => { if(e.target.files[0]) loadOrder(e.target.files[0]); e.target.value=""; };
const drop = $("drop");
["dragenter","dragover"].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave","drop"].forEach(t => drop.addEventListener(t, e => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", e => { e.preventDefault(); const f = e.dataTransfer.files[0]; if(f) loadOrder(f); });
let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(render, 150); });
api("/api/state").then(apply);
})();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
