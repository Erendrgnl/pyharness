// PyHarness web arayüzü — derleme adımı ve dış bağımlılık yok.
// Sunucu ile iletişim: POST /api/rpc/{ns}/{method} ve /ws (canlı olaylar).

// ================================================================== yardımcılar
import { renderMarkdown, enhance, fileCard } from '/static/viewers.js';
import { initProjects, viewProjects, viewProject, onProjectEvent } from '/static/projects.js';
import { lang, setLang, t } from '/static/i18n.js';
import { initPages, viewSubagents, viewSchedules, refreshScheduleTable, viewMcp, viewSkills, viewModels } from '/static/pages.js';

const $ = (sel, el = document) => el.querySelector(sel);

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else if (k === 'html') el.innerHTML = v; // sadece kaçışlanmış içerik için
    else if (k in el && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// Tarih/saat biçimi tarayıcının yerel ayarından bağımsızdır: GG.AA.YYYY SS:DD, 24 saat (AM/PM yok)
const p2 = (n) => String(n).padStart(2, '0');
const fmtTime = (t) => { if (!t) return '-'; const d = new Date(t * 1000); return `${p2(d.getDate())}.${p2(d.getMonth() + 1)}.${d.getFullYear()} ${p2(d.getHours())}:${p2(d.getMinutes())}`; };
const fmtClock = (t) => { if (!t) return '-'; const d = new Date(t * 1000); return `${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`; };
// "31.12.2026 14:30" (ayraç . / -; saat 24'lük) → saniye cinsinden zaman; geçersizse null. Tarayıcının saatine göre yorumlanır.
function parseDateTime(text) {
  const m = String(text || '').trim().match(/^(\d{1,2})[./-](\d{1,2})[./-](\d{4})\s+(\d{1,2}):(\d{2})$/);
  if (!m) return null;
  const [d, mo, y, h, mi] = m.slice(1).map(Number);
  const dt = new Date(y, mo - 1, d, h, mi, 0);
  if (dt.getFullYear() !== y || dt.getMonth() !== mo - 1 || dt.getDate() !== d || h > 23 || mi > 59) return null;   // 31.02 gibi taşmaları ele
  return dt.getTime() / 1000;
}
const MODES = { auto: 'Tam yetki', ask: 'Sor', 'read-only': 'Salt okunur' };
const EFFORTS = { '': 'Akıl yürütme: varsayılan', none: 'Akıl yürütme: yok', minimal: 'Akıl yürütme: minimal', low: 'Akıl yürütme: düşük', medium: 'Akıl yürütme: orta', high: 'Akıl yürütme: yüksek', xhigh: 'Akıl yürütme: çok yüksek', max: 'Akıl yürütme: azami' };
const SOURCES = { api: 'API', schedule: 'zamanlanmış görev', parent: 'üst ajan', hook: 'kanca' };

function fmtBytes(n) {
  return n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
}

// Kalıcı klasör izinleri (zamanlanmış görev, alt ajan profili): okuma ve yazma olarak iki liste, her satıra bir yol
const PATH_HELP = 'Her satıra bir klasör (mutlak yol ya da çalışma dizinine göre). Altındaki tüm klasörler dahildir; burada ve çalışma dizininde olmayan hiçbir yere erişilemez.';
const pathLines = (entries, write) => (entries || []).filter((e) => !!e.write === write).map((e) => e.path).join('\n');
function pathEntries(readText, writeText) {
  const lines = (t) => String(t || '').split('\n').map((x) => x.trim()).filter(Boolean);
  return [...lines(readText).map((path) => ({ path, write: false })), ...lines(writeText).map((path) => ({ path, write: true }))];
}
const pathSummary = (entries) => (entries || []).map((e) => `${e.write ? 'yaz' : 'oku'}: ${e.path}`).join('\n');
const pathCell = (entries) => (entries || []).length ? (entries || []).map((e) => h('span', { class: 'clip', title: `${e.write ? 'yazma' : 'okuma'}: ${e.path}` }, `${e.write ? 'yaz' : 'oku'}: ${e.path}`)) : ['yalnızca çalışma dizini'];

function fmtDur(sec) {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return '-';
  if (sec < 1) return `${Math.round(sec * 1000)} ms`;
  if (sec < 60) return `${sec.toFixed(1)} sn`;
  return `${Math.floor(sec / 60)} dk ${Math.round(sec % 60)} sn`;
}
const fmtNum = (n) => (n === null || n === undefined ? '-' : n >= 10000 ? `${(n / 1000).toFixed(1)}k` : String(n));

// Markdown: marked + DOMPurify; kod/mermaid/medya zenginleştirmesi viewers.js içinde.
// Akış sırasında (live) yalnızca HTML üretilir; tamamlanan mesajda enhance() ile renklendirilir.
function mdBlock(text, sid, cls = 'assistant-text') {
  const box = h('div', { class: cls, html: renderMarkdown(text, sid) });
  enhance(box, sid);
  return box;
}

function pretty(jsonText) {
  try { return JSON.stringify(typeof jsonText === 'string' ? JSON.parse(jsonText || '{}') : jsonText, null, 2); } catch { return String(jsonText); }
}

function toast(message, isError = false) {
  const t = $('#toast');
  t.textContent = message;
  t.className = 'toast' + (isError ? ' err' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add('hidden'), isError ? 6000 : 2500);
}

// Basit form diyaloğu: alanlar → değerler (iptalde null)
function dialog(title, fields, submit = 'Kaydet', extra = null, after = null) {
  const dlg = $('#dialog');
  const form = $('#dialog-form');
  form.replaceChildren(h('h3', {}, title));
  if (extra) form.append(extra);
  for (const f of fields) {
    let input;
    if (f.type === 'select') {
      input = h('select', { name: f.name }, ...f.options.map(([v, l]) => h('option', { value: v, selected: v === f.value }, l)));
    } else if (f.type === 'textarea') {
      input = h('textarea', { name: f.name, rows: f.rows || 4 }, f.value || '');
    } else if (f.type === 'checkbox') {
      form.append(h('label', { class: 'row' }, h('input', { type: 'checkbox', name: f.name, checked: !!f.value }), ' ', f.label));
      continue;
    } else {
      input = h('input', { name: f.name, type: f.type || 'text', value: f.value ?? '', required: f.required, placeholder: f.placeholder || '' });
    }
    form.append(h('label', {}, f.label, input));
  }
  if (after) form.append(after);
  form.append(h('div', { class: 'row end' },
    h('button', { class: 'btn', value: 'cancel', formnovalidate: true }, submit ? 'Vazgeç' : 'Kapat'),
    submit ? h('button', { class: 'btn primary', value: 'ok' }, submit) : null));
  dlg.returnValue = '';
  dlg.showModal();
  return new Promise((resolve) => {
    dlg.onclose = () => {
      if (dlg.returnValue !== 'ok') return resolve(null);
      const data = Object.fromEntries(new FormData(form).entries());
      for (const f of fields) if (f.type === 'checkbox') data[f.name] = data[f.name] === 'on';
      resolve(data);
    };
  });
}

// ================================================================== API
class ApiError extends Error {}

async function rpc(ns, method, args = {}) {
  const r = await fetch(`/api/rpc/${ns}/${method}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Harness': '1' },
    body: JSON.stringify({ args }),
    credentials: 'same-origin',
  });
  let data = {};
  try { data = await r.json(); } catch { /* boş yanıt */ }
  if (r.status === 401) { showLogin(); throw new ApiError('oturum açılmamış'); }
  if (!data.ok) throw new ApiError(data.error?.message || `HTTP ${r.status}`);
  return data.result;
}

async function call(fn, okMessage) {
  try {
    const r = await fn();
    if (okMessage) toast(okMessage);
    return r;
  } catch (e) {
    toast(e.message, true);
    return undefined;
  }
}

// ================================================================== durum
const S = {
  me: null,
  sessions: [],
  approvals: [],
  route: { view: 'home' },
  page: null, // açık sohbet sayfası (ChatPage)
  views: new Set(), // canlı olay alan görünümler (ChatView, TrajectoryView)
  ws: null,
};

// ================================================================== tema (koyu / açık)
// Dil seçici: gösterilen kod, geçilecek dildir (TR ↔ EN)
for (const b of document.querySelectorAll('#lang-toggle, #lang-toggle-login')) {
  b.textContent = lang === 'tr' ? 'EN' : 'TR';
  b.title = lang === 'tr' ? 'English' : 'Türkçe';
  b.addEventListener('click', () => setLang(lang === 'tr' ? 'en' : 'tr'));
}
$('#theme-toggle')?.addEventListener('click', () => {
  const next = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', next);
  try { localStorage.setItem('ph.theme', next); } catch { /* yok */ }
});

// ================================================================== giriş
function showLogin() {
  $('#app').classList.add('hidden');
  $('#login').classList.remove('hidden');
  if (S.ws) { S.ws.onclose = null; S.ws.close(); S.ws = null; }
}

$('#login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const r = await fetch('/auth/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: fd.get('username'), password: fd.get('password') }),
  });
  const data = await r.json().catch(() => ({}));
  if (!data.ok) { $('#login-error').textContent = data.error?.message || 'giriş başarısız'; return; }
  $('#login-error').textContent = '';
  e.target.reset();
  boot();
});

$('#logout').addEventListener('click', async () => {
  await fetch('/auth/logout', { method: 'POST' });
  showLogin();
});

$('#change-password').addEventListener('click', async () => {
  const v = await dialog('Parola değiştir', [
    { name: 'current', label: 'Mevcut parola', type: 'password', required: true },
    { name: 'new', label: 'Yeni parola (en az 8 karakter)', type: 'password', required: true },
  ]);
  if (v) call(() => rpc('users', 'password', v), 'Parola güncellendi');
});

// ================================================================== açılış
async function boot() {
  try {
    S.me = await rpc('me', 'get');
  } catch { return; }
  $('#login').classList.add('hidden');
  $('#app').classList.remove('hidden');
  $('#me-name').textContent = `${S.me.user.username}${S.me.user.role === 'admin' ? ` (${t('yönetici')})` : ''}`;
  $('#me-avatar').textContent = (S.me.user.username || '?').slice(0, 1).toUpperCase();
  const f = S.me.features;
  $('#nav-projects').classList.toggle('hidden', !f.projects);
  $('#nav-schedules').classList.toggle('hidden', !f.scheduler);
  $('#nav-subagents').classList.toggle('hidden', !f.subagents);
  $('#nav-mcp').classList.toggle('hidden', !f.mcp);
  $('#nav-skills').classList.toggle('hidden', !f.skills);
  $('#nav-plugins').classList.toggle('hidden', !f.plugins);
  $('#nav-models').classList.toggle('hidden', !f.models);
  $('#nav-users').classList.toggle('hidden', S.me.user.role !== 'admin');
  connectWs();
  await Promise.all([loadSessions(), loadApprovals()]);
  route();
}

async function loadSessions() {
  S.sessions = await rpc('sessions', 'list');
  renderSessionList();
}

async function loadApprovals() {
  S.approvals = await rpc('approvals', 'list');
  S.page?.renderApprovals();
}

function deleteBtn(s) {
  const b = h('button', { class: 'sess-del', type: 'button', title: 'Oturumu sil', 'aria-label': 'Oturumu sil' });
  b.innerHTML = '<svg viewBox="0 0 24 24"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 002 2h6a2 2 0 002-2l1-12M9 7V4h6v3"/></svg>';
  b.addEventListener('click', async (e) => {
    e.preventDefault(); e.stopPropagation();
    const v = await dialog('Oturum silinsin mi?', [], 'Sil', h('p', {}, `"${s.title || '(başlıksız)'}" günlüğü ve alt ajan oturumlarıyla birlikte kalıcı olarak silinecek.`));
    if (!v) return;
    if (await call(() => rpc('sessions', 'delete', { session_id: s.id }), 'Silindi')) {
      const wasActive = S.route.view === 'chat' && S.page?.sid === s.id;
      if (wasActive && S.page) S.page.heroEl = null;   // zaten siliniyor, dispose tekrar silmesin
      await loadSessions();
      if (wasActive) location.hash = '#/';
    }
  });
  return b;
}

let sessionListKey = '';
function renderSessionList() {
  const active = S.route.view === 'chat' ? S.page?.sid : null;
  const key = JSON.stringify([active, S.sessions.map((s) => [s.id, s.title, s.status, s.origin])]);
  if (key === sessionListKey) return; // değişiklik yoksa DOM'a dokunma
  sessionListKey = key;
  const list = $('#session-list');
  list.replaceChildren(...S.sessions.map((s) => h('a', {
    class: 'session-item' + (active === s.id ? ' active' : ''), href: `#/s/${s.id}`, title: s.title || '',
  },
  h('span', { class: 'dot' + (s.status === 'running' ? ' running' : '') }),
  h('span', { class: 'title' }, s.title || '(başlıksız)'),
  s.profile ? h('span', { class: 'badge' }, s.profile) : null,
  s.origin !== 'web' ? h('span', { class: 'badge' }, { api: 'API', schedule: 'görev' }[s.origin] || s.origin) : null,
  deleteBtn(s))));
  if (!S.sessions.length) list.append(h('div', { class: 'muted', style: 'padding:6px 8px' }, 'Henüz oturum yok'));
}

// Profilsiz yeni oturum kaydedilmez: karşılama ekranı açılır, oturum ilk mesajla birlikte oluşur.
$('#new-session').addEventListener('click', () => {
  if (location.hash.replace(/^#\/?/, '') === '') route(); else location.hash = '#/';
});

async function newSession(profile = null) {
  const meta = await call(() => rpc('sessions', 'create', profile ? { profile } : {}));
  if (!meta) return;
  await loadSessions();
  location.hash = `#/s/${meta.id}`;
}

// ================================================================== yönlendirme
window.addEventListener('hashchange', route);

function route() {
  const hash = location.hash.replace(/^#\/?/, '');
  const [view, arg] = hash.split('/');
  S.route = { view: view === 's' ? 'chat' : (view || 'home'), arg };
  const navView = S.route.view === 'project' ? 'projects' : S.route.view === 'decide' ? 'models' : S.route.view;
  document.querySelectorAll('#side-nav a').forEach((a) => a.classList.toggle('active', a.dataset.view === navView));
  document.body.classList.toggle('hero-on', S.route.view === 'home' || (S.route.view === 'chat' && !!S.page?.heroEl));
  if (!(S.route.view === 'chat' && S.page?.sid === arg)) { S.page?.dispose(); S.page = null; }
  const views = { chat: () => openChat(arg), projects: viewProjects, project: () => viewProject(arg), schedules: viewSchedules, subagents: viewSubagents, mcp: viewMcp, skills: viewSkills, plugins: viewPlugins, models: viewModels, decide: viewModels, users: viewUsers, home: viewHome };
  (views[S.route.view] || viewHome)();
  renderSessionList();
}

document.querySelectorAll('#side-nav a').forEach((a) => { a.title = a.textContent.trim(); a.setAttribute('aria-label', a.title); });
document.querySelectorAll('#side-nav a').forEach((a) => a.addEventListener('click', () => { location.hash = `#/${a.dataset.view}`; }));

// Animasyonlu karşılama sahnesi: ana sayfada ve her yeni (boş) oturumda kullanılır.
// opts: { model, mode, onModel(v), onMode(v), onSubmit(text) -> Promise<bool> (false: gönderilemedi) }
function buildHero(opts) {
  const name = S.me.user.username;
  const hr = new Date().getHours();
  const greet = hr < 5 ? 'İyi geceler' : hr < 12 ? 'Günaydın' : hr < 18 ? 'İyi günler' : 'İyi akşamlar';
  const svgNs = 'http://www.w3.org/2000/svg';
  const cubeSvg = () => { const s = document.createElementNS(svgNs, 'svg'); s.setAttribute('aria-hidden', 'true'); s.innerHTML = '<use href="#cube"/>'; return s; };

  // ---- gönderme ----
  let busy = false;
  const ta = h('textarea', { rows: 2, placeholder: '', 'aria-label': 'Görev' });
  const send = h('button', { class: 'hero-send', type: 'button', title: 'Gönder', 'aria-label': 'Gönder' });
  send.innerHTML = '<svg viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></svg>';
  const sync = () => {
    send.classList.toggle('ready', !!ta.value.trim() && !busy);
    ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, 240) + 'px';
  };
  const submit = async () => {
    const text = ta.value.trim();
    if (!text || busy) return;
    busy = true; send.classList.add('busy'); sync();
    const ok = await opts.onSubmit(text);
    if (ok === false) { busy = false; send.classList.remove('busy'); sync(); }
  };
  ta.addEventListener('input', sync);
  ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } });
  send.addEventListener('click', submit);

  // ---- küp sahnesi ----
  const sats = [['teal', 150, 34, 0, 28], ['purple', 128, 28, -4.7, 24], ['orange', 168, 38, -9.3, 31], ['green', 140, 26, -14, 26], ['yellow', 158, 30, -18.6, 29], ['red', 120, 24, -23, 25]];
  const orbit = h('div', { class: 'orbit', 'aria-hidden': 'true' }, ...sats.map(([c, r, s, ph, sp]) =>
    h('div', { class: 'ring', style: `--ph:${ph}s;--sp:${sp}s;--r:${r}px;--s:${s}px` }, h('div', { class: 'sat fx-' + c, style: `--r:${r}px;--s:${s}px;--sp:${sp}s;--ph:${ph}s` }, cubeSvg()))));
  const plat = h('div', { class: 'hero-plat', 'aria-hidden': 'true' });
  plat.innerHTML = '<svg viewBox="0 0 200 100" width="200" height="100"><path d="M100 4 196 50 100 96 4 50Z"/><path class="p2" d="M100 20 160 50 100 80 40 50Z"/><path class="p3" d="M100 4 196 50 100 96 4 50Z"/></svg>';
  const main = h('div', { class: 'hero-main', title: 'PyHarness' }, cubeSvg());
  const stage = h('div', { class: 'hero-stage reveal', style: '--i:0', 'aria-hidden': 'true' },
    h('div', { class: 'hero-glow' }), plat, h('div', { class: 'orbit-track' }), orbit, main);

  // ---- özellik kartları (kenar çubuğundaki küp simgeleri yeniden kullanılır) ----
  const f = S.me.features;
  const features = [
    ['projects', 'Projeler', 'Orkestratör işi bölsün, ajanlar paralel çalışsın', 'fx-primary', f.projects],
    ['subagents', 'Alt ajanlar', 'Kendi talimat ve araçlarıyla uzman profiller', 'fx-teal', f.subagents],
    ['schedules', 'Zamanlanmış görevler', 'Cron ya da tek seferlik otomatik çalıştır', 'fx-green', f.scheduler],
    ['mcp', 'MCP sunucuları', 'Ajanına dış araçlar ve veri kaynakları bağla', 'fx-purple', f.mcp],
    ['skills', 'Skill\'ler', 'Yeniden kullanılabilir bilgi ve iş akışları', 'fx-yellow', f.skills],
    ['plugins', 'Eklentiler', 'Sistemi canlı aç, kapat, genişlet', 'fx-blue', f.plugins],
    ['models', 'Model yönetimi', 'Sohbet ve karar modelleri, sağlayıcı ve API anahtarları', 'fx-orange', f.models],
    ['users', 'Kullanıcılar', 'Hesapları, rolleri ve erişimi yönet', 'fx-dark', S.me.user.role === 'admin'],
  ].filter((x) => x[4]);
  const arrow = () => { const s = document.createElementNS(svgNs, 'svg'); s.setAttribute('class', 't-arrow'); s.setAttribute('viewBox', '0 0 24 24'); s.innerHTML = '<path d="M5 12h14M13 6l6 6-6 6"/>'; return s; };
  const tiles = h('div', { class: 'tiles' }, ...features.map(([view, label, desc, fx], i) => {
    const icon = document.querySelector(`#nav-${view} .nav-cube`)?.cloneNode(true) || h('span');
    icon.style.setProperty('--d', (5 + (i % 3) * 1.2) + 's'); icon.style.setProperty('--dl', (-i * 0.9) + 's');
    const t = h('a', { class: `tile reveal ${fx}`, style: `--i:${6 + i}`, tabindex: 0, role: 'link', 'aria-label': label },
      icon, h('span', { class: 't-txt' }, h('span', { class: 't-name' }, label), h('span', { class: 't-desc' }, desc)), arrow());
    t.addEventListener('click', () => { location.hash = `#/${view}`; });
    t.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); location.hash = `#/${view}`; } });
    t.addEventListener('pointermove', (e) => { const r = t.getBoundingClientRect(); t.style.setProperty('--mx', (e.clientX - r.left) + 'px'); t.style.setProperty('--my', (e.clientY - r.top) + 'px'); });
    return t;
  }));

  // ---- hazır öneriler ----
  const ideas = ['Çalışma dizinimdeki dosyaları özetle', 'Bu klasördeki kodu incele ve hataları bul', 'Kısa bir rapor taslağı hazırla', 'Her sabah 09:00\'da çalışacak bir görev kur'];
  const starters = h('div', { class: 'starters reveal', style: '--i:5' }, ...ideas.map((t) =>
    h('button', { class: 'starter', type: 'button', onclick: () => { ta.value = t; sync(); ta.focus(); } }, t)));

  // ---- model ve izin modu: tıklanınca değişen hap seçiciler ----
  const modelSel = h('select', { 'aria-label': 'Model', onchange: (e) => opts.onModel?.(e.target.value) },
    ...(S.me.models.length ? S.me.models.map((m) => h('option', { value: m.ref }, m.ref)) : [h('option', { value: '' }, 'model tanımlı değil')]));
  modelSel.value = opts.model || '';
  const modeSel = h('select', { 'aria-label': 'İzin modu', onchange: (e) => opts.onMode?.(e.target.value) },
    ...Object.entries(MODES).map(([v, l]) => h('option', { value: v }, l)));
  modeSel.value = opts.mode;
  const effortSel = h('select', { 'aria-label': 'Akıl yürütme düzeyi', onchange: (e) => opts.onEffort?.(e.target.value) },
    ...Object.entries(EFFORTS).map(([v, l]) => h('option', { value: v }, l)));
  effortSel.value = opts.effort || '';
  const caretSvg = () => { const c = document.createElementNS(svgNs, 'svg'); c.setAttribute('class', 'caret'); c.setAttribute('viewBox', '0 0 24 24'); c.innerHTML = '<path d="M6 9l6 6 6-6"/>'; return c; };
  const pill = (cls, title, sel) => h('label', { class: `pill ${cls}`, title }, h('i'), sel, caretSvg());
  const pills = [pill('model', 'Model', modelSel), pill('mode', 'İzin modu: Tam yetki · Sor · Salt okunur', modeSel), pill('effort', 'Akıl yürütme düzeyi', effortSel)];

  const composer = h('div', { class: 'hero-composer reveal', style: '--i:4' },
    h('div', { class: 'hero-box' }, ta,
      h('div', { class: 'hero-bar' }, ...pills,
        h('span', { class: 'hero-hint' }, h('kbd', {}, 'Enter'), ' gönder · ', h('kbd', {}, 'Shift'), '+', h('kbd', {}, 'Enter'), ' yeni satır'),
        send)));

  // alt ajan profilli oturum: karşılama hangi ajanla konuşulduğunu gösterir (profil açıklaması gelince alt satıra yazılır)
  const prof = opts.profile || null;
  const sub = h('p', { class: 'hero-sub reveal', style: '--i:3' }, prof
    ? 'Bu sohbet alt ajanın talimatları, araçları ve klasör izinleriyle çalışır.'
    : 'Bir görev yaz; ajan çalışma dizininde araçlarla tamamlasın, sen canlı izle.');
  if (prof) {
    rpc('subagents', 'list').then((d) => {
      const a = (d?.agents || []).find((x) => x.name === prof);
      if (a?.description) sub.textContent = a.description;
    }).catch(() => { /* açıklama yoksa varsayılan metin kalır */ });
  }

  const page = h('div', { class: 'page home' },
    h('div', { class: 'home-bg', 'aria-hidden': 'true' }, h('i'), h('i'), h('i')),
    h('div', { class: 'home-inner' },
      stage,
      h('div', { class: 'hero-badge reveal', style: '--i:1' }, prof ? 'Alt ajan' : 'PyHarness'),
      prof ? h('h1', { class: 'hero-title reveal', style: '--i:2' }, h('em', {}, prof))
        : h('h1', { class: 'hero-title reveal', style: '--i:2' }, `${greet}, `, h('em', {}, name), ' ', h('span', { class: 'wave' }, '👋')),
      sub,
      // alt ajan sohbetinde genel öneriler ve sayfa kartları yerine yalnızca mesaj kutusu
      composer, ...(prof ? [] : [starters, tiles])));

  // imleç paralaksı: sahne imlece doğru hafifçe kayar
  page.addEventListener('pointermove', (e) => {
    const r = page.getBoundingClientRect();
    stage.style.setProperty('--px', (((e.clientX - r.left) / r.width) * 2 - 1).toFixed(3));
    stage.style.setProperty('--py', (((e.clientY - r.top) / r.height) * 2 - 1).toFixed(3));
  });

  // daktilo efekti: boş ve odaksızken örnek görevler sırayla yazılır
  const samples = ['Ne yapmamı istersin?', ...ideas, 'Projeyi analiz et ve bir yol haritası çıkar'];
  let si = 0, ci = 0, del = false, wait = 0;
  const tick = setInterval(() => {
    if (!page.isConnected) { if (page._seen) clearInterval(tick); return; }
    page._seen = true;
    if (ta.value || document.activeElement === ta) { ta.placeholder = 'Ne yapmamı istersin?'; ci = 0; del = false; return; }
    if (wait > 0) { wait--; return; }
    const full = samples[si];
    if (!del) { ci++; if (ci >= full.length) { del = true; wait = 22; } }
    else { ci -= 2; if (ci <= 0) { ci = 0; del = false; si = (si + 1) % samples.length; wait = 4; } }
    ta.placeholder = full.slice(0, Math.max(ci, 0)) + (ci > 0 ? '▍' : '');
  }, 55);
  ta.placeholder = 'Ne yapmamı istersin?';
  return { el: page, ta, modelSel, modeSel, effortSel, focus: () => setTimeout(() => ta.focus({ preventScroll: true }), 350), dispose: () => clearInterval(tick) };
}

function viewHome() {
  document.body.classList.add('hero-on');
  let model = S.me.default_model || '';
  let mode = S.me.default_mode;
  const hero = buildHero({
    model, mode,
    onModel: (v) => { model = v; },
    onMode: (v) => { mode = v; },
    onSubmit: async (text) => {
      const meta = await call(() => rpc('sessions', 'create', { ...(model ? { model } : {}), mode }));
      if (!meta) return false;
      await call(() => rpc('sessions', 'send', { session_id: meta.id, content: text }));
      await loadSessions();
      location.hash = `#/s/${meta.id}`;
      return true;
    },
  });
  $('#main').replaceChildren(hero.el);
  hero.focus();
}

// ================================================================== sohbet görünümü
// Bir oturumun olaylarını bir kaba çizer. Ana sohbette ve yan paneldeki alt ajan
// sekmelerinde aynı sınıf kullanılır.
class ChatView {
  constructor(sid, { onMeta, welcome = false } = {}) {
    this.sid = sid;
    this.onMeta = onMeta;
    this.welcome = welcome;
    this.onEmpty = null;
    this.inner = h('div', { class: 'chat-inner' });
    this.body = h('div', { class: 'chat-body' }, this.inner);
    this.toolEls = new Map();
    this.live = null;
    this.events = [];
    this.start = 0;
    this.meta = null;
    S.views.add(this);
  }

  dispose() { S.views.delete(this); if (this._raf) cancelAnimationFrame(this._raf); }

  async load() {
    const data = await rpc('sessions', 'get', { session_id: this.sid, tail: 150 });
    this.meta = data.meta;
    this.children = data.children;
    this.events = data.events;
    this.start = data.start;
    this.toolEls.clear();
    this.live = null;
    this.inner.replaceChildren();
    if (this.start > 0) {
      this.olderBtn = h('button', { class: 'btn small block', style: 'margin-bottom:14px', onclick: () => this.loadOlder() }, `Daha eski ${this.start} olayı göster`);
      this.inner.append(this.olderBtn);
    }
    const frag = document.createDocumentFragment();
    for (const ev of this.events) this.renderEvent(ev, frag);
    this.inner.append(frag);
    this.updateWelcome();
    this.onMeta?.(this.meta);
    requestAnimationFrame(() => { this.body.scrollTop = this.body.scrollHeight; });
    return data;
  }

  // Yeni (henüz mesajsız) oturumun başında karşılama; ilk mesajla birlikte kaybolur.
  updateWelcome() {
    if (!this.welcome) return;
    this.onEmpty?.(!this.events.some((e) => e.type === 'user/message') && this.start === 0);
  }

  async loadOlder() {
    const from = Math.max(0, this.start - 300);
    const older = await call(() => rpc('sessions', 'events', { session_id: this.sid, start: from, end: this.start }));
    if (!older) return;
    const frag = document.createDocumentFragment();
    for (const ev of older) this.renderEvent(ev, frag);
    const prevHeight = this.body.scrollHeight;
    this.olderBtn.after(frag);
    this.events = older.concat(this.events);
    this.start = from;
    if (from === 0) this.olderBtn.remove(); else this.olderBtn.textContent = `Daha eski ${from} olayı göster`;
    this.body.scrollTop += this.body.scrollHeight - prevHeight;
  }

  nearBottom() { return this.body.scrollHeight - this.body.scrollTop - this.body.clientHeight < 120; }

  onEvent(ev) {
    const have = this.start + this.events.length;
    if (ev.seq < have) return; // zaten yüklü
    if (ev.seq > have) { this.load(); return; } // boşluk var: yeniden eşitle
    this.events.push(ev);
    if (ev.type === 'user/message') this.updateWelcome();
    const stick = this.nearBottom();
    this.renderEvent(ev, this.inner);
    if (stick) this.body.scrollTop = this.body.scrollHeight;
  }

  renderEvent(ev, target) {
    const d = ev.data || {};
    switch (ev.type) {
      case 'user/message':
        target.append(h('div', { class: 'msg user' },
          h('div', { class: 'meta' }, d.source && d.source !== 'user' ? `${SOURCES[d.source] || d.source} · ` : '', fmtTime(ev.ts)),
          h('div', { class: 'bubble' }, d.content)));
        break;
      case 'assistant/message': {
        this.clearLive();
        const box = h('div', { class: 'msg assistant' });
        if (d.reasoning) box.append(h('details', { class: 'reasoning' }, h('summary', {}, 'Düşünce'), h('div', {}, d.reasoning)));
        if (d.content) box.append(mdBlock(d.content, this.sid));
        for (const tc of d.tool_calls || []) {
          const card = this.toolCard(tc);
          this.toolEls.set(tc.id, card);
          box.append(card);
        }
        target.append(box);
        break;
      }
      case 'tool/result': {
        let card = this.toolEls.get(d.call_id);
        if (!card) { card = this.toolCard({ name: d.name, arguments: '{}' }); target.append(card); }
        card._res = { ...d, seq: ev.seq };
        this.attachDownload(card, d);
        this.attachPresent(card, d);
        card.classList.remove('pending');
        card.classList.toggle('error', !!d.is_error);
        if (card._built) this.fillResult(card);
        break;
      }
      case 'error':
        target.append(h('div', { class: 'notice err' }, (d.kind === 'cancelled' ? '' : 'Hata: ') + d.message));
        break;
      case 'turn/end':
        if (d.reason === 'cancelled') target.append(h('div', { class: 'notice' }, 'Durduruldu'));
        else if (d.reason === 'max_steps') target.append(h('div', { class: 'notice' }, 'Adım sınırına ulaşıldı'));
        else if (d.reason === 'length') target.append(h('div', { class: 'notice' }, 'Yanıt uzunluk sınırında kesildi'));
        break;
      case 'access/grant':
        target.append(h('div', { class: 'notice' }, `Erişim izni: ${d.path} (${d.write ? 'okuma+yazma' : 'okuma'}, ${d.by})`));
        break;
      case 'access/revoke':
        target.append(h('div', { class: 'notice' }, `Erişim izni geri alındı: ${d.path}`));
        break;
      case 'mcp/enable':
        target.append(h('div', { class: 'notice' }, `MCP sunucusu açıldı: ${d.server} (${d.by})`));
        break;
      case 'mcp/disable':
        target.append(h('div', { class: 'notice' }, `MCP sunucusu kapatıldı: ${d.server}`));
        break;
      case 'skills/set':
        target.append(h('div', { class: 'notice' }, `Skill ${d.active ? 'açıldı' : 'kapatıldı'}: ${d.skill} (${d.by})`));
        break;
      case 'context/reset':
        target.append(h('div', { class: 'notice' }, 'Bağlam özetlendi'));
        break;
      case 'context/compress': {
        const k = (n) => (n >= 1000 ? `${Math.round(n / 1000)}k` : `${n}`);
        target.append(h('div', { class: 'notice' },
          `Bağlam sıkıştırıldı (${d.reason === 'hata' ? 'model bağlam hatası' : 'eşik aşıldı'}): ~${k(d.tokens_before)} → ~${k(d.tokens_after)} token`));
        break;
      }
      default:
        break;
    }
  }

  // Araç kartı: içerik sadece açılınca oluşturulur (uzun oturumlarda hız için).
  toolCard(tc) {
    const hint = toolHint(tc.arguments);
    const el = h('details', { class: 'tool pending' },
      h('summary', {}, h('span', { class: 'name' }, tc.name), h('span', { class: 'hint' }, hint)));
    el._tc = tc;
    el.addEventListener('toggle', () => {
      if (!el.open || el._built) return;
      el._built = true;
      el._result = h('pre', { class: 'result muted' }, 'çalışıyor…');
      el._extra = h('div');
      el.append(h('div', { class: 'io' }, h('div', { class: 'muted' }, 'Argümanlar'), h('pre', {}, pretty(tc.arguments)),
        h('div', { class: 'muted' }, 'Sonuç'), el._result, el._extra));
      if (el._res) this.fillResult(el);
    });
    return el;
  }

  // present_file: sohbette dosya kartı (önizleme + tam ekran görüntüleyici + indirme)
  attachPresent(card, d) {
    const f = d.meta?.present;
    if (!f || d.is_error || card._fileCard) return;
    card._fileCard = fileCard(f);
    card.after(card._fileCard);
  }

  // Ajan bir dosya yazdı ya da send_file ile sundu: özet satırında indirme bağlantısı
  attachDownload(card, d) {
    const f = d.meta?.file;
    if (!f || d.is_error || card._dl) return;
    const size = fmtBytes(f.size);
    card._dl = h('a', {
      class: 'chip dl', title: f.note || `İndir: ${f.path}`, download: f.name,
      href: `/api/download?session=${encodeURIComponent(this.sid)}&path=${encodeURIComponent(f.path)}`,
      onclick: (e) => e.stopPropagation(),
    }, `⬇ ${f.name} (${size})`);
    card.querySelector('summary').append(card._dl);
  }

  fillResult(card) {
    const d = card._res;
    card._result.className = 'result';
    card._result.textContent = d.content;
    card._extra.replaceChildren();
    if (d.truncated) {
      card._extra.append(h('a', { onclick: async () => {
        const full = await call(() => rpc('sessions', 'event', { session_id: this.sid, seq: d.seq }));
        if (full) { card._result.textContent = full.data.content; card._extra.replaceChildren(); }
      } }, `Tamamını göster (${d.truncated} karakter)`));
    }
    const subs = [...String(d.content).matchAll(/\(oturum ([0-9a-f]{16})\)/g)].map((m) => m[1]);
    for (const sid of subs) card._extra.append(h('a', { class: 'chip', onclick: () => S.page?.openSubagent(sid) }, 'alt ajan oturumunu aç'));
  }

  onStream(chunk) {
    if (chunk.type === 'text' || chunk.type === 'reasoning') {
      const l = this.liveBox();
      if (chunk.type === 'text') l.buf += chunk.text; else l.rbuf += chunk.text;
      this.scheduleLive();
    } else if (chunk.type === 'step_start') {
      this.clearLive();
    }
  }

  liveBox() {
    if (!this.live) {
      const reasoning = h('div', {});
      const det = h('details', { class: 'reasoning hidden', open: true }, h('summary', {}, 'Düşünüyor…'), reasoning);
      const text = h('div', { class: 'assistant-text' });
      const el = h('div', { class: 'msg assistant live' }, det, text);
      this.inner.append(el);
      this.live = { el, det, reasoning, text, buf: '', rbuf: '' };
    }
    return this.live;
  }

  // Akış sırasında markdown her parçada değil, kare başına bir kez çizilir.
  scheduleLive() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => {
      this._raf = null;
      const l = this.live;
      if (!l) return;
      const stick = this.nearBottom();
      if (l.buf) l.text.innerHTML = renderMarkdown(l.buf, this.sid);
      if (l.rbuf) { l.det.classList.remove('hidden'); l.reasoning.textContent = l.rbuf; }
      if (stick) this.body.scrollTop = this.body.scrollHeight;
    });
  }

  clearLive() {
    if (this.live) { this.live.el.remove(); this.live = null; }
  }

  onStatus(status) {
    if (this.meta) this.meta.status = status;
    if (status !== 'running') this.clearLive();
    this.onMeta?.(this.meta);
  }

  onMetaUpdate(meta) {
    if (!this.meta) return;
    this.meta = { ...this.meta, ...meta };
    this.onMeta?.(this.meta);
  }
}

function toolHint(args) {
  try {
    const o = JSON.parse(args || '{}');
    const v = o.command || o.path || o.pattern || (o.tasks && o.tasks.map((t) => (t.agent ? `${t.agent}: ` : '') + (t.task || t)).join(' | ')) || o.name || '';
    return String(v).slice(0, 140);
  } catch { return ''; }
}

// ================================================================== sohbet sayfası
class ChatPage {
  constructor(sid) {
    this.sid = sid;
    this.view = new ChatView(sid, { onMeta: (m) => this.onMeta(m), welcome: true });
    this.view.onEmpty = (empty) => this.syncHero(empty);
    this.heroEl = null;
    this.heroCtl = null;
    this.side = { open: false, tab: 'trajectory', tabs: new Map(), width: Number(localGet('sideWidth')) || 520 };
    this.trajectory = null;
  }

  dispose() {
    const m = this.view.meta;
    if (this.heroEl && !this.sentFirst && m && m.origin === 'web' && !m.profile && !m.parent_id) {   // hiç mesaj yazılmamış boş oturum: sakla(ma)
      rpc('sessions', 'delete', { session_id: this.sid }).then(() => loadSessions()).catch(() => {});
    }
    this.heroCtl?.dispose();
    document.body.classList.remove('hero-on');
    this.view.dispose();
    this.trajectory?.dispose();
    for (const t of this.side.tabs.values()) t.view.dispose();
  }

  async open() {
    this.build();
    try { await this.view.load(); } catch (e) { toast(e.message, true); location.hash = '#/'; return; }
    for (const ch of this.view.children || []) this.addSubTab(ch.id, ch.title, false);
    this.renderApprovals();
    if (!this.heroEl) this.ta.focus();
  }

  // Boş (yeni) oturumda animasyonlu karşılama; ilk mesajla sohbet görünümüne geçilir.
  syncHero(empty) {
    if (!this.mainCol) return;
    if (empty && !this.heroEl) {
      const m = this.view.meta || {};
      this.heroCtl = buildHero({
        model: m.model || S.me.default_model || '', mode: m.mode || S.me.default_mode, profile: m.profile || null,
        effort: m.effort || '',
        onModel: (v) => this.update({ model: v }), onMode: (v) => this.update({ mode: v }), onEffort: (v) => this.update({ effort: v }),
        onSubmit: async (text) => { try { await rpc('sessions', 'send', { session_id: this.sid, content: text }); this.sentFirst = true; return true; } catch (e) { toast(e.message, true); return false; } },
      });
      this.heroEl = this.heroCtl.el;
      this.mainCol.prepend(this.heroEl);
      this.mainCol.classList.add('hero-mode');
      document.body.classList.add('hero-on');
      this.heroCtl.focus();
    } else if (!empty && this.heroEl) {
      this.heroCtl.dispose();
      this.heroEl.remove(); this.heroEl = this.heroCtl = null;
      this.mainCol.classList.remove('hero-mode');
      document.body.classList.remove('hero-on');
      this.ta.focus();
    }
  }

  build() {
    this.titleEl = h('div', { class: 'title', title: 'Yeniden adlandırmak için tıklayın', onclick: () => this.rename() });
    this.modelSel = h('select', { title: 'Model', onchange: (e) => this.update({ model: e.target.value }) });
    this.modeSel = h('select', { title: 'İzin modu', onchange: (e) => this.update({ mode: e.target.value }) },
      ...Object.entries(MODES).map(([v, l]) => h('option', { value: v }, l)));
    this.effortSel = h('select', { title: 'Akıl yürütme düzeyi', onchange: (e) => this.update({ effort: e.target.value }) },
      ...Object.entries(EFFORTS).map(([v, l]) => h('option', { value: v }, l)));
    this.cancelBtn = h('button', { class: 'btn small danger hidden', onclick: () => call(() => rpc('sessions', 'cancel', { session_id: this.sid }), 'Durduruldu') }, 'Durdur');
    this.profileBadge = h('span', { class: 'badge hidden' });
    this.parentLink = h('a', { class: 'chip hidden' }, '↑ üst oturum');
    const head = h('div', { class: 'chat-head' }, this.parentLink, this.titleEl, this.profileBadge, this.modelSel, this.modeSel, this.effortSel, this.cancelBtn,
      S.me.features.access ? h('button', { class: 'btn small', title: 'Çalışma dizini dışındaki klasörlere erişim izinleri', onclick: () => accessDialog(this.sid) }, 'Klasörler') : null,
      S.me.features.mcp ? h('button', { class: 'btn small', title: 'Bu oturumda açık MCP sunucuları', onclick: () => mcpDialog(this.sid) }, 'MCP') : null,
      S.me.features.skills ? h('button', { class: 'btn small', title: 'Bu oturumda açık skill\'ler', onclick: () => skillsDialog(this.sid) }, 'Skill') : null,
      h('button', { class: 'btn small', title: 'Model ve araç çağrılarını izle', onclick: () => this.toggleSide('trajectory') }, 'İzleme'),
      h('button', { class: 'btn small', title: 'Oturumu sil', onclick: () => this.remove() }, 'Sil'));
    this.ta = h('textarea', { rows: 1, placeholder: 'Mesaj yaz… (ajan çalışırken yazdıkların sıradaki adıma eklenir)' });
    this.ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); this.send(); } });
    this.ta.addEventListener('input', () => { this.ta.style.height = 'auto'; this.ta.style.height = Math.min(this.ta.scrollHeight, 240) + 'px'; saveDraft(this.sid, this.ta.value); });
    this.ta.value = loadDraft(this.sid);   // gönderilmemiş taslak (sohbet/sayfa değiştirince kaybolmasın)
    this.approvalsEl = h('div');
    const attach = S.me.features.uploads ? this.attachControls() : null;
    const composer = h('div', { class: 'composer' }, this.approvalsEl,
      h('div', { class: 'composer-inner' }, attach, this.ta, h('button', { class: 'btn primary', onclick: () => this.send() }, 'Gönder')));
    if (attach) this.enableDrop(composer);
    const mainCol = this.mainCol = h('div', { class: 'chat-main' }, head, this.view.body, composer);
    this.sideTabsEl = h('div', { class: 'side-tabs' });
    this.sideBody = h('div', { class: 'side-body' });
    const handle = h('div', { class: 'side-handle', title: 'Genişliği ayarlamak için sürükleyin' });
    handle.addEventListener('mousedown', (e) => this.dragStart(e));
    this.sideEl = h('div', { class: 'side hidden' }, handle, this.sideTabsEl, this.sideBody);
    this.sideEl.style.width = `${this.side.width}px`;
    $('#main').replaceChildren(h('div', { class: 'chat-layout' }, mainCol, this.sideEl));
    if (this.ta.value) this.ta.dispatchEvent(new Event('input'));   // geri yüklenen taslağa göre yükseklik
  }

  onMeta(m) {
    if (!m) return;
    this.titleEl.textContent = m.title || '(başlıksız)';
    const models = S.me.models.map((x) => x.ref);
    const current = m.model || S.me.default_model;
    if (this.modelSel.options.length !== models.length) {
      this.modelSel.replaceChildren(...models.map((r) => h('option', { value: r }, r)));
    }
    this.modelSel.value = current;
    this.modeSel.value = m.mode;
    this.effortSel.value = m.effort || '';
    if (this.heroCtl) { this.heroCtl.modelSel.value = current; this.heroCtl.modeSel.value = m.mode; this.heroCtl.effortSel.value = m.effort || ''; }
    this.cancelBtn.classList.toggle('hidden', m.status !== 'running');
    this.profileBadge.classList.toggle('hidden', !m.profile);
    this.profileBadge.textContent = m.profile || '';
    this.parentLink.classList.toggle('hidden', !m.parent_id);
    if (m.parent_id) this.parentLink.href = `#/s/${m.parent_id}`;
  }

  async update(fields) {
    const meta = await call(() => rpc('sessions', 'update', { session_id: this.sid, ...fields }), 'Kaydedildi');
    if (meta) { Object.assign(this.view.meta, meta); this.onMeta(this.view.meta); }
  }

  async rename() {
    const v = await dialog('Oturumu yeniden adlandır', [{ name: 'title', label: 'Başlık', value: this.view.meta.title }]);
    if (v) { await this.update({ title: v.title }); loadSessions(); }
  }

  async remove() {
    const v = await dialog('Oturum silinsin mi?', [], 'Sil', h('p', {}, 'Oturum, günlüğü ve alt ajan oturumları kalıcı olarak silinecek.'));
    if (!v) return;
    if (await call(() => rpc('sessions', 'delete', { session_id: this.sid }), 'Silindi')) {
      await loadSessions();
      location.hash = '#/';
    }
  }

  // Dosya yükleme: dosya çalışma dizinindeki uploads/ klasörüne gider, yolu mesaja eklenir
  attachControls() {
    const input = h('input', { type: 'file', multiple: true, class: 'hidden', onchange: (e) => { this.upload([...e.target.files]); e.target.value = ''; } });
    this.ta.addEventListener('paste', (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (files.length) { e.preventDefault(); this.upload(files); }
    });
    return h('span', {}, input, h('button', { class: 'btn attach', type: 'button', title: 'Dosya yükle (çalışma dizinindeki uploads/ klasörüne). Sürükle-bırak ve yapıştırma da çalışır.', onclick: () => input.click() }, '📎'));
  }

  enableDrop(el) {
    for (const t of ['dragenter', 'dragover']) el.addEventListener(t, (e) => { if (e.dataTransfer?.types?.includes('Files')) { e.preventDefault(); el.classList.add('drop'); } });
    for (const t of ['dragleave', 'drop']) el.addEventListener(t, () => el.classList.remove('drop'));
    el.addEventListener('drop', (e) => { if (e.dataTransfer?.files?.length) { e.preventDefault(); this.upload([...e.dataTransfer.files]); } });
  }

  async upload(files) {
    const max = S.me.upload_max_bytes || Infinity;
    const added = [];
    for (const f of files) {
      if (f.size > max) { toast(`${f.name}: en fazla ${Math.round(max / 1e6)} MB yüklenebilir`, true); continue; }
      toast(`Yükleniyor: ${f.name}`);
      try {
        const r = await fetch(`/api/upload?name=${encodeURIComponent(f.name)}`, {
          method: 'POST', headers: { 'X-Harness': '1', 'Content-Type': 'application/octet-stream' }, body: f, credentials: 'same-origin',
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok || !j.ok) throw new Error(j.error?.message || `HTTP ${r.status}`);
        added.push(j.result.path);
        toast(`Yüklendi: ${j.result.path}`);
      } catch (e) {
        toast(`${f.name}: ${e.message}`, true);
      }
    }
    if (added.length) {
      const note = added.map((p) => `[Yüklenen dosya: ${p}]`).join('\n');
      this.ta.value = this.ta.value ? `${this.ta.value.replace(/\s+$/, '')}\n${note}\n` : `${note}\n`;
      this.ta.dispatchEvent(new Event('input'));
      this.ta.focus();
    }
  }

  async send() {
    const text = this.ta.value.trim();
    if (!text) return;
    this.ta.value = '';
    this.ta.style.height = 'auto';
    saveDraft(this.sid, '');
    await call(() => rpc('sessions', 'send', { session_id: this.sid, content: text }));
  }

  renderApprovals() {
    const mine = (a) => a.root_session_id === this.sid || a.session_id === this.sid || this.side.tabs.has(a.session_id);
    this.approvalsEl.replaceChildren(...S.approvals.filter(mine).map((a) => approvalCard(a, a.session_id !== this.sid)),
      ...(S.approvals.some((a) => !mine(a)) ? [h('div', { class: 'notice' }, 'Başka bir oturumda onay bekleyen istek var: ',
        ...S.approvals.filter((a) => !mine(a)).map((a) => h('a', { href: `#/s/${a.root_session_id}` }, a.title)))] : []));
  }

  // ---------------------------------------------------------------- yan panel
  toggleSide(tab) {
    if (this.side.open && this.side.tab === tab) { this.closeSide(); return; }
    this.showSide(tab);
  }

  showSide(tab) {
    this.side.open = true;
    this.side.tab = tab;
    this.sideEl.classList.remove('hidden');
    if (tab === 'trajectory') {
      if (!this.trajectory) this.trajectory = new TrajectoryView(this.sid);
      this.sideBody.replaceChildren(this.trajectory.el);
      this.trajectory.load();
    } else {
      const t = this.side.tabs.get(tab);
      this.sideBody.replaceChildren(t.el);
      if (!t.loaded) { t.loaded = true; t.view.load(); }
    }
    this.renderSideTabs();
  }

  closeSide() {
    this.side.open = false;
    this.sideEl.classList.add('hidden');
    this.renderSideTabs();
  }

  renderSideTabs() {
    const tab = (id, label, extra) => h('span', { class: 'tab' + (this.side.tab === id ? ' active' : ''), onclick: () => this.showSide(id) }, label, extra || '');
    this.sideTabsEl.replaceChildren(
      tab('trajectory', 'İzleme'),
      ...[...this.side.tabs.entries()].map(([id, t]) => tab(id, t.title,
        h('span', { class: 'dot' + (t.view.meta?.status === 'running' ? ' running' : ''), style: 'margin-left:6px;display:inline-block' }))),
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn small', title: 'Paneli kapat', onclick: () => this.closeSide() }, '×'));
  }

  addSubTab(sid, title, open) {
    if (!this.side.tabs.has(sid)) {
      const view = new ChatView(sid, { onMeta: () => this.renderSideTabs() });
      const head = h('div', { class: 'sub-head' },
        h('span', { class: 'muted' }, 'Alt ajan oturumu (salt okunur)'),
        h('span', { class: 'spacer' }),
        S.me.features.subagents ? h('button', { class: 'btn small', onclick: () => saveAsProfile(view) }, 'Profil olarak kaydet') : null,
        h('a', { class: 'btn small', href: `#/s/${sid}` }, 'Tam ekranda aç'));
      const el = h('div', { class: 'sub-view' }, head, view.body);
      this.side.tabs.set(sid, { view, el, title: shortTitle(title), loaded: false });
    }
    if (open) this.showSide(sid); else this.renderSideTabs();
  }

  openSubagent(sid) {
    const known = this.view.children?.find((c) => c.id === sid);
    this.addSubTab(sid, known?.title || 'alt ajan', true);
  }

  onStream(chunk) {
    if (chunk.type === 'subagent') {
      this.view.children = [...(this.view.children || []), { id: chunk.session_id, title: chunk.title }];
      // alt ajan başlayınca yan panelde canlı sekmesi açılır (İzleme açıksa sadece sekme eklenir)
      const open = !this.side.open || this.side.tab !== 'trajectory';
      this.addSubTab(chunk.session_id, chunk.title, open);
    }
  }

  dragStart(e) {
    e.preventDefault();
    const startX = e.clientX;
    const startW = this.sideEl.offsetWidth;
    const move = (ev) => {
      const w = Math.min(Math.max(320, startW + (startX - ev.clientX)), window.innerWidth - 420);
      this.sideEl.style.width = `${w}px`;
      this.side.width = w;
    };
    const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); localSet('sideWidth', this.side.width); };
    window.addEventListener('mousemove', move);
    window.addEventListener('mouseup', up);
  }
}

function shortTitle(t) { const s = String(t || 'alt ajan'); return s.length > 28 ? s.slice(0, 27) + '…' : s; }
function localGet(k) { try { return localStorage.getItem('ph.' + k); } catch { return null; } }
function localSet(k, v) { try { localStorage.setItem('ph.' + k, String(v)); } catch { /* yok */ } }
function localDel(k) { try { localStorage.removeItem('ph.' + k); } catch { /* yok */ } }
// mesaj kutusu taslağı oturum başına saklanır; boşsa silinir
function loadDraft(sid) { return localGet('draft.' + sid) || ''; }
function saveDraft(sid, text) { if (text.trim()) localSet('draft.' + sid, text); else localDel('draft.' + sid); }

async function openChat(sid) {
  if (S.page?.sid === sid) return;
  S.page = new ChatPage(sid);
  await S.page.open();
  renderSessionList();
}

function approvalCard(a, foreign) {
  let detail;
  if (a.kind === 'access') {
    detail = h('div', { class: 'kv' }, ...Object.entries(a.detail || {}).map(([k, v]) => h('div', {}, h('span', { class: 'muted' }, k + ': '), h('code', {}, String(v)))));
  } else {
    detail = h('pre', {}, pretty(a.detail));
  }
  return h('div', { class: 'approval' + (a.kind === 'access' ? ' access' : '') },
    h('div', { class: 'row wrap' },
      h('strong', {}, a.kind === 'access' ? 'İzin gerekiyor: ' : 'Onay gerekiyor: ', a.title),
      foreign ? h('span', { class: 'badge' }, 'alt ajan') : null,
      h('span', { class: 'spacer' }),
      ...(a.choices || []).map((c) => h('button', {
        class: 'btn small' + (c.primary ? ' primary' : '') + (c.danger ? ' danger' : ''),
        onclick: () => answer(a.id, c.id),
      }, c.label))),
    detail);
}

async function answer(id, decision) {
  await call(() => rpc('approvals', 'answer', { approval_id: id, decision }));
  S.approvals = S.approvals.filter((a) => a.id !== id);
  S.page?.renderApprovals();
}

// ================================================================== klasör izinleri
async function accessDialog(sid) {
  const data = await call(() => rpc('access', 'list', { session_id: sid }));
  if (!data) return;
  const list = h('div', { class: 'grant-list' });
  const render = (grants) => {
    list.replaceChildren(
      h('div', { class: 'grant' }, h('code', {}, data.workspace), h('span', { class: 'badge ok' }, 'çalışma dizini')),
      ...grants.map((g) => h('div', { class: 'grant' }, h('code', {}, g.path),
        h('span', { class: 'badge' }, g.write ? 'okuma+yazma' : 'okuma'),
        h('button', { class: 'btn small danger', onclick: async (e) => {
          e.preventDefault();
          if (await call(() => rpc('access', 'revoke', { session_id: sid, path: g.path }), 'Geri alındı')) {
            render(grants.filter((x) => x.path !== g.path));
          }
        } }, 'Geri al'))));
  };
  render(data.grants);
  const extra = h('div', {},
    h('p', { class: 'muted' }, 'Ajan bu oturumda sadece aşağıdaki yollara erişebilir. Dışarıdaki bir yola dokunmak istediğinde ayrıca onay ister. Buradan önceden izin de verebilirsiniz.' +
      (data.grantable_roots.length ? ` İzin verilebilir kökler: ${data.grantable_roots.join(', ')}` : '')),
    list);
  const v = await dialog('Klasör erişim izinleri', [
    { name: 'path', label: 'Yeni izin: mutlak yol', placeholder: '/home/kullanici/projem' },
    { name: 'write', label: 'Yazma izni de ver', type: 'checkbox' },
  ], 'İzin ver', extra);
  if (v && v.path.trim()) await call(() => rpc('access', 'grant', { session_id: sid, path: v.path.trim(), write: v.write }), 'İzin verildi');
}

// ================================================================== MCP sunucuları
// Her kullanıcı kendi MCP sunucularını (kendi token'larıyla) tanımlar; sunucular oturumda
// ayrıca açılır. Gizli değerler (token) sunucudan geri gelmez: ••••••
const MCP_MASK = '••••••';
const MCP_STATES = { connected: ['bağlı', 'ok'], starting: ['bağlanıyor', ''], reconnecting: ['yeniden bağlanıyor', ''], error: ['hata', 'err'], auth: ['giriş gerekli', 'err'], stopped: ['kullanımda değil', ''] };

function mcpBadge(state) {
  const [label, cls] = MCP_STATES[state] || [state, ''];
  return h('span', { class: `badge ${cls}` }, label);
}

const mcpLines = (obj, sep) => Object.entries(obj || {}).map(([k, v]) => `${k}${sep}${v}`).join('\n');
function mcpParseLines(text, sep) {
  const out = {};
  for (const raw of String(text || '').split('\n')) {
    const line = raw.trim();
    if (!line) continue;
    const i = line.indexOf(sep);
    if (i <= 0) throw new Error(`"${line}" satırı "ad${sep}değer" biçiminde olmalı`);
    out[line.slice(0, i).trim()] = line.slice(i + 1).trim();
  }
  return out;
}
const mcpList = (text) => String(text || '').split(/[,\n]/).map((x) => x.trim()).filter(Boolean);

async function testMcp(id) {
  toast('Bağlanılıyor…');
  const r = await call(() => rpc('mcp', 'test', { id }));
  if (!r) return;
  const body = r.ok
    ? h('div', {}, h('p', {}, `Bağlandı${r.server?.name ? `: ${r.server.name}` : ''}. ${r.tools.length} araç bulundu.`),
      h('div', { class: 'grant-list' }, ...r.tools.map((t) => h('div', { class: 'grant' }, h('code', {}, t.name), h('span', { class: 'muted' }, t.description)))))
    : h('p', { class: 'form-error' }, r.error);
  await dialog(`Bağlantı denemesi: ${id}`, [], null, body);
}

async function editMcp(s, policy, prefill = {}) {
  const v = s || { id: '', description: '', transport: policy.allow_stdio ? 'stdio' : 'http', command: '', args: [], env: {}, url: '', headers: {}, tools_allow: [], tools_deny: [], ...prefill };
  const transports = policy.allow_stdio ? [['stdio', 'stdio (yerel komut)'], ['http', 'http (uzak sunucu)']] : [['http', 'http (uzak sunucu)']];
  const res = await dialog(s ? `Sunucuyu düzenle: ${s.id}` : 'MCP sunucusu ekle', [
    { name: 'id', label: 'Ad (küçük harf, rakam, - _)', value: v.id, required: true, placeholder: 'github' },
    { name: 'description', label: 'Açıklama', value: v.description || '' },
    { name: 'transport', label: 'Tür', type: 'select', value: v.transport, options: transports },
    { name: 'command', label: 'stdio: komut', value: v.command || '', placeholder: 'npx' },
    { name: 'args', label: 'stdio: argümanlar (her satıra bir tane)', type: 'textarea', rows: 3, value: (v.args || []).join('\n') },
    { name: 'env', label: 'stdio: ortam değişkenleri (AD=değer, her satıra bir tane; token\'lar burada)', type: 'textarea', rows: 3, value: mcpLines(v.env, '=') },
    { name: 'url', label: 'http: adres', value: v.url || '', placeholder: 'https://mcp.ornek.com/mcp' },
    { name: 'headers', label: 'http: başlıklar (Ad: değer, her satıra bir tane; örn. Authorization: Bearer ...)', type: 'textarea', rows: 3, value: mcpLines(v.headers, ': ') },
    { name: 'read_paths', label: 'stdio: okuyabileceği klasörler (her satıra bir yol, altları dahil; sandbox içinde yalnızca bunlar + çalışma dizini görünür)', type: 'textarea', rows: 2, value: pathLines(v.paths, false) },
    { name: 'write_paths', label: 'stdio: yazabileceği klasörler (okuma dahil, altları dahil)', type: 'textarea', rows: 2, value: pathLines(v.paths, true) },
    { name: 'allow_network', label: 'stdio: ağ erişimi (uzak API / paket indirme)', type: 'checkbox', value: v.allow_network !== false },
    { name: 'tools_allow', label: 'Sadece bu araçlar (virgülle; * kullanılabilir; boşsa hepsi)', value: (v.tools_allow || []).join(', ') },
    { name: 'tools_deny', label: 'Bu araçlar hariç (virgülle)', value: (v.tools_deny || []).join(', ') },
  ], 'Kaydet');
  if (!res) return;
  if (s && res.id !== s.id) { toast('Ad değiştirilemez; yeni sunucu olarak eklemek için önce eskisini silin', true); return; }
  let env; let headers;
  try { env = mcpParseLines(res.env, '='); headers = mcpParseLines(res.headers, ':'); } catch (e) { toast(e.message, true); return; }
  const server = {
    ...(s ? { enabled: s.enabled } : {}),
    id: res.id.trim(), description: res.description.trim(), transport: res.transport,
    command: res.transport === 'stdio' ? res.command.trim() : null, args: String(res.args || '').split('\n').map((x) => x.trim()).filter(Boolean),
    env, url: res.transport === 'http' ? res.url.trim() : null, headers,
    paths: res.transport === 'stdio' ? pathEntries(res.read_paths, res.write_paths) : [], allow_network: !!res.allow_network,
    tools_allow: mcpList(res.tools_allow), tools_deny: mcpList(res.tools_deny),
  };
  if (await call(() => rpc('mcp', 'save', { server }), 'Kaydedildi')) viewMcp();
}

// Sohbet başlığındaki "MCP" düğmesi: bu oturumda hangi sunucular açık
async function mcpDialog(sid) {
  const list = h('div', { class: 'grant-list' });
  const render = async () => {
    const servers = await call(() => rpc('mcp', 'session', { session_id: sid }));
    if (!servers) return;
    list.replaceChildren(...(servers.length ? servers.map((s) => h('div', { class: 'grant' },
      h('code', { class: 'name' }, s.id), s.description ? h('span', { class: 'muted' }, s.description) : null,
      s.active ? mcpBadge(s.state) : null, s.active && s.state === 'connected' ? h('span', { class: 'muted' }, `${s.tools} araç`) : null,
      s.error && s.active ? h('span', { class: 'muted', title: s.error }, s.error.slice(0, 60)) : null,
      switchEl(s.active, !s.enabled, async (v) => {
        await call(() => rpc('mcp', 'session_set', { session_id: sid, id: s.id, active: v }), v ? 'Açıldı' : 'Kapatıldı');
        render();
      }))) : [h('div', { class: 'empty' }, 'Henüz MCP sunucun yok. Sol menüdeki "MCP sunucuları" sayfasından ekleyebilirsin.')]));
  };
  await render();
  const extra = h('div', {},
    h('p', { class: 'muted' }, 'Ajan yalnızca burada açtığın sunucuların araçlarını görür; yeni oturumlar kapalı başlar. Ajan kapalı bir sunucuyu gerekirse senden onay isteyerek açtırabilir.'),
    list);
  await dialog('Bu oturumdaki MCP sunucuları', [], null, extra);
}

// ================================================================== Skill'ler (kullanıcıya özel)
async function editSkill(id, prefill = {}) {
  let v = { id: '', description: '', body: '', ...prefill };
  if (id) { v = await call(() => rpc('skills', 'get', { id })); if (!v) return; }
  const res = await dialog(id ? `Skill'i düzenle: ${id}` : 'Skill ekle', [
    { name: 'id', label: 'Ad (küçük harf, rakam, - _)', value: v.id, required: true, placeholder: 'kod-inceleme' },
    { name: 'description', label: 'Açıklama (ajan skill\'i bu cümleden tanır: ne zaman kullanılacağını yaz)', value: v.description, required: true },
    { name: 'body', label: 'SKILL.md içeriği (markdown)', type: 'textarea', rows: 14, value: v.body },
  ], 'Kaydet');
  if (!res) return;
  if (id && res.id !== id) { toast('Ad değiştirilemez; yeni skill olarak eklemek için önce eskisini silin', true); return; }
  const skill = { id: res.id.trim(), description: res.description.trim(), body: res.body };
  if (await call(() => rpc('skills', 'save', { skill }), 'Kaydedildi')) viewSkills();
}

async function skillFiles(id) {
  const v = await call(() => rpc('skills', 'get', { id }));
  if (!v) return;
  const path = h('input', { type: 'text', placeholder: 'references/api.md', class: 'mono' });
  const content = h('textarea', { rows: 6, placeholder: 'Dosya içeriği' });
  const rows = Object.entries(v.contents).map(([p, c]) => h('div', { class: 'grant' },
    h('code', {}, p), h('span', { class: 'muted' }, `${(c.length / 1000).toFixed(1)} KB`),
    h('button', { type: 'button', class: 'btn small danger', onclick: async () => {
      if (await call(() => rpc('skills', 'delete_file', { id, path: p }), 'Silindi')) { $('#dialog').close(); skillFiles(id); }
    } }, 'Sil')));
  const body = h('div', {},
    h('p', { class: 'muted' }, 'Yardımcı dosyalar yalnızca metindir; ajan bunları skill_read ile okur. SKILL.md "Düzenle"den değişir.'),
    h('div', { class: 'grant-list' }, ...(rows.length ? rows : [h('div', { class: 'empty' }, 'Ek dosya yok')])),
    h('h4', {}, 'Dosya ekle / üzerine yaz'), path, content,
    h('div', { class: 'row end' }, h('button', { type: 'button', class: 'btn primary', onclick: async () => {
      if (await call(() => rpc('skills', 'put_file', { id, path: path.value.trim(), content: content.value }), 'Kaydedildi')) { $('#dialog').close(); skillFiles(id); }
    } }, 'Ekle')));
  await dialog(`Dosyalar: ${id}`, [], null, body);
  if (S.route.view === 'skills') viewSkills();
}

// Sohbet başlığındaki "Skill" düğmesi: bu oturumda hangi skill'ler açık
async function skillsDialog(sid) {
  const list = h('div', { class: 'grant-list' });
  const render = async () => {
    const skills = await call(() => rpc('skills', 'session', { session_id: sid }));
    if (!skills) return;
    list.replaceChildren(...(skills.length ? skills.map((s) => h('div', { class: 'grant' },
      h('code', { class: 'name' }, s.id), h('span', { class: 'muted' }, s.description),
      s.overridden ? h('span', { class: 'badge' }, 'bu oturuma özel') : (s.user_enabled ? null : h('span', { class: 'badge' }, 'genelde kapalı')),
      switchEl(s.active, false, async (v) => {
        await call(() => rpc('skills', 'session_set', { session_id: sid, id: s.id, active: v }), v ? 'Açıldı' : 'Kapatıldı');
        render();
      }))) : [h('div', { class: 'empty' }, 'Henüz skill\'in yok. Sol menüdeki "Skill\'ler" sayfasından ekleyebilirsin.')]));
  };
  await render();
  const extra = h('div', {},
    h('p', { class: 'muted' }, 'Ajan yalnızca açık skill\'leri görür. Buradaki anahtar yalnızca bu oturumu etkiler; genel açık/kapalı durumu Skill\'ler sayfasındadır.'),
    list);
  await dialog('Bu oturumdaki skill\'ler', [], null, extra);
}

// ================================================================== İzleme (trajectory)
// Her model çağrısını ve araç çağrısını turlara göre gruplar; üstte zaman çizelgesi,
// altta seçilen kaydın girdisi, çıktısı, zamanlaması ve ham olayı.
class TrajectoryView {
  constructor(sid) {
    this.sid = sid;
    this.events = [];
    this.pending = new Map(); // canlı: 'model' ya da call_id → kayıt
    this.filter = 'all';
    this.query = '';
    this.turn = 'all';
    this.selected = null;
    this.summaryEl = h('div', { class: 'tj-summary' });
    this.overviewEl = h('div', { class: 'tj-overview' });
    this.turnSel = h('select', { class: 'small', onchange: (e) => { this.turn = e.target.value; this.render(); } });
    const filterSel = h('select', { class: 'small', onchange: (e) => { this.filter = e.target.value; this.render(); } },
      h('option', { value: 'all' }, 'Tümü'), h('option', { value: 'model' }, 'Model çağrıları'), h('option', { value: 'tool' }, 'Araç çağrıları'), h('option', { value: 'error' }, 'Hatalar'));
    const search = h('input', { class: 'small', placeholder: 'Ara…', oninput: (e) => { this.query = e.target.value.toLowerCase(); this.renderLedger(); } });
    this.ledgerEl = h('div', { class: 'tj-ledger' });
    this.inspectorEl = h('div', { class: 'tj-inspector hidden' });
    this.el = h('div', { class: 'tj' },
      h('div', { class: 'tj-toolbar' }, this.turnSel, filterSel, search,
        h('button', { class: 'btn small', title: 'Yenile', onclick: () => this.load() }, '↻')),
      this.summaryEl, this.overviewEl, this.ledgerEl, this.inspectorEl);
    S.views.add(this);
    this.tick = setInterval(() => { if (this.pending.size) this.render(); }, 1000);
  }

  dispose() { S.views.delete(this); clearInterval(this.tick); }

  async load() {
    const evs = await call(() => rpc('sessions', 'events', { session_id: this.sid, start: 0 }));
    if (!evs) return;
    this.events = evs;
    this.pending.clear();
    this.render();
  }

  onEvent(ev) {
    if (ev.seq < this.events.length) return;
    if (ev.seq > this.events.length) { this.load(); return; }
    this.events.push(ev);
    if (ev.type === 'assistant/message' || (ev.type === 'error' && ev.data.request)) this.pending.delete('model');
    if (ev.type === 'tool/result') this.pending.delete(ev.data.call_id);
    if (ev.type === 'turn/end') this.pending.clear();
    this.render();
  }

  onStream(chunk) {
    if (chunk.type === 'step_start') {
      this.pending.set('model', { kind: 'model', pending: true, ts: chunk.ts, request: chunk.request, turn: this.currentTurn() });
      this.render();
    } else if (chunk.type === 'tool_start') {
      this.pending.set(chunk.call.id, { kind: 'tool', pending: true, ts: chunk.ts, name: chunk.call.name, args: chunk.call.arguments, turn: this.currentTurn() });
      this.render();
    }
  }

  onStatus() {}

  currentTurn() { return this.events.filter((e) => e.type === 'turn/start').length; }

  records() {
    const recs = [];
    const calls = new Map();
    const turns = [];
    let turn = 0; let modelNo = 0;
    for (const ev of this.events) {
      const d = ev.data || {};
      switch (ev.type) {
        case 'turn/start':
          turn += 1;
          turns.push({ turn, ts: ev.ts, end: null, reason: null, steps: 0 });
          break;
        case 'turn/end': {
          const t = turns[turns.length - 1];
          if (t) Object.assign(t, { end: ev.ts, reason: d.reason, steps: d.steps });
          break;
        }
        case 'user/message':
          recs.push({ kind: 'user', turn, seq: ev.seq, ts: ev.ts, end: ev.ts, text: d.content, source: d.source });
          break;
        case 'assistant/message': {
          modelNo += 1;
          const tm = d.timing || {};
          const rec = {
            kind: 'model', no: modelNo, turn, seq: ev.seq, ts: tm.start ?? ev.ts, end: tm.end ?? ev.ts,
            first: tm.first_token, model: d.model, usage: d.usage || {}, request: d.request || {}, finish: d.finish_reason,
            content: d.content, reasoning: d.reasoning, tool_calls: d.tool_calls || [],
          };
          recs.push(rec);
          for (const tc of rec.tool_calls) calls.set(tc.id, tc);
          break;
        }
        case 'tool/result': {
          const tc = calls.get(d.call_id) || {};
          const m = d.meta || {};
          recs.push({
            kind: 'tool', turn, seq: ev.seq, ts: m.start ?? ev.ts, end: m.end ?? ev.ts, run: m.run_start,
            name: d.name, args: tc.arguments, is_error: d.is_error, content: d.content, truncated: d.truncated,
            approval: m.approval, access: m.access,
          });
          break;
        }
        case 'error': {
          const tm = d.timing || {};
          recs.push({ kind: 'error', turn, seq: ev.seq, ts: tm.start ?? ev.ts, end: tm.end ?? ev.ts, message: d.message, request: d.request, errKind: d.kind });
          break;
        }
        case 'access/grant':
          recs.push({ kind: 'access', turn, seq: ev.seq, ts: ev.ts, end: ev.ts, path: d.path, write: d.write, by: d.by });
          break;
        default:
          break;
      }
    }
    for (const p of this.pending.values()) recs.push({ ...p, end: Date.now() / 1000 });
    return { recs, turns };
  }

  render() {
    const { recs, turns } = this.records();
    // tur seçici
    const opts = [['all', 'Bütün turlar'], ...turns.map((t) => [String(t.turn), `Tur ${t.turn} · ${fmtClock(t.ts)}`])];
    if (this.turnSel.options.length !== opts.length) {
      this.turnSel.replaceChildren(...opts.map(([v, l]) => h('option', { value: v }, l)));
      this.turnSel.value = this.turn;
    }
    const inTurn = (r) => this.turn === 'all' || String(r.turn) === this.turn;
    this.recs = recs.filter(inTurn);
    this.turns = turns.filter(inTurn);
    this.renderSummary();
    this.renderOverview();
    this.renderLedger();
  }

  renderSummary() {
    const models = this.recs.filter((r) => r.kind === 'model' && !r.pending);
    const tools = this.recs.filter((r) => r.kind === 'tool' && !r.pending);
    const sum = (arr, f) => arr.reduce((a, r) => a + (f(r) || 0), 0);
    const inTok = sum(models, (r) => r.usage.prompt_tokens);
    const outTok = sum(models, (r) => r.usage.completion_tokens);
    const mTime = sum(models, (r) => r.end - r.ts);
    const tTime = sum(tools, (r) => r.end - (r.run ?? r.ts));
    const errors = this.recs.filter((r) => r.kind === 'error' || r.is_error).length;
    const stat = (label, value) => h('div', { class: 'stat' }, h('div', { class: 'v' }, value), h('div', { class: 'l' }, label));
    this.summaryEl.replaceChildren(
      stat('model çağrısı', models.length), stat('araç çağrısı', tools.length),
      stat('girdi token', fmtNum(inTok)), stat('çıktı token', fmtNum(outTok)),
      stat('model süresi', fmtDur(mTime)), stat('araç süresi', fmtDur(tTime)),
      ...(errors ? [stat('hata', errors)] : []));
  }

  renderOverview() {
    const spans = this.recs.filter((r) => r.kind === 'model' || r.kind === 'tool' || (r.kind === 'error' && r.request));
    if (!spans.length) { this.overviewEl.replaceChildren(h('div', { class: 'muted', style: 'padding:6px' }, 'Henüz çağrı yok')); return; }
    const t0 = Math.min(...spans.map((r) => r.ts));
    const t1 = Math.max(...spans.map((r) => r.end), t0 + 0.001);
    const pct = (t) => ((t - t0) / (t1 - t0)) * 100;
    const lane = (label, items) => h('div', { class: 'lane' }, h('span', { class: 'lane-label' }, label),
      h('div', { class: 'lane-track' }, ...items.map((r) => {
        const left = pct(r.ts); const width = Math.max(pct(r.end) - left, 0.4);
        const bar = h('div', {
          class: `bar ${r.kind}${r.pending ? ' pending' : ''}${r.is_error || r.kind === 'error' ? ' err' : ''}${this.selected === r.seq ? ' sel' : ''}`,
          style: `left:${left}%;width:${width}%`,
          title: `${r.kind === 'tool' ? r.name : r.kind === 'model' ? `Model #${r.no || ''}` : 'Hata'} · ${fmtDur(r.end - r.ts)} · ${fmtClock(r.ts)}`,
          onclick: () => r.seq !== undefined && this.select(r),
        });
        if (r.kind === 'model' && r.first) {
          bar.append(h('div', { class: 'ttft', style: `width:${Math.min(100, ((r.first - r.ts) / Math.max(r.end - r.ts, 0.001)) * 100)}%` }));
        }
        return bar;
      })));
    this.overviewEl.replaceChildren(
      lane('Model', spans.filter((r) => r.kind !== 'tool')),
      lane('Araç', spans.filter((r) => r.kind === 'tool')),
      h('div', { class: 'axis' }, h('span', {}, fmtClock(t0)), h('span', {}, fmtDur(t1 - t0)), h('span', {}, fmtClock(t1))));
  }

  renderLedger() {
    const q = this.query;
    const match = (r) => {
      if (this.filter === 'model' && r.kind !== 'model') return false;
      if (this.filter === 'tool' && r.kind !== 'tool') return false;
      if (this.filter === 'error' && !(r.kind === 'error' || r.is_error)) return false;
      if (!q) return true;
      return [r.name, r.text, r.content, r.args, r.model, r.message, r.path].some((x) => x && String(x).toLowerCase().includes(q));
    };
    const stick = this.ledgerEl.scrollHeight - this.ledgerEl.scrollTop - this.ledgerEl.clientHeight < 60;
    const frag = document.createDocumentFragment();
    for (const t of this.turns) {
      const rows = this.recs.filter((r) => r.turn === t.turn && match(r));
      const dur = t.end ? fmtDur(t.end - t.ts) : 'sürüyor';
      frag.append(h('div', { class: 'tj-turn' }, `Tur ${t.turn}`, h('span', { class: 'muted' }, ` · ${fmtClock(t.ts)} · ${dur}${t.steps ? ` · ${t.steps} adım` : ''}${t.reason ? ` · ${t.reason}` : ''}`)));
      for (const r of rows) frag.append(this.row(r, t.ts));
    }
    const orphans = this.recs.filter((r) => r.turn === 0 && match(r));
    for (const r of orphans) frag.append(this.row(r, r.ts));
    this.ledgerEl.replaceChildren(frag);
    if (!this.turns.length && !orphans.length) this.ledgerEl.append(h('div', { class: 'empty' }, 'Kayıt yok'));
    if (stick) this.ledgerEl.scrollTop = this.ledgerEl.scrollHeight;
  }

  row(r, base) {
    const off = h('span', { class: 'off' }, `+${fmtDur(r.ts - base)}`);
    let kind; let main; let side = '';
    if (r.kind === 'user') {
      kind = h('span', { class: 'k user' }, r.source && r.source !== 'user' ? (SOURCES[r.source] || r.source) : 'Kullanıcı');
      main = String(r.text).slice(0, 160);
    } else if (r.kind === 'model') {
      kind = h('span', { class: 'k model' }, r.pending ? 'Model …' : `Model #${r.no}`);
      const req = r.request || {};
      main = r.pending
        ? `${req.messages ?? '?'} mesaj · ${(req.tools || []).length} araç · yanıt bekleniyor`
        : `${r.model || ''} · ${req.messages ?? '?'} mesaj · ${(req.tools || []).length} araç · ↑${fmtNum(r.usage.prompt_tokens)} ↓${fmtNum(r.usage.completion_tokens)}`
          + (r.first ? ` · TTFT ${fmtDur(r.first - r.ts)}` : '') + (r.tool_calls.length ? ` · ${r.tool_calls.length} araç çağrısı` : '')
          + (req.attempts > 1 ? ` · ${req.attempts} deneme` : '');
      side = r.pending ? fmtDur(Date.now() / 1000 - r.ts) : fmtDur(r.end - r.ts);
    } else if (r.kind === 'tool') {
      kind = h('span', { class: 'k tool' + (r.is_error ? ' err' : '') }, r.name);
      main = toolHint(r.args) + (r.approval ? ` · ${r.approval}` : '');
      side = r.pending ? `${fmtDur(Date.now() / 1000 - r.ts)}…` : fmtDur(r.end - r.ts);
    } else if (r.kind === 'error') {
      kind = h('span', { class: 'k err' }, r.errKind === 'cancelled' ? 'Durduruldu' : 'Hata');
      main = r.message;
      side = r.request ? fmtDur(r.end - r.ts) : '';
    } else if (r.kind === 'access') {
      kind = h('span', { class: 'k access' }, 'Erişim');
      main = `${r.path} (${r.write ? 'okuma+yazma' : 'okuma'}, ${r.by})`;
    }
    return h('div', {
      class: 'tj-row' + (r.pending ? ' pending' : '') + (this.selected === r.seq && r.seq !== undefined ? ' sel' : ''),
      onclick: () => r.seq !== undefined && this.select(r),
    }, off, kind, h('span', { class: 'main' }, main), h('span', { class: 'dur' }, side));
  }

  async select(r) {
    this.selected = r.seq;
    this.renderLedger();
    this.renderOverview();
    const el = this.inspectorEl;
    el.classList.remove('hidden');
    const tabsEl = h('div', { class: 'tabs' });
    const content = h('div', { class: 'tab-body' });
    const tabs = [];
    const raw = async () => {
      const ev = await rpc('sessions', 'event', { session_id: this.sid, seq: r.seq });
      return h('pre', {}, JSON.stringify(ev, null, 2));
    };
    const kv = (rows) => h('table', { class: 'kv-table' }, ...rows.filter(Boolean).map(([k, v]) => h('tr', {}, h('th', {}, k), h('td', {}, v ?? '-'))));
    if (r.kind === 'model') {
      tabs.push(['Girdi', async () => {
        const req = await rpc('sessions', 'request', { session_id: this.sid, seq: r.seq });
        return h('div', {},
          h('div', { class: 'muted' }, `${req.messages.length} mesaj · araçlar: ${(req.tools || []).join(', ') || '-'}`),
          ...req.messages.map((m, i) => h('details', { class: 'msg-io', open: i === req.messages.length - 1 },
            h('summary', {}, h('span', { class: 'k ' + m.role }, m.role), ' ',
              h('span', { class: 'muted' }, String(m.content ?? '').slice(0, 100) || (m.tool_calls ? `${m.tool_calls.length} araç çağrısı` : ''))),
            h('pre', {}, m.content ?? ''), m.tool_calls ? h('pre', {}, pretty(m.tool_calls)) : null)));
      }]);
      tabs.push(['Çıktı', async () => h('div', {},
        r.reasoning ? h('details', { class: 'reasoning', open: true }, h('summary', {}, 'Düşünce'), h('div', {}, r.reasoning)) : null,
        r.content ? mdBlock(r.content, this.sid) : h('div', { class: 'muted' }, '(metin yok)'),
        ...r.tool_calls.map((tc) => h('div', {}, h('strong', { class: 'mono' }, tc.name), h('pre', {}, pretty(tc.arguments)))))]);
      tabs.push(['Zamanlama', async () => {
        const total = r.end - r.ts; const ttft = r.first ? r.first - r.ts : null;
        const out = r.usage.completion_tokens; const decode = r.first ? r.end - r.first : null;
        return kv([['Başlangıç', fmtClock(r.ts)], ['Bitiş', fmtClock(r.end)], ['Toplam süre', fmtDur(total)],
          ['İlk token (TTFT)', fmtDur(ttft)], ['Üretim süresi', fmtDur(decode)],
          ['Hız', out && decode ? `${(out / decode).toFixed(1)} token/sn` : '-'],
          ['Girdi token', fmtNum(r.usage.prompt_tokens)], ['Çıktı token', fmtNum(out)],
          ['Model', r.model], ['Bitiş nedeni', r.finish], ['Deneme', r.request.attempts],
          ['Mesaj sayısı', r.request.messages], ['Araç sayısı', (r.request.tools || []).length]]);
      }]);
    } else if (r.kind === 'tool') {
      tabs.push(['Girdi', async () => h('pre', {}, pretty(r.args))]);
      tabs.push(['Çıktı', async () => {
        if (!r.truncated) return h('pre', {}, r.content);
        const ev = await rpc('sessions', 'event', { session_id: this.sid, seq: r.seq });
        return h('pre', {}, ev.data.content);
      }]);
      tabs.push(['Zamanlama', async () => {
        const wait = r.run ? r.run - r.ts : null;
        return kv([['Başlangıç', fmtClock(r.ts)], ['Bitiş', fmtClock(r.end)], ['Toplam', fmtDur(r.end - r.ts)],
          ['Onay bekleme', fmtDur(wait)], ['Çalışma', fmtDur(r.run ? r.end - r.run : null)],
          ['Onay', r.approval], ['Erişim', (r.access || []).join('; ') || '-'], ['Durum', r.is_error ? 'hata' : 'başarılı']]);
      }]);
    } else if (r.kind === 'user') {
      tabs.push(['Mesaj', async () => h('pre', {}, r.text)]);
    } else {
      tabs.push(['Ayrıntı', async () => h('pre', {}, r.message || r.path || '')]);
    }
    tabs.push(['Ham', raw]);
    const show = async (i) => {
      [...tabsEl.children].forEach((c, j) => c.classList.toggle('active', i === j));
      content.replaceChildren(h('div', { class: 'muted' }, 'yükleniyor…'));
      try { content.replaceChildren(await tabs[i][1]()); } catch (e) { content.replaceChildren(h('div', { class: 'notice err' }, e.message)); }
    };
    tabsEl.append(...tabs.map(([label], i) => h('span', { class: 'tab', onclick: () => show(i) }, label)),
      h('span', { class: 'spacer' }), h('button', { class: 'btn small', onclick: () => { el.classList.add('hidden'); this.selected = null; this.renderLedger(); this.renderOverview(); } }, '×'));
    el.replaceChildren(tabsEl, content);
    show(r.kind === 'model' ? 2 : 0);
  }
}

// ================================================================== WebSocket
function connectWs(delay = 500) {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  S.ws = ws;
  ws.onmessage = (e) => onWs(JSON.parse(e.data));
  ws.onopen = () => { delay = 500; };
  ws.onclose = (e) => {
    if (S.ws !== ws) return;
    if (e.code === 4401) { showLogin(); return; }
    setTimeout(() => connectWs(Math.min(delay * 2, 10000)), delay * (0.5 + Math.random() / 2));
  };
}

let sessionsReload = null;
function reloadSessionsSoon() {
  clearTimeout(sessionsReload);
  sessionsReload = setTimeout(loadSessions, 300);
}

function forViews(sid, fn) { for (const v of S.views) if (v.sid === sid) fn(v); }

function onWs(m) {
  switch (m.t) {
    case 'ready':
      // yeniden bağlanınca kaçırılan olaylar için açık görünümleri tazele
      if (S.wsConnectedBefore) {
        for (const v of S.views) v.load();
        loadApprovals();
        loadSessions();
      }
      S.wsConnectedBefore = true;
      break;
    case 'event':
      forViews(m.sid, (v) => v.onEvent(m.ev));
      break;
    case 'stream':
      forViews(m.sid, (v) => v.onStream(m.chunk));
      if (S.page?.sid === m.sid) S.page.onStream(m.chunk);
      break;
    case 'status': {
      forViews(m.sid, (v) => v.onStatus(m.status));
      const s = S.sessions.find((x) => x.id === m.sid);
      if (s) { s.status = m.status; renderSessionList(); }
      break;
    }
    case 'sessions':
      reloadSessionsSoon();
      break;
    case 'meta':
      forViews(m.sid, (v) => v.onMetaUpdate?.(m.meta));
      break;
    case 'approval':
      S.approvals.push(m.approval);
      S.page?.renderApprovals();
      if (!S.page || (S.page.sid !== m.approval.root_session_id && S.page.sid !== m.approval.session_id)) toast(`Onay bekleniyor: ${m.approval.title}`);
      break;
    case 'approval_resolved':
      S.approvals = S.approvals.filter((a) => a.id !== m.id);
      S.page?.renderApprovals();
      break;
    case 'project':
      onProjectEvent(m.pid);
      break;
    case 'schedules':
      if (S.route.view === 'schedules') refreshScheduleTable();
      break;
    case 'subagents':
      if (S.route.view === 'subagents') viewSubagents();
      break;
    case 'plugins':
      if (S.route.view === 'plugins') viewPlugins();
      break;
    case 'mcp':
      if (S.route.view === 'mcp') viewMcp();
      break;
    case 'skills':
      if (S.route.view === 'skills') viewSkills();
      break;
    default:
      break;
  }
}

setInterval(() => { if (S.ws?.readyState === 1) S.ws.send('{"t":"ping"}'); }, 25000);

function switchEl(checked, disabled, onChange) {
  const input = h('input', { type: 'checkbox', checked, disabled });
  input.addEventListener('change', () => onChange(input.checked));
  return h('label', { class: 'switch', style: 'margin:0' }, input, h('span'));
}

// ================================================================== zamanlanmış görevler
const CRON_PRESETS = [
  ['', 'Hazır seçim…'], ['0 9 * * *', 'Her gün 09:00'], ['0 9 * * 1-5', 'Hafta içi 09:00'],
  ['0 * * * *', 'Saat başı'], ['*/15 * * * *', '15 dakikada bir'], ['30 8 * * 1', 'Pazartesi 08:30'], ['0 18 * * 5', 'Cuma 18:00'],
];

// Form bir kez çizilir; görevler değiştikçe sadece tablo yenilenir (yazılan form silinmez).
// ================================================================== tanımlı alt ajanlar
async function editSubagent(a, allTools, prefill = {}) {
  const v = a || prefill;
  const toolBox = h('div', { class: 'tool-grid' }, ...allTools.map((t) => h('label', { class: 'row' },
    h('input', { type: 'checkbox', name: `tool:${t}`, checked: v.tools ? v.tools.includes(t) : false }), ' ', h('span', { class: 'mono' }, t))));
  const allBox = h('input', { type: 'checkbox', name: 'all_tools', checked: !v.tools });
  const extra = h('div', {}, h('label', { class: 'row' }, allBox, ' Ebeveynin bütün araçlarını kullanabilsin'), toolBox);
  allBox.addEventListener('change', () => toolBox.classList.toggle('disabled', allBox.checked));
  toolBox.classList.toggle('disabled', allBox.checked);
  const res = await dialog(a ? `Alt ajanı düzenle: ${a.name}` : 'Alt ajan ekle', [
    { name: 'name', label: 'Ad (küçük harf, rakam, - _)', value: v.name || '', required: true, placeholder: 'kod-inceleyici' },
    { name: 'description', label: 'Ne zaman kullanılır (ana ajan bunu görür)', value: v.description || '', required: true },
    { name: 'instructions', label: 'Talimatlar (alt ajanın sistem prompt\'u; claudecode/* modellerinde Claude Code\'un sistem prompt\'una eklenir)', type: 'textarea', rows: 7, value: v.instructions || '' },
    { name: 'model', label: 'Model', type: 'select', value: v.model || '', options: [['', 'Ebeveynin modeli'], ...S.me.models.map((m) => [m.ref, m.ref])] },
    { name: 'read_paths', label: 'Okuyabileceği klasörler (her satıra bir yol, altları dahil)', type: 'textarea', rows: 2, value: pathLines(v.paths, false) },
    { name: 'write_paths', label: 'Yazabileceği klasörler (okuma dahil, altları dahil)', type: 'textarea', rows: 2, value: pathLines(v.paths, true) },
  ], 'Kaydet', null, h('div', {}, extra, h('p', { class: 'muted' }, PATH_HELP + ' Bu alt ajan, oturumda verilen klasörlere ek olarak buradakilere her zaman erişir (ana oturumda tanımlı olmasa da, zamanlanmış görevlerde de).')));
  if (!res) return undefined;
  const tools = res.all_tools === 'on' ? null : allTools.filter((t) => res[`tool:${t}`] === 'on');
  const ok = await call(() => rpc('subagents', 'save', {
    name: res.name, description: res.description, instructions: res.instructions,
    tools, model: res.model || null, original_name: a?.name || null,
    paths: pathEntries(res.read_paths, res.write_paths),
  }), 'Kaydedildi');
  if (ok && S.route.view === 'subagents') viewSubagents();
  return ok;
}

async function saveAsProfile(view) {
  const data = await call(() => rpc('subagents', 'list'));
  if (!data) return;
  const first = view.events.find((e) => e.type === 'user/message');
  const task = first ? String(first.data.content).split('Görev:\n').pop() : '';
  const name = String(view.meta?.title || '').split(':')[0].toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 30) || 'alt-ajan';
  await editSubagent(null, data.tools, { name, description: '', instructions: `Aşağıdakine benzer görevleri yürütürsün:\n${task}` });
}

// ================================================================== eklentiler
async function viewPlugins() {
  const data = await call(() => rpc('plugins', 'list'));
  if (data === undefined) return;
  const stateBadge = (p) => {
    const cls = { running: 'ok', failed: 'err', waiting: 'warn', disabled: '' }[p.state] ?? '';
    const label = { running: 'çalışıyor', failed: 'hata', waiting: 'bekliyor', disabled: 'kapalı' }[p.state] || p.state;
    return h('span', { class: 'badge ' + cls }, label);
  };
  $('#main').replaceChildren(h('div', { class: 'page' },
    h('h2', {}, 'Eklentiler'),
    h('p', { class: 'sub' }, 'Değişiklikler profil dosyasına yazılır ve hemen uygulanır; bağımlı eklentiler kendiliğinden durup yeniden başlar. Korunan eklentiler kapatılamaz. Yeni eklenti paketleri sunucuda pip ile kurulur, burada etkinleştirilir.'),
    h('div', { class: 'card' }, h('strong', {}, 'Bundle\'lar'),
      h('table', {}, ...data.bundles.map((b) => h('tr', {},
        h('td', {}, h('strong', {}, b.name), b.error ? h('div', { class: 'muted', style: 'color:var(--err)' }, b.error) : h('div', { class: 'muted mono' }, b.ref || '')),
        h('td', { style: 'width:60px' }, switchEl(b.enabled, b.builtin, async (v) => { await call(() => rpc('plugins', 'set_bundle', { bundle: b.name, enabled: v }), 'Uygulandı'); viewPlugins(); })))))),
    h('div', { class: 'card' }, h('strong', {}, 'Eklenti satırları'),
      h('table', {}, h('tr', {}, ...['Eklenti', 'Durum', 'Sağlar', 'Kaynak', 'Açık'].map((t) => h('th', {}, t))),
        ...data.plugins.map((p) => h('tr', {},
          h('td', {}, h('strong', { class: 'mono' }, p.id), p.protected ? h('span', { class: 'badge', style: 'margin-left:6px' }, 'korunan') : null,
            h('div', { class: 'muted' }, p.description || p.module)),
          h('td', {}, stateBadge(p),
            p.missing?.length ? h('div', { class: 'muted' }, 'eksik: ' + p.missing.join(', ')) : null,
            p.error ? h('div', { class: 'muted', style: 'color:var(--err)' }, p.error) : null,
            p.state === 'failed' ? h('button', { class: 'btn small', onclick: async () => { await call(() => rpc('plugins', 'retry', { plugin_id: p.id })); viewPlugins(); } }, 'Tekrar dene') : null),
          h('td', { class: 'mono muted' }, (p.provides || []).join(', ')),
          h('td', { class: 'muted' }, p.source),
          h('td', {}, switchEl(!p.disabled, p.protected, async (v) => { await call(() => rpc('plugins', 'set_enabled', { plugin_id: p.id, enabled: v }), v ? 'Açıldı' : 'Kapatıldı'); viewPlugins(); }))))))));
}

// ================================================================== kullanıcılar
async function viewUsers() {
  const users = await call(() => rpc('users', 'list'));
  if (users === undefined) return;
  $('#main').replaceChildren(h('div', { class: 'page' },
    h('h2', {}, 'Kullanıcılar'),
    h('p', { class: 'sub' }, 'Her kullanıcının ayrı oturumları ve çalışma dizini vardır. Dış API anahtarları config.yaml içinde tanımlanır (python -m harness apikey new).'),
    h('div', { class: 'card' },
      h('div', { class: 'row' }, h('span', { class: 'spacer' }), h('button', { class: 'btn primary', onclick: addUser }, '+ Kullanıcı ekle')),
      h('table', {}, h('tr', {}, ...['Kullanıcı', 'Rol', 'Oluşturma', 'Etkin', ''].map((t) => h('th', {}, t))),
        ...users.map((u) => h('tr', {},
          h('td', {}, u.username),
          h('td', {}, h('select', { style: 'width:auto', disabled: u.id === S.me.user.id, onchange: (e) => call(() => rpc('users', 'update', { user_id: u.id, role: e.target.value }), 'Güncellendi') },
            h('option', { value: 'user', selected: u.role === 'user' }, 'kullanıcı'), h('option', { value: 'admin', selected: u.role === 'admin' }, 'yönetici'))),
          h('td', {}, fmtTime(u.created_at)),
          h('td', {}, switchEl(!u.disabled, u.id === S.me.user.id, (v) => call(() => rpc('users', 'update', { user_id: u.id, disabled: !v }), 'Güncellendi'))),
          h('td', {}, h('button', { class: 'btn small', onclick: async () => {
            const v = await dialog(`${u.username} için yeni parola`, [{ name: 'password', label: 'Parola (en az 8 karakter)', type: 'password', required: true }]);
            if (v) call(() => rpc('users', 'update', { user_id: u.id, password: v.password }), 'Parola güncellendi');
          } }, 'Parola sıfırla'))))))));
}

async function addUser() {
  const v = await dialog('Kullanıcı ekle', [
    { name: 'username', label: 'Kullanıcı adı', required: true },
    { name: 'password', label: 'Parola (en az 8 karakter)', type: 'password', required: true },
    { name: 'role', label: 'Rol', type: 'select', value: 'user', options: [['user', 'kullanıcı'], ['admin', 'yönetici']] },
  ], 'Ekle');
  if (v && await call(() => rpc('users', 'create', v), 'Eklendi')) viewUsers();
}

initPages({ h, $, rpc, call, toast, dialog, S, MODES, PATH_HELP, fmtTime, fmtBytes, pathCell, pathLines, pathEntries, pathSummary, parseDateTime, switchEl, newSession, editMcp, testMcp, editSkill, skillFiles, editSubagent });
initProjects({ h, rpc, call, toast, dialog, fmtClock, S, MODES, approvalCard, mdBlock, $ });
boot();
