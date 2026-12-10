#!/usr/bin/env python3
"""
DXF to RADAN .sym converter - local web app  (Fuse Fabrication)

Double-click "Start DXF to SYM.bat" (or run this file). Your browser opens a
page where you drag DXF files in, check each part, and save the .sym files
to a folder. Everything runs on this computer; nothing is uploaded.

Needs only Python 3.8+ from python.org. No extra packages.
"""
import base64, math, os, re, struct, subprocess, sys, zlib
from datetime import datetime, timezone

# ----------------------------------------------------------------- settings
DEFAULTS = {
    "bend_mark_length": 0.25,   # in template units; 0 = full bend line
    "bend_mark_pen": "5",
    "move_to_origin": True,     # lower-left corner of the cut profile to 0,0 (RADAN does this on import)
    "overwrite": True,          # overwrite an existing .sym of the same name
}
TAU = 2 * math.pi

# ----------------------------------------------------------- number codec
def dec(s):
    if not s:
        return 0.0
    v = [ord(c) - 48 for c in s]
    while len(v) < 3:
        v.append(0)
    exp = v[0] | ((v[1] & 31) << 6)
    sign = (v[2] >> 5) & 1
    m, nb = v[2] & 15, 4
    for x in v[3:]:
        m = (m << 6) | x
        nb += 6
    m = m << (52 - nb) if nb <= 52 else m >> (nb - 52)
    return struct.unpack(">d", struct.pack(">Q", (sign << 63) | (exp << 52) | m))[0]

def enc(x):
    if not x or not math.isfinite(x):
        return ""
    b = struct.unpack(">Q", struct.pack(">d", x))[0]
    sign = b >> 63
    em = b & ((1 << 63) - 1)
    exp, m = em >> 52, em & ((1 << 52) - 1)
    v = [exp & 63, (exp >> 6) & 31, (sign << 5) | (m >> 48)]
    for i in range(7, -1, -1):
        v.append((m >> (6 * i)) & 63)
    while len(v) > 3 and v[-1] == 0:
        v.pop()
    if len(v) >= 7:
        while len(v) < 11:
            v.append(0)
    return "".join(chr(c + 48) for c in v)

def enc_id(n):
    s = ""
    while True:
        s += chr(48 + (n & 63))
        n >>= 6
        if n <= 0:
            return s

def dec_id(s):
    n = 0
    for c in reversed(s):
        n = n * 64 + (ord(c) - 48)
    return n

# ------------------------------------------------------- geometry helpers
# entity dicts: line {k,a,b} | arc {k,s,e,c,ccw} | circle {k,c,r}; plus pen / layer
def hyp(x, y):
    return math.hypot(x, y)

def arc_sweep(e):
    a0 = math.atan2(e["s"][1] - e["c"][1], e["s"][0] - e["c"][0])
    a1 = math.atan2(e["e"][1] - e["c"][1], e["e"][0] - e["c"][0])
    d = a1 - a0
    if e["ccw"]:
        while d <= 1e-12: d += TAU
        while d > TAU + 1e-12: d -= TAU
    else:
        while d >= -1e-12: d -= TAU
        while d < -TAU - 1e-12: d += TAU
    return d

def rad(e):
    return e["r"] if e["k"] == "circle" else hyp(e["s"][0] - e["c"][0], e["s"][1] - e["c"][1])

def ent_len(e):
    if e["k"] == "line": return hyp(e["b"][0] - e["a"][0], e["b"][1] - e["a"][1])
    if e["k"] == "circle": return TAU * e["r"]
    return abs(arc_sweep(e)) * rad(e)

def sample_pts(e, n=24):
    if e["k"] == "line":
        return [e["a"], e["b"]]
    r = rad(e)
    a0 = 0.0 if e["k"] == "circle" else math.atan2(e["s"][1] - e["c"][1], e["s"][0] - e["c"][0])
    sw = TAU if e["k"] == "circle" else arc_sweep(e)
    k = max(8, math.ceil(n * abs(sw) / math.pi))
    return [[e["c"][0] + r * math.cos(a0 + sw * i / k), e["c"][1] + r * math.sin(a0 + sw * i / k)] for i in range(k + 1)]

def ent_extents(e):
    if e["k"] == "line":
        return [e["a"], e["b"]]
    r = rad(e)
    pts = [] if e["k"] == "circle" else [e["s"], e["e"]]
    for q in range(4):
        a = q * math.pi / 2
        p = [e["c"][0] + r * math.cos(a), e["c"][1] + r * math.sin(a)]
        if e["k"] == "circle":
            pts.append(p); continue
        a0 = math.atan2(e["s"][1] - e["c"][1], e["s"][0] - e["c"][0])
        sw = arc_sweep(e)
        d = (a - a0) * (1 if sw > 0 else -1 if sw < 0 else 0)
        while d < 0: d += TAU
        while d >= TAU: d -= TAU
        if d <= abs(sw): pts.append(p)
    return pts

def bbox(ents):
    x0 = y0 = math.inf; x1 = y1 = -math.inf
    for e in ents:
        for p in ent_extents(e):
            x0 = min(x0, p[0]); y0 = min(y0, p[1]); x1 = max(x1, p[0]); y1 = max(y1, p[1])
    return {"min": [x0, y0], "max": [x1, y1]}

def transform_ent(e, f, mirror):
    t = dict(e)
    if e["k"] == "line":
        t["a"], t["b"] = f(e["a"]), f(e["b"])
    elif e["k"] == "circle":
        c = f(e["c"]); p = f([e["c"][0] + e["r"], e["c"][1]])
        t["c"], t["r"] = c, hyp(p[0] - c[0], p[1] - c[1])
    else:
        t["s"], t["e"], t["c"] = f(e["s"]), f(e["e"]), f(e["c"])
        t["ccw"] = (not e["ccw"]) if mirror else e["ccw"]
    return t

def ends_of(e):
    return (e["a"], e["b"]) if e["k"] == "line" else (e["s"], e["e"])

# --------------------------------------- loop analysis (area, perimeters)
def analyze(ents, tol=None):
    cut = [e for e in ents if e["pen"] == "1"]
    b = bbox(cut or ents)
    size = max(b["max"][0] - b["min"][0], b["max"][1] - b["min"][1], 1)
    if tol is None:
        tol = size * 1e-6 + 1e-7
    loops, opn, open_chains, segs = [], [], [], []
    for e in cut:
        if e["k"] == "circle":
            loops.append({"area": math.pi * e["r"] ** 2, "len": TAU * e["r"]}); continue
        s, t = ends_of(e)
        segs.append({"e": e, "s": s, "t": t, "used": False})
    near = lambda p, q: abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol

    def term(e, rev):
        s, t = ends_of(e)
        p, q = (t, s) if rev else (s, t)
        a = (p[0] * q[1] - q[0] * p[1]) / 2
        if e["k"] == "arc":
            r = rad(e); sw = arc_sweep(e)
            if rev: sw = -sw
            a += r * r * (sw - math.sin(sw)) / 2
        return a

    for g in segs:
        if g["used"]: continue
        g["used"] = True
        chain = [(g, False)]
        head, tail = g["s"], g["t"]
        closed = near(head, tail)
        while not closed:
            n = next((h for h in segs if not h["used"] and (near(h["s"], tail) or near(h["t"], tail))), None)
            if not n: break
            n["used"] = True
            rev = not near(n["s"], tail)
            chain.append((n, rev)); tail = n["s"] if rev else n["t"]
            closed = near(head, tail)
        while not closed:
            n = next((h for h in segs if not h["used"] and (near(h["s"], head) or near(h["t"], head))), None)
            if not n: break
            n["used"] = True
            rev = not near(n["t"], head)
            chain.insert(0, (n, rev)); head = n["t"] if rev else n["s"]
            closed = near(head, tail)
        ln = sum(ent_len(c[0]["e"]) for c in chain)
        if closed:
            loops.append({"area": sum(term(c[0]["e"], c[1]) for c in chain), "len": ln})
        else:
            opn.append({"len": ln, "count": len(chain)}); open_chains.append([c[0]["e"] for c in chain])
    for l in loops: l["abs"] = abs(l["area"])
    loops.sort(key=lambda l: -l["abs"])
    outer = loops[0] if loops else None
    return {
        "loops": len(loops), "open": opn, "open_chains": open_chains,
        "area_gross": outer["abs"] if outer else 0,
        "area": outer["abs"] - sum(l["abs"] for l in loops[1:]) if outer else 0,
        "outer_perim": outer["len"] if outer else 0,
        "perim": sum(ent_len(e) for e in cut),
        "bbox": b, "size_x": b["max"][0] - b["min"][0], "size_y": b["max"][1] - b["min"][1],
    }

# ------------------------------- clean-up of duplicate / stray cut pieces
def dist_to_ent(p, e):
    if e["k"] == "line":
        dx, dy = e["b"][0] - e["a"][0], e["b"][1] - e["a"][1]
        L2 = dx * dx + dy * dy
        t = ((p[0] - e["a"][0]) * dx + (p[1] - e["a"][1]) * dy) / L2 if L2 else 0
        t = max(0, min(1, t))
        return hyp(p[0] - e["a"][0] - t * dx, p[1] - e["a"][1] - t * dy)
    r = rad(e); d = hyp(p[0] - e["c"][0], p[1] - e["c"][1])
    if e["k"] == "circle": return abs(d - r)
    a0 = math.atan2(e["s"][1] - e["c"][1], e["s"][0] - e["c"][0]); sw = arc_sweep(e)
    a = math.atan2(p[1] - e["c"][1], p[0] - e["c"][0])
    t = (a - a0) * (1 if sw > 0 else -1 if sw < 0 else 0)
    while t < 0: t += TAU
    while t >= TAU: t -= TAU
    if t <= abs(sw): return abs(d - r)
    return min(hyp(p[0] - e["s"][0], p[1] - e["s"][1]), hyp(p[0] - e["e"][0], p[1] - e["e"][1]))

def clean_cut(ents, tol=None):
    removed = {"duplicate": 0, "overlap": 0}
    cut = [e for e in ents if e["pen"] == "1"]; other = [e for e in ents if e["pen"] != "1"]
    b = bbox(cut or ents)
    size = max(b["max"][0] - b["min"][0], b["max"][1] - b["min"][1], 1)
    if tol is None: tol = max(size * 2e-5, 1e-4)
    kept = []
    for e in cut:
        dup = any(k["k"] == e["k"] and all(dist_to_ent(p, k) < tol for p in sample_pts(e, 8))
                  and all(dist_to_ent(p, e) < tol for p in sample_pts(k, 8)) for k in kept)
        if dup: removed["duplicate"] += 1
        else: kept.append(e)
    changed = True
    while changed:
        changed = False
        st = analyze(kept, tol)
        if not st["open_chains"]: break
        for ch in st["open_chains"]:
            ids = {id(e) for e in ch}
            rest = [e for e in kept if id(e) not in ids]
            eps = [p for e in ch for p in ends_of(e)]
            ends = [p for i, p in enumerate(eps)
                    if not any(j != i and hyp(p[0] - q[0], p[1] - q[1]) < tol for j, q in enumerate(eps))]
            touching = sum(1 for p in ends if any(dist_to_ent(p, r) < tol * 5 for r in rest))
            covered = all(any(dist_to_ent(p, r) < tol * 5 for r in rest) for e in ch for p in sample_pts(e, 16))
            spur = len(ch) <= 3 and len(ends) == 2 and touching == 2 and sum(ent_len(e) for e in ch) < 0.02 * size
            if covered or spur:
                kept = [e for e in kept if id(e) not in ids]
                removed["overlap"] += len(ch)
                changed = True
                break
    return kept + other, removed

# ----------------------------------------------------- read RADAN .sym
DDC_RE = re.compile(r'(<RadanFile[^>]*extension="ddc"[^>]*>\s*<!\[CDATA\[)([\s\S]*?)(\]\]>)')

def sym_parts(text):
    m = DDC_RE.search(text)
    if not m:
        raise ValueError("this file has no RADAN geometry block, so it can't be used as a template")
    lines = re.split(r"\r?\n", m.group(2))
    geo_idx = [i for i, l in enumerate(lines) if re.match(r"^[GH],", l)]
    return {"pre": text[:m.end(1)], "post": text[m.end(2):], "lines": lines,
            "first_geo": geo_idx[0] if geo_idx else -1, "last_geo": geo_idx[-1] if geo_idx else -1}

def sym_geometry(lines):
    ents = []
    for line in lines:
        if not re.match(r"^[GH],", line): continue
        f = line.split(","); n = [dec(x) for x in f[10].split(".")]
        while len(n) < 6: n.append(0.0)
        pen = f[8] or "1"
        s = [n[0], n[1]]; t = [n[0] + n[2], n[1] + n[3]]
        if line[0] == "G":
            ents.append({"k": "line", "pen": pen, "a": s, "b": t}); continue
        c = [n[0] + n[4], n[1] + n[5]]
        if abs(n[2]) < 1e-12 and abs(n[3]) < 1e-12:
            ents.append({"k": "circle", "pen": pen, "c": c, "r": hyp(n[4], n[5]), "s": s})
        else:
            ents.append({"k": "arc", "pen": pen, "s": s, "e": t, "c": c, "ccw": f[9] == "1"})
    return ents

# ----------------------------------------------------- write RADAN .sym
def geo_line(e, ident):
    ids = enc_id(ident)
    if e["k"] == "line":
        n = [enc(v) for v in (e["a"][0], e["a"][1], e["b"][0] - e["a"][0], e["b"][1] - e["a"][1])]
        if e.get("bend_mark"):
            n += [enc(e["bend_mark"]), enc(e["bend_mark"])]   # RADAN tags its bend marks this way (14 mm)
        n += [""] * (17 - len(n))
        return f"G,,1,{ids},,1,,,{e['pen']},,{'.'.join(n)},.,,,"
    if e["k"] == "circle":
        s = e.get("s") or [e["c"][0] - e["r"], e["c"][1]]
        d = [0.0, 0.0]; c = [e["c"][0] - s[0], e["c"][1] - s[1]]; ccw = True
    else:
        s = e["s"]; d = [e["e"][0] - s[0], e["e"][1] - s[1]]; c = [e["c"][0] - s[0], e["c"][1] - s[1]]; ccw = e["ccw"]
    n = [enc(v) for v in (s[0], s[1], d[0], d[1], c[0], c[1], 1, 0, 0, 1)]
    n += [""] * (21 - len(n))
    return f"H,,1,{ids},,1,,,{e['pen']},{'1' if ccw else ''},{'.'.join(n)},"

def xml_esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

def set_attr(xml, name, value):
    m = re.search(r'(<Attr\b[^>]*?\bname="' + re.escape(name) + r'"[^>]*?)(/?>)', xml)
    if not m: return xml
    tag = re.sub(r'\s+value="[^"]*"', "", m.group(1), count=1)
    if value not in (None, ""):
        tag += f' value="{xml_esc(value)}"'
    return xml[:m.start()] + tag + m.group(2) + xml[m.end():]

def clear_mc(xml, name):
    rx = re.compile(r'(<Attr\b[^>]*?\bname="' + re.escape(name) + r'"[^>]*>)([\s\S]*?)(</Attr>)')
    return rx.sub(lambda m: m.group(1) + re.sub(r"\s*<MC\b[^>]*/>", "", m.group(2)) + m.group(3), xml, count=1)

def attr_of(text, name):
    m = re.search(r'<Attr\b[^>]*\bname="' + re.escape(name) + r'"[^>]*?\bvalue="([^"]*)"', text)
    return m.group(1) if m else ""

def pf(s):
    """parseFloat-style: leading number or nan"""
    m = re.match(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?", str(s or ""))
    return float(m.group(0)) if m else math.nan

def num(v):
    r = float(f"{float(v):.10g}")
    if r == int(r) and abs(r) < 1e21: return str(int(r))
    return repr(r)

CANON_B = {
    "D": "B,D,>,,1,2,3,4,5,6,7,8,9,:,<,=,>,",
    "E": "B,E,],?,@,E1,R1,A,B,C,D,E,F,G,k1,H,I,J,F1,;,K,L,:,M,N,O,P,Q,R,S,T,<,=,>,U,m1,n1,52,62,:2,>2,?2,U2,V2,e2,i2,j2,k2,",
    "F": "B,F,],?,@,E1,R1,A,B,C,D,E,F,G,k1,H,I,J,F1,;,K,L,:,M,N,O,P,Q,R,S,T,<,=,>,U,m1,n1,52,62,:2,>2,?2,U2,V2,e2,i2,j2,k2,",
    "G": "B,G,N,?,@,E1,R1,J,V,W,I,l1,O,P,Q,R,V1,W1,A2,B2,C2,D2,E2,F2,G2,H2,O2,P2,Q2,R2,W2,[2,\\2,",
    "H": "B,H,N,?,@,E1,R1,J,V,W,I,F,O,P,Q,R,S,T,X,Y,Z,[,V1,W1,A2,B2,C2,D2,E2,F2,G2,H2,W2,",
    "N": "B,N,6,?,@,E1,R1,D,j,",
}
DENSITY_LB_IN3 = [(r"stainless|304|316", 0.289), (r"alum|5052|6061|3003", 0.0975), (r"copper", 0.323),
                  (r"brass", 0.307), (r"steel|a36|a-36|crs|hrs|galv|p&o", 0.2836)]

def to_units(v, frm, to):
    if frm == to: return v
    if frm == "mm" and to == "in": return v / 25.4
    if frm == "in" and to == "mm": return v * 25.4
    return v

def thumbnail(ents):
    """120x120 1-bit BMP, black lines on white, like RADAN's own"""
    W = H = 120; stride = 16; bits = bytearray(stride * H)
    if ents:
        b = bbox(ents)
        sw = max(b["max"][0] - b["min"][0], 1e-9); sh = max(b["max"][1] - b["min"][1], 1e-9)
        s = min(107 / sw, 107 / sh); ox = (W - sw * s) / 2; oy = (H - sh * s) / 2

        def plot(x, y):
            x = math.floor(x + 0.5); y = math.floor(y + 0.5)
            if 0 <= x < W and 0 <= y < H: bits[y * stride + (x >> 3)] |= 0x80 >> (x & 7)
        for e in ents:
            pts = [[ox + (p[0] - b["min"][0]) * s, oy + (p[1] - b["min"][1]) * s] for p in sample_pts(e, 32)]
            for i in range(1, len(pts)):
                (x0, y0), (x1, y1) = pts[i - 1], pts[i]
                n = max(1, math.ceil(hyp(x1 - x0, y1 - y0) * 2))
                for k in range(n + 1): plot(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n)
    head = b"BM" + struct.pack("<IHHI", 62 + len(bits), 0, 0, 62)
    head += struct.pack("<IiiHHIIiiII", 40, W, H, 1, 1, 0, len(bits), 0, 0, 0, 0)
    data = head + bytes([255, 255, 255, 0, 0, 0, 0, 0]) + bytes(bits)
    b64 = base64.b64encode(data).decode()
    return "\n".join(b64[i:i + 76] for i in range(0, len(b64), 76))

def build_sym(template, ents, meta, now=None):
    now = now or datetime.now().astimezone()
    T = sym_parts(template)
    L = [l.rstrip("\r") for l in T["lines"]]
    while L and L[-1] == "": L.pop()
    tmpl_geo = sym_geometry(L)
    st = analyze(ents)
    first = T["first_geo"] if T["first_geo"] >= 0 else next((i for i, l in enumerate(L) if l.startswith("U,,,,")), -1) + 1
    last_g = T["last_geo"] if T["last_geo"] >= 0 else first - 1
    b_defs = dict(CANON_B)
    for l in L:
        if l.startswith("B,"): b_defs[l.split(",")[1]] = l
    pre = [l for l in L[:first] if not re.match(r"^[AB],", l)]
    tail = L[last_g + 1:]
    tmpl_ids = [dec_id(l.split(",")[3]) for l in L if re.match(r"^[GH],", l)]
    tmpl_last = max(tmpl_ids) if tmpl_ids else 2
    last = 3 + len(ents) - 1

    def remap(s):
        v = dec_id(s)
        return enc_id(v - tmpl_last + last) if v > tmpl_last else enc_id(min(v, last))
    u = now.astimezone(timezone.utc)
    stamp = u.strftime("%Y-%m-%d.%H-%M-%S GMT")
    cut_t = [e for e in tmpl_geo if e["pen"] == "1"]
    tb = bbox(cut_t or tmpl_geo) if tmpl_geo else None
    max_id = last
    new_tail = []
    for l in tail:
        if re.match(r"^[FN],", l):
            f = l.split(",")
            if len(f) > 3 and f[3]:
                f[3] = remap(f[3]); max_id = max(max_id, dec_id(f[3]))
            l = ",".join(f)
            if l.startswith("N,"):
                i = l.find("$")
                if i >= 0: l = l[:i] + "$" + stamp
            elif tb and re.search("tdatum", l, re.I):   # keep the datum where it sits relative to the part
                g = l.split(","); ns = g[17].split("."); n = [dec(x) for x in ns]
                n[6] += st["bbox"]["max"][0] - tb["max"][0]
                n[7] += (st["bbox"]["min"][1] + st["bbox"]["max"][1]) / 2 - (tb["min"][1] + tb["max"][1]) / 2
                ns[6] = enc(n[6]); ns[7] = enc(n[7]); g[17] = ".".join(ns); l = ",".join(g)
        new_tail.append(l)
    head = []
    for l in pre:
        if l.startswith("D,"):
            i = l.find("$"); l = (l[:i] if i >= 0 else l + ",") + "$" + meta["name"]
        elif l.startswith("E,"):
            f = l.split(","); f[3] = enc_id(max_id); l = ",".join(f)
        head.append(l)
    geo = [geo_line(e, 3 + i) for i, e in enumerate(ents)]
    used = {l[0] for l in head + geo + new_tail if l and "D" <= l[0] <= "Z" and l[0] not in "UC"}
    bl = [b_defs[t] for t in ["D", "E", "F", "G", "H", "N"] if t in used and t in b_defs]
    ddc = "\r\n".join([f"A,{len(bl)},"] + bl + head + geo + new_tail)
    xml = T["pre"] + ddc + "\r\n" + T["post"]
    xml = re.sub(r'\s*<RadanFile\b(?![^>]*extension="ddc")[^>]*>[\s\S]*?</RadanFile>', "", xml)
    xml = re.sub(r"\s*<History\b[^>]*>[\s\S]*?</History>", "", xml)
    thumb = ('<Thumbnail image-type="bmp" image-encoding="base64Binary">\n    <![CDATA[\n'
             + thumbnail(ents) + "\n]]>\n  </Thumbnail>")
    if re.search(r"<Thumbnail\b[\s\S]*?</Thumbnail>", xml):
        xml = re.sub(r"<Thumbnail\b[\s\S]*?</Thumbnail>", lambda m: thumb, xml, count=1)
    else:
        xml = re.sub(r"(\s*)<RadanFile\b", lambda m: m.group(1) + thumb + m.group(1) + "<RadanFile", xml, count=1)

    # weight: density from the template part when the material matches, else a table
    un = meta["units"]
    thk = to_units(pf(meta["thickness"]), "mm" if meta["thick_units"] == "mm" else "in", un)
    tu = attr_of(template, "Geometry units") or "in"
    tw, ta = pf(attr_of(template, "Weight")), pf(attr_of(template, "Area"))
    tt = to_units(pf(attr_of(template, "Thickness")), "mm" if attr_of(template, "Thickness units") == "mm" else "in", tu)
    dens = None
    if tw > 0 and ta > 0 and tt > 0 and attr_of(template, "Material").strip().lower() == str(meta["material"]).strip().lower() and tu == un:
        dens = tw / (ta * tt)
    else:
        for rx, d in DENSITY_LB_IN3:
            if re.search(rx, meta["material"] or "", re.I):
                dens = d * 0.45359237 / 16387.064 if un == "mm" else d; break
    weight = dens * st["area"] * thk if dens and thk > 0 and meta["thick_units"] != "swg" else None

    ts = now.isoformat(timespec="seconds")
    sets = {
        "File name": meta["name"], "Created": ts, "Modified": ts, "Geometry time": ts, "Tooling time": None,
        "Material": meta["material"], "Thickness": meta["thickness"], "Thickness units": meta["thick_units"],
        "Geometry units": un, "Area": num(st["area"]), "Area including holes": num(st["area_gross"]),
        "Bounding box X": num(st["size_x"]), "Bounding box Y": num(st["size_y"]),
        "Outer perimeter": num(st["outer_perim"]), "Perimeter": num(st["perim"]),
        "Weight": num(weight) if weight else None, "Workflow status": None, "Last estimated cost": None,
    }
    if meta.get("strategy") is not None: sets["Strategy"] = meta["strategy"]
    for k, v in sets.items(): xml = set_attr(xml, k, v)
    xml = clear_mc(xml, "Workflow status")
    if meta.get("strategy") is not None:
        xml = re.sub(r'(<Attr\b[^>]*name="Strategy"[^>]*>[\s\S]*?<MC\b[^>]*\bvalue=")[^"]*(")',
                     lambda m: m.group(1) + xml_esc(meta["strategy"]) + m.group(2), xml, count=1)
    xml = re.sub(r'(<Info\b[^>]*name="Number of Loops"[^>]*value=")\d+(")', lambda m: f'{m.group(1)}{st["loops"]}{m.group(2)}', xml)
    xml = re.sub(r"\r?\n", "\r\n", xml)
    for _ in range(3):
        xml = set_attr(xml, "File size", str(len(xml.encode("utf-8"))))
    return xml, st, weight

# ------------------------------------------- splines and ellipses -> arcs
def spline_points(deg, knots, ctrl, weights, fit):
    if len(ctrl) < 2:
        return fit if fit and len(fit) > 1 else []
    n = len(ctrl); p = min(deg, n - 1)
    U = knots
    if not U or len(U) != n + p + 1:
        U = [0] * (p + 1) + list(range(1, n - p)) + [n - p] * (p + 1)
    W = weights if weights and len(weights) == n else [1.0] * n
    u0, u1 = U[p], U[n]

    def at(u):
        k = p
        while k < n - 1 and u >= U[k + 1]: k += 1
        d = [[ctrl[k - p + j][0] * W[k - p + j], ctrl[k - p + j][1] * W[k - p + j], W[k - p + j]] for j in range(p + 1)]
        for r in range(1, p + 1):
            for j in range(p, r - 1, -1):
                i = k - p + j; den = U[i + p - r + 1] - U[i]; a = (u - U[i]) / den if den else 0
                d[j] = [(1 - a) * d[j - 1][q] + a * d[j][q] for q in range(3)]
        return [d[p][0] / d[p][2], d[p][1] / d[p][2]]
    spans = max(1, len(set(U[p:n + 1])) - 1); N = max(64, spans * 48)
    return [at(u0 + (u1 - u0) * i / N) for i in range(N + 1)]

def circ(a, b, c):
    d = 2 * (a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1]))
    if abs(d) < 1e-14: return None
    A = a[0] ** 2 + a[1] ** 2; B = b[0] ** 2 + b[1] ** 2; C = c[0] ** 2 + c[1] ** 2
    return [(A * (b[1] - c[1]) + B * (c[1] - a[1]) + C * (a[1] - b[1])) / d,
            (A * (c[0] - b[0]) + B * (a[0] - c[0]) + C * (b[0] - a[0])) / d]

def fit_polyline(P, tol):
    out = []
    if len(P) < 2: return out
    dist = lambda a, b: hyp(a[0] - b[0], a[1] - b[1])

    def try_fit(i, j):
        a, b = P[i], P[j]; L = dist(a, b)
        if L < 1e-12: return None
        if all(abs((b[0] - a[0]) * (a[1] - q[1]) - (a[0] - q[0]) * (b[1] - a[1])) / L <= tol for q in P[i + 1:j]):
            return {"k": "line", "a": a, "b": b}
        m = P[(i + j) >> 1]; c = circ(a, m, b)
        if not c: return None
        r = dist(c, a)
        if r > 1e6: return None
        if any(abs(dist(q, c) - r) > tol for q in P[i + 1:j]): return None
        cr = (m[0] - a[0]) * (b[1] - a[1]) - (m[1] - a[1]) * (b[0] - a[0])
        return {"k": "arc", "s": a, "e": b, "c": c, "ccw": cr > 0}
    i = 0
    while i < len(P) - 1:
        best = try_fit(i, i + 1) or {"k": "line", "a": P[i], "b": P[i + 1]}
        bj = i + 1; step = 1; j = i + 1
        while True:
            nj = min(len(P) - 1, j + step)
            if nj == j: break
            f = try_fit(i, nj)
            if not f: break
            best = f; bj = nj; j = nj; step *= 2
        hi = min(len(P) - 1, bj + step); lo = bj
        while hi - lo > 1:
            mid = (lo + hi) >> 1; f = try_fit(i, mid)
            if f: best = f; lo = mid
            else: hi = mid
        out.append(best); i = lo
    return out

def poly_to_ents(pts, closed):
    out = []; n = len(pts)
    for j in range(n if closed else n - 1):
        p, q = pts[j], pts[(j + 1) % n]
        s, e = [p["x"], p["y"]], [q["x"], q["y"]]
        if hyp(e[0] - s[0], e[1] - s[1]) < 1e-12: continue
        if abs(p["b"]) < 1e-12:
            out.append({"k": "line", "a": s, "b": e}); continue
        th = 4 * math.atan(p["b"]); ch = hyp(e[0] - s[0], e[1] - s[1]); r = ch / (2 * math.sin(abs(th) / 2))
        mx, my = (s[0] + e[0]) / 2, (s[1] + e[1]) / 2; dd = math.sqrt(max(r * r - ch * ch / 4, 0))
        ux, uy = -(e[1] - s[1]) / ch, (e[0] - s[0]) / ch
        side = (1 if abs(th) < math.pi else -1) * (1 if p["b"] > 0 else -1)
        out.append({"k": "arc", "s": s, "e": e, "c": [mx + ux * dd * side, my + uy * dd * side], "ccw": p["b"] > 0})
    return out

# ------------------------------------------------------------ DXF reader
def ffloat(v, d=0.0):
    try:
        x = float(v); return x if math.isfinite(x) else d
    except (TypeError, ValueError):
        return d

def parse_dxf(text):
    L = re.split(r"\r\n|\r|\n", text)
    P = []
    for i in range(0, len(L) - 1, 2):
        try: c = int(L[i].strip())
        except ValueError: c = None
        P.append((c, L[i + 1]))
    units = 0; blocks = {}; top = []; skipped = {}
    pos = [0]

    def read_ent():
        i = pos[0]; typ = P[i][1].strip(); codes = []; i += 1
        while i < len(P) and P[i][0] != 0:
            codes.append(P[i]); i += 1
        pos[0] = i
        return {"type": typ, "codes": codes}
    section = None
    while pos[0] < len(P):
        c, v = P[pos[0]]; v = v.strip()
        if c == 0 and v == "SECTION":
            section = P[pos[0] + 1][1].strip() if pos[0] + 1 < len(P) else ""; pos[0] += 2; continue
        if c == 0 and v == "ENDSEC":
            section = None; pos[0] += 1; continue
        if section == "HEADER" and c == 9 and v == "$INSUNITS":
            try: units = int(P[pos[0] + 1][1].strip())
            except ValueError: units = 0
            pos[0] += 2; continue
        if section == "BLOCKS" and c == 0 and v == "BLOCK":
            b = read_ent(); g = lambda k: next((x[1].strip() for x in b["codes"] if x[0] == k), "")
            blk = {"name": g(2), "base": [ffloat(g(10)), ffloat(g(20))], "ents": []}
            while pos[0] < len(P) and not (P[pos[0]][0] == 0 and P[pos[0]][1].strip() == "ENDBLK"):
                blk["ents"].append(read_ent())
            if pos[0] < len(P): read_ent()
            blocks[blk["name"]] = blk; continue
        if section == "ENTITIES" and c == 0:
            top.append(read_ent()); continue
        pos[0] += 1

    ents, layers, converted = [], [], {}
    fit_tol = 0.01 if units == 4 else 0.0005

    def skip(t): skipped[t] = skipped.get(t, 0) + 1

    def convert(lst, xf, mirror, inherit, depth):
        k = 0
        while k < len(lst):
            r = lst[k]
            G = lambda c, d="": next((x[1].strip() for x in r["codes"] if x[0] == c), d)
            N = lambda c, d=0.0: ffloat(G(c, ""), d)
            layer = G(8, "0")
            if layer == "0" and inherit: layer = inherit
            ocs = N(230, 1) < 0
            oc = (lambda p: [-p[0], p[1]]) if ocs else (lambda p: p)
            if layer not in layers: layers.append(layer)

            def add(e, flip):
                t = transform_ent(e, lambda p: xf(oc(p)), mirror != flip); t["layer"] = layer; ents.append(t)
            typ = r["type"]
            if typ == "LINE":
                ents.append({"k": "line", "layer": layer, "a": xf(oc([N(10), N(20)])), "b": xf(oc([N(11), N(21)]))})
            elif typ == "CIRCLE":
                add({"k": "circle", "c": [N(10), N(20)], "r": N(40)}, False)
            elif typ == "ARC":
                c = [N(10), N(20)]; rr = N(40); a0 = math.radians(N(50)); a1 = math.radians(N(51))
                add({"k": "arc", "c": c, "s": [c[0] + rr * math.cos(a0), c[1] + rr * math.sin(a0)],
                     "e": [c[0] + rr * math.cos(a1), c[1] + rr * math.sin(a1)], "ccw": True}, ocs)
            elif typ == "LWPOLYLINE":
                closed = (int(ffloat(G(70, "0"))) & 1) == 1; pts = []; cur = None
                for cc, vv in r["codes"]:
                    if cc == 10: cur = {"x": ffloat(vv), "y": 0.0, "b": 0.0}; pts.append(cur)
                    elif cc == 20 and cur: cur["y"] = ffloat(vv)
                    elif cc == 42 and cur: cur["b"] = ffloat(vv)
                for e in poly_to_ents(pts, closed): add(e, ocs)
            elif typ == "POLYLINE":
                closed = (int(ffloat(G(70, "0"))) & 1) == 1; pts = []
                while k + 1 < len(lst) and lst[k + 1]["type"] == "VERTEX":
                    k += 1; vx = lst[k]
                    gv = lambda c: next((ffloat(x[1]) for x in vx["codes"] if x[0] == c), 0.0)
                    pts.append({"x": gv(10), "y": gv(20), "b": gv(42)})
                if k + 1 < len(lst) and lst[k + 1]["type"] == "SEQEND": k += 1
                for e in poly_to_ents(pts, closed): add(e, ocs)
            elif typ == "INSERT":
                b = blocks.get(G(2))
                if not b or depth > 8: skip("INSERT")
                else:
                    ip = oc([N(10), N(20)]); sx = N(41, 1); sy = N(42, 1); rot = math.radians(N(50))
                    if abs(abs(sx) - abs(sy)) > 1e-9: skip("INSERT (stretched)")
                    else:
                        cs, sn = math.cos(rot), math.sin(rot)

                        def f(p, b=b, ip=ip, sx=sx, sy=sy, cs=cs, sn=sn, xf=xf):
                            x = (p[0] - b["base"][0]) * sx; y = (p[1] - b["base"][1]) * sy
                            return xf([ip[0] + x * cs - y * sn, ip[1] + x * sn + y * cs])
                        convert(b["ents"], f, mirror != ((sx * sy < 0) != ocs), layer, depth + 1)
            elif typ == "SPLINE":
                deg = int(ffloat(G(71, "3"), 3)); knots, ctrl, w, fit = [], [], [], []; cur = fc = None
                for cc, vv in r["codes"]:
                    if cc == 40: knots.append(ffloat(vv))
                    elif cc == 41: w.append(ffloat(vv))
                    elif cc == 10: cur = [ffloat(vv), 0.0]; ctrl.append(cur)
                    elif cc == 20 and cur: cur[1] = ffloat(vv)
                    elif cc == 11: fc = [ffloat(vv), 0.0]; fit.append(fc)
                    elif cc == 21 and fc: fc[1] = ffloat(vv)
                pts = spline_points(deg, knots, ctrl, w if len(w) == len(ctrl) else None, fit) if len(ctrl) >= 2 else fit
                if len(pts) < 2: skip("SPLINE")
                else:
                    if (int(ffloat(G(70, "0"))) & 1) and hyp(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) > 0:
                        pts.append(pts[0])
                    for e in fit_polyline(pts, fit_tol): add(e, ocs)
                    converted["SPLINE"] = converted.get("SPLINE", 0) + 1
            elif typ == "ELLIPSE":
                c = [N(10), N(20)]; mj = [N(11), N(21)]; ratio = N(40, 1); t0 = N(41, 0); t1 = N(42, TAU)
                if t1 <= t0: t1 += TAU
                n = max(64, math.ceil((t1 - t0) / TAU * 256)); pts = []
                for q in range(n + 1):
                    t = t0 + (t1 - t0) * q / n; ct, stn = math.cos(t), math.sin(t)
                    pts.append([c[0] + mj[0] * ct - mj[1] * ratio * stn, c[1] + mj[1] * ct + mj[0] * ratio * stn])
                for e in fit_polyline(pts, fit_tol): add(e, ocs)
                converted["ELLIPSE"] = converted.get("ELLIPSE", 0) + 1
            elif typ in ("POINT", "ATTDEF", "ATTRIB", "VIEWPORT"):
                pass
            else:
                skip(typ)
            k += 1
    convert(top, lambda p: p, False, None, 0)
    return {"units": units, "ents": ents, "layers": layers, "skipped": skipped, "converted": converted}

# ------------------------------------------ DXF entities -> RADAN entities
def default_pen(layer):
    m = re.search(r"pen\s*_?(\d+)", layer, re.I)
    if m: return m.group(1)
    if re.search(r"bend", layer, re.I): return "bend"
    if re.search(r"mark|etch|scribe|engrav|text|label|part.?no", layer, re.I): return "5"
    if re.search(r"sketch|dim|hidden|center|centre|note|title|border|defpoint|construct|annot|phantom|tangent|form", layer, re.I):
        return "skip"
    return "1"

def prepare_dxf(dxf, frm, to, origin, bend_len, bend_pen, pen_for=default_pen):
    k = to_units(1, frm, to)
    S = lambda p: [p[0] * k, p[1] * k]
    ents, bends = [], []
    for e in dxf["ents"]:
        pen = pen_for(e["layer"])
        if pen == "skip": continue
        if e["k"] == "line":
            if hyp(e["b"][0] - e["a"][0], e["b"][1] - e["a"][1]) * k < 1e-7: continue
            t = {"k": "line", "pen": pen, "a": S(e["a"]), "b": S(e["b"])}
        elif e["k"] == "circle":
            t = {"k": "circle", "pen": pen, "c": S(e["c"]), "r": e["r"] * k}
        else:
            t = {"k": "arc", "pen": pen, "s": S(e["s"]), "e": S(e["e"]), "c": S(e["c"]), "ccw": e["ccw"]}
        if pen == "bend":
            if t["k"] == "line": bends.append(t)
            continue
        ents.append(t)
    ents, removed = clean_cut(ents)
    tag = to_units(14, "mm", to)
    for b in bends:
        L = hyp(b["b"][0] - b["a"][0], b["b"][1] - b["a"][1]); u = [(b["b"][0] - b["a"][0]) / L, (b["b"][1] - b["a"][1]) / L]
        if not bend_len > 0 or L <= 2 * bend_len:
            ents.append({"k": "line", "pen": bend_pen, "a": b["a"], "b": b["b"], "bend_mark": tag}); continue
        m = bend_len
        ents.append({"k": "line", "pen": bend_pen, "a": b["b"], "b": [b["b"][0] - u[0] * m, b["b"][1] - u[1] * m], "bend_mark": tag})
        ents.append({"k": "line", "pen": bend_pen, "a": b["a"], "b": [b["a"][0] + u[0] * m, b["a"][1] + u[1] * m], "bend_mark": tag})
    if origin and ents:
        cut = [e for e in ents if e["pen"] == "1"]
        bb = bbox(cut or ents); off = [-bb["min"][0], -bb["min"][1]]
        ents = [transform_ent(e, lambda p: [p[0] + off[0], p[1] + off[1]], False) for e in ents]
    ents.sort(key=lambda e: 0 if e["pen"] == "1" else 1)
    return ents, removed, len(bends)

# ---------------------------------------------------------- the program
BUILTIN_TEMPLATE_NAME = "built-in (copy of FUSE-Turnhead1-P019)"
BUILTIN_TEMPLATE_B64 = """PD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0iVVRGLTgiPz4KPFJhZGFuQ29tcG91bmREb2N1bWVudCB4bWxucz0iaHR0cDov
L3d3dy5yYWRhbi5jb20vbnMvcmNkIj4KICA8UmFkYW5BdHRyaWJ1dGVzPgogICAgPEdyb3VwIGNsYXNzPSJzeXN0ZW0iIG5hbWU9
IlN5c3RlbSIgZGVzYz0iVGhlc2UgYXR0cmlidXRlcyBkZXNjcmliZSB0aGUgUkFEQU4gc3lzdGVtIHVzZWQgdG8gY3JlYXRlIHRo
aXMgZmlsZS4iCiAgICAgICAgb3JkPSI3Ij4KICAgICAgPEF0dHIgbnVtPSIxMyIgbmFtZT0iTGFuZ3VhZ2UiIGRlc2M9IlJBREFO
IGxhbmd1YWdlIGNvZGUuIiB0eXBlPSJpIiBvcmQ9IjEiIHZhbHVlPSIxIj4KICAgICAgICA8VmFsaWQgcGVybT0iciIvPgogICAg
ICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTQiIG5hbWU9IkxpY2VuY2UiIGRlc2M9IlJBREFOIGxpY2VuY2UgY29kZS4iIHR5
cGU9InMiIG9yZD0iMiIgdmFsdWU9IjQwMTMtMDQ1NC0xNTkzLTQ4MTEtMjQ2OS04NTM0Ij4KICAgICAgICA8VmFsaWQgcGVybT0i
ciIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTUiIG5hbWU9IkJ1aWxkIiBkZXNjPSJSQURBTiBzb2Z0d2FyZSBi
dWlsZC4iIHR5cGU9InMiIG9yZD0iMyIgdmFsdWU9IjIwMjUuMS4yNTI1Ij4KICAgICAgICA8VmFsaWQgcGVybT0iciIvPgogICAg
ICA8L0F0dHI+CiAgICA8L0dyb3VwPgogICAgPEdyb3VwIGNsYXNzPSJjdXN0b20iIG5hbWU9IldvcmtmbG93IHN0YXRlIiBkZXNj
PSJBdHRyaWJ1dGVzIHVzZWQgZm9yIHVwZGF0aW5nIHRoZSB3b3JrZmxvdyBzdGF0dXMiIG9yZD0iMTIiPgogICAgICA8QXR0ciBu
dW09IjE2IiBuYW1lPSJHZW9tZXRyeSB0aW1lIiBkZXNjPSJUaW1lIHRoZSBnZW9tZXRyeSB3YXMgbGFzdCBtb2RpZmllZC4iIHR5
cGU9InQiIG9yZD0iMSIKICAgICAgICAgIHZhbHVlPSIyMDI2LTA5LTEwVDA5OjUzOjU2LTA0OjAwIj4KICAgICAgICA8VmFsaWQg
cGVybT0iaCIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTgiIG5hbWU9IlRvb2xpbmcgdGltZSIgZGVzYz0iVGlt
ZSB0aGUgdG9vbGluZyB3YXMgbGFzdCBtb2RpZmllZC4iIHR5cGU9InQiIG9yZD0iMyI+CiAgICAgICAgPFZhbGlkIHBlcm09Imgi
Lz4KICAgICAgPC9BdHRyPgogICAgPC9Hcm91cD4KICAgIDxHcm91cCBjbGFzcz0ic3lzdGVtIiBuYW1lPSJGaWxlIiBkZXNjPSJU
aGVzZSBhdHRyaWJ1dGVzIGFyZSBiYXNpYyBwcm9wZXJ0aWVzIG9mIHRoZSBmaWxlLiIgb3JkPSIxIj4KICAgICAgPEF0dHIgbnVt
PSIxMDEiIG5hbWU9IkNyZWF0ZWQiIGRlc2M9IlRpbWUgZmlsZSB3YXMgY3JlYXRlZC4iIHR5cGU9InQiIG9yZD0iMyIgdmFsdWU9
IjIwMjYtMDktMTBUMDk6NTQ6MDUtMDQ6MDAiPgogICAgICAgIDxWYWxpZCBwZXJtPSJyIi8+CiAgICAgIDwvQXR0cj4KICAgICAg
PEF0dHIgbnVtPSIxMDIiIG5hbWU9Ik1vZGlmaWVkIiBkZXNjPSJUaW1lIGZpbGUgd2FzIGxhc3QgbW9kaWZpZWQuIiB0eXBlPSJ0
IiBvcmQ9IjQiCiAgICAgICAgICB2YWx1ZT0iMjAyNi0wOS0xMFQwOTo1NDowNS0wNDowMCI+CiAgICAgICAgPFZhbGlkIHBlcm09
InIiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBudW09IjEwMyIgbmFtZT0iRmlsZSBzaXplIiBkZXNjPSJGaWxlIHNpemUg
aW4gYnl0ZXMuIiB0eXBlPSJpIiBvcmQ9IjUiIHZhbHVlPSIyNjY5MCI+CiAgICAgICAgPFZhbGlkIHBlcm09InIiLz4KICAgICAg
PC9BdHRyPgogICAgICA8QXR0ciBudW09IjEwNSIgbmFtZT0iQXNzb2NpYXRlZCBmaWxlcyIgZGVzYz0iQXNzb2NpYXRlZCBmaWxl
cy4iIHR5cGU9InMiIG9yZD0iNiI+CiAgICAgICAgPFZhbGlkIHBlcm09ImgiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBu
dW09IjEwNyIgbmFtZT0iRXh0ZW5zaW9uIiBkZXNjPSJGaWxlIG5hbWUgZXh0ZW5zaW9uLiIgdHlwZT0icyIgb3JkPSIyIiB2YWx1
ZT0ic3ltIj4KICAgICAgICA8VmFsaWQgcGVybT0iciIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTEwIiBuYW1l
PSJGaWxlIG5hbWUiIGRlc2M9IkZpbGUgbmFtZSB3aXRob3V0IGl0cyBleHRlbnNpb24uIiB0eXBlPSJzIiBvcmQ9IjEiCiAgICAg
ICAgICB2YWx1ZT0iRlVTRS1UdXJuaGVhZDEtUDAxOSI+CiAgICAgICAgPFZhbGlkIHBlcm09InIiLz4KICAgICAgPC9BdHRyPgog
ICAgICA8QXR0ciBudW09IjE0MSIgbmFtZT0iQ2hlY2tvdXQgdXNlciIgZGVzYz0iVGhlIHVzZXJuYW1lIHRvIHdoaWNoIHRoaXMg
ZmlsZSBpcyBjaGVja2VkIG91dCIgdHlwZT0icyIgb3JkPSI3Ij4KICAgICAgICA8VmFsaWQgcGVybT0iciIvPgogICAgICA8L0F0
dHI+CiAgICAgIDxBdHRyIG51bT0iMTQyIiBuYW1lPSJDaGVja291dCB0aW1lIiBkZXNjPSJUaGUgdGltZSBhdCB3aGljaCB0aGlz
IGZpbGUgd2FzIGNoZWNrZWQgb3V0IiB0eXBlPSJ0IiBvcmQ9IjgiPgogICAgICAgIDxWYWxpZCBwZXJtPSJyIi8+CiAgICAgIDwv
QXR0cj4KICAgICAgPEF0dHIgbnVtPSIxNDMiIG5hbWU9IkZpbGVzdG9yZSIgZGVzYz0iUmFkY29udHJvbCBsb2NhbCBmaWxlc3Rv
cmUgcGF0aCIgdHlwZT0icyIgb3JkPSI5Ij4KICAgICAgICA8VmFsaWQgcGVybT0iaCIvPgogICAgICA8L0F0dHI+CiAgICAgIDxB
dHRyIG51bT0iMTQ0IiBuYW1lPSJDdXJyZW50IHZlcnNpb24iCiAgICAgICAgICBkZXNjPSdBIGZsYWcgdG8gc2hvdyAod2hlbiBz
ZXQgdG8gInllcyIpIHRoYXQgdGhpcyBpcyB0aGUgY3VycmVudCB2ZXJzaW9uIG9mIGEgZmlsZScgdHlwZT0icyIgb3JkPSIxMCI+
CiAgICAgICAgPFZhbGlkIHBlcm09InIiLz4KICAgICAgPC9BdHRyPgogICAgPC9Hcm91cD4KICAgIDxHcm91cCBjbGFzcz0iY3Vz
dG9tIiBuYW1lPSJEZXNjcmlwdGlvbiIgZGVzYz0iVXNlIHRoZXNlIGF0dHJpYnV0ZXMgdG8gZ2l2ZSBhIGRlc2NyaXB0aW9uIG9m
IHRoZSBmaWxlLiIgb3JkPSIyIj4KICAgICAgPEF0dHIgbnVtPSIxMDgiIG5hbWU9IlRpdGxlIiBkZXNjPSJUaGUgdGl0bGUgb2Yg
dGhpcyBmaWxlLiIgdHlwZT0icyIgb3JkPSIxIj4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWF4PSI4MCIvPgogICAgICA8L0F0
dHI+CiAgICAgIDxBdHRyIG51bT0iMTA5IiBuYW1lPSJDb21tZW50cyIgZGVzYz0iQ29tbWVudHMgYWJvdXQgdGhpcyBmaWxlLiIg
dHlwZT0icyIgb3JkPSIyIj4KICAgICAgICA8VmFsaWQgcGVybT0iZSIvPgogICAgICA8L0F0dHI+CiAgICA8L0dyb3VwPgogICAg
PEdyb3VwIGNsYXNzPSJjdXN0b20iIG5hbWU9Ik1hbnVmYWN0dXJpbmciIGRlc2M9IlRoZXNlIGF0dHJpYnV0ZXMgYXJlIHRoZSBt
YW51ZmFjdHVyaW5nIHByb3BlcnRpZXMgb2YgdGhlIGZpbGUuIgogICAgICAgIG9yZD0iNiI+CiAgICAgIDxBdHRyIG51bT0iMTE5
IiBuYW1lPSJNYXRlcmlhbCIgZGVzYz0iTWF0ZXJpYWwuIiB0eXBlPSJzIiBvcmQ9IjEiIHZhbHVlPSJNaWxkIFN0ZWVsLUEzNiI+
CiAgICAgICAgPFZhbGlkIHBlcm09ImUiIG1heD0iMTAwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxMjAiIG5h
bWU9IlRoaWNrbmVzcyIgZGVzYz0iVGhpY2tuZXNzLiIgdHlwZT0iciIgb3JkPSIyIiB2YWx1ZT0iMC4yNSI+CiAgICAgICAgPFZh
bGlkIHBlcm09ImUiIG1pbj0iMCIgbWF4PSI5OTk5OSIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTIxIiBuYW1l
PSJUaGlja25lc3MgdW5pdHMiIGRlc2M9IlRoaWNrbmVzcyB1bml0cy4iIHR5cGU9InMiIG9yZD0iNCIgdmFsdWU9ImluIj4KICAg
ICAgICA8VmFsaWQgcGVybT0iZSIgZXhwcj0ibW18aW58c3dnIiBtYXg9IjgwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIg
bnVtPSIxMjIiIG5hbWU9Ik9yaWVudGF0aW9uIgogICAgICAgICAgZGVzYz0iQWxsb3dlZCBuZXN0IG9yaWVudGF0aW9ucyAoMT0w
wrAsIDI9OTDCsCwgMz0wLzkwwrAsIDU9MC8xODDCsCwgNj05MC8yNzDCsCwgNz0wLzkwLzE4MC8yNzDCsCwgOD1hbnkpLiIgdHlw
ZT0iaSIKICAgICAgICAgIG9yZD0iNiIgdmFsdWU9IjgiPgogICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtaW49IjEiIG1heD0iOCIv
PgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTIzIiBuYW1lPSJDeWNsZSB0aW1lIiBkZXNjPSJDeWNsZSB0aW1lIGlu
IG1pbnV0ZXMuIiB0eXBlPSJyIiBvcmQ9IjI3Ij4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWluPSIwIi8+CiAgICAgIDwvQXR0
cj4KICAgICAgPEF0dHIgbnVtPSIxMjciIG5hbWU9Ik1hY2hpbmUiIGRlc2M9Ik1hY2hpbmUgbmFtZS4iIHR5cGU9InMiIG9yZD0i
MjEiPgogICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtYXg9IjgwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxMzIi
IG5hbWU9Ik1pcnJvciIgZGVzYz0iV2hldGhlciB0aGUgcGFydCBjYW4gYmUgbWlycm9yZWQgaW4gbmVzdGluZy4iIHR5cGU9InMi
IG9yZD0iOCI+CiAgICAgICAgPFZhbGlkIHBlcm09ImUiIGV4cHI9Inllc3xubyIgbWF4PSI4MCIvPgogICAgICA8L0F0dHI+CiAg
ICAgIDxBdHRyIG51bT0iMTM5IiBuYW1lPSJTVEwgaWQiIGRlc2M9IlN0YW5kYXJkIFRvb2wgTG9hZGluZyBmaWxlIGlkLiIgdHlw
ZT0iaSIgb3JkPSIyMiI+CiAgICAgICAgPFZhbGlkIHBlcm09ImUiIG1pbj0iMCIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRy
IG51bT0iMTQ1IiBuYW1lPSJDb21tb24gY3V0dGluZyIgZGVzYz0iV2hldGhlciB0aGUgcGFydCBpcyBzdWl0YWJsZSBmb3IgY29t
bW9uIGxpbmUgY3V0dGluZyBpbiBuZXN0aW5nLiIKICAgICAgICAgIHR5cGU9InMiIG9yZD0iOSI+CiAgICAgICAgPFZhbGlkIHBl
cm09ImUiIGV4cHI9Im5vbmV8dW5yZXN0cmljdGVkfHNhbWUgcGFydCIgbWF4PSI4MCIvPgogICAgICA8L0F0dHI+CiAgICAgIDxB
dHRyIG51bT0iMTQ2IiBuYW1lPSJTdHJhdGVneSIgZGVzYz0iQXV0b3Rvb2xpbmcgc3RyYXRlZ3kuIiB0eXBlPSJzIiBvcmQ9IjIz
IiB2YWx1ZT0iTzIiPgogICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtYXg9IjYwIi8+CiAgICAgICAgPE1DIG1hY2hpbmU9InBzeXNf
RlVTMDAxXzIiIHZhbHVlPSJPMiIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTU4IiBuYW1lPSJPcmllbnRhdGlv
biBtb2RlIgogICAgICAgICAgZGVzYz0iT3JpZW50YXRpb24gbW9kZSBvZiB0aGUgcGFydCAoMD1GcmVlLCAxPVNpbmdsZSBvciBP
cHBvc2l0ZSwgMj1TaW5nbGUpLiIgdHlwZT0iaSIgb3JkPSI3Ij4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWluPSIwIiBtYXg9
IjIiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBudW09IjE2MCIgbmFtZT0iUGlja2luZyBjbHVzdGVyIgogICAgICAgICAg
ZGVzYz0iV2hldGhlciB0byBuZXN0IHRoZSBwYXJ0IGluIGNsdXN0ZXJzIHRoYXQgYXJlIHN1aXRhYmxlIGZvciBhIHBhcnQgcGlj
a2VyLiIgdHlwZT0icyIgb3JkPSIxMSI+CiAgICAgICAgPFZhbGlkIHBlcm09ImUiIGV4cHI9Inllc3xubyIgbWF4PSI4MCIvPgog
ICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTY0IiBuYW1lPSJXZWlnaHQiCiAgICAgICAgICBkZXNjPSJUaGUgd2VpZ2h0
IG9mIHRoZSBwYXJ0IGluIGxiIG9yIGtnLCBkZXBlbmRpbmcgb24gdGhlIGdlb21ldHJ5IHVuaXRzIGF0dHJpYnV0ZSB2YWx1ZS4i
IHR5cGU9InIiIG9yZD0iNSIKICAgICAgICAgIHZhbHVlPSI0LjQ1NDY0NjY5NSI+CiAgICAgICAgPFZhbGlkIHBlcm09ImUiIG1p
bj0iMCIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTgxIiBuYW1lPSJNYXhpbXVtIENDIGdyb3VwIiBkZXNjPSJU
aGUgbWF4aW11bSBudW1iZXIgb2YgcGFydHMgaW4gYSBjb21tb24gY3V0IGdyb3VwLiIgdHlwZT0iaSIKICAgICAgICAgIG9yZD0i
MTAiPgogICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtaW49IjIiIG1heD0iOTk5OTk5Ii8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0
dHIgbnVtPSIxODYiIG5hbWU9IldvcmtmbG93IHN0YXR1cyIgZGVzYz0iVGhlIHdvcmtmbG93IHN0YXR1cyBvZiB0aGlzIGZpbGUu
IiB0eXBlPSJzIiBvcmQ9IjI5IiB2YWx1ZT0iMSAtIE9LIj4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWF4PSI4MCIvPgogICAg
ICAgIDxNQyBtYWNoaW5lPSJwc3lzX0ZVUzAwMV8yIiB2YWx1ZT0iMSAtIE9LIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIg
bnVtPSIxOTYiIG5hbWU9IktpdCBvZiBwYXJ0cyIgZGVzYz0iU3ltYm9sIGlzIGEga2l0IG9mIHBhcnRzICh5ZXM9KE5vbi1yaWdp
ZCkga2l0LCBubz1SaWdpZCBuZXN0IG9mIHBhcnRzKS4iCiAgICAgICAgICB0eXBlPSJzIiBvcmQ9IjEyIj4KICAgICAgICA8VmFs
aWQgcGVybT0iZSIgZXhwcj0ieWVzfG5vIiBtYXg9IjgwIi8+CiAgICAgIDwvQXR0cj4KICAgIDwvR3JvdXA+CiAgICA8R3JvdXAg
Y2xhc3M9ImN1c3RvbSIgbmFtZT0iR2VvbWV0cnkiIGRlc2M9IlRoZXNlIGF0dHJpYnV0ZXMgYXJlIHRoZSBnZW9tZXRyeSBwcm9w
ZXJ0aWVzIG9mIHRoZSBwYXJ0LiIgb3JkPSI1Ij4KICAgICAgPEF0dHIgbnVtPSIxNjIiIG5hbWU9IkFyZWEiIGRlc2M9IlRoZSBh
cmVhIG9mIHRoZSBwYXJ0LiIgdHlwZT0iciIgb3JkPSI2IiB2YWx1ZT0iNjIuODM3NzkxNzUiPgogICAgICAgIDxWYWxpZCBwZXJt
PSJlIiBtaW49IjAiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBudW09IjE2MyIgbmFtZT0iQXJlYSBpbmNsdWRpbmcgaG9s
ZXMiIGRlc2M9IlRoZSBhcmVhIG9mIHRoZSBwYXJ0LCBpZ25vcmluZyBhbnkgaG9sZXMuIiB0eXBlPSJyIiBvcmQ9IjciCiAgICAg
ICAgICB2YWx1ZT0iNjIuODM3NzkxNzUiPgogICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtaW49IjAiLz4KICAgICAgPC9BdHRyPgog
ICAgICA8QXR0ciBudW09IjE2NSIgbmFtZT0iQm91bmRpbmcgYm94IFgiIGRlc2M9IlRoZSBtYXhpbXVtIGV4dGVudCBvZiB0aGUg
c3ltYm9sJ3MgZ2VvbWV0cnkgaW4gdGhlIFggZGlyZWN0aW9uLiIKICAgICAgICAgIHR5cGU9InIiIG9yZD0iMiIgdmFsdWU9IjMy
Ij4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWluPSIwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxNjYiIG5h
bWU9IkJvdW5kaW5nIGJveCBZIiBkZXNjPSJUaGUgbWF4aW11bSBleHRlbnQgb2YgdGhlIHN5bWJvbCdzIGdlb21ldHJ5IGluIHRo
ZSBZIGRpcmVjdGlvbi4iCiAgICAgICAgICB0eXBlPSJyIiBvcmQ9IjMiIHZhbHVlPSIyLjEyNSI+CiAgICAgICAgPFZhbGlkIHBl
cm09ImUiIG1pbj0iMCIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTY3IiBuYW1lPSJPdXRlciBwZXJpbWV0ZXIi
CiAgICAgICAgICBkZXNjPSJUaGUgdG90YWwgbGVuZ3RoIG9mIGFsbCB0aGUgbGluZXMgYW5kIGFyY3MgaW4gdGhlIG91dGVybW9z
dCBsb29wIG9mIHRoZSBnZW9tZXRyeSBvbmx5LiIgdHlwZT0iciIgb3JkPSI1IgogICAgICAgICAgdmFsdWU9IjY3LjU4MjM4NjM2
Ij4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWluPSIwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxNjgiIG5h
bWU9IlBlcmltZXRlciIgZGVzYz0iVGhlIHRvdGFsIGxlbmd0aCBvZiBhbGwgdGhlIGxpbmVzIGFuZCBhcmNzIGluIHRoZSBnZW9t
ZXRyeS4iIHR5cGU9InIiCiAgICAgICAgICBvcmQ9IjQiIHZhbHVlPSI2Ny41ODIzODYzNiI+CiAgICAgICAgPFZhbGlkIHBlcm09
ImUiIG1pbj0iMCIvPgogICAgICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTY5IiBuYW1lPSJHZW9tZXRyeSB1bml0cyIgZGVz
Yz0iVGhlIHVuaXRzIGluIHdoaWNoIHRoZSBwYXJ0J3MgZ2VvbWV0cmljIGF0dHJpYnV0ZXMgYXJlIG1lYXN1cmVkLiIKICAgICAg
ICAgIHR5cGU9InMiIG9yZD0iMSIgdmFsdWU9ImluIj4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgZXhwcj0ibW18aW58bXxmdCIg
bWF4PSI4MCIvPgogICAgICA8L0F0dHI+CiAgICA8L0dyb3VwPgogICAgPEdyb3VwIGNsYXNzPSJjdXN0b20iIG5hbWU9IkNvc3Qg
ZXN0aW1hdGUiIGRlc2M9IlRoZXNlIGF0dHJpYnV0ZXMgYXJlIHVzZWQgdG8gZXN0aW1hdGUgY29zdHMuIiBvcmQ9IjEwIj4KICAg
ICAgPEF0dHIgbnVtPSIxNzIiIG5hbWU9Ikxhc3QgZXN0aW1hdGVkIGNvc3QiIGRlc2M9IlRoZSBsYXN0IGVzdGltYXRlZCBjb3N0
IHBlciBpdGVtIGluIHJ1biBvZiBxdWFudGl0eS1vZmYuIgogICAgICAgICAgdHlwZT0iciIgb3JkPSIxIj4KICAgICAgICA8VmFs
aWQgcGVybT0iZSIgbWluPSIwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxNzMiIG5hbWU9IlNldHVwIGNvc3Qi
IGRlc2M9IlRoZSBzZXR0aW5nIHVwIGNvbXBvbmVudCBvZiB0aGUgbGFzdCBjb3N0IGVzdGltYXRlLiIgdHlwZT0iciIgb3JkPSIy
Ij4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWluPSIwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxNzQiIG5h
bWU9IlJ1bnRpbWUgY29zdCIgZGVzYz0iVGhlIHJ1bnRpbWUgY29tcG9uZW50IG9mIHRoZSBsYXN0IGNvc3QgZXN0aW1hdGUuIiB0
eXBlPSJyIiBvcmQ9IjMiPgogICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtaW49IjAiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0
ciBudW09IjE3NSIgbmFtZT0iTWF0ZXJpYWwgY29zdCIgZGVzYz0iVGhlIG1hdGVyaWFsIGNvbXBvbmVudCBvZiB0aGUgbGFzdCBj
b3N0IGVzdGltYXRlLiIgdHlwZT0iciIgb3JkPSI0Ij4KICAgICAgICA8VmFsaWQgcGVybT0iZSIgbWluPSIwIi8+CiAgICAgIDwv
QXR0cj4KICAgICAgPEF0dHIgbnVtPSIxNzYiIG5hbWU9Ikxhc3QgZXN0aW1hdGUgc2hlZXQgY29zdCIgZGVzYz0iVGhlIGNvc3Qg
b2YgdGhlIHNoZWV0IHVzZWQgaW4gdGhlIGxhc3QgY29zdCBlc3RpbWF0ZS4iCiAgICAgICAgICB0eXBlPSJyIiBvcmQ9IjUiPgog
ICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtaW49IjAiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBudW09IjE3NyIgbmFtZT0i
TGFzdCBlc3RpbWF0ZSBxdWFudGl0eSIgZGVzYz0iVGhlIHF1YW50aXR5IHVzZWQgdG8gcHJvZHVjZSB0aGUgbGFzdCBjb3N0IGVz
dGltYXRlLiIgdHlwZT0iaSIKICAgICAgICAgIG9yZD0iNiI+CiAgICAgICAgPFZhbGlkIHBlcm09ImUiIG1pbj0iMSIvPgogICAg
ICA8L0F0dHI+CiAgICAgIDxBdHRyIG51bT0iMTc4IiBuYW1lPSJMYXN0IGVzdGltYXRlIHNoZWV0IFggZGltZW5zaW9uIgogICAg
ICAgICAgZGVzYz0iVGhlIFggZGltZW5zaW9uIG9mIHRoZSBzaGVldCB1c2VkIGluIHRoZSBsYXN0IGNvc3QgZXN0aW1hdGUuIiB0
eXBlPSJyIiBvcmQ9IjciPgogICAgICAgIDxWYWxpZCBwZXJtPSJlIiBtaW49IjAiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0
ciBudW09IjE3OSIgbmFtZT0iTGFzdCBlc3RpbWF0ZSBzaGVldCBZIGRpbWVuc2lvbiIKICAgICAgICAgIGRlc2M9IlRoZSBZIGRp
bWVuc2lvbiBvZiB0aGUgc2hlZXQgdXNlZCBpbiB0aGUgbGFzdCBjb3N0IGVzdGltYXRlLiIgdHlwZT0iciIgb3JkPSI4Ij4KICAg
ICAgICA8VmFsaWQgcGVybT0iZSIgbWluPSIwIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxODAiIG5hbWU9Ikxh
c3QgZXN0aW1hdGUgc2hlZXQgdW5pdHMiCiAgICAgICAgICBkZXNjPSJUaGUgdW5pdHMgb2YgdGhlIGRpbWVuc2lvbnMgb2YgdGhl
IHNoZWV0IHVzZWQgaW4gdGhlIGxhc3QgY29zdCBlc3RpbWF0ZS4iIHR5cGU9InMiIG9yZD0iOSI+CiAgICAgICAgPFZhbGlkIHBl
cm09ImUiIGV4cHI9Im1tfGluY2hlcyIgbWF4PSI4MCIvPgogICAgICA8L0F0dHI+CiAgICA8L0dyb3VwPgogICAgPEdyb3VwIGNs
YXNzPSJjdXN0b20iIG5hbWU9IlJhZGJlbmQiIGRlc2M9IlRoZXNlIGF0dHJpYnV0ZXMgcmVjb3JkIHRoZSBmaWxlJ3MgUmFkYmVu
ZCBwcm9wZXJ0aWVzLiIgb3JkPSIxMSI+CiAgICAgIDxBdHRyIG51bT0iMTk3IiBuYW1lPSIzRCBib3VuZGluZyBib3ggWCIgZGVz
Yz0iVGhlIFggY29tcG9uZW50IG9mIHRoZSAzRCBib3VuZGluZyBib3giIHR5cGU9InIiIG9yZD0iOCI+CiAgICAgICAgPFZhbGlk
IHBlcm09InIiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBudW09IjE5OCIgbmFtZT0iM0QgYm91bmRpbmcgYm94IFkiIGRl
c2M9IlRoZSBZIGNvbXBvbmVudCBvZiB0aGUgM0QgYm91bmRpbmcgYm94IiB0eXBlPSJyIiBvcmQ9IjkiPgogICAgICAgIDxWYWxp
ZCBwZXJtPSJyIi8+CiAgICAgIDwvQXR0cj4KICAgICAgPEF0dHIgbnVtPSIxOTkiIG5hbWU9IjNEIGJvdW5kaW5nIGJveCBaIiBk
ZXNjPSJUaGUgWiBjb21wb25lbnQgb2YgdGhlIDNEIGJvdW5kaW5nIGJveCIgdHlwZT0iciIgb3JkPSIxMCI+CiAgICAgICAgPFZh
bGlkIHBlcm09InIiLz4KICAgICAgPC9BdHRyPgogICAgPC9Hcm91cD4KICAgIDxHcm91cCBjbGFzcz0iY3VzdG9tIiBuYW1lPSJV
c2VyIiBkZXNjPSJZb3UgY2FuIHVzZSB0aGVzZSBhdHRyaWJ1dGVzIGZvciB5b3VyIG93biBwdXJwb3Nlcy4iIG9yZD0iMTMiPgog
ICAgICA8QXR0ciBudW09IjIwMCIgbmFtZT0iVXNlciBzdHJpbmciIHR5cGU9InMiIG9yZD0iMCI+CiAgICAgICAgPFZhbGlkIHBl
cm09ImUiIG1heD0iODAiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBudW09IjMwMCIgbmFtZT0iVXNlciBpbnRlZ2VyIiB0
eXBlPSJpIiBvcmQ9IjEwMCI+CiAgICAgICAgPFZhbGlkIHBlcm09ImUiLz4KICAgICAgPC9BdHRyPgogICAgICA8QXR0ciBudW09
IjQwMCIgbmFtZT0iVXNlciB0aW1lIiB0eXBlPSJ0IiBvcmQ9IjIwMCI+CiAgICAgICAgPFZhbGlkIHBlcm09ImUiLz4KICAgICAg
PC9BdHRyPgogICAgICA8QXR0ciBudW09IjUwMCIgbmFtZT0iVXNlciByZWFsIiB0eXBlPSJyIiBvcmQ9IjMwMCI+CiAgICAgICAg
PFZhbGlkIHBlcm09ImUiLz4KICAgICAgPC9BdHRyPgogICAgPC9Hcm91cD4KICA8L1JhZGFuQXR0cmlidXRlcz4KICA8VGh1bWJu
YWlsIGltYWdlLXR5cGU9ImJtcCIgaW1hZ2UtZW5jb2Rpbmc9ImJhc2U2NEJpbmFyeSI+CiAgICA8IVtDREFUQVsKUWsyV0hBQUFB
QUFBQUhZQUFBQW9BQUFBZUFBQUFIZ0FBQUFCQUFRQUFBQUFBQ0FjQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBLy8vLwpBQUFBQUFE
Ly93QUEvLy8vQVAvLy93RC8vLzhBLy8vL0FQLy8vd0QvLy84QS8vLy9BUC8vL3dELy8vOEEvLy8vQVAvLy93RC8vLzhBCi8vLy9B
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
CkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEK
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJF
UkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVFBQQpBQUFBQVFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFRQUFBQUFBQUJBQUFpSWlBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUVBQUFBQUFBQUJBQUFpSWlJQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUVBQUFBQUFBQUFFQUFpSWlJQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQkFBQUFBQUFBQUFBUUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBUUFBQUFBQUFBQUFB
UUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBUUFBQUFB
QUFBQUFBQkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJFUkVSCkVSRVJFUkVSRVJFUkVSRVJFUkVSRVJF
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
CkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUEK
QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUEKQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQQpBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB
QUFBQUFBQUFBQUFBQUFBQUFBQUFBCkFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQT09Cl1dPgogIDwvVGh1bWJuYWlsPgog
IDxSYWRhbkZpbGUgZXh0ZW5zaW9uPSJkZGMiPgogICAgPCFbQ0RBVEFbQSw0LApCLEQsPiwsMSwyLDMsNCw1LDYsNyw4LDksOiw8
LD0sPiwKQixFLF0sPyxALEUxLFIxLEEsQixDLEQsRSxGLEcsazEsSCxJLEosRjEsOyxLLEwsOixNLE4sTyxQLFEsUixTLFQsPCw9
LD4sVSxtMSxuMSw1Miw2Miw6Miw+Miw/MixVMixWMixlMixpMixqMixrMiwKQixHLE4sPyxALEUxLFIxLEosVixXLEksbDEsTyxQ
LFEsUixWMSxXMSxBMixCMixDMixEMixFMixGMixHMixIMixPMixQMixRMixSMixXMixbMixcMiwKQixILE4sPyxALEUxLFIxLEos
VixXLEksRixPLFAsUSxSLFMsVCxYLFksWixbLFYxLFcxLEEyLEIyLEMyLEQyLEUyLEYyLEcyLEgyLFcyLApELC0xLDYsLjdAOVAu
LjdAMFAuLjdAOVAuLjdAMFAuM0A5SVZJVklWSVYubz8wLm8/MC4kRlVTRS1UdXJuaGVhZDEtUDAxOQpFLCwtMSxmLCwsLCwsLDEs
MSwxLCwsMSwxLG8/MC4uLm8/MC4uLi4uLi4uLm8/MC5vPzAuJC8KQywkClUsLCQKVSwkClUsLCwsMiwsLCwsLCwKRywsMSwzLCwx
LCwsMSwsbz8zYGExRV45VDAuMEAxLm8/U2BhMUVeOVQwLm8/WzxjPGM8YzwwLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsNCwsMSws
LDEsLDRAMC5tPzs8YzxjPGNAMC5vP1NgYG05QkFsMC5vPzs8YzxjPGM8MC4uLi4uLi4uLi4uLi4sLiwsLApHLCwxLDUsLDEsLCwx
LCw0QDAubT87PGM8YzxjQDAuLm0/UzxjPGM8Y0AwLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsNiwsMSwsLDEsLC5sPzAuLm0/Mzxj
PGM8Y0AwLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsNywsMSwsLDEsLDBAOi5sPzAuMEBaLi4uLi4uLi4uLi4uLi4sLiwsLApHLCwx
LDgsLDEsLCwxLCwyQDJQLmw/MC4xQFIuLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsOSwsMSwsLDEsLDJAPlAubD8wLjFAUi4uLi4u
Li4uLi4uLi4uLC4sLCwKRywsMSw6LCwxLCwsMSwsM0A1QC5sPzAuMUBSLi4uLi4uLi4uLi4uLi4sLiwsLApHLCwxLDssLDEsLCwx
LCwzQDtALmw/MC4xQFIuLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsPCwsMSwsLDEsLDRAMC5sPzAuMEBaLi4uLi4uLi4uLi4uLi4s
LiwsLApHLCwxLD0sLDEsLCwxLCxvPzNgYTFFXjlUMC4wQDEuM0A9UWloNjNuQjAuLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsPiws
MSwsLDEsLDBAOi4uLmw/MC4uLi4uLi4uLi4uLi4sLiwsLApHLCwxLD8sLDEsLCwxLCwxQDMuLm8/WC4uLi4uLi4uLi4uLi4uLC4s
LCwKRywsMSxALCwxLCwsMSwsMUAzLmw/MC4ubD9QLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsQSwsMSwsLDEsLDJAMlAuLi5sPzAu
Li4uLi4uLi4uLi4uLC4sLCwKRywsMSxCLCwxLCwsMSwsMkA1UC4ubz9YLi4uLi4uLi4uLi4uLi4sLiwsLApHLCwxLEMsLDEsLCwx
LCwyQDVQLmw/MC4ubD9QLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsRCwsMSwsLDEsLDNANUAuLi5sPzAuLi4uLi4uLi4uLi4uLC4s
LCwKRywsMSxFLCwxLCwsMSwsM0A2YC4ubz9YLi4uLi4uLi4uLi4uLi4sLiwsLApHLCwxLEYsLDEsLCwxLCwzQDZgLmw/MC4ubD9Q
Li4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsRywsMSwsLDEsLDNAO0AuLi5sPzAuLi4uLi4uLi4uLi4uLC4sLCwKRywsMSxILCwxLCws
MSwsM0A8YC4ubz9YLi4uLi4uLi4uLi4uLi4sLiwsLApHLCwxLEksLDEsLCwxLCwzQDxgLmw/MC4ubD9QLi4uLi4uLi4uLi4uLiwu
LCwsCkcsLDEsSiwsMSwsLDEsLDJAPlAuLi5sPzAuLi4uLi4uLi4uLi4uLC4sLCwKRywsMSxLLCwxLCwsMSwsM0AwYC4ubz9YLi4u
Li4uLi4uLi4uLi4sLiwsLApHLCwxLEwsLDEsLCwxLCwzQDBgLmw/MC4ubD9QLi4uLi4uLi4uLi4uLiwuLCwsCkgsLDEsTiwsMSws
LDUsLG8/PUlfOlVoQDwwLm8/M1hcWzc9PUIwLms/PD43M1lnTjAwLms/XD43M1FgaFAwLi5rP1w+NzNZZ04wMC5vPzAuLi5vPzAu
Li4uLi4uLi4uLiwKRywsMSxPLCwxLCwsNSwsbz8/OldWY29DXjAubz8xZ2Q+aTY5YDAuLms/VTpVQllEWjAwLi4uLi4uLi4uLi4u
LiwuLCwsCkgsLDEsUCwsMSwsLDUsLG8/PzpXVmNvQ14wLm8/MFM5aV5QZzgwLms/XD43M1FgaFAwLms/XD43M1lnTjAwLms/XD43
M1lnTjAwLi5vPzAuLi5vPzAuLi4uLi4uLi4uLiwKRywsMSxRLCwxLCwsNSwsbz89SV86VWhAPDAubj89VFJrMGNXPDAubD9VOlVC
WURaQDAuLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsUiwsMSwsLDUsLG8/OmBKUEBdWmowLm4/NVhUbDFDZ0QwLi5uPzFYZEo9NlNA
MC4uLi4uLi4uLi4uLi4sLiwsLApHLCwxLFMsLDEsLCw1LCxvPzpgSlBAXVpqMC5vPzNYXFs3PT1CMC5sPzU6VUJZRFpAMC4uLi4u
Li4uLi4uLi4uLC4sLCwKSCwsMSxULCwxLCwsNSwxLDBAMTg1PDY1V2IwLm4/OTpFZE1RbkgwLms/PD43M1lnTjAwLms/XD43M1Fg
aFAwLms/PD43M1lnTjAwLlI/MD07Lm8/MC4uLm8/MC4uLi4uLi4uLi4uLApHLCwxLFUsLDEsLCw1LCwwQDIwUUo9SUZeMC5uPzVY
VGwxQ2dEMC5pPzw+NzNRYGgwMC4uLi4uLi4uLi4uLi4uLC4sLCwKSCwsMSxWLCwxLCwsNSwxLDBAMj5YTV86PzowLm4/NVhUbDBD
MlgwLms/PD43M1FgaFAwLms/PD43M1lnTjAwLlI/UD07Lms/PD43M1lnTjAwLm8/MC4uLm8/MC4uLi4uLi4uLi4uLApHLCwxLFcs
LDEsLCw1LCwwQDM3NFtmPWBrMC5uPzk6RWRNUW5IMC4ubT81OlVCWURaQDAuLi4uLi4uLi4uLi4uLC4sLCwKSCwsMSxYLCwxLCws
NSwxLDBAMzc0W2ZNbjYwLm8/MWdkPmk2OWAwLms/XD43M1lnTjAwLms/PD43M1FgaFAwLms/XD43M1lnTjAwLlI/UD07Lm8/MC4u
Lm8/MC4uLi4uLi4uLi4uLApHLCwxLFksLDEsLCw1LCwwQDI+WE1fOj86MC5vPzNYXFs3PT1CMC5pP1w+NzNRYGgwMC5CPzAuLi4u
Li4uLi4uLi4uLC4sLCwKSCwsMSxaLCwxLCwsNSwxLDBAMjBRSj1JRl4wLm8/M1hcWzddV1owLms/XD43M1FgaFAwLms/XD43M1ln
TjAwLlI/MD07Lms/XD43M1lnTjAwLm8/MC4uLm8/MC4uLi4uLi4uLi4uLApHLCwxLFssLDEsLCw1LCwwQDE4NTw2RWRtMC5vPzFn
ZD5pNjliMC4ubT9VOlVCWURaSDAuLi4uLi4uLi4uLi4uLC4sLCwKRywsMSxcLCwxLCwsNSwsMEA0Z204NERkTTAubz8xZ2Q+aTY5
YjAuaz88PjczUWBoUDAuaz88PjczUWBoMDAuLi4uLi4uLi4uLi4uLC4sLCwKRywsMSxdLCwxLCwsNSwsMEA1YElGO0hGPjAubz8z
WFxbNz09QjAuLm4/UVhkSj02U0AwLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsXiwsMSwsLDUsLDBAN21PaU0xOlkwLm8/MWdkPmk2
OWAwLi5rP1w+NzNRYGgwMC4uLi4uLi4uLi4uLi4sLiwsLApILCwxLF8sLDEsLCw1LDEsMEA3bU9pTTE6WTAubz8wNmtiWm82QDAu
az88PjczUWBoUDAuaz9cPjczWWdOMDAuaz88PjczWWdOMDAuLm8/MC4uLm8/MC4uLi4uLi4uLi4uLApHLCwxLGAsLDEsLCw1LCww
QDhlbDdUNFxKMC5uPzxcNlxpYDVMMC5qPzw+NzNRYGgwMC4uLi4uLi4uLi4uLi4uLC4sLCwKSCwsMSxhLCwxLCwsNSwxLDBAOUI6
PldWTUIwLm4/PFw2XGlgNUwwLms/PD43M1lnTjAwLms/PD43M1FgaFAwLi5rPzw+NzNZZ04wMC5vPzAuLi5vPzAuLi4uLi4uLi4u
LiwKSCwsMSxiLCwxLCwsNSwsMEA3bU9pTGBtTjAubz8xZ2Q+aTY5YDAuaz88PjczWWdOMDAuaz88PjczUWBoUDAuaz88PjczWWdO
MDAuUj9QPTsubz8wLi4ubz8wLi4uLi4uLi4uLi4sCkcsLDEsYywsMSwsLDUsLDBAOGVsN1Q0XEowLm8/M1hcWzc9PUIwLmo/PD43
M1FgaDAwLkI/MC4uLi4uLi4uLi4uLi4sLiwsLApILCwxLGQsLDEsLCw1LCwwQDlCOj5XVk1DMC5vPzNYXFs3XVdcMC5rPzw+NzNR
YGhQMC5rP1w+NzNZZ05QMC5SP1A9PC5rP1w+NzNZZ05QMC5vPzAuLi5vPzAuLi4uLi4uLi4uLiwKRywsMSxlLCwxLCwsNSwsMEA6
OlZMXllvMzAubz8xZ2Q+aTY5YjAuLmw/UVhkSj02U1AwLi4uLi4uLi4uLi4uLiwuLCwsCkcsLDEsZiwsMSwsLDUsLDBAOjpWTF5Z
bzMwLm4/P0VLRz5qWlwwLmw/VTpVQllEWkAwLm0/U0lcZks9VmAwLi4uLi4uLi4uLi4uLiwuLCwsCl1dPgogIDwvUmFkYW5GaWxl
PgogIDxRdW90YXRpb25JbmZvPgogICAgPEluZm8gbnVtPSIwIiBuYW1lPSJOdW1iZXIgb2YgTG9vcHMiIHZhbHVlPSIxIi8+CiAg
PC9RdW90YXRpb25JbmZvPgo8L1JhZGFuQ29tcG91bmREb2N1bWVudD4="""

def builtin_template():
    return base64.b64decode("".join(BUILTIN_TEMPLATE_B64.split())).decode("utf-8")

def read_text(path):
    with open(path, "rb") as f:
        raw = f.read()
    for encd in ("utf-8-sig", "cp1252", "latin-1"):
        try: return raw.decode(encd)
        except UnicodeDecodeError: pass
    return raw.decode("latin-1", "replace")


# ================================================================ web app
import io, json, socket, threading, uuid, webbrowser, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PREFS_PATH = os.path.join(HERE, "settings.json")

def default_out_folder():
    home = os.path.expanduser("~")
    desk = os.path.join(home, "Desktop")
    return os.path.join(desk if os.path.isdir(desk) else home, "RADAN SYM")

def load_prefs():
    try:
        with open(PREFS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_prefs(p):
    try:
        with open(PREFS_PATH, "w", encoding="utf-8") as f:
            json.dump(p, f, indent=2)
    except Exception:
        pass

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.files = {}          # id -> {"name", "dxf"}
        self.order = []
        self.template = None     # (name, text) when the user loaded one
        self.results = {}        # id -> sym text from the last conversion
        local = os.path.join(HERE, "template.sym")
        if os.path.exists(local):
            try:
                t = read_text(local); sym_parts(t); self.template = ("template.sym (in the tool folder)", t)
            except Exception:
                pass

    def tpl(self):
        return self.template or (BUILTIN_TEMPLATE_NAME, builtin_template())

STATE = State()

def tpl_info():
    name, t = STATE.tpl()
    return {"name": name, "custom": STATE.template is not None,
            "material": attr_of(t, "Material"), "thickness": attr_of(t, "Thickness"),
            "thickUnits": attr_of(t, "Thickness units") or "in", "strategy": attr_of(t, "Strategy"),
            "units": attr_of(t, "Geometry units") or "in"}

def preview_paths(ents):
    out = []
    for e in ents:
        pts = sample_pts(e, 16)
        out.append({"p": e["pen"], "d": [[round(x, 5), round(y, 5)] for x, y in pts]})
    return out

def convert_all(req):
    s = req.get("settings", {})
    pens = req.get("pens", {})
    name_t, template = STATE.tpl()
    tu = attr_of(template, "Geometry units") or "in"
    bend_len = pf(s.get("bendLen", 0.25)); bend_len = 0 if math.isnan(bend_len) else bend_len
    results = []
    with STATE.lock:
        ids = list(STATE.order)
        files = {i: STATE.files[i] for i in ids}
    new_results = {}
    for fid in ids:
        f = files[fid]; dxf = f["dxf"]
        r = {"id": fid, "name": f["name"], "layers": dxf["layers"], "notes": [], "error": None}
        mode = s.get("dxfUnits", "auto")
        src = mode if mode in ("in", "mm") else ("mm" if dxf["units"] == 4 else "in" if dxf["units"] == 1 else None)
        frm = src or tu
        try:
            ents, removed, nb = prepare_dxf(dxf, frm, tu, bool(s.get("origin", True)), bend_len,
                                            str(s.get("bendPen", "5")), lambda l: pens.get(l) or default_pen(l))
            r["preview"] = preview_paths(ents)
            if not ents:
                r["error"] = "Nothing to write. Every layer is set to Leave out, or the file has no lines, arcs or circles."
            else:
                meta = {"name": f["name"], "material": s.get("material", ""), "thickness": s.get("thickness", ""),
                        "thick_units": s.get("thickUnits", "in"), "units": tu, "strategy": s.get("strategy", "")}
                xml, st, weight = build_sym(template, ents, meta)
                new_results[fid] = xml
                c = {"line": 0, "arc": 0, "circle": 0}
                for e in ents: c[e["k"]] += 1
                r["stats"] = {"sizeX": st["size_x"], "sizeY": st["size_y"], "area": st["area"], "perim": st["perim"],
                              "loops": st["loops"], "open": len(st["open"]), "weight": weight, "units": tu, "counts": c,
                              "cut": sum(1 for e in ents if e["pen"] == "1"), "bends": nb}
                rm = removed["duplicate"] + removed["overlap"]
                if rm: r["notes"].append(["warn", f"Removed {rm} stray piece{'s' if rm > 1 else ''} lying on top of the profile. Check those corners in RADAN."])
            if dxf["converted"]:
                r["notes"].append(["ok", "Converted to lines and arcs: " + ", ".join(f"{k.lower()}s ×{v}" for k, v in dxf["converted"].items())])
            if dxf["skipped"]:
                r["notes"].append(["warn", "Left out: " + ", ".join(f"{k} ×{v}" for k, v in dxf["skipped"].items())])
            if not src:
                r["notes"].append(["warn", f"The DXF doesn't say its units, so it was read as {tu}. Change DXF units if that's wrong."])
            elif frm != tu:
                r["notes"].append(["ok", f"Converted from {frm} to {tu}"])
        except Exception as e:
            r["error"] = f"Couldn't convert this file: {e}"
        results.append(r)
    with STATE.lock:
        STATE.results = new_results
    return results

def safe_name(n):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", n).strip() or "part"

def open_folder(path):
    try:
        if os.name == "nt": os.startfile(path)
        elif sys.platform == "darwin": subprocess.Popen(["open", path])
        else: subprocess.Popen(["xdg-open", path])
    except Exception:
        pass

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)): body = json.dumps(body).encode()
        elif isinstance(body, str): body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            return self.send(200, PAGE, "text/html; charset=utf-8")
        if self.path == "/api/info":
            p = load_prefs()
            return self.send(200, {"template": tpl_info(), "folder": p.get("folder") or default_out_folder(),
                                   "prefs": p.get("settings", {})})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        try:
            req = self.body()
        except Exception:
            return self.send(400, {"error": "bad request"})
        try:
            if self.path == "/api/add":
                out = []
                for f in req.get("files", []):
                    name = os.path.splitext(os.path.basename(f.get("name", "part")))[0]
                    try:
                        dxf = parse_dxf(f.get("text", ""))
                        if not dxf["ents"] and not dxf["skipped"]:
                            raise ValueError("no geometry found. If it's a binary DXF, save it as ASCII DXF and try again.")
                    except Exception as e:
                        out.append({"name": f.get("name"), "error": str(e)}); continue
                    fid = uuid.uuid4().hex[:10]
                    with STATE.lock:
                        STATE.files[fid] = {"name": name, "dxf": dxf}; STATE.order.append(fid)
                    out.append({"name": f.get("name"), "id": fid})
                return self.send(200, {"added": out})
            if self.path == "/api/remove":
                with STATE.lock:
                    ids = req.get("ids")
                    if ids is None:
                        STATE.files.clear(); STATE.order.clear()
                    else:
                        for i in ids:
                            STATE.files.pop(i, None)
                            if i in STATE.order: STATE.order.remove(i)
                return self.send(200, {"ok": True})
            if self.path == "/api/convert":
                p = load_prefs(); p["settings"] = req.get("settings", {}); save_prefs(p)
                return self.send(200, {"results": convert_all(req)})
            if self.path == "/api/template":
                if req.get("reset"):
                    STATE.template = None
                else:
                    t = req.get("text", ""); sym_parts(t)
                    STATE.template = (os.path.basename(req.get("name", "template.sym")), t)
                return self.send(200, {"template": tpl_info()})
            if self.path == "/api/save":
                folder = os.path.expanduser(req.get("folder", "").strip()) or default_out_folder()
                os.makedirs(folder, exist_ok=True)
                saved = []
                with STATE.lock:
                    items = [(STATE.files[i]["name"], STATE.results[i]) for i in req.get("ids", []) if i in STATE.results and i in STATE.files]
                for name, xml in items:
                    path = os.path.join(folder, safe_name(name) + ".sym")
                    with open(path, "w", encoding="utf-8", newline="") as fh: fh.write(xml)
                    saved.append(path)
                p = load_prefs(); p["folder"] = folder; save_prefs(p)
                if req.get("open"): open_folder(folder)
                return self.send(200, {"saved": saved, "folder": folder})
            if self.path == "/api/zip":
                buf = io.BytesIO(); used = set()
                with STATE.lock:
                    items = [(STATE.files[i]["name"], STATE.results[i]) for i in req.get("ids", []) if i in STATE.results and i in STATE.files]
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                    for name, xml in items:
                        n = safe_name(name) + ".sym"; k = 2
                        while n in used: n = f"{safe_name(name)} ({k}).sym"; k += 1
                        used.add(n); z.writestr(n, xml.encode("utf-8"))
                return self.send(200, buf.getvalue(), "application/zip")
            if self.path == "/api/quit":
                self.send(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
        except Exception as e:
            return self.send(400, {"error": str(e)})
        self.send(404, {"error": "not found"})

def free_port(start=8765):
    for p in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p)); return p
            except OSError:
                continue
    return 0

def main():
    port = free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print("DXF to RADAN .sym converter")
    print(f"Running at {url}")
    print("Your browser should open by itself. If not, paste that address into it.")
    print("Close this window (or click Quit on the page) to stop the tool.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    srv.server_close()

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DXF to RADAN SYM</title>
<style>
:root{
  --bg:#F3F5F6; --surface:#FFFFFF; --ink:#18222B; --muted:#5B6874; --line:#D3DAE0;
  --accent:#0B6A86; --accent-ink:#FFFFFF; --mark:#C2410C;
  --ok:#1F7A45; --ok-bg:#E3F3E9; --warn:#9A5B00; --warn-bg:#FBEFD9; --bad:#A4262C; --bad-bg:#FBE4E5;
  --sans:"IBM Plex Sans","Segoe UI",system-ui,-apple-system,sans-serif;
  --mono:"IBM Plex Mono",Consolas,ui-monospace,monospace;
}
@media (prefers-color-scheme:dark){:root{
  color-scheme:dark; --bg:#11171C; --surface:#182129; --ink:#E3E9EE; --muted:#93A1AD; --line:#2B3842;
  --accent:#4DB3D1; --accent-ink:#0B1A20; --mark:#F0894A;
  --ok:#6FD39A; --ok-bg:#16301F; --warn:#F2B35A; --warn-bg:#33270F; --bad:#F2878C; --bad-bg:#3A1A1C;}}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--ink);font:15px/1.5 var(--sans);margin:0}
.wrap{max-width:1040px;margin:0 auto;padding:28px 20px 48px;display:flex;flex-direction:column;gap:20px}
header{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-end;gap:12px}
h1{font-size:26px;font-weight:600;margin:0;letter-spacing:-.01em}
h1 span{font-family:var(--mono);font-weight:500;color:var(--accent)}
.sub{color:var(--muted);margin:4px 0 0;max-width:64ch}
.panel{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:16px 18px;display:flex;flex-direction:column;gap:12px}
.panel h2{font-size:15px;font-weight:600;margin:0}
.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px 16px}
.fields label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}
input[type=text],input[type=number],select{font:14px var(--sans);color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:7px 9px;width:100%}
.row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;font-size:14px}
.row b{font-weight:500}
.check{display:flex;gap:8px;align-items:center;font-size:14px}
.drop{border:1.5px dashed var(--line);border-radius:10px;background:var(--surface);padding:30px 20px;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:14px;text-align:center;cursor:pointer}
.drop.over{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 7%,var(--surface))}
.drop p{margin:0;color:var(--muted)} .drop strong{color:var(--ink)}
button,.btn{font:500 14px var(--sans);border-radius:7px;padding:9px 16px;cursor:pointer;border:1px solid var(--line);background:var(--surface);color:var(--ink)}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink)}
button.small,.btn.small{padding:6px 12px;font-size:13px}
button:disabled{opacity:.45;cursor:not-allowed}
button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.bar{display:flex;flex-wrap:wrap;align-items:center;gap:10px;justify-content:space-between}
.status{font-size:13px;color:var(--muted);min-height:1.2em;overflow-wrap:anywhere}
.save{display:flex;flex-wrap:wrap;gap:8px;align-items:center;width:100%}
.save input{flex:1 1 280px;font-family:var(--mono);font-size:13px}
table{border-collapse:collapse;font-size:14px;width:100%;max-width:560px}
td{padding:4px 8px 4px 0;border-bottom:1px solid var(--line)} td:first-child{font-family:var(--mono);font-size:13px;overflow-wrap:anywhere}
td select{width:auto}
.list{display:flex;flex-direction:column;gap:14px}
.part{background:var(--surface);border:1px solid var(--line);border-radius:10px;display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);overflow:hidden}
.part canvas{width:100%;height:230px;display:block;align-self:center}
.info{border-left:1px solid var(--line);padding:14px 18px;display:flex;flex-direction:column;gap:10px;min-width:0}
.info h3{font-size:16px;font-weight:600;margin:0;overflow-wrap:anywhere}
dl{display:grid;grid-template-columns:auto 1fr;gap:3px 14px;margin:0;font-size:13.5px}
dt{color:var(--muted)} dd{margin:0;font-family:var(--mono);font-size:13px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.pill{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:500;border-radius:12px;padding:3px 10px;max-width:100%}
.pill::before{content:"";flex:none;width:7px;height:7px;border-radius:50%;background:currentColor}
.pill.ok{color:var(--ok);background:var(--ok-bg)} .pill.warn{color:var(--warn);background:var(--warn-bg)} .pill.bad{color:var(--bad);background:var(--bad-bg)}
.row-actions{display:flex;gap:8px;margin-top:auto}
footer{color:var(--muted);font-size:13px;max-width:72ch}
.empty{text-align:center;color:var(--muted);padding:24px 0;margin:0}
.offline{display:none;background:var(--bad-bg);color:var(--bad);border-radius:8px;padding:10px 14px;font-size:14px}
@media (max-width:720px){.part{grid-template-columns:1fr}.part canvas{height:200px}.info{border-left:0;border-top:1px solid var(--line)}}
</style></head><body>
<div class="wrap">
  <header>
    <div>
      <h1>DXF to RADAN <span>.sym</span></h1>
      <p class="sub">Drop DXF flat patterns here to turn them into RADAN part files. This runs on your own computer, so nothing is uploaded anywhere.</p>
    </div>
    <button class="small" id="quit">Quit tool</button>
  </header>
  <div class="offline" id="offline">The converter isn't running. Start it again with "Start DXF to SYM.bat", then reload this page.</div>

  <section class="panel">
    <h2>Part settings</h2>
    <div class="fields">
      <label>Material<input type="text" id="mat"></label>
      <label>Thickness<input type="number" id="thk" step="any" min="0"></label>
      <label>Thickness units<select id="thu"><option>in</option><option>mm</option><option>swg</option></select></label>
      <label>Strategy<input type="text" id="strat"></label>
      <label>DXF units<select id="dxu"><option value="auto">From the file</option><option value="in">Inches</option><option value="mm">Millimetres</option></select></label>
      <label>Bend mark length<input type="number" id="bendLen" step="any" min="0" value="0.25"></label>
      <label>Bend mark pen<select id="bendPen"><option>2</option><option>3</option><option>4</option><option selected>5</option><option>6</option><option>7</option><option>8</option><option>9</option></select></label>
    </div>
    <label class="check"><input type="checkbox" id="origin" checked> Move each part's lower-left corner to 0,0, like RADAN does on import</label>
    <div class="row"><span>Template: <b id="tplName"></b></span>
      <label class="btn small">Use another .sym as template<input type="file" id="tplPick" accept=".sym" hidden></label>
      <button class="small" id="tplReset" hidden>Back to built-in</button></div>
  </section>

  <label class="drop" id="drop" for="picker">
    <p><strong>Drag .dxf files here</strong> or</p>
    <span class="btn">Choose files</span>
    <input id="picker" type="file" accept=".dxf" multiple hidden>
  </label>

  <section class="panel" id="layerPanel" hidden>
    <h2>Layers</h2>
    <p class="sub" style="margin:0">Pen 1 is the cut profile. Bend marks turns each bend line into a short mark at both ends, the way your RADAN parts have them. Layers set to Leave out aren't written to the part.</p>
    <table><tbody id="layers"></tbody></table>
  </section>

  <section class="panel" id="savePanel">
    <h2>Save</h2>
    <div class="save">
      <input type="text" id="folder" aria-label="Folder to save .sym files in">
      <label class="check"><input type="checkbox" id="openAfter" checked> Open the folder after saving</label>
    </div>
    <div class="bar">
      <div class="status" id="status" role="status"></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button id="clear">Clear list</button>
        <button id="zipAll">Download .zip</button>
        <button id="saveAll" class="primary">Save all to folder</button>
      </div>
    </div>
  </section>

  <div class="list" id="list"></div>

  <footer>Each part is written into a copy of the template, so it keeps your RADAN attribute setup and machine. Area, perimeter, bounding box, loop count, weight and the preview picture are worked out from the new geometry. Splines are converted to lines and arcs within 0.0005 in. Tooling and workflow status are left empty for RADAN to fill in.</footer>
</div>

<script>
(() => {
"use strict";
const $=id=>document.getElementById(id);
let results=[], pens={}, busy=0, pending=false;
const fmt=(v,d=3)=>Number.isFinite(v)?v.toFixed(d):"–";
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const status=t=>$("status").textContent=t;

async function api(path,body){
  try{
    const r=await fetch(path,body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    $("offline").style.display="none";
    if(path==="/api/zip"&&r.ok) return r.blob();
    const j=await r.json(); if(!r.ok) throw new Error(j.error||"Request failed"); return j;
  }catch(e){ if(e instanceof TypeError){ $("offline").style.display="block"; } throw e; }
}
function defaultPen(l){
  const m=l.match(/pen\s*_?(\d+)/i); if(m) return m[1];
  if(/bend/i.test(l)) return "bend";
  if(/mark|etch|scribe|engrav|text|label|part.?no/i.test(l)) return "5";
  if(/sketch|dim|hidden|center|centre|note|title|border|defpoint|construct|annot|phantom|tangent|form/i.test(l)) return "skip";
  return "1";
}
function settings(){ return {material:$("mat").value.trim(),thickness:$("thk").value.trim(),thickUnits:$("thu").value,strategy:$("strat").value.trim(),
  dxfUnits:$("dxu").value,bendLen:$("bendLen").value,bendPen:$("bendPen").value,origin:$("origin").checked}; }
function applyTemplate(t,useValues){
  $("tplName").textContent=t.name; $("tplReset").hidden=!t.custom;
  if(useValues){ $("mat").value=t.material; $("thk").value=t.thickness; $("thu").value=t.thickUnits||"in"; $("strat").value=t.strategy; }
}
async function convert(){
  if(busy){ pending=true; return; }
  busy=1;
  try{ const j=await api("/api/convert",{settings:settings(),pens}); results=j.results; renderLayers(); render(); }
  catch(e){ status("Couldn't convert: "+e.message); }
  busy=0; if(pending){ pending=false; convert(); }
}
function css(n){return getComputedStyle(document.documentElement).getPropertyValue(n).trim();}
function draw(cv,paths){
  const dpr=window.devicePixelRatio||1, w=cv.clientWidth, h=cv.clientHeight;
  cv.width=Math.round(w*dpr); cv.height=Math.round(h*dpr);
  const ctx=cv.getContext("2d"); ctx.setTransform(dpr,0,0,dpr,0,0); ctx.clearRect(0,0,w,h);
  if(!paths||!paths.length) return;
  let x0=Infinity,y0=Infinity,x1=-Infinity,y1=-Infinity;
  for(const p of paths) for(const [x,y] of p.d){x0=Math.min(x0,x);y0=Math.min(y0,y);x1=Math.max(x1,x);y1=Math.max(y1,y);}
  const pad=16, sw=Math.max(x1-x0,1e-6), sh=Math.max(y1-y0,1e-6), s=Math.min((w-2*pad)/sw,(h-2*pad)/sh), ox=(w-sw*s)/2, oy=(h-sh*s)/2;
  ctx.lineWidth=1.2; ctx.lineJoin="round";
  for(const p of paths){ ctx.strokeStyle=p.p==="1"?css("--ink"):css("--mark"); ctx.beginPath();
    p.d.forEach(([x,y],i)=>{const X=ox+(x-x0)*s, Y=h-(oy+(y-y0)*s); i?ctx.lineTo(X,Y):ctx.moveTo(X,Y);}); ctx.stroke(); }
}
function renderLayers(){
  const all=[...new Set(results.flatMap(r=>r.layers))].sort();
  $("layerPanel").hidden=!all.length;
  const tb=$("layers"); tb.replaceChildren();
  for(const l of all){
    const tr=document.createElement("tr"), a=document.createElement("td"), b=document.createElement("td"), sel=document.createElement("select");
    a.textContent=l; sel.setAttribute("aria-label","Pen for layer "+l);
    [["1","Pen 1 (cut)"],["bend","Bend marks"],...["2","3","4","5","6","7","8","9"].map(n=>[n,"Pen "+n]),["skip","Leave out"]]
      .forEach(([v,t])=>{const o=document.createElement("option");o.value=v;o.textContent=t;sel.append(o);});
    sel.value=pens[l]??defaultPen(l);
    sel.onchange=()=>{pens[l]=sel.value;convert();};
    b.append(sel); tr.append(a,b); tb.append(tr);
  }
}
function render(){
  const list=$("list"); list.replaceChildren();
  for(const r of results){
    const card=document.createElement("article"); card.className="part";
    const cv=document.createElement("canvas"); cv.setAttribute("aria-label","Drawing of "+r.name);
    const info=document.createElement("div"); info.className="info";
    const pills=[], st=r.stats;
    if(r.error) pills.push(`<span class="pill bad">${esc(r.error)}</span>`);
    else if(!st.cut) pills.push(`<span class="pill bad">No cut geometry. Set the profile's layer to Pen 1.</span>`);
    else if(st.open) pills.push(`<span class="pill warn">${st.open} open profile${st.open>1?"s":""}. Some cut lines don't join up, so area and loop count may be off. Check whether part of the outline is on a layer set to Leave out.</span>`);
    else pills.push(`<span class="pill ok">All cut profiles are closed</span>`);
    for(const [k,t] of r.notes) pills.push(`<span class="pill ${k}">${esc(t)}</span>`);
    const u=st?st.units:"";
    info.innerHTML=`<h3></h3>${pills.join("")}
      ${st?`<dl>
        <dt>Size</dt><dd>${fmt(st.sizeX)} × ${fmt(st.sizeY)} ${esc(u)}</dd>
        <dt>Area</dt><dd>${fmt(st.area,4)} ${esc(u)}²</dd>
        <dt>Cut length</dt><dd>${fmt(st.perim)} ${esc(u)}</dd>
        <dt>Loops</dt><dd>${st.loops}</dd>
        ${st.weight?`<dt>Weight</dt><dd>${fmt(st.weight)} ${u==="mm"?"kg":"lb"}</dd>`:""}
        <dt>Entities</dt><dd>${st.counts.line} lines, ${st.counts.arc} arcs, ${st.counts.circle} circles</dd>
      </dl>`:""}
      <div class="row-actions"><button class="small" data-act="save" ${r.error?"disabled":""}>Save to folder</button><button class="small" data-act="rm">Remove</button></div>`;
    info.querySelector("h3").textContent=r.name+".sym";
    info.querySelector('[data-act="save"]').onclick=()=>save([r.id]);
    info.querySelector('[data-act="rm"]').onclick=async()=>{await api("/api/remove",{ids:[r.id]});convert();};
    card.append(cv,info); list.append(card);
    requestAnimationFrame(()=>draw(cv,r.preview));
  }
  const ok=results.filter(r=>!r.error).length;
  $("saveAll").disabled=!ok; $("zipAll").disabled=!ok; $("clear").disabled=!results.length;
  $("saveAll").textContent=ok>1?`Save all ${ok} to folder`:"Save to folder";
  if(!results.length) list.innerHTML=`<p class="empty">Add a DXF to see the part and its RADAN file here.</p>`;
}
const okIds=()=>results.filter(r=>!r.error).map(r=>r.id);
async function save(ids){
  try{ const j=await api("/api/save",{ids,folder:$("folder").value,open:$("openAfter").checked});
    $("folder").value=j.folder; status(`Saved ${j.saved.length} part${j.saved.length>1?"s":""} to ${j.folder}`); }
  catch(e){ status("Couldn't save: "+e.message+". Check the folder path."); }
}
async function addFiles(fl){
  const picked=[...fl].filter(f=>/\.dxf$/i.test(f.name));
  const syms=[...fl].filter(f=>/\.sym$/i.test(f.name));
  if(syms.length) await loadTemplate(syms[0]);
  if(!picked.length){ if(!syms.length) status("Those weren't DXF files. Choose files ending in .dxf."); return; }
  status(`Reading ${picked.length} file${picked.length>1?"s":""}…`);
  const files=[]; for(const f of picked) files.push({name:f.name,text:await f.text()});
  try{
    const j=await api("/api/add",{files});
    const errs=j.added.filter(a=>a.error).map(a=>a.name+": "+a.error);
    await convert();
    status(errs.length?errs.join(" "):`Loaded ${picked.length} file${picked.length>1?"s":""}.`);
  }catch(e){ status("Couldn't read the files: "+e.message); }
}
async function loadTemplate(f){
  try{ const j=await api("/api/template",{name:f.name,text:await f.text()}); applyTemplate(j.template,true); status("Using "+f.name+" as the template."); convert(); }
  catch(e){ status(f.name+": "+e.message); }
}
const drop=$("drop");
["dragenter","dragover"].forEach(t=>drop.addEventListener(t,e=>{e.preventDefault();drop.classList.add("over");}));
["dragleave","drop"].forEach(t=>drop.addEventListener(t,e=>{e.preventDefault();drop.classList.remove("over");}));
drop.addEventListener("drop",e=>addFiles(e.dataTransfer.files));
// dropping anywhere on the page works too, instead of the browser opening the file
window.addEventListener("dragover",e=>e.preventDefault());
window.addEventListener("drop",e=>{e.preventDefault(); if(!drop.contains(e.target)) addFiles(e.dataTransfer.files);});
$("picker").addEventListener("change",e=>{addFiles(e.target.files);e.target.value="";});
$("tplPick").addEventListener("change",e=>{const f=e.target.files[0]; e.target.value=""; if(f) loadTemplate(f);});
$("tplReset").onclick=async()=>{const j=await api("/api/template",{reset:true}); applyTemplate(j.template,true); convert();};
["mat","thk","thu","dxu","strat","bendLen","bendPen","origin"].forEach(id=>$(id).addEventListener("change",convert));
$("saveAll").onclick=()=>save(okIds());
$("zipAll").onclick=async()=>{
  try{ const blob=await api("/api/zip",{ids:okIds()}); const a=document.createElement("a");
    a.href=URL.createObjectURL(blob); a.download=results.length===1?results[0].name+".zip":`RADAN parts (${okIds().length}).zip`; a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),5000); }
  catch(e){ status("Couldn't make the .zip: "+e.message); }
};
$("clear").onclick=async()=>{await api("/api/remove",{}); pens={}; results=[]; renderLayers(); render(); status("");};
$("quit").onclick=async()=>{ try{await api("/api/quit",{});}catch(e){} document.body.innerHTML='<p class="empty" style="padding:60px">The converter has stopped. You can close this tab.</p>'; };
let rt; addEventListener("resize",()=>{clearTimeout(rt);rt=setTimeout(render,150);});
(async()=>{
  try{
    const j=await api("/api/info");
    applyTemplate(j.template,true);
    $("folder").value=j.folder;
    const p=j.prefs||{};
    if(p.dxfUnits) $("dxu").value=p.dxfUnits;
    if(p.bendLen!==undefined) $("bendLen").value=p.bendLen;
    if(p.bendPen) $("bendPen").value=p.bendPen;
    if(p.origin!==undefined) $("origin").checked=!!p.origin;
    await convert();
  }catch(e){}
  render();
})();
})();
</script>
</body></html>
"""

if __name__ == "__main__":
    main()
