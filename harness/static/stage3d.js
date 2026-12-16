// Proje akışı için izometrik 3B sahne (three.js, yerel paket).
// Orkestratör solda büyük mavi küp; görevler bağımlılık katmanlarıyla sağa doğru dizilir.
// Küp rengi ajanı, parlaklığı durumu anlatır: bekleyen koyu, çalışan parlak ve nefes alır, biten yeşil işaretli, hatalı kırmızı titrer.
// Bağımlılık yaylarında paketler akar; token harcandıkça küpten parçacıklar yükselir.
import * as THREE from '/static/vendor/three.js';

const NEUTRAL = { l: '#28293D', r: '#55586E', t: '#9090A7' };      // görseldeki "Dark" küp
const RED = { l: '#FF3B3D', r: '#FF5C5C', t: '#FF817E' };
const GREEN = '#39DA8A';
const PRIMARY = { l: '#3568D4', r: '#3D7BFA', t: '#6798FF' };
const FLOW = new THREE.Vector3(1, 0, -1).normalize();               // ekranda sağa
const ACROSS = new THREE.Vector3(1, 0, 1).normalize();              // ekranda aşağı (izleyiciye)
const LAYER_GAP = 5.2;
const ROW_GAP = 4.0;

const lerp = (a, b, t) => a + (b - a) * t;
const ease = (t) => 1 - Math.pow(1 - t, 3);

function mixColor(out, a, b, t) { out.copy(a).lerp(b, t); return out; }

function glowTexture() {
  const c = document.createElement('canvas');
  c.width = c.height = 128;
  const g = c.getContext('2d');
  const grad = g.createRadialGradient(64, 64, 4, 64, 64, 62);
  grad.addColorStop(0, 'rgba(255,255,255,.95)');
  grad.addColorStop(.35, 'rgba(255,255,255,.35)');
  grad.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = grad; g.fillRect(0, 0, 128, 128);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function badgeTexture(kind) {
  const c = document.createElement('canvas');
  c.width = c.height = 96;
  const g = c.getContext('2d');
  g.beginPath(); g.arc(48, 48, 40, 0, Math.PI * 2);
  g.fillStyle = kind === 'ok' ? '#04C272' : '#FF3B3D'; g.fill();
  g.lineWidth = 4; g.strokeStyle = 'rgba(255,255,255,.9)'; g.stroke();
  g.lineWidth = 9; g.lineCap = 'round'; g.lineJoin = 'round'; g.strokeStyle = '#fff';
  g.beginPath();
  if (kind === 'ok') { g.moveTo(29, 50); g.lineTo(43, 63); g.lineTo(68, 35); } else { g.moveTo(32, 32); g.lineTo(64, 64); g.moveTo(64, 32); g.lineTo(32, 64); }
  g.stroke();
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

export function webglAvailable() {
  try {
    const c = document.createElement('canvas');
    return !!(window.WebGLRenderingContext && (c.getContext('webgl2') || c.getContext('webgl')));
  } catch { return false; }
}

export class Stage {
  /**
   * @param {HTMLElement} host   sahnenin çizileceği kap (position: relative)
   * @param {{onSelect?: (key: string|null) => void}} opts
   */
  constructor(host, opts = {}) {
    this.host = host;
    this.opts = opts;
    this.reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    this.nodes = new Map();        // anahtar → düğüm (orkestratör için '__orch__')
    this.edges = [];               // {from, to, curve, line, packets}
    this.particles = [];
    this.packets = [];
    this.selected = null;
    this.hover = null;
    this.last = performance.now();
    this.t = 0;
    this.visible = true;
    this.disposed = false;
    this.sig = '';

    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setClearColor(0x000000, 0);
    this.renderer.domElement.className = 'stage-canvas';
    host.append(this.renderer.domElement);

    this.labels = document.createElement('div');
    this.labels.className = 'stage-labels';
    host.append(this.labels);

    this.scene = new THREE.Scene();
    this.world = new THREE.Group();
    this.scene.add(this.world);
    this.camera = new THREE.OrthographicCamera(-10, 10, 6, -6, -100, 100);
    this.camera.position.set(12, 15, 12);
    this.camera.lookAt(0, 0, 0);
    this.controls = new THREE.OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.08;
    this.controls.enablePan = false;
    this.controls.minPolarAngle = Math.PI * 0.18;
    this.controls.maxPolarAngle = Math.PI * 0.46;
    this.controls.minZoom = 0.4;
    this.controls.maxZoom = 3;
    this.controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.ROTATE };
    this.interacting = false;
    this.controls.addEventListener('start', () => { this.interacting = true; });
    this.controls.addEventListener('end', () => { this.interacting = false; this.idleSince = this.t; });

    // zemin ızgarası
    this.grid = new THREE.GridHelper(60, 60, 0x3b3c58, 0x2f3048);
    this.grid.material.transparent = true;
    this.grid.material.opacity = 0.35;
    this.grid.position.y = -0.62;
    this.world.add(this.grid);
    this.applyTheme = () => {
      const light = document.documentElement.getAttribute('data-theme') === 'light';
      const mats = Array.isArray(this.grid.material) ? this.grid.material : [this.grid.material];
      mats.forEach((m) => { m.opacity = light ? 0.55 : 0.35; });
      this.grid.material = mats.length === 1 ? mats[0] : mats;
      const c1 = new THREE.Color(light ? 0xcfd0de : 0x3b3c58), c2 = new THREE.Color(light ? 0xdcdde8 : 0x2f3048);
      const col = this.grid.geometry.attributes.color;
      for (let i = 0; i < col.count; i++) {
        const c = Math.floor(i / 2) % 2 === 0 ? c1 : c2;
        col.setXYZ(i, c.r, c.g, c.b);
      }
      col.needsUpdate = true;
      this.light = light;
    };
    this.applyTheme();
    this.themeObs = new MutationObserver(() => this.applyTheme());
    this.themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

    this.glowTex = glowTexture();
    this.okTex = badgeTexture('ok');
    this.errTex = badgeTexture('err');
    this.ray = new THREE.Raycaster();
    this.pointer = new THREE.Vector2(-9, -9);

    this._onMove = (e) => {
      const r = this.renderer.domElement.getBoundingClientRect();
      this.pointer.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
      this.pointerInside = true;
    };
    this._onLeave = () => { this.pointerInside = false; this.pointer.set(-9, -9); };
    this._down = null;
    this._onDown = (e) => { this._down = [e.clientX, e.clientY]; };
    this._onUp = (e) => {
      if (!this._down) return;
      const moved = Math.hypot(e.clientX - this._down[0], e.clientY - this._down[1]);
      this._down = null;
      if (moved > 5) return;                      // sürükleme: seçim değil
      const key = this.pick();
      this.select(key);
      this.opts.onSelect?.(key);
    };
    const el = this.renderer.domElement;
    el.addEventListener('pointermove', this._onMove);
    el.addEventListener('pointerleave', this._onLeave);
    el.addEventListener('pointerdown', this._onDown);
    el.addEventListener('pointerup', this._onUp);

    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(host);
    this.io = new IntersectionObserver((es) => { this.visible = es[0]?.isIntersecting ?? true; });
    this.io.observe(host);
    this._vis = () => { this.visible = !document.hidden; };
    document.addEventListener('visibilitychange', this._vis);
    this.resize();
    this.loop = this.loop.bind(this);
    this.raf = requestAnimationFrame(this.loop);
  }

  // ------------------------------------------------------------------ veri
  /** data: {orch: {status, label}, tasks: [{key,title,agent,status,deps,tokens}], color: (agent)=>{l,r,t,css} } */
  setData(data) {
    this.color = data.color;
    const tasks = data.tasks;
    // yerleşim imzası: yalnızca görev kümesi/bağımlılık değişince yeniden kur
    const sig = JSON.stringify(tasks.map((t) => [t.key, t.agent, t.deps]));
    if (sig !== this.sig) { this.sig = sig; this.rebuild(tasks, data); }
    for (const t of tasks) this.updateNode(this.nodes.get(t.key), t);
    this.updateNode(this.nodes.get('__orch__'), { key: '__orch__', status: data.orch.status, title: data.orch.label, tokens: data.orch.tokens || 0, agent: null });
    this.updateEdges();
  }

  layout(tasks) {
    const depth = new Map();
    const byKey = new Map(tasks.map((t) => [t.key, t]));
    const dep = (k, seen = new Set()) => {
      if (depth.has(k)) return depth.get(k);
      if (seen.has(k)) return 1;
      seen.add(k);
      const t = byKey.get(k);
      const d = !t || !t.deps.length ? 1 : 1 + Math.max(...t.deps.map((x) => dep(x, seen)));
      depth.set(k, d);
      return d;
    };
    tasks.forEach((t) => dep(t.key));
    const layers = new Map();
    for (const t of tasks) { const d = depth.get(t.key); if (!layers.has(d)) layers.set(d, []); layers.get(d).push(t.key); }
    const maxLayer = Math.max(0, ...layers.keys());
    const maxRows = Math.max(1, ...[...layers.values()].map((a) => a.length));
    const pos = new Map();
    pos.set('__orch__', new THREE.Vector3());
    const total = maxLayer * LAYER_GAP;
    for (const [d, keys] of layers) {
      keys.forEach((k, i) => {
        const v = (i - (keys.length - 1) / 2) * ROW_GAP;
        pos.set(k, new THREE.Vector3().addScaledVector(FLOW, d * LAYER_GAP - total / 2).addScaledVector(ACROSS, v));
      });
    }
    pos.get('__orch__').addScaledVector(FLOW, -total / 2);
    return { pos, maxLayer, maxRows };
  }

  rebuild(tasks) {
    for (const n of this.nodes.values()) this.disposeNode(n);
    for (const e of this.edges) this.disposeEdge(e);
    this.nodes.clear();
    this.edges = [];
    this.labels.replaceChildren();
    const { pos, maxLayer, maxRows } = this.layout(tasks);
    this.extent = { w: (maxLayer + 1) * LAYER_GAP + 3, h: Math.max(2, maxRows) * ROW_GAP * 0.7 + 3.5 };
    const orch = this.makeNode('__orch__', pos.get('__orch__'), 1.7, PRIMARY, 'Orkestratör');
    this.nodes.set('__orch__', orch);
    const nodeOf = (k) => this.nodes.get(k);
    tasks.forEach((t, i) => {
      const n = this.makeNode(t.key, pos.get(t.key), 1.25, null, t.title);
      n.phase = i * 0.9;
      this.nodes.set(t.key, n);
    });
    for (const t of tasks) {
      const from = t.deps.length ? t.deps : ['__orch__'];
      for (const d of from) this.edges.push(this.makeEdge(nodeOf(d), nodeOf(t.key)));
    }
    this.fit();
  }

  makeNode(key, position, size, fixedColors, title) {
    const g = new THREE.Group();
    g.position.copy(position);
    const geo = new THREE.RoundedBoxGeometry(size, size, size, 4, size * 0.13);
    // BoxGeometry yüz sırası: +x, -x, +y, -y, +z, -z. İzometrik bakışta +x sağ, +z sol, +y üst görünür.
    const mats = ['r', 'l', 't', 'l', 'l', 'l'].map(() => new THREE.MeshBasicMaterial({ color: 0xffffff }));
    const cube = new THREE.Mesh(geo, mats);
    cube.position.y = size / 2 - 0.62 + 0.1;
    cube.userData.key = key;
    g.add(cube);
    const edgesGeo = new THREE.EdgesGeometry(new THREE.BoxGeometry(size, size, size));
    const outline = new THREE.LineSegments(edgesGeo, new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.0 }));
    outline.position.copy(cube.position);
    outline.scale.setScalar(1.12);
    g.add(outline);
    // zemin eşlik karesi (görseldeki baklava çerçeve)
    const padSize = size * 1.55;
    const pad = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.PlaneGeometry(padSize, padSize)),
      new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.55 }));
    pad.rotation.x = -Math.PI / 2;
    pad.position.y = -0.6;
    g.add(pad);
    const glow = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.glowTex, color: 0xffffff, transparent: true, opacity: 0.0, blending: THREE.AdditiveBlending, depthWrite: false }));
    glow.scale.setScalar(size * 3.2);
    glow.position.set(0, cube.position.y - 0.2, 0);
    g.add(glow);
    const shadow = new THREE.Mesh(new THREE.CircleGeometry(size * 0.75, 32),
      new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.28, depthWrite: false }));
    shadow.rotation.x = -Math.PI / 2;
    shadow.position.y = -0.61;
    g.add(shadow);
    const badge = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.okTex, transparent: true, opacity: 0, depthTest: false }));
    badge.scale.setScalar(0.62);
    badge.position.set(size * 0.55, cube.position.y + size * 0.78, 0);
    badge.renderOrder = 10;
    g.add(badge);
    this.world.add(g);

    const label = document.createElement('div');
    label.className = 's-label';
    label.innerHTML = '<i class="s-dot"></i><span class="s-title"></span><span class="s-sub"></span>';
    this.labels.append(label);
    label.addEventListener('click', () => { this.select(key); this.opts.onSelect?.(key); });
    return {
      key, group: g, cube, mats, outline, pad, glow, shadow, badge, label, size, base: new THREE.Vector3().copy(position),
      title, fixed: fixedColors, status: 'pending', lit: 0, litTarget: 0, popT: 9, shake: 0, phase: 0, tokens: 0,
      colors: { l: new THREE.Color(NEUTRAL.l), r: new THREE.Color(NEUTRAL.r), t: new THREE.Color(NEUTRAL.t) },
      agentCss: '#9090A7', hoverT: 0, selT: 0,
    };
  }

  makeEdge(a, b) {
    const p0 = a.group.position.clone().addScaledVector(FLOW, a.size * 0.5 + 0.35).setY(0.15);
    const p1 = b.group.position.clone().addScaledVector(FLOW, -b.size * 0.5 - 0.35).setY(0.15);
    const mid = p0.clone().add(p1).multiplyScalar(0.5);
    mid.y = 0.15 + Math.min(2.4, 0.8 + p0.distanceTo(p1) * 0.22);
    const curve = new THREE.QuadraticBezierCurve3(p0, mid, p1);
    const pts = curve.getPoints(40);
    const geo = new THREE.BufferGeometry().setFromPoints(pts);
    const line = new THREE.Line(geo, new THREE.LineBasicMaterial({ color: 0x4d4f72, transparent: true, opacity: 0.8 }));
    this.world.add(line);
    return { from: a, to: b, curve, line, active: false, spawn: Math.random(), color: new THREE.Color(0x4d4f72) };
  }

  disposeNode(n) {
    this.world.remove(n.group);
    n.group.traverse((o) => {
      o.geometry?.dispose();
      if (Array.isArray(o.material)) o.material.forEach((m) => m.dispose()); else o.material?.dispose();
    });
    n.label.remove();
  }

  disposeEdge(e) { this.world.remove(e.line); e.line.geometry.dispose(); e.line.material.dispose(); }

  // ------------------------------------------------------------------ durum
  updateNode(n, t) {
    if (!n) return;
    const prev = n.status;
    n.status = t.status;
    n.title = t.title || n.title;
    if (n.key !== '__orch__') {
      const c = this.color(t.agent);
      n.target = { l: new THREE.Color(c.l), r: new THREE.Color(c.r), t: new THREE.Color(c.t) };
      n.agentCss = c.css;
    } else {
      n.target = { l: new THREE.Color(PRIMARY.l), r: new THREE.Color(PRIMARY.r), t: new THREE.Color(PRIMARY.t) };
      n.agentCss = PRIMARY.r;
    }
    const s = t.status;
    if (s === 'failed') n.target = { l: new THREE.Color(RED.l), r: new THREE.Color(RED.r), t: new THREE.Color(RED.t) };
    n.litTarget = { pending: 0, skipped: 0.1, cancelled: 0.1, running: 1, done: 1, partial: 1, failed: 1, draft: 0.15, idle: 0.35 }[s] ?? 1;
    if (n.key === '__orch__') n.litTarget = s === 'draft' ? 0.3 : 1;
    if (prev !== s) {
      if (s === 'done' && prev === 'running') { n.popT = 0; this.ringBurst(n, GREEN); }
      if (s === 'failed') { n.shake = 1; this.ringBurst(n, RED.r); }
      if (s === 'running') n.popT = 0.5;
      const showBadge = s === 'done' || s === 'failed';
      n.badge.material.map = s === 'failed' ? this.errTex : this.okTex;
      n.badge.material.needsUpdate = true;
      n.badgeTarget = showBadge ? 1 : 0;
    }
    if (n.badgeTarget === undefined) n.badgeTarget = (s === 'done' || s === 'failed') ? 1 : 0;
    // token artışı: küpten yükselen parçacıklar + "+N"
    if (typeof t.tokens === 'number') {
      const diff = t.tokens - n.tokens;
      if (diff > 0 && n.tokens > 0 || (diff > 0 && n.seenTokens)) this.tokenBurst(n, diff);
      n.tokens = t.tokens;
      n.seenTokens = true;
    }
    const sub = n.label.querySelector('.s-sub');
    n.label.querySelector('.s-title').textContent = n.key === '__orch__' ? (n.title || 'Orkestratör') : n.title;
    sub.textContent = n.key === '__orch__' ? '' : (t.agent || 'genel ajan');
    n.label.querySelector('.s-dot').style.background = n.agentCss;
    n.label.dataset.status = s;
    n.label.classList.toggle('orch', n.key === '__orch__');
  }

  updateEdges() {
    for (const e of this.edges) {
      const to = e.to.status;
      e.active = to === 'running';
      const done = e.from.status === 'done' && (to === 'done' || to === 'running');
      const col = e.active ? new THREE.Color(e.to.agentCss) : done ? new THREE.Color(GREEN) : new THREE.Color(0x4d4f72);
      e.color.copy(col);
      e.line.material.color.copy(col);
      e.line.material.opacity = e.active ? 1 : done ? 0.75 : 0.5;
    }
  }

  ringBurst(n, css) {
    const ring = new THREE.Mesh(new THREE.RingGeometry(0.5, 0.58, 48), new THREE.MeshBasicMaterial({ color: css, transparent: true, opacity: 0.9, side: THREE.DoubleSide, depthWrite: false }));
    ring.rotation.x = -Math.PI / 2;
    ring.position.copy(n.group.position).setY(-0.58);
    this.world.add(ring);
    this.particles.push({ kind: 'ring', obj: ring, age: 0, life: 0.9 });
  }

  tokenBurst(n, amount) {
    if (this.reduced) return;
    const count = Math.min(7, 2 + Math.round(Math.log10(amount + 1) * 1.6));
    for (let i = 0; i < count; i++) {
      const s = 0.1 + Math.random() * 0.08;
      const m = new THREE.Mesh(new THREE.BoxGeometry(s, s, s), new THREE.MeshBasicMaterial({ color: new THREE.Color(n.agentCss).lerp(new THREE.Color('#ffffff'), 0.35), transparent: true, opacity: 1 }));
      m.position.copy(n.group.position).add(new THREE.Vector3((Math.random() - 0.5) * n.size * 0.7, n.size * 0.9, (Math.random() - 0.5) * n.size * 0.7));
      this.world.add(m);
      this.particles.push({ kind: 'cube', obj: m, age: 0, life: 1.4 + Math.random() * 0.6, vy: 1.2 + Math.random() * 1.1, vx: (Math.random() - 0.5) * 0.7, spin: (Math.random() - 0.5) * 6 });
    }
    // "+N" yüzen etiket (HTML)
    const el = document.createElement('div');
    el.className = 's-float';
    el.textContent = '+' + (amount >= 1000 ? (amount / 1000).toFixed(1) + 'k' : amount);
    el.style.color = n.agentCss;
    this.labels.append(el);
    this.floaters = this.floaters || [];
    this.floaters.push({ el, node: n, age: 0 });
  }

  select(key) {
    this.selected = key;
  }

  // ------------------------------------------------------------------ görüntü
  fit() {
    if (!this.extent) return;
    const w = this.host.clientWidth || 800, h = this.host.clientHeight || 400;
    const aspect = w / h;
    const viewH = 10;
    this.camera.left = -viewH * aspect / 2; this.camera.right = viewH * aspect / 2;
    this.camera.top = viewH / 2; this.camera.bottom = -viewH / 2;
    const zx = (viewH * aspect) / (this.extent.w * 0.74 + 2.5);
    const zy = viewH / (this.extent.h + 1.5);
    this.camera.zoom = Math.max(0.45, Math.min(1.5, Math.min(zx, zy)));
    this.camera.updateProjectionMatrix();
  }

  resetView() {
    this.camera.position.set(12, 15, 12);
    this.controls.target.set(0, 0, 0);
    this.controls.update();
    this.fit();
  }

  resize() {
    const w = this.host.clientWidth, h = this.host.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.renderer.domElement.style.width = '100%';
    this.renderer.domElement.style.height = '100%';
    this.fit();
  }

  pick() {
    this.ray.setFromCamera(this.pointer, this.camera);
    const cubes = [...this.nodes.values()].map((n) => n.cube);
    const hit = this.ray.intersectObjects(cubes, false)[0];
    return hit ? hit.object.userData.key : null;
  }

  loop() {
    this.raf = requestAnimationFrame(this.loop);
    if (this.disposed) return;
    const now = performance.now();
    const dt = Math.min((now - this.last) / 1000, 0.05);
    this.last = now;
    if (!this.visible) return;
    this.t += dt;
    this.animate(dt);
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
    this.placeLabels();
  }

  animate(dt) {
    const t = this.t;
    const calm = this.reduced;
    // sahneye hafif sallanma: kullanıcı sürüklemiyorsa
    if (!calm && !this.interacting) this.world.rotation.y = Math.sin(t * 0.25) * 0.05;
    // üzerine gelinen küp
    const hoverKey = this.pointerInside && !this.interacting ? this.pick() : null;
    if (hoverKey !== this.hover) { this.hover = hoverKey; this.renderer.domElement.style.cursor = hoverKey ? 'pointer' : 'grab'; }
    const tmp = new THREE.Color();
    for (const n of this.nodes.values()) {
      n.lit = lerp(n.lit, n.litTarget, 1 - Math.exp(-dt * 6));
      n.hoverT = lerp(n.hoverT, this.hover === n.key ? 1 : 0, 1 - Math.exp(-dt * 12));
      n.selT = lerp(n.selT, this.selected === n.key ? 1 : 0, 1 - Math.exp(-dt * 10));
      const neutral = { l: NEUTRAL.l, r: NEUTRAL.r, t: NEUTRAL.t };
      const face = (k) => mixColor(tmp, new THREE.Color(neutral[k]), n.target[k], n.lit).clone();
      const l = face('l'), r = face('r'), top = face('t');
      n.mats[0].color.copy(r); n.mats[1].color.copy(l); n.mats[2].color.copy(top);
      n.mats[3].color.copy(l); n.mats[4].color.copy(l); n.mats[5].color.copy(l);
      // yüz renklerinin parlaklığı: bekleyen daha sönük
      const dim = n.status === 'skipped' || n.status === 'cancelled' ? 0.55 : 1;
      for (const m of n.mats) m.color.multiplyScalar(dim);
      const running = n.status === 'running' || (n.key === '__orch__' && n.status === 'running');
      let y = 0, sc = 1;
      if (running && !calm) { y = Math.sin(t * 3 + n.phase) * 0.13 + 0.12; sc = 1 + Math.sin(t * 3 + n.phase) * 0.025; }
      else if (!calm) y = Math.sin(t * 1.2 + n.phase) * 0.03;
      if (n.popT < 1) { n.popT += dt * 2.2; const p = Math.min(n.popT, 1); sc *= 1 + Math.sin(p * Math.PI) * 0.22; y += Math.sin(p * Math.PI) * 0.35; }
      sc *= 1 + n.hoverT * 0.07 + n.selT * 0.04;
      y += n.hoverT * 0.12;
      let sx = 0;
      if (n.shake > 0) { n.shake = Math.max(0, n.shake - dt * 1.6); sx = Math.sin(t * 50) * 0.08 * n.shake; }
      n.cube.position.y = n.size / 2 - 0.52 + y;
      n.cube.position.x = sx;
      n.cube.scale.setScalar(sc);
      n.outline.position.copy(n.cube.position);
      n.outline.scale.setScalar(1.12 * sc);
      n.outline.material.color.copy(n.target.t);
      n.outline.material.opacity = n.selT * 0.95 + n.hoverT * 0.4;
      n.pad.material.color.copy(running ? n.target.t : n.target.r);
      n.pad.material.opacity = (running ? 0.75 + Math.sin(t * 4 + n.phase) * 0.2 : 0.22 + n.lit * 0.3) + n.selT * 0.3;
      n.pad.scale.setScalar(1 + (running && !calm ? Math.sin(t * 3 + n.phase) * 0.04 : 0) + n.selT * 0.1);
      n.glow.material.color.copy(n.target.r);
      n.glow.material.opacity = (running ? 0.55 + Math.sin(t * 3 + n.phase) * 0.18 : n.status === 'done' ? 0.18 : 0.06) * n.lit + n.selT * 0.25;
      n.glow.position.y = n.cube.position.y - 0.25;
      n.shadow.scale.setScalar(1 - y * 0.35);
      n.shadow.material.opacity = (this.light ? 0.13 : 0.3) - y * 0.1;
      const bt = n.badgeTarget ?? 0;
      n.badge.material.opacity = lerp(n.badge.material.opacity, bt, 1 - Math.exp(-dt * 8));
      n.badge.position.y = n.cube.position.y + n.size * 0.78 + Math.sin(t * 2 + n.phase) * 0.03;
    }
    // yaylar ve akan paketler
    for (const e of this.edges) {
      if (e.active && !calm) {
        e.spawn -= dt;
        if (e.spawn <= 0) { e.spawn = 0.55; this.spawnPacket(e); }
      }
    }
    for (let i = this.packets.length - 1; i >= 0; i--) {
      const p = this.packets[i];
      p.u += dt * 0.55;
      if (p.u >= 1) { this.world.remove(p.obj); p.obj.geometry.dispose(); p.obj.material.dispose(); this.packets.splice(i, 1); continue; }
      p.obj.position.copy(p.edge.curve.getPoint(ease(p.u) * 0.9 + p.u * 0.1));
      p.obj.rotation.y += dt * 4; p.obj.rotation.x += dt * 3;
      p.obj.material.opacity = Math.min(1, p.u * 6) * Math.min(1, (1 - p.u) * 6);
    }
    for (let i = this.particles.length - 1; i >= 0; i--) {
      const p = this.particles[i];
      p.age += dt;
      const k = p.age / p.life;
      if (k >= 1) { this.world.remove(p.obj); p.obj.geometry.dispose(); p.obj.material.dispose(); this.particles.splice(i, 1); continue; }
      if (p.kind === 'ring') {
        const s = 1 + ease(k) * 4.2; p.obj.scale.setScalar(s); p.obj.material.opacity = (1 - k) * 0.85;
      } else {
        p.obj.position.y += p.vy * dt; p.obj.position.x += p.vx * dt; p.vy *= 1 - dt * 0.9;
        p.obj.rotation.x += p.spin * dt; p.obj.rotation.y += p.spin * dt;
        p.obj.material.opacity = 1 - k * k;
      }
    }
  }

  spawnPacket(edge) {
    const m = new THREE.Mesh(new THREE.BoxGeometry(0.17, 0.17, 0.17), new THREE.MeshBasicMaterial({ color: edge.to.target.t, transparent: true, opacity: 0 }));
    this.world.add(m);
    this.packets.push({ obj: m, edge, u: 0 });
  }

  placeLabels() {
    const w = this.host.clientWidth, h = this.host.clientHeight;
    const v = new THREE.Vector3();
    for (const n of this.nodes.values()) {
      v.copy(n.cube.position).applyMatrix4(n.group.matrixWorld);
      v.y += n.size * 0.5 + 0.15;
      const world = this.world.matrixWorld;
      v.set(n.group.position.x, n.cube.position.y + n.size * 0.5 + 0.35, n.group.position.z).applyMatrix4(world);
      v.project(this.camera);
      const x = (v.x * 0.5 + 0.5) * w, y = (-v.y * 0.5 + 0.5) * h;
      n.label.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -100%)`;
      n.label.classList.toggle('hover', this.hover === n.key);
      n.label.classList.toggle('sel', this.selected === n.key);
    }
    if (this.floaters) {
      for (let i = this.floaters.length - 1; i >= 0; i--) {
        const f = this.floaters[i];
        f.age += 1 / 60;
        if (f.age > 1.6) { f.el.remove(); this.floaters.splice(i, 1); continue; }
        v.set(f.node.group.position.x, f.node.cube.position.y + f.node.size * 0.5 + 0.9, f.node.group.position.z).applyMatrix4(this.world.matrixWorld).project(this.camera);
        const x = (v.x * 0.5 + 0.5) * w, y = (-v.y * 0.5 + 0.5) * h - f.age * 34;
        f.el.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -100%)`;
        f.el.style.opacity = String(Math.max(0, 1 - f.age / 1.6));
      }
    }
  }

  dispose() {
    this.disposed = true;
    cancelAnimationFrame(this.raf);
    this.ro.disconnect();
    this.io.disconnect();
    this.themeObs?.disconnect();
    document.removeEventListener('visibilitychange', this._vis);
    const el = this.renderer.domElement;
    el.removeEventListener('pointermove', this._onMove);
    el.removeEventListener('pointerleave', this._onLeave);
    el.removeEventListener('pointerdown', this._onDown);
    el.removeEventListener('pointerup', this._onUp);
    for (const n of this.nodes.values()) this.disposeNode(n);
    for (const e of this.edges) this.disposeEdge(e);
    for (const p of [...this.particles, ...this.packets]) { p.obj.geometry.dispose(); p.obj.material.dispose(); }
    this.controls.dispose();
    this.glowTex.dispose(); this.okTex.dispose(); this.errTex.dispose();
    this.renderer.dispose();
    this.renderer.forceContextLoss?.();
    el.remove();
    this.labels.remove();
  }
}
