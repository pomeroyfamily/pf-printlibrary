// 3D viewer for the model panel: draws the compact "PLM1" mesh the server prepares (api/files/{id}/mesh).
// Drag = rotate, right-drag / two fingers = pan, wheel / pinch = zoom. Model Z is up, like the slicers.
import * as T from "./vendor/three-pl.min.js";

const css = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;

export function parse(buf) {
  const dv = new DataView(buf);
  const magic = String.fromCharCode(...new Uint8Array(buf, 0, 4));
  if (magic !== "PLM2") throw new Error("not a mesh");
  const hlen = dv.getUint32(4, true);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, hlen)));
  const off = 8 + hlen, nv = header.verts;
  const q = new Uint16Array(buf.slice(off, off + nv * 6));          // copies: offsets may not be aligned
  const index = new Uint32Array(buf.slice(off + nv * 6));
  const [lo, hi] = header.bbox;
  const span = [0, 1, 2].map((k) => (hi[k] - lo[k]) || 1);
  const pos = new Float32Array(q.length);
  for (let i = 0; i < q.length; i += 3) {
    pos[i] = lo[0] + q[i] / 65535 * span[0];
    pos[i + 1] = lo[1] + q[i + 1] / 65535 * span[1];
    pos[i + 2] = lo[2] + q[i + 2] / 65535 * span[2];
  }
  return { header, pos, index };
}

export function create(box) {
  const renderer = new T.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = T.SRGBColorSpace;
  box.prepend(renderer.domElement);

  const scene = new T.Scene();
  const camera = new T.PerspectiveCamera(35, 1, 0.1, 100000);
  camera.up.set(0, 0, 1);
  scene.add(new T.HemisphereLight(0xffffff, 0x8a8f99, 1.6));
  const head = new T.DirectionalLight(0xffffff, 1.8);          // follows the camera, like a slicer
  camera.add(head); head.position.set(0.4, 0.6, 1);
  scene.add(camera);

  const controls = new T.OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.12;
  controls.screenSpacePanning = true;

  const model = new T.Group();
  scene.add(model);
  let mesh = null, grid = null, radius = 50, wire = false, running = false, raf = 0, last = null, smooth = null;

  function resize() {
    const w = box.clientWidth || 300, h = box.clientHeight || 300;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  new ResizeObserver(() => { resize(); draw(); }).observe(box);

  function draw() { renderer.render(scene, camera); }
  function loop() {
    if (!running) return;
    controls.update();
    draw();
    raf = requestAnimationFrame(loop);
  }

  function clear() {
    if (mesh) {
      mesh.geometry.dispose();
      for (const m of [].concat(mesh.material)) m.dispose();
      model.remove(mesh); mesh = null;
    }
    if (grid) { grid.geometry.dispose(); grid.material.dispose(); model.remove(grid); grid = null; }
  }

  // smooth shading suits sculpted figures (lots of tiny triangles); flat suits crisp functional parts
  const autoSmooth = (h) => h.tris > 150000;
  function show(data) {
    clear();
    last = data;
    const { header, pos, index } = data;
    const sm = smooth === null ? autoSmooth(header) : smooth;
    let g = new T.BufferGeometry();
    g.setAttribute("position", new T.BufferAttribute(pos, 3));
    g.setIndex(new T.BufferAttribute(index, 1));
    header.groups.forEach((gr, i) => g.addGroup(gr.start * 3, gr.count * 3, i));
    if (!sm) g = g.toNonIndexed();       // own corners per triangle = flat facets
    g.computeVertexNormals();
    const mats = header.groups.map((gr) => new T.MeshStandardMaterial({ color: new T.Color(gr.color), roughness: 0.62,
      metalness: 0.0, flatShading: !sm, side: T.DoubleSide, wireframe: wire }));
    mesh = new T.Mesh(g, mats.length ? mats : new T.MeshStandardMaterial({ color: 0x96a6b8 }));
    // sit it on the bed, centred
    const [lo, hi] = header.bbox;
    mesh.position.set(-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2]);
    model.add(mesh);
    const size = Math.max(hi[0] - lo[0], hi[1] - lo[1], 10);
    const step = size > 300 ? 50 : size > 120 ? 20 : 10;
    const cells = Math.ceil(size * 1.4 / step);
    grid = new T.GridHelper(cells * step, cells, new T.Color(css("--muted", "#888")), new T.Color(css("--line", "#ccc")));
    grid.rotation.x = Math.PI / 2;
    grid.material.transparent = true; grid.material.opacity = 0.55;
    model.add(grid);
    radius = 0.5 * Math.hypot(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]) || 50;
    controls.target.set(0, 0, (hi[2] - lo[2]) / 2);
    camera.near = radius / 100; camera.far = radius * 100; camera.updateProjectionMatrix();
    view("iso");
  }

  const DIRS = { iso: [0.8, -1, 0.75], front: [0, -1, 0.0001], back: [0, 1, 0.0001], left: [-1, 0, 0.0001],
                 right: [1, 0, 0.0001], top: [0, -0.0001, 1] };
  function view(name) {
    const d = new T.Vector3(...(DIRS[name] || DIRS.iso)).normalize();
    const dist = radius / Math.sin(T.MathUtils.degToRad(camera.fov / 2)) * 1.08;
    camera.position.copy(controls.target).addScaledVector(d, dist);
    controls.update(); draw();
  }

  return {
    show, view, resize,
    isSmooth() { return last ? (smooth === null ? autoSmooth(last.header) : smooth) : false; },
    setSmooth(on) {
      smooth = on;
      if (last) { const cam = camera.position.clone(), tgt = controls.target.clone(); show(last); camera.position.copy(cam); controls.target.copy(tgt); controls.update(); draw(); }
    },
    async load(url, signal) {
      const r = await fetch(url, { signal });
      if (!r.ok) {
        let msg = r.statusText;
        try { msg = (await r.json()).detail || msg; } catch {}
        throw new Error(msg);
      }
      const data = parse(await r.arrayBuffer());
      if (signal?.aborted) throw new DOMException("another model was opened", "AbortError");
      show(data);
      return data.header;
    },
    wireframe(on) {
      wire = on;
      if (mesh) for (const m of [].concat(mesh.material)) m.wireframe = on;
      draw();
    },
    start() { if (!running) { running = true; resize(); loop(); } },
    stop() { running = false; cancelAnimationFrame(raf); },
    clear() { clear(); last = null; draw(); },
  };
}
