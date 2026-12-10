#!/usr/bin/env python3
"""
STEP viewer: drag a .step/.stp file onto a browser page and get a shaded 3D render.

Setup (once):      pip install cadquery
Run:               python step_viewer.py            (opens http://127.0.0.1:8765)
Options:           python step_viewer.py --port 9000 --no-browser

How it works: this script runs a tiny local web server (standard library only).
The browser sends the dropped file to /api/mesh, CadQuery/OpenCascade tessellates
it, and the page draws it with three.js (loaded from a CDN, so the browser needs
internet access the first time). Nothing leaves your computer except that CDN fetch.
"""
import argparse
import json
import os
import sys
import tempfile
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_UPLOAD = 300 * 1024 * 1024  # bytes


# ----------------------------------------------------------------------------
# STEP -> mesh
# ----------------------------------------------------------------------------
def mesh_from_step(path):
    """Return a JSON-able dict with a triangle mesh, edge polylines and stats."""
    import cadquery as cq  # imported lazily so the server can report a clean error

    wp = cq.importers.importStep(path)
    vals = wp.vals()
    if not vals:
        raise ValueError("No geometry found in this STEP file.")
    shape = vals[0] if len(vals) == 1 else cq.Compound.makeCompound(vals)

    bb = shape.BoundingBox()
    diag = max(bb.DiagonalLength, 1e-9)
    tol = diag * 0.0004          # linear deflection
    ang = 0.15                   # angular deflection (radians)

    positions, indices = [], []
    offset = 0
    faces = shape.Faces()
    for f in faces:
        try:
            verts, tris = f.tessellate(tol, ang)
        except Exception:
            continue
        for v in verts:
            positions += [round(v.x, 5), round(v.y, 5), round(v.z, 5)]
        for a, b, c in tris:
            indices += [offset + a, offset + b, offset + c]
        offset += len(verts)

    edges_out = []
    edges = shape.Edges()
    for e in edges:
        try:
            n = 1 if e.geomType() == "LINE" else 32
            pts = [e.positionAt(i / n) for i in range(n + 1)]
            edges_out.append([round(c, 5) for p in pts for c in (p.x, p.y, p.z)])
        except Exception:
            continue

    def safe(fn, default=None):
        try:
            return fn()
        except Exception:
            return default

    return {
        "positions": positions,
        "indices": indices,
        "edges": edges_out,
        "stats": {
            "solids": len(shape.Solids()),
            "faces": len(faces),
            "edges": len(edges),
            "triangles": len(indices) // 3,
            "bbox_min": [bb.xmin, bb.ymin, bb.zmin],
            "bbox_max": [bb.xmax, bb.ymax, bb.zmax],
            "volume_mm3": safe(shape.Volume),
            "area_mm2": safe(shape.Area),
            "units_note": "OpenCascade converts STEP lengths to millimetres on import.",
        },
    }


# ----------------------------------------------------------------------------
# Web page
# ----------------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>STEP Viewer</title>
<style>
  :root{--bg:#1b2027;--panel:#252c35;--fg:#e6eaf0;--mut:#9aa6b4;--acc:#4da3ff}
  *{box-sizing:border-box} html,body{margin:0;height:100%;background:var(--bg);color:var(--fg);
    font:14px/1.4 system-ui,-apple-system,Segoe UI,sans-serif;overflow:hidden}
  #view{position:fixed;inset:0}
  #bar{position:fixed;top:10px;left:10px;display:flex;gap:6px;flex-wrap:wrap;z-index:5;max-width:calc(100% - 20px)}
  button,label.btn{background:var(--panel);color:var(--fg);border:1px solid #38424f;border-radius:6px;
    padding:6px 10px;cursor:pointer;font:inherit}
  button:hover,label.btn:hover{border-color:var(--acc)} button.on{background:#2c4a6b;border-color:var(--acc)}
  input[type=color]{width:30px;height:30px;border:1px solid #38424f;border-radius:6px;background:var(--panel);padding:2px}
  #info{position:fixed;left:10px;bottom:10px;background:rgba(37,44,53,.92);border:1px solid #38424f;
    border-radius:8px;padding:10px 12px;font-size:13px;z-index:5;min-width:260px;display:none}
  #info b{color:var(--mut);font-weight:500} #info div{display:flex;justify-content:space-between;gap:16px}
  #drop{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;z-index:4;pointer-events:none}
  #drop div{border:2px dashed #46566a;border-radius:16px;padding:36px 48px;color:var(--mut);text-align:center;font-size:16px}
  body.over #drop div{border-color:var(--acc);color:var(--fg)} body.loaded #drop{display:none}
  #msg{position:fixed;top:56px;left:10px;z-index:6;color:#ff9b9b;max-width:560px;white-space:pre-wrap;font-size:13px}
  #busy{position:fixed;right:14px;top:14px;z-index:6;color:var(--mut);display:none}
</style></head><body>
<div id="view"></div>
<div id="drop"><div><b>Drop a STEP file here</b><br>.step / .stp<br><span style="font-size:13px">or use Open</span></div></div>
<div id="bar">
  <label class="btn">Open<input id="file" type="file" accept=".step,.stp,.STEP,.STP" hidden></label>
  <button id="bShade" class="on">Shaded</button>
  <button id="bEdges" class="on">Edges</button>
  <button id="bWire">Wireframe</button>
  <button id="bOrtho">Ortho</button>
  <button data-v="iso">Iso</button><button data-v="top">Top</button>
  <button data-v="front">Front</button><button data-v="right">Right</button>
  <button id="bFit">Fit</button>
  <input id="col" type="color" value="#9fb0c2" title="Part colour">
  <button id="bUnits">in</button>
</div>
<div id="msg"></div><div id="busy">Tessellating...</div>
<div id="info"></div>
<script type="importmap">{"imports":{"three":"https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js",
"three/addons/":"https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/"}}</script>
<script type="module">
import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';

const $ = s => document.querySelector(s);
const host = $('#view');
const renderer = new THREE.WebGLRenderer({antialias:true});
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
host.appendChild(renderer.domElement);
const scene = new THREE.Scene(); scene.background = new THREE.Color(0x0f1419);
const persp = new THREE.PerspectiveCamera(35, 1, 0.01, 1e5);
const ortho = new THREE.OrthographicCamera(-1, 1, 1, -1, -1e5, 1e5);
persp.up.set(0,0,1); ortho.up.set(0,0,1);
let cam = persp, useOrtho = false;
const controls = new OrbitControls(cam, renderer.domElement); controls.enableDamping = true;

scene.add(new THREE.HemisphereLight(0xffffff, 0x3a4350, 0.9));
const key = new THREE.DirectionalLight(0xffffff, 1.6); scene.add(key);
const fill = new THREE.DirectionalLight(0xbcd2ff, 0.5); scene.add(fill);

let group = null, mesh = null, lines = null, wire = null, radius = 1, center = new THREE.Vector3();
let lastName = '', stats = null, units = 'in', showShade = true, showEdges = true, showWire = false;
const mat = new THREE.MeshStandardMaterial({color:0x9fb0c2, metalness:0.35, roughness:0.45, side:THREE.DoubleSide});

function resize(){
  const off = document.getElementById('fuse-hdr') ? 64 : 0;
  const w = innerWidth, h = innerHeight - off; renderer.setSize(w, h);
  persp.aspect = w/h; persp.updateProjectionMatrix();
  const a = w/h, s = radius*1.4; ortho.left=-s*a; ortho.right=s*a; ortho.top=s; ortho.bottom=-s; ortho.updateProjectionMatrix();
}
addEventListener('resize', resize); resize();

function setView(name){
  const d = radius*3.2, dirs = {iso:[1,-1.1,0.9], top:[0,0.0001,1], front:[0,-1,0], right:[1,0,0]};
  const v = new THREE.Vector3(...dirs[name]).normalize().multiplyScalar(d).add(center);
  cam.position.copy(v); cam.up.set(0,0,1); controls.target.copy(center); cam.lookAt(center);
  if (cam === ortho){ cam.zoom = 1; cam.updateProjectionMatrix(); }
  controls.update();
}
function swapCam(){
  const p = cam.position.clone(), t = controls.target.clone();
  cam = useOrtho ? ortho : persp; controls.object = cam;
  cam.position.copy(p); controls.target.copy(t); cam.lookAt(t); cam.zoom = 1; cam.updateProjectionMatrix(); controls.update();
}

function build(data){
  if (group){ scene.remove(group); group.traverse(o=>{o.geometry&&o.geometry.dispose();}); }
  group = new THREE.Group();
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(data.positions, 3));
  g.setIndex(data.indices); g.computeVertexNormals(); g.computeBoundingSphere();
  mesh = new THREE.Mesh(g, mat); mesh.visible = showShade; group.add(mesh);
  wire = new THREE.LineSegments(new THREE.WireframeGeometry(g), new THREE.LineBasicMaterial({color:0x6fa8dc, transparent:true, opacity:.55}));
  wire.visible = showWire; group.add(wire);
  const pts = [];
  for (const e of data.edges){ for (let i=0;i+5<e.length;i+=3){ pts.push(e[i],e[i+1],e[i+2],e[i+3],e[i+4],e[i+5]); } }
  const eg = new THREE.BufferGeometry(); eg.setAttribute('position', new THREE.Float32BufferAttribute(pts,3));
  lines = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({color:0x0b0f14})); lines.visible = showEdges; group.add(lines);
  scene.add(group);
  const s = data.stats, mn = new THREE.Vector3(...s.bbox_min), mx = new THREE.Vector3(...s.bbox_max);
  center.copy(mn).add(mx).multiplyScalar(.5); radius = Math.max(mn.distanceTo(mx)/2, 1e-6);
  key.position.copy(center).add(new THREE.Vector3(radius*2, -radius*3, radius*4));
  fill.position.copy(center).add(new THREE.Vector3(-radius*3, radius*2, -radius));
  cam.near = radius/1000; cam.far = radius*100; persp.near = radius/1000; persp.far = radius*100; persp.updateProjectionMatrix();
  resize(); setView('iso');
}

function fmt(v){ return units==='in' ? (v/25.4).toFixed(4)+' in' : v.toFixed(3)+' mm'; }
function showInfo(name){
  lastName = name; const s = stats; if(!s) return;
  const sz = s.bbox_max.map((m,i)=>m-s.bbox_min[i]);
  const vol = s.volume_mm3==null ? '-' : (units==='in' ? (s.volume_mm3/16387.064).toFixed(4)+' in³' : s.volume_mm3.toFixed(1)+' mm³');
  const steel = s.volume_mm3==null ? '-' : (units==='in' ? (s.volume_mm3/16387.064*0.2836).toFixed(3)+' lb' : (s.volume_mm3*7.85e-6).toFixed(3)+' kg');
  const row = (a,b)=>`<div><b>${a}</b><span>${b}</span></div>`;
  $('#info').style.display='block';
  $('#info').innerHTML = row('File', name) + row('Size X', fmt(sz[0])) + row('Size Y', fmt(sz[1])) + row('Size Z', fmt(sz[2])) +
    row('Volume', vol) + row('Mass if steel', steel) + row('Solids / faces / edges', `${s.solids} / ${s.faces} / ${s.edges}`) +
    row('Triangles', s.triangles.toLocaleString());
}

async function load(file){
  $('#msg').textContent=''; $('#busy').style.display='block';
  try{
    const r = await fetch('/api/mesh', {method:'POST', headers:{'X-Filename':encodeURIComponent(file.name)}, body:file});
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || r.statusText);
    stats = data.stats; build(data); showInfo(file.name); document.body.classList.add('loaded');
  }catch(e){ $('#msg').textContent = 'Could not load: ' + e.message; }
  $('#busy').style.display='none';
}

const dz = document.body;
['dragenter','dragover'].forEach(t=>addEventListener(t,e=>{e.preventDefault(); dz.classList.add('over');}));
['dragleave','drop'].forEach(t=>addEventListener(t,e=>{e.preventDefault(); dz.classList.remove('over');}));
addEventListener('drop', e=>{ const f=e.dataTransfer.files[0]; if(f) load(f); });
$('#file').addEventListener('change', e=>{ const f=e.target.files[0]; if(f) load(f); e.target.value=''; });

const tog = (id,on)=>$(id).classList.toggle('on',on);
$('#bShade').onclick = ()=>{ showShade=!showShade; tog('#bShade',showShade); if(mesh) mesh.visible=showShade; };
$('#bEdges').onclick = ()=>{ showEdges=!showEdges; tog('#bEdges',showEdges); if(lines) lines.visible=showEdges; };
$('#bWire').onclick  = ()=>{ showWire=!showWire; tog('#bWire',showWire); if(wire) wire.visible=showWire; };
$('#bOrtho').onclick = ()=>{ useOrtho=!useOrtho; tog('#bOrtho',useOrtho); swapCam(); };
$('#bFit').onclick = ()=>setView('iso');
document.querySelectorAll('[data-v]').forEach(b=>b.onclick=()=>setView(b.dataset.v));
$('#col').oninput = e=>mat.color.set(e.target.value);
$('#bUnits').onclick = ()=>{ units = units==='in'?'mm':'in'; $('#bUnits').textContent=units; showInfo(lastName); };

(function loop(){ requestAnimationFrame(loop); controls.update(); renderer.render(scene, cam); })();
</script></body></html>
"""


# ----------------------------------------------------------------------------
# HTTP server
# ----------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quiet
        pass

    def _json(self, code, obj):
        body = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] in ("/", "/index.html"):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != "/api/mesh":
            return self.send_error(404)
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > MAX_UPLOAD:
                return self._json(413, {"error": "File is empty or larger than the upload limit."})
            raw = self.rfile.read(n)
            if b"ISO-10303-21" not in raw[:200]:
                return self._json(400, {"error": "That does not look like a STEP file (no ISO-10303-21 header)."})
            fd, tmp = tempfile.mkstemp(suffix=".step")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(raw)
                self._json(200, mesh_from_step(tmp))
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        except ImportError as e:
            traceback.print_exc()
            self._json(500, {"error": "CadQuery could not be loaded by this Python (%s). "
                                      "Real error: %s: %s. To install into THIS Python run:  "
                                      "\"%s\" -m pip install cadquery"
                                      % (sys.executable, type(e).__name__, e, sys.executable)})
        except Exception as e:
            traceback.print_exc()
            self._json(500, {"error": f"{type(e).__name__}: {e}"})


def main():
    ap = argparse.ArgumentParser(description="Drag-and-drop STEP viewer")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)  # local only
    url = f"http://127.0.0.1:{args.port}/"
    print(f"STEP viewer running at {url}   (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
