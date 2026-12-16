// Projeler: liste, yeni proje ve proje detayı (3B akış sahnesi, görev panosu, zaman çizelgesi, ajanlar, rapor).
// app.js bu modülü yükler ve initProjects ile ortak yardımcıları verir.
import { Stage, webglAvailable } from '/static/stage3d.js';

let A = null; // {h, rpc, call, toast, dialog, fmtDur, fmtClock, S, MODES, approvalCard, mdBlock, $}
export function initProjects(api) { A = api; }

// ------------------------------------------------------------------ renkler ve etiketler
const PAL = {
  teal: { l: '#01CEDD', r: '#74E0E6', t: '#A9EFF3' }, purple: { l: '#6700CD', r: '#AA5DD9', t: '#DEA5E8' },
  orange: { l: '#FD8901', r: '#FDAC41', t: '#FACD76' }, yellow: { l: '#FFCC00', r: '#FEDD49', t: '#FEEE71' },
  green: { l: '#04C272', r: '#39DA8A', t: '#57EBA3' }, blue: { l: '#0063F8', r: '#5A8EEE', t: '#9FBEF8' },
  light: { l: '#EAEBEF', r: '#F2F2F4', t: '#FAFAFC' }, primary: { l: '#3568D4', r: '#3D7BFA', t: '#6798FF' },
};
const AGENT_ORDER = ['teal', 'purple', 'orange', 'yellow', 'green', 'blue'];
const TASK_LABEL = { pending: 'Bekliyor', running: 'Çalışıyor', done: 'Tamamlandı', failed: 'Hata', skipped: 'Atlandı', cancelled: 'İptal' };
const PROJ_LABEL = { draft: 'Taslak', running: 'Çalışıyor', done: 'Tamamlandı', partial: 'Kısmen', failed: 'Başarısız', cancelled: 'İptal edildi' };
const GENERIC = 'genel ajan';

function agentPalette(tasks) {
  const map = new Map();
  let i = 0;
  for (const t of tasks) {
    const k = t.agent || '';
    if (!map.has(k)) map.set(k, k ? { fx: AGENT_ORDER[i++ % AGENT_ORDER.length] } : { fx: 'light' });
  }
  return (agent) => {
    const e = map.get(agent || '') || { fx: 'light' };
    const c = PAL[e.fx];
    return { ...c, css: c.r, fx: e.fx };
  };
}

const fmtTok = (n) => (n == null ? '-' : n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 10000 ? `${(n / 1000).toFixed(1)}k` : n >= 1000 ? `${(n / 1000).toFixed(2)}k` : String(n));
const clock = (sec) => { sec = Math.max(0, Math.round(sec)); const m = Math.floor(sec / 60), s = sec % 60; return m >= 60 ? `${Math.floor(m / 60)}sa ${m % 60}dk` : `${m}:${String(s).padStart(2, '0')}`; };

function cubeIcon(fx, cls = '') {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('class', `cube-ico fx-${fx} ${cls}`);
  const use = document.createElementNS(ns, 'use');
  use.setAttribute('href', '#cube');
  svg.append(use);
  return svg;
}

function statusChip(kind, status, labels) {
  return A.h('span', { class: `pj-chip s-${status}` }, A.h('i'), labels[status] || status);
}

// sayıyı eski değerinden yenisine akıtır (token sayacı)
function countTo(el, value, fmt = (v) => String(Math.round(v))) {
  const from = el._v ?? 0;
  el._v = value;
  cancelAnimationFrame(el._raf);
  if (from === value || window.matchMedia('(prefers-reduced-motion: reduce)').matches) { el.textContent = fmt(value); return; }
  const t0 = performance.now(), dur = 700;
  const step = (now) => {
    const k = Math.min(1, (now - t0) / dur);
    el.textContent = fmt(from + (value - from) * (1 - Math.pow(1 - k, 3)));
    if (k < 1) el._raf = requestAnimationFrame(step);
  };
  el._raf = requestAnimationFrame(step);
}

function sparkline(series, running) {
  const W = 220, H = 48;
  const pts = (series || []).map((p) => [p[0], p[1] + p[2]]);
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  svg.setAttribute('class', 'spark');
  svg.setAttribute('preserveAspectRatio', 'none');
  if (pts.length < 2) { svg.innerHTML = `<line x1="0" y1="${H - 2}" x2="${W}" y2="${H - 2}" class="spark-base"/>`; return svg; }
  const t0 = pts[0][0], t1 = pts[pts.length - 1][0] || t0 + 1, max = Math.max(1, pts[pts.length - 1][1]);
  const X = (t) => ((t - t0) / Math.max(0.001, t1 - t0)) * (W - 6) + 2;
  const Y = (v) => H - 4 - (v / max) * (H - 10);
  let d = `M ${X(pts[0][0]).toFixed(1)} ${Y(pts[0][1]).toFixed(1)}`;
  for (const [t, v] of pts.slice(1)) d += ` L ${X(t).toFixed(1)} ${Y(v).toFixed(1)}`;
  const last = pts[pts.length - 1];
  svg.innerHTML = `<defs><linearGradient id="sg${Math.random().toString(36).slice(2, 7)}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3D7BFA" stop-opacity=".45"/><stop offset="1" stop-color="#3D7BFA" stop-opacity="0"/></linearGradient></defs>`;
  const gid = svg.querySelector('linearGradient').id;
  svg.innerHTML += `<path d="${d} L ${X(last[0]).toFixed(1)} ${H} L ${X(pts[0][0]).toFixed(1)} ${H} Z" fill="url(#${gid})"/>`
    + `<path d="${d}" class="spark-line"/>`
    + (running ? `<circle cx="${X(last[0]).toFixed(1)}" cy="${Y(last[1]).toFixed(1)}" r="3.2" class="spark-dot"/>` : '');
  return svg;
}

function ring(pct, label) {
  const R = 22, C = 2 * Math.PI * R;
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 56 56');
  svg.setAttribute('class', 'ring');
  svg.innerHTML = `<circle cx="28" cy="28" r="${R}" class="ring-bg"/><circle cx="28" cy="28" r="${R}" class="ring-fg" stroke-dasharray="${C.toFixed(1)}" stroke-dashoffset="${(C * (1 - pct)).toFixed(1)}" transform="rotate(-90 28 28)"/><text x="28" y="32" text-anchor="middle" class="ring-t">${label}</text>`;
  return svg;
}

// ------------------------------------------------------------------ yaşam döngüsü
let current = null; // açık sayfa: {kind, dispose, refreshSoon}

export function onProjectEvent(pid) {
  if (!current) return;
  if (current.kind === 'detail' && current.pid === pid) current.refreshSoon();
  else if (current.kind === 'list') current.refreshSoon();
}

function mount(page) {
  current?.dispose();
  current = page;
  A.S.page = {
    sid: null,
    dispose: () => { if (current === page) { page.dispose(); current = null; } },
    renderApprovals: () => page.renderApprovals?.(),
  };
}

function debounce(fn, ms) { let t = null; return () => { clearTimeout(t); t = setTimeout(fn, ms); }; }

// ------------------------------------------------------------------ liste
export async function viewProjects() {
  const { h, rpc, call, S } = A;
  const root = h('div', { class: 'page pj-page' });
  const grid = h('div', { class: 'pj-grid' });
  let items = [];
  const page = {
    kind: 'list',
    dispose() { clearInterval(tick); },
    refreshSoon: debounce(() => load(), 250),
  };
  const tick = setInterval(() => { if (document.hidden) return; for (const c of grid.querySelectorAll('[data-live-start]')) c.querySelector('.pj-elapsed').textContent = clock(Date.now() / 1000 - Number(c.dataset.liveStart)); }, 1000);
  mount(page);
  root.append(
    h('div', { class: 'pj-head' },
      h('div', {}, h('h2', {}, 'Projeler'),
        h('p', { class: 'sub' }, 'Bir orkestratör işi görevlere böler, alt ajanlar paralel çalışır. Akışı ve token kullanımını canlı izle.')),
      h('button', { class: 'btn primary', onclick: () => newProjectDialog() }, '+ Yeni proje')),
    grid);
  A.$('#main').replaceChildren(root);

  async function load() {
    const rows = await call(() => rpc('projects', 'list'));
    if (!rows) return;
    items = rows;
    draw();
  }

  function draw() {
    if (!items.length) {
      grid.replaceChildren(h('div', { class: 'pj-empty' },
        h('div', { class: 'pj-empty-cubes' }, ...['primary', 'teal', 'purple'].map((fx, i) => cubeIcon(fx, `e${i}`))),
        h('h3', {}, 'Henüz proje yok'),
        h('p', { class: 'muted' }, 'Hedefi ve kullanılacak ajanları yaz; orkestratör görevleri planlar ve dağıtır.'),
        h('button', { class: 'btn primary', onclick: () => newProjectDialog() }, '+ Yeni proje')));
      return;
    }
    grid.replaceChildren(...items.map((p, i) => projectCard(p, i)));
  }

  function projectCard(p, i) {
    const pct = p.tasks_total ? p.tasks_done / p.tasks_total : 0;
    const tot = (p.tokens_in || 0) + (p.tokens_out || 0);
    const cubes = (p.used_agents || []).slice(0, 5);
    const pal = agentPalette((p.used_agents || []).map((a) => ({ agent: a === 'genel' ? '' : a })));
    const card = h('a', { class: `pj-card s-${p.status}`, href: `#/project/${p.id}`, style: `--i:${i}` },
      h('div', { class: 'pj-card-top' },
        h('div', { class: 'pj-card-cubes' }, p.status === 'running' ? cubeIcon('primary', 'bob') : cubeIcon('primary'),
          ...cubes.map((a, k) => cubeIcon(pal(a === 'genel' ? '' : a).fx, `mini m${k}${p.status === 'running' ? ' bob' : ''}`))),
        statusChip('p', p.status, PROJ_LABEL)),
      h('h3', { class: 'pj-card-title' }, p.name),
      h('p', { class: 'pj-card-prompt' }, p.prompt),
      h('div', { class: 'pj-bar' }, h('i', { style: `width:${Math.round(pct * 100)}%` })),
      h('div', { class: 'pj-card-meta' },
        h('span', {}, `${p.tasks_done}/${p.tasks_total} görev`),
        p.tasks_running ? h('span', { class: 'live' }, `${p.tasks_running} çalışıyor`) : null,
        p.tasks_failed ? h('span', { class: 'bad' }, `${p.tasks_failed} sorunlu`) : null,
        h('span', { class: 'tok' }, `${fmtTok(tot)} token`),
        p.started_at ? h('span', { class: 'pj-elapsed' }, clock((p.finished_at || Date.now() / 1000) - p.started_at)) : null));
    if (p.status === 'running' && p.started_at) card.dataset.liveStart = p.started_at;
    return card;
  }

  async function newProjectDialog() {
    const profiles = (await call(() => rpc('subagents', 'list')))?.agents || [];
    const fields = [
      { name: 'name', label: 'Proje adı', required: true, placeholder: 'örn. Q4 satış raporu' },
      { name: 'prompt', label: 'İstem: ne yapılacak, hangi ajanlar çağrılacak, akış nasıl olsun', type: 'textarea', rows: 7, required: true,
        placeholder: 'Örn: data/satis.csv dosyasını analiz et. Önce "veri-analisti" ajanı özet çıkarsın; paralel olarak "grafik-uzmani" görselleri hazırlasın. Sonra "rapor-yazari" her ikisini birleştirip docx rapor yazsın.' },
      { name: 'mode', label: 'İzin modu (görev ajanları için)', type: 'select', value: 'auto',
        options: [['auto', 'Tam yetki (ajanlar araçları doğrudan çalıştırır)'], ['ask', 'Sor (onay kartları proje sayfasında çıkar)'], ['read-only', 'Salt okunur (dosya yazılamaz)']] },
      { name: 'max_parallel', label: 'Aynı anda en fazla kaç ajan', type: 'number', value: 3 },
    ];
    if (A.S.me.models?.length > 1) {
      fields.splice(2, 0, { name: 'model', label: 'Model (boş: varsayılan)', type: 'select', value: '',
        options: [['', `varsayılan (${A.S.me.default_model || '-'})`], ...A.S.me.models.map((m) => [m.ref || m, m.ref || m])] });
    }
    for (const p of profiles) fields.push({ name: `agent:${p.name}`, type: 'checkbox', label: `${p.name} — ${p.description}`.slice(0, 110), value: false });
    const hint = profiles.length
      ? h('p', { class: 'muted pj-hint' }, 'Aşağıdan seçtiğin alt ajanlar kullanılabilir olur; hiçbirini seçmezsen tanımlı tüm ajanlar ve genel ajan kullanılabilir.')
      : h('p', { class: 'muted pj-hint' }, 'Tanımlı alt ajan yok: görevler genel amaçlı ajanlarla çalışır. "Alt ajanlar" sayfasından uzman ajan tanımlayabilirsin.');
    const v = await A.dialog('Yeni proje', fields, 'Oluştur ve başlat', null, hint);
    if (!v) return;
    const agents = profiles.filter((p) => v[`agent:${p.name}`]).map((p) => p.name);
    const created = await call(() => rpc('projects', 'create', {
      name: v.name, prompt: v.prompt, mode: v.mode, model: v.model || '', max_parallel: Number(v.max_parallel) || 3,
      agents: agents.length ? agents : null, start: true,
    }));
    if (created) location.hash = `#/project/${created.id}`;
  }

  await load();
}

// ------------------------------------------------------------------ detay
export async function viewProject(pid) {
  const { h, rpc, call, S } = A;
  const root = h('div', { class: 'page pj-page pj-detail' });
  const state = { data: null, selected: null, tab: 'board', offset: 0, stage: null, pal: null };
  const page = {
    kind: 'detail', pid,
    dispose() { clearInterval(tick); state.stage?.dispose(); },
    refreshSoon: debounce(() => load(), 160),
    renderApprovals: () => drawSide(),
  };
  mount(page);
  A.$('#main').replaceChildren(root);
  setTimeout(() => root.classList.add('settled'), 900);   // ilk giriş animasyonundan sonra yeniden çizimler animasyonsuz

  const el = {
    head: h('div', { class: 'pj-head' }),
    kpis: h('div', { class: 'pj-kpis' }),
    stageWrap: h('div', { class: 'pj-stage-wrap' }),
    side: h('div', { class: 'pj-side' }),
    tabs: h('div', { class: 'pj-tabs' }),
    body: h('div', { class: 'pj-tabbody' }),
  };
  el.stageHost = h('div', { class: 'pj-stage' });
  el.legend = h('div', { class: 'pj-legend' });
  el.stageWrap.append(el.stageHost, el.legend,
    h('div', { class: 'pj-stage-tools' },
      h('button', { class: 'icon-chip', title: 'Görünümü sıfırla', onclick: () => state.stage?.resetView() }, '⟲')),
    h('div', { class: 'pj-stage-hint' }, 'Sürükle: döndür · Tekerlek: yakınlaştır · Küpe tıkla: ayrıntı'));
  root.append(el.head, el.kpis, h('div', { class: 'pj-main' }, el.stageWrap, el.side), el.tabs, el.body);

  const tick = setInterval(() => { if (!document.hidden) drawLive(); }, 1000);

  async function load() {
    const d = await call(() => rpc('projects', 'get', { project_id: pid }));
    if (!d) { location.hash = '#/projects'; return; }
    state.offset = (d.now || Date.now() / 1000) - Date.now() / 1000;
    state.data = d;
    update();
  }

  const nowS = () => Date.now() / 1000 + state.offset;

  function update() {
    const d = state.data;
    state.pal = agentPalette(d.tasks);
    drawHead();
    drawKpis();
    drawStage();
    drawSide();
    drawTabs();
    drawBody();
  }

  // ---- üst başlık
  function drawHead() {
    const p = state.data.project;
    const running = p.status === 'running';
    const startable = ['draft', 'failed', 'cancelled', 'partial'].includes(p.status);
    el.head.replaceChildren(
      h('div', { class: 'pj-title' },
        h('a', { class: 'pj-back', href: '#/projects' }, '← Projeler'),
        h('div', { class: 'pj-title-row' }, cubeIcon('primary', running ? 'bob big' : 'big'), h('h2', {}, p.name), statusChip('p', p.status, PROJ_LABEL))),
      h('div', { class: 'pj-actions' },
        startable ? h('button', { class: 'btn primary', onclick: async () => { if (await call(() => rpc('projects', 'start', { project_id: pid }), 'Başlatıldı')) load(); } }, p.status === 'draft' ? 'Başlat' : 'Yeniden başlat') : null,
        running ? h('button', { class: 'btn danger', onclick: async () => { await call(() => rpc('projects', 'cancel', { project_id: pid }), 'Durduruldu'); load(); } }, 'Durdur') : null,
        h('button', { class: 'btn', onclick: async () => {
          if (!confirm('Proje, görevleri ve oturumları silinsin mi?')) return;
          if (await call(() => rpc('projects', 'delete', { project_id: pid }), 'Silindi')) location.hash = '#/projects';
        } }, 'Sil')));
  }

  // ---- KPI şeridi
  function agentTokens() {
    const d = state.data, byAgent = new Map();
    let used = 0;
    for (const t of d.tasks) {
      const k = t.agent || GENERIC, v = (t.tokens_in || 0) + (t.tokens_out || 0);
      byAgent.set(k, (byAgent.get(k) || 0) + v);
      used += v;
    }
    const total = (d.project.tokens_in || 0) + (d.project.tokens_out || 0);
    return { byAgent, orch: Math.max(0, total - used), total };
  }

  function drawKpis() {
    const d = state.data, p = d.project;
    const total = (p.tokens_in || 0) + (p.tokens_out || 0);
    const running = d.tasks.filter((t) => t.status === 'running');
    const done = d.tasks.filter((t) => t.status === 'done').length;
    const pending = d.tasks.filter((t) => t.status === 'pending').length;
    const { byAgent, orch } = agentTokens();
    // token kartı: yeniden çizim yerine sayaç korunur
    let tokCard = el.kpis.querySelector('.kpi-tok');
    const build = !tokCard;
    if (build) {
      tokCard = h('div', { class: 'kpi kpi-tok fx-primary' },
        h('div', { class: 'kpi-label' }, 'Token kullanımı'),
        h('div', { class: 'kpi-big' }, h('span', { class: 'tok-total' }, '0')),
        h('div', { class: 'kpi-sub tok-sub' }), h('div', { class: 'spark-wrap' }), h('div', { class: 'tok-dist' }));
    }
    countTo(tokCard.querySelector('.tok-total'), total, (v) => fmtTok(Math.round(v)));
    tokCard.querySelector('.tok-sub').textContent = `girdi ${fmtTok(p.tokens_in || 0)} · çıktı ${fmtTok(p.tokens_out || 0)}`;
    tokCard.querySelector('.spark-wrap').replaceChildren(sparkline(d.series, p.status === 'running'));
    const dist = tokCard.querySelector('.tok-dist');
    dist.replaceChildren(
      ...(orch > 0 ? [h('i', { class: 'seg', style: `flex:${orch};background:${PAL.primary.r}`, title: `Orkestratör: ${fmtTok(orch)}` })] : []),
      ...[...byAgent].filter(([, v]) => v > 0).map(([a, v]) => h('i', { class: 'seg', style: `flex:${v};background:${state.pal(a === GENERIC ? '' : a).r}`, title: `${a}: ${fmtTok(v)}` })));

    const cards = [
      tokCard,
      h('div', { class: 'kpi fx-teal' }, h('div', { class: 'kpi-label' }, 'Aktif ajan'),
        h('div', { class: 'kpi-big' }, String(running.length), h('small', {}, ` / ${p.max_parallel} paralel`)),
        h('div', { class: 'kpi-cubes' }, ...running.slice(0, 8).map((t) => cubeIcon(state.pal(t.agent).fx, 'bob mini')),
          p.status === 'running' && !running.length ? h('span', { class: 'kpi-sub' }, 'orkestratör planlıyor…') : null)),
      h('div', { class: 'kpi fx-green kpi-ring' }, h('div', {},
        h('div', { class: 'kpi-label' }, 'Görevler'),
        h('div', { class: 'kpi-big' }, `${done}`, h('small', {}, ` / ${d.tasks.length}`)),
        h('div', { class: 'kpi-sub' }, `${running.length} çalışıyor · ${pending} bekliyor`)),
        ring(d.tasks.length ? done / d.tasks.length : 0, d.tasks.length ? `${Math.round((done / d.tasks.length) * 100)}%` : '–')),
      h('div', { class: 'kpi fx-orange' }, h('div', { class: 'kpi-label' }, 'Süre'),
        h('div', { class: 'kpi-big kpi-elapsed' }, '–'),
        h('div', { class: 'kpi-sub kpi-rate' }, '')),
    ];
    el.kpis.replaceChildren(...cards);
    drawLive();
  }

  function drawLive() {
    const d = state.data;
    if (!d) return;
    const p = d.project;
    const e = el.kpis.querySelector('.kpi-elapsed');
    if (e) e.textContent = p.started_at ? clock((p.finished_at || nowS()) - p.started_at) : '–';
    const r = el.kpis.querySelector('.kpi-rate');
    if (r) {
      const s = d.series || [];
      if (p.status === 'running' && s.length > 1) {
        const last = s[s.length - 1], ref = s.findLast((x) => last[0] - x[0] >= 20) || s[0];
        const dt = Math.max(1, last[0] - ref[0]);
        const idle = nowS() - last[0];
        r.textContent = `${Math.round(((last[1] + last[2]) - (ref[1] + ref[2])) / dt)} token/sn${idle > 20 ? ' · boşta' : ''}`;
      } else r.textContent = p.started_at ? `başladı ${A.fmtClock(p.started_at)}` : '';
    }
    const tl = el.body.querySelector('.tl-live');
    if (tl) tl.textContent = clock(nowS() - (p.started_at || nowS()));
  }

  // ---- 3B sahne
  function drawStage() {
    const d = state.data, p = d.project;
    if (!state.stage && !state.stageFailed) {
      if (!webglAvailable()) {
        state.stageFailed = true;
        el.stageHost.append(h('div', { class: 'pj-nogl' }, h('b', {}, '3B görünüm kullanılamıyor'), h('span', {}, 'Tarayıcıda WebGL kapalı. Görev panosu ve zaman çizelgesi çalışmaya devam eder.')));
      } else {
        try {
          state.stage = new Stage(el.stageHost, { onSelect: (key) => { state.selected = key === '__orch__' ? null : key; drawSide(); drawBody(); } });
        } catch (e) {
          state.stageFailed = true;
          el.stageHost.append(h('div', { class: 'pj-nogl' }, h('b', {}, '3B görünüm başlatılamadı'), h('span', {}, String(e.message || e))));
        }
      }
    }
    const orchStatus = p.status === 'running' ? (d.tasks.some((t) => t.status === 'running') ? 'idle' : 'running') : p.status === 'draft' ? 'draft' : p.status === 'done' ? 'done' : p.status === 'failed' ? 'failed' : p.status === 'partial' ? 'partial' : 'cancelled';
    const orchTok = Math.max(0, ((p.tokens_in || 0) + (p.tokens_out || 0)) - d.tasks.reduce((s, t) => s + (t.tokens_in || 0) + (t.tokens_out || 0), 0));
    state.stage?.setData({
      orch: { status: orchStatus, label: 'Orkestratör', tokens: orchTok },
      color: state.pal,
      tasks: d.tasks.map((t) => ({ key: t.key, title: t.title, agent: t.agent, status: t.status, deps: t.depends_on || [], tokens: (t.tokens_in || 0) + (t.tokens_out || 0) })),
    });
    state.stage?.select(state.selected);
    const seen = new Map();
    for (const t of d.tasks) seen.set(t.agent || '', state.pal(t.agent));
    el.legend.replaceChildren(
      h('span', { class: 'lg' }, cubeIcon('primary', 'tiny'), 'Orkestratör'),
      ...[...seen].map(([a, c]) => h('span', { class: 'lg' }, cubeIcon(c.fx, 'tiny'), a || GENERIC)),
      ...(d.tasks.length ? [] : [h('span', { class: 'lg muted' }, p.status === 'running' ? 'Orkestratör görevleri planlıyor…' : 'Henüz görev yok')]));
    el.stageWrap.classList.toggle('no-tasks', !d.tasks.length);
  }

  // ---- yan panel
  function drawSide() {
    const d = state.data;
    if (!d) return;
    const p = d.project;
    const t = state.selected ? d.tasks.find((x) => x.key === state.selected) : null;
    const approvals = (S.approvals || []).filter((a) => a.root_session_id === p.orchestrator_sid || a.session_id === p.orchestrator_sid);
    const nodes = [];
    for (const a of approvals) nodes.push(A.approvalCard(a, false));
    if (t) {
      const c = state.pal(t.agent);
      const dur = t.started_at ? clock((t.finished_at || nowS()) - t.started_at) : '–';
      nodes.push(h('div', { class: `pj-detail-card fx-${c.fx}`, style: `--ac:${c.r}` },
        h('div', { class: 'pj-dc-top' }, h('span', { class: 'key' }, t.key), statusChip('t', t.status, TASK_LABEL),
          h('button', { class: 'icon-chip', title: 'Seçimi kaldır', onclick: () => { state.selected = null; drawStage(); drawSide(); drawBody(); } }, '✕')),
        h('h3', {}, t.title),
        h('div', { class: 'pj-agent-chip' }, cubeIcon(c.fx, 'tiny'), t.agent || GENERIC),
        h('p', { class: 'pj-desc' }, t.description),
        (t.depends_on || []).length ? h('div', { class: 'pj-deps' }, h('span', { class: 'muted' }, 'Bağımlı: '),
          ...t.depends_on.map((k) => h('a', { class: 'chip', onclick: () => { state.selected = k; drawStage(); drawSide(); drawBody(); } }, k))) : null,
        h('div', { class: 'pj-stats' },
          h('div', {}, h('b', {}, fmtTok(t.tokens_in)), h('span', {}, 'girdi')),
          h('div', {}, h('b', {}, fmtTok(t.tokens_out)), h('span', {}, 'çıktı')),
          h('div', {}, h('b', {}, dur), h('span', {}, 'süre'))),
        t.error ? h('div', { class: 'pj-error' }, t.error) : null,
        t.result ? h('div', { class: 'pj-result' }, A.mdBlock(t.result, t.session_id || '', 'assistant-text')) : null,
        t.result_truncated ? h('a', { onclick: async () => {
          const full = await call(() => rpc('projects', 'task', { project_id: pid, key: t.key }));
          if (full) { t.result = full.result; t.result_truncated = 0; drawSide(); }
        } }, `Tamamını göster (${t.result_truncated} karakter)`) : null,
        t.session_id ? h('a', { class: 'btn small', href: `#/s/${t.session_id}` }, 'Ajan oturumunu aç') : null));
    } else {
      nodes.push(h('div', { class: 'pj-detail-card fx-primary', style: '--ac:#3D7BFA' },
        h('div', { class: 'pj-dc-top' }, h('span', { class: 'key' }, 'orkestratör'), statusChip('p', p.status, PROJ_LABEL)),
        h('h3', {}, 'Proje istemi'),
        h('p', { class: 'pj-desc pj-prompt' }, p.prompt),
        h('div', { class: 'pj-stats' },
          h('div', {}, h('b', {}, p.mode === 'auto' ? 'Tam' : p.mode === 'ask' ? 'Sor' : 'Okur'), h('span', {}, 'izin modu')),
          h('div', {}, h('b', {}, String(p.max_parallel)), h('span', {}, 'paralel')),
          h('div', {}, h('b', {}, String(d.tasks.length)), h('span', {}, 'görev'))),
        p.error ? h('div', { class: 'pj-error' }, p.error) : null,
        p.orchestrator_sid ? h('a', { class: 'btn small', href: `#/s/${p.orchestrator_sid}` }, 'Orkestratör oturumunu aç') : null));
    }
    if (p.status === 'running') {
      const ta = h('textarea', { rows: 2, placeholder: 'Orkestratöre not gönder (bir sonraki adımda dikkate alır)…' });
      ta.addEventListener('keydown', async (e) => {
        if (e.key !== 'Enter' || e.shiftKey) return;
        e.preventDefault();
        const text = ta.value.trim();
        if (!text) return;
        ta.value = '';
        await call(() => rpc('projects', 'message', { project_id: pid, text }), 'Not gönderildi');
      });
      nodes.push(h('div', { class: 'pj-steer' }, ta));
    }
    el.side.replaceChildren(...nodes);
  }

  // ---- sekmeler
  const TABS = [['board', 'Görev panosu'], ['flow', 'Akış'], ['agents', 'Ajanlar'], ['report', 'Rapor']];
  function drawTabs() {
    el.tabs.replaceChildren(...TABS.map(([k, label]) => h('button', {
      class: 'pj-tab' + (state.tab === k ? ' active' : ''), onclick: () => { state.tab = k; drawTabs(); drawBody(); },
    }, label, k === 'board' ? h('span', { class: 'cnt' }, String(state.data.tasks.length)) : null,
    k === 'flow' ? h('span', { class: 'cnt' }, String(state.data.events.length)) : null)));
  }

  function drawBody() {
    const f = { board: drawBoard, flow: drawFlow, agents: drawAgents, report: drawReport }[state.tab];
    const keep = el.body.querySelector('.tl')?.scrollTop;
    el.body.replaceChildren(f());
    drawLive();
    const tl = el.body.querySelector('.tl');
    if (tl) tl.scrollTop = keep ?? tl.scrollHeight;
  }

  function taskCard(t) {
    const c = state.pal(t.agent);
    const tot = (t.tokens_in || 0) + (t.tokens_out || 0);
    const inPct = tot ? Math.round(((t.tokens_in || 0) / tot) * 100) : 0;
    return h('div', { class: `tk s-${t.status}${state.selected === t.key ? ' sel' : ''}`, style: `--ac:${c.r};--ac-l:${c.l}`,
      onclick: () => { state.selected = t.key; drawStage(); drawSide(); drawBody(); } },
    h('div', { class: 'tk-top' }, h('span', { class: 'key' }, t.key), t.status === 'running' ? h('span', { class: 'tk-live' }, h('i'), h('i'), h('i')) : null),
    h('div', { class: 'tk-title' }, t.title),
    h('div', { class: 'tk-meta' }, h('span', { class: 'tk-agent' }, cubeIcon(c.fx, 'tiny'), t.agent || GENERIC),
      (t.depends_on || []).length ? h('span', { class: 'muted' }, `⤷ ${t.depends_on.length}`) : null),
    tot ? h('div', { class: 'tk-tok', title: `girdi ${t.tokens_in} · çıktı ${t.tokens_out}` },
      h('div', { class: 'tk-bar' }, h('i', { style: `width:${inPct}%` })), h('span', {}, `${fmtTok(tot)} token`)) : null,
    t.started_at ? h('div', { class: 'tk-dur muted' }, clock((t.finished_at || nowS()) - t.started_at)) : null);
  }

  function drawBoard() {
    const d = state.data;
    const cols = [
      ['pending', 'Bekliyor', ['pending']], ['running', 'Çalışıyor', ['running']],
      ['done', 'Tamamlandı', ['done']], ['bad', 'Sorunlu', ['failed', 'skipped', 'cancelled']],
    ];
    if (!d.tasks.length) return h('div', { class: 'pj-placeholder' }, d.project.status === 'running' ? 'Orkestratör görevleri planlıyor…' : 'Bu projede henüz görev yok.');
    return h('div', { class: 'board' }, ...cols.map(([k, label, sts]) => {
      const list = d.tasks.filter((t) => sts.includes(t.status));
      return h('div', { class: `pj-lane pj-lane-${k}` },
        h('div', { class: 'pj-lane-head' }, h('i'), label, h('span', { class: 'cnt' }, String(list.length))),
        h('div', { class: 'pj-lane-body' }, ...list.map(taskCard), list.length ? null : h('div', { class: 'pj-lane-empty' }, '—')));
    }));
  }

  const EV = {
    project: { fx: 'primary', text: (e) => ({ created: 'Proje oluşturuldu', started: 'Proje başladı', done: 'Proje tamamlandı', partial: 'Proje kısmen tamamlandı', failed: `Proje başarısız${e.data.error ? ': ' + e.data.error : ''}`, cancelled: 'Proje durduruldu' }[e.data.op] || e.data.op) },
    plan: { fx: 'blue', text: (e) => `Plan: ${e.data.tasks.length} görev eklendi (${e.data.tasks.map((t) => t.key).join(', ')})` },
    task_start: { fx: null, text: (e) => `${e.task_key} başladı${e.data.agent ? ` · ${e.data.agent}` : ''}` },
    task_done: { fx: 'green', text: (e) => `${e.task_key} tamamlandı` },
    task_failed: { fx: 'red', text: (e) => `${e.task_key} hata verdi${e.data.error ? ': ' + e.data.error : ''}` },
    task_skipped: { fx: 'dark', text: (e) => `${e.task_key} atlandı (bağımlı görev tamamlanamadı)` },
  };

  function drawFlow() {
    const d = state.data;
    const t0 = d.project.started_at || (d.events[0]?.ts ?? 0);
    const items = d.events.map((e) => {
      if (e.kind === 'note') {
        const user = e.data.who === 'user';
        return h('div', { class: `tl-note ${user ? 'user' : 'orch'}` }, h('div', { class: 'who' }, user ? 'Sen' : 'Orkestratör', h('time', {}, `+${clock(e.ts - t0)}`)), h('div', { class: 'txt' }, e.data.text));
      }
      const spec = EV[e.kind] || { fx: 'dark', text: () => e.kind };
      const task = e.task_key ? d.tasks.find((t) => t.key === e.task_key) : null;
      const fx = spec.fx || state.pal(task?.agent).fx;
      return h('div', { class: `tl-item k-${e.kind}`, onclick: () => { if (task) { state.selected = task.key; drawStage(); drawSide(); drawBody(); } } },
        cubeIcon(fx, 'tiny'), h('span', { class: 'txt' }, spec.text(e)), h('time', {}, `+${clock(e.ts - t0)}`));
    });
    if (d.project.status === 'running') items.push(h('div', { class: 'tl-item live' }, h('i', { class: 'pulse' }), h('span', { class: 'txt' }, 'Süreç devam ediyor'), h('time', { class: 'tl-live' }, '')));
    if (!items.length) return h('div', { class: 'pj-placeholder' }, 'Henüz olay yok.');
    return h('div', { class: 'tl' }, ...items);
  }

  function drawAgents() {
    const d = state.data, p = d.project;
    const { byAgent, orch } = agentTokens();
    const groups = new Map();
    for (const t of d.tasks) { const k = t.agent || ''; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(t); }
    const cards = [];
    const orchRunning = p.status === 'running' && !d.tasks.some((t) => t.status === 'running');
    cards.push(h('div', { class: 'ag fx-primary' + (orchRunning ? ' working' : '') },
      h('div', { class: 'ag-top' }, cubeIcon('primary', orchRunning ? 'bob big' : 'big'), h('div', {}, h('b', {}, 'Orkestratör'), h('div', { class: 'muted' }, 'planlar, dağıtır, birleştirir'))),
      h('div', { class: 'ag-stats' }, h('div', {}, h('b', {}, fmtTok(orch)), h('span', {}, 'token')), h('div', {}, h('b', {}, String(d.tasks.length)), h('span', {}, 'görev dağıttı')))));
    for (const [name, list] of groups) {
      const c = state.pal(name);
      const working = list.some((t) => t.status === 'running');
      cards.push(h('div', { class: `ag fx-${c.fx}` + (working ? ' working' : '') },
        h('div', { class: 'ag-top' }, cubeIcon(c.fx, working ? 'bob big' : 'big'),
          h('div', {}, h('b', {}, name || GENERIC), h('div', { class: 'muted' }, (d.profiles.find((x) => x.name === name)?.description) || 'genel amaçlı ajan'))),
        h('div', { class: 'ag-stats' },
          h('div', {}, h('b', {}, `${list.filter((t) => t.status === 'done').length}/${list.length}`), h('span', {}, 'görev')),
          h('div', {}, h('b', {}, fmtTok(byAgent.get(name || GENERIC) || 0)), h('span', {}, 'token')),
          h('div', {}, h('b', {}, working ? 'çalışıyor' : 'boşta'), h('span', {}, 'durum'))),
        h('div', { class: 'ag-tasks' }, ...list.map((t) => h('a', { class: `chip s-${t.status}`, title: t.title, onclick: () => { state.selected = t.key; drawStage(); drawSide(); drawBody(); } }, t.key)))));
    }
    const unused = d.profiles.filter((x) => !groups.has(x.name) && (!p.agents || p.agents.includes(x.name)));
    for (const u of unused) {
      cards.push(h('div', { class: 'ag idle' }, h('div', { class: 'ag-top' }, cubeIcon('dark', 'big'), h('div', {}, h('b', {}, u.name), h('div', { class: 'muted' }, u.description))),
        h('div', { class: 'muted ag-note' }, 'bu projede kullanılmadı')));
    }
    return h('div', { class: 'ag-grid' }, ...cards);
  }

  function drawReport() {
    const p = state.data.project;
    if (!p.summary) {
      return h('div', { class: 'pj-placeholder' }, p.status === 'running' ? 'Orkestratör sonuçları birleştirince rapor burada görünür.' : 'Rapor yok.');
    }
    return h('div', { class: 'pj-report' }, A.mdBlock(p.summary, p.orchestrator_sid || '', 'assistant-text'));
  }

  await load();
}
