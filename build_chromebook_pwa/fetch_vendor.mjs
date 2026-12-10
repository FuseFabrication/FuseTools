// Downloads everything the app needs to run offline into app/vendor (three.js, the STEP reader,
// Python-in-the-browser "Pyodide" and its libraries), then writes app/precache.json.
// Needs Node.js 18+ and internet. Safe to re-run.   Usage:  node fetch_vendor.mjs
import { execSync } from "node:child_process";
import fs from "node:fs"; import path from "node:path"; import os from "node:os"; import { fileURLToPath } from "node:url";
const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = path.join(HERE, "app"), V = path.join(APP, "vendor");
fs.mkdirSync(path.join(V, "pyodide"), { recursive: true }); fs.mkdirSync(path.join(V, "wheels"), { recursive: true });

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fusevendor-"));
console.log("Installing npm packages...");
execSync("npm init -y", { cwd: tmp, stdio: "ignore" });
execSync("npm install three occt-import-js pyodide", { cwd: tmp, stdio: "inherit" });
const nm = p => path.join(tmp, "node_modules", p);
const cp = (a, b) => fs.copyFileSync(a, b);

// --- 3D viewer
cp(nm("three/build/three.module.js"), path.join(V, "three.module.js"));
if (fs.existsSync(nm("three/build/three.core.js"))) cp(nm("three/build/three.core.js"), path.join(V, "three.core.js"));
let oc = fs.readFileSync(nm("three/examples/jsm/controls/OrbitControls.js"), "utf8");
oc = oc.replace(/from\s+['"]three['"]/g, "from './three.module.js'");
fs.writeFileSync(path.join(V, "OrbitControls.js"), oc);
cp(nm("occt-import-js/dist/occt-import-js.js"), path.join(V, "occt-import-js.js"));
cp(nm("occt-import-js/dist/occt-import-js.wasm"), path.join(V, "occt-import-js.wasm"));

// --- Pyodide core
const pyv = JSON.parse(fs.readFileSync(nm("pyodide/package.json"), "utf8")).version;
const CDN = `https://cdn.jsdelivr.net/pyodide/v${pyv}/full/`;
console.log("Pyodide", pyv);
for (const f of fs.readdirSync(nm("pyodide"))) {
  if (/^(pyodide\.(js|asm\.js|asm\.mjs|asm\.wasm|mjs)|python_stdlib\.zip|pyodide-lock\.json)$/.test(f)) cp(nm("pyodide/" + f), path.join(V, "pyodide", f));
}
const lock = JSON.parse(fs.readFileSync(path.join(V, "pyodide", "pyodide-lock.json"), "utf8")).packages;
const norm = n => n.toLowerCase().replace(/[-_.]+/g, "-");
const byName = {}; for (const [k, v] of Object.entries(lock)) byName[norm(k)] = v;

// --- which libraries do the tools ask for?
const tools = JSON.parse(fs.readFileSync(path.join(APP, "tools.json"), "utf8"));
const need = new Set();                 // packages taken from Pyodide's own set
const addPy = n => { n = norm(n); if (need.has(n)) return; const p = byName[n]; if (!p) throw new Error("Pyodide has no package: " + n); need.add(n); (p.depends || []).forEach(addPy); };

// Libraries Pyodide does not include are fetched from PyPI as pure-python wheels (with their own requirements).
const wheelIdx = {};                    // name -> {file, py:[pyodide pkgs], wheels:[names]}
const stubs = new Set();                // pure libs that only exist as native builds: stubbed in the browser
const SKIP_MARKER = /extra\s*==|sys_platform|platform_system|os_name|implementation_name\s*==\s*['"]pypy/;
async function resolve(name) {
  const key = norm(name);
  if (wheelIdx[key] || stubs.has(key)) return;
  const j = await (await fetch(`https://pypi.org/pypi/${key}/json`)).json();
  const f = j.urls.find(u => /-(py3|py2\.py3)-none-any\.whl$/.test(u.filename));
  if (!f) { console.log("  (no pure-python wheel for " + key + ": will be stubbed)"); stubs.add(key); return; }
  const ent = wheelIdx[key] = { file: f.filename, py: [], wheels: [] };
  const dest = path.join(V, "wheels", f.filename);
  if (!fs.existsSync(dest)) { console.log("  " + f.filename); fs.writeFileSync(dest, Buffer.from(await (await fetch(f.url)).arrayBuffer())); }
  for (const r of j.info.requires_dist || []) {
    const [spec, marker = ""] = r.split(";");
    if (SKIP_MARKER.test(marker)) continue;
    const dep = norm(spec.trim().match(/^[A-Za-z0-9._-]+/)[0]);
    if (byName[dep]) { ent.py.push(dep); addPy(dep); }
    else { await resolve(dep); if (wheelIdx[dep]) ent.wheels.push(dep); }
  }
}
// order a tool's wheels so requirements load first
const closure = (names, out = []) => { for (const n of names) { const k = norm(n); if (!wheelIdx[k] || out.includes(k)) continue; closure(wheelIdx[k].wheels, out); out.push(k); } return out; };

const resolved = {};
for (const t of tools) {
  if (t.type !== "python") continue;
  const py = new Set(), wh = [];
  for (const p of [...(t.pyodide || []), ...(t.wheels || [])]) {
    const k = norm(p);
    if (byName[k]) { py.add(k); addPy(k); } else { await resolve(k); wh.push(k); }
  }
  const order = closure(wh);
  for (const w of order) wheelIdx[w].py.forEach(x => py.add(x));
  resolved[t.id] = { pyodide: [...py], wheels: order.map(w => wheelIdx[w].file), stubs: [...stubs] };
}
for (const n of need) {
  const file = byName[n].file_name, dest = path.join(V, "pyodide", file);
  if (fs.existsSync(dest)) continue;
  process.stdout.write("  " + file + " ... ");
  const r = await fetch(CDN + file); if (!r.ok) throw new Error(file + " " + r.status);
  fs.writeFileSync(dest, Buffer.from(await r.arrayBuffer())); console.log("ok");
}
// keep only the packages we need in the lock file so Pyodide never looks for others
const slim = JSON.parse(fs.readFileSync(path.join(V, "pyodide", "pyodide-lock.json"), "utf8"));
for (const k of Object.keys(slim.packages)) if (!need.has(norm(k))) delete slim.packages[k];
fs.writeFileSync(path.join(V, "pyodide", "pyodide-lock.json"), JSON.stringify(slim));
fs.writeFileSync(path.join(V, "resolved.json"), JSON.stringify(resolved, null, 1));

// --- list of every file for offline use
const files = [];
const walk = d => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, e.name); if (e.isDirectory()) walk(p); else files.push(p); } };
walk(APP);
const rel = files.map(f => "./" + path.relative(APP, f).split(path.sep).join("/")).filter(f => !f.endsWith("precache.json"));
rel.unshift("./");
fs.writeFileSync(path.join(APP, "precache.json"), JSON.stringify(rel));
fs.rmSync(tmp, { recursive: true, force: true });
console.log("Done. " + rel.length + " files listed for offline use.");
