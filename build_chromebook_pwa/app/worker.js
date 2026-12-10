// (module worker, v3)
// Runs Python (Pyodide) in the background so the page never freezes.
// Messages in:  {type:"init", tool}  then  {type:"request", id, method, path, headers, body}
// Messages out: {type:"status", text} {type:"ready"} {type:"response", id, status, headers, body} {type:"error", text}
postMessage({ type: "status", text: "Loading the Python engine..." });
import { loadPyodide } from "./vendor/pyodide/pyodide.mjs";
let py = null, call = null;

const say = text => postMessage({ type: "status", text });

async function init(tool) {
  say("Starting Python (first start can take a minute)...");
  py = await loadPyodide({ indexURL: "vendor/pyodide/" });
  const SITE = py.runPython("import site; site.getsitepackages()[0]");   // Pyodide 314 unpacks wheels into the current folder unless told where
  const res = (await (await fetch("vendor/resolved.json")).json())[tool.id] || { pyodide: [], wheels: [], stubs: [] };
  if (res.pyodide.length) { say("Loading " + res.pyodide.join(", ") + "..."); await py.loadPackage(res.pyodide); }
  for (const f of res.wheels) {                    // pure-python libraries shipped with the app
    say("Loading " + f.split("-")[0] + "...");
    py.unpackArchive(await (await fetch("vendor/wheels/" + f)).arrayBuffer(), "wheel", { extractDir: SITE });
  }
  if (res.stubs.length) {                          // libraries that only exist as native builds
    py.runPython(`
import sys, types
class _Stub(types.ModuleType):
    def __getattr__(self, n):
        if n.startswith("__"): raise AttributeError(n)
        return type(n, (), {})
for _n in ${JSON.stringify(res.stubs)}:
    sys.modules.setdefault(_n.replace("-", "_"), _Stub(_n))
`);
  }
  say("Loading tool files...");
  py.FS.mkdirTree("/tool");
  const files = await (await fetch("tools/" + tool.dir + "/files.json")).json();
  for (const f of files) {
    const data = new Uint8Array(await (await fetch("tools/" + tool.dir + "/" + encodeURI(f))).arrayBuffer());
    const full = "/tool/" + f;
    py.FS.mkdirTree(full.substring(0, full.lastIndexOf("/")));
    py.FS.writeFile(full, data);
  }
  py.FS.mkdirTree("/host");
  py.FS.writeFile("/host/fusehost.py", new Uint8Array(await (await fetch("py/fusehost.py")).arrayBuffer()));
  say("Starting the tool...");
  await py.runPythonAsync(`
import sys, json
sys.path.insert(0, "/host")
import fusehost
fusehost.load("/tool", ${JSON.stringify(tool.script)}, ${JSON.stringify(tool.argv || [])})
def _call(method, path, hdr_json, body):
    st, h, b = fusehost.request(method, path, json.loads(hdr_json), bytes(body.to_py()))
    return st, json.dumps(h), memoryview(b)
`);
  call = py.globals.get("_call");
}

onmessage = async e => {
  const m = e.data;
  try {
    if (m.type === "init") { await init(m.tool); postMessage({ type: "ready" }); }
    else if (m.type === "request") {
      const r = call(m.method, m.path, JSON.stringify(m.headers || {}), m.body || new Uint8Array(0));
      const [status, hjson, mv] = r.toJs ? r.toJs() : r;
      let body;                                    // Pyodide may hand the bytes back as a typed array or as a Python buffer proxy
      if (mv && typeof mv.getBuffer === "function") { const buf = mv.getBuffer("u8"); body = buf.data.slice(); buf.release(); mv.destroy?.(); }
      else if (ArrayBuffer.isView(mv)) body = new Uint8Array(mv.buffer, mv.byteOffset, mv.byteLength).slice();
      else body = new Uint8Array(mv);
      r.destroy?.();
      postMessage({ type: "response", id: m.id, status, headers: JSON.parse(hjson), body }, [body.buffer]);
    }
  } catch (err) { postMessage({ type: "error", id: m.id, text: String(err && err.message || err) }); }
};
