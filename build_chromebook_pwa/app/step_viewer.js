import * as THREE from "three";
import { OrbitControls } from "./vendor/OrbitControls.js";

const canvas = document.getElementById("c"), msg = document.getElementById("msg");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
const scene = new THREE.Scene(); scene.background = new THREE.Color(0x0f1419);
const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100000);
const controls = new OrbitControls(camera, canvas); controls.enableDamping = true;
scene.add(new THREE.HemisphereLight(0xffffff, 0x445566, 1.1));
const dl = new THREE.DirectionalLight(0xffffff, 1.2); dl.position.set(1, 2, 3); camera.add(dl); scene.add(camera);
let model = null, occtPromise = null;

function resize() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix();
}
window.addEventListener("resize", resize); resize();
(function loop() { requestAnimationFrame(loop); controls.update(); renderer.render(scene, camera); })();

function getOcct() {
  if (!occtPromise) {
    occtPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script"); s.src = "./vendor/occt-import-js.js";
      s.onload = () => occtimportjs({ locateFile: n => "./vendor/" + n }).then(resolve, reject);
      s.onerror = () => reject(new Error("occt-import-js not found in vendor folder"));
      document.head.appendChild(s);
    });
  }
  return occtPromise;
}

async function openFile(file) {
  try {
    msg.textContent = "Reading " + file.name + "...";
    const occt = await getOcct();
    const res = occt.ReadStepFile(new Uint8Array(await file.arrayBuffer()), null);
    if (!res.success) throw new Error("Could not read this STEP file");
    if (model) { scene.remove(model); model.traverse(o => { o.geometry?.dispose(); o.material?.dispose(); }); }
    model = new THREE.Group();
    for (const m of res.meshes) {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(m.attributes.position.array, 3));
      if (m.attributes.normal) g.setAttribute("normal", new THREE.Float32BufferAttribute(m.attributes.normal.array, 3));
      g.setIndex(new THREE.Uint32BufferAttribute(m.index.array, 1));
      if (!m.attributes.normal) g.computeVertexNormals();
      const col = m.color ? new THREE.Color(m.color[0], m.color[1], m.color[2]) : new THREE.Color(0xb8c2cc);
      model.add(new THREE.Mesh(g, new THREE.MeshStandardMaterial({ color: col, metalness: 0.3, roughness: 0.5, side: THREE.DoubleSide })));
    }
    scene.add(model);
    const box = new THREE.Box3().setFromObject(model), size = box.getSize(new THREE.Vector3()), c = box.getCenter(new THREE.Vector3());
    const r = Math.max(size.x, size.y, size.z) || 1;
    camera.near = r / 1000; camera.far = r * 100; camera.updateProjectionMatrix();
    camera.position.copy(c).add(new THREE.Vector3(r * 1.2, r * 1.0, r * 1.5)); controls.target.copy(c); controls.update();
    document.getElementById("drop").style.display = "none";
    msg.textContent = file.name + " - " + size.x.toFixed(2) + " x " + size.y.toFixed(2) + " x " + size.z.toFixed(2);
  } catch (e) { msg.textContent = "Error: " + e.message; }
}
document.getElementById("file").addEventListener("change", e => e.target.files[0] && openFile(e.target.files[0]));
addEventListener("dragover", e => e.preventDefault());
addEventListener("drop", e => { e.preventDefault(); e.dataTransfer.files[0] && openFile(e.dataTransfer.files[0]); });
