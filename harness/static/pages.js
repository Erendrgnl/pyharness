// Yönetim sayfaları: Alt ajanlar, Zamanlanmış görevler, MCP sunucuları, Skill'ler.
// Kart tabanlı, arama/süzgeçli, küp simgeli görünüm. İş mantığı (RPC çağrıları, düzenleme diyalogları) app.js'te kalır;
// app.js initPages ile ortak yardımcıları verir.

let A = null;
export function initPages(api) { A = api; }

// ------------------------------------------------------------------ simgeler (24x24, çizgi)
const ICON = {
  agents: '<path d="M16 21v-2a4 4 0 00-4-4H6a4 4 0 00-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 00-3-3.87M16 3.13a4 4 0 010 7.75"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  plug: '<path d="M9 2v6M15 2v6M7 8h10v4a5 5 0 01-10 0V8zM12 17v5"/>',
  book: '<path d="M4 5a2 2 0 012-2h12v16H6a2 2 0 00-2 2V5z"/><path d="M8 7h6M8 11h6"/>',
  terminal: '<path d="M4 17l6-5-6-5M12 19h8"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 010 18M12 3a14 14 0 000 18"/>',
  cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
  folder: '<path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V7z"/>',
  file: '<path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8l-5-5z"/><path d="M14 3v5h5"/>',
  tool: '<path d="M14.7 6.3a4 4 0 005 5L21 13l-8 8-4-4 8-8-2.3-2.7zM3 21l4-4"/>',
  play: '<path d="M7 4l13 8-13 8V4z"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4"/>',
  trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',
  chat: '<path d="M21 12a8 8 0 01-11.6 7.1L4 20l1-4.6A8 8 0 1121 12z"/>',
  refresh: '<path d="M20 11a8 8 0 10-2.3 5.7M20 4v7h-7"/>',
  check: '<path d="M5 12l5 5 9-10"/>',
  alert: '<path d="M12 3l10 18H2L12 3zM12 10v5M12 18v.5"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.5"/>',
  upload: '<path d="M12 16V4M7 9l5-5 5 5M4 20h16"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  bolt: '<path d="M13 2L4 14h7l-1 8 9-12h-7l1-8z"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 018 0v3"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
  repeat: '<path d="M17 2l4 4-4 4M3 12V10a4 4 0 014-4h14M7 22l-4-4 4-4M21 12v2a4 4 0 01-4 4H3"/>',
};

function svgEl(name, cls = '') {
  const ns = 'http://www.w3.org/2000/svg';
  const s = document.createElementNS(ns, 'svg');
  s.setAttribute('viewBox', '0 0 24 24');
  s.setAttribute('class', `ic ${cls}`);
  s.setAttribute('aria-hidden', 'true');
  s.innerHTML = ICON[name] || '';
  return s;
}

// küp zemin + ortada çizgi simgesi (kenar çubuğundaki küp simgeleriyle aynı dil)
function cubeTile(fx, glyph, size = 'md') {
  const ns = 'http://www.w3.org/2000/svg';
  const bg = document.createElementNS(ns, 'svg');
  bg.setAttribute('class', 'cube-bg');
  const use = document.createElementNS(ns, 'use');
  use.setAttribute('href', '#cube');
  bg.append(use);
  return A.h('span', { class: `cube-tile ${size} fx-${fx}` }, bg, svgEl(glyph, 'glyph'));
}

const PALETTE = ['teal', 'purple', 'orange', 'yellow', 'green', 'blue', 'primary'];
function hashFx(name) { let x = 0; for (const c of String(name)) x = (x * 31 + c.charCodeAt(0)) >>> 0; return PALETTE[x % PALETTE.length]; }

function chip(icon, text, { title = '', cls = '' } = {}) {
  return A.h('span', { class: `mg-chip ${cls}`, title }, icon ? svgEl(icon) : null, text);
}

function iconBtn(icon, title, onclick, cls = '') {
  return A.h('button', { class: `mg-ib ${cls}`, type: 'button', title, 'aria-label': title, onclick }, svgEl(icon));
}

function textBtn(icon, label, onclick, cls = '') {
  return A.h('button', { class: `btn small mg-tb ${cls}`, type: 'button', onclick }, icon ? svgEl(icon) : null, label);
}

function pageHeader({ fx, glyph, title, desc, stats = [], actions = [] }) {
  const { h } = A;
  return h('div', { class: `mg-head fx-${fx}` },
    h('div', { class: 'mg-head-main' }, cubeTile(fx, glyph, 'lg'),
      h('div', { class: 'mg-head-text' }, h('h2', {}, title), h('p', { class: 'sub' }, desc),
        stats.length ? h('div', { class: 'mg-stats' }, ...stats.map((s) => h('span', { class: 'mg-stat' }, h('b', {}, String(s.value)), ' ', s.label))) : null)),
    actions.length ? h('div', { class: 'mg-actions' }, ...actions) : null);
}

function note(kind, text) {
  return A.h('div', { class: `mg-note ${kind}` }, svgEl(kind === 'warn' ? 'alert' : 'info'), A.h('span', {}, text));
}

// Arama + süzgeç çubuğu; durum modül düzeyinde saklanır, yeniden çizimde korunur.
const UI = {}; // sayfa → {q, filter}
function toolbar(page, filters, onChange, placeholder) {
  const { h } = A;
  const st = (UI[page] ||= { q: '', filter: 'all' });
  const input = h('input', { type: 'search', class: 'mg-search-input', placeholder, value: st.q, 'aria-label': placeholder });
  input.addEventListener('input', () => { st.q = input.value; onChange(); });
  const chips = h('div', { class: 'mg-filters' });
  const drawChips = () => chips.replaceChildren(...filters.map((f) => h('button', {
    type: 'button', class: 'mg-filter' + (st.filter === f.key ? ' on' : ''),
    onclick: () => { st.filter = f.key; drawChips(); onChange(); },
  }, f.label, h('span', { class: 'n' }, String(f.count)))));
  drawChips();
  return h('div', { class: 'mg-toolbar' }, h('label', { class: 'mg-search' }, svgEl('search'), input), chips);
}

function empty({ fx, glyph, title, text, actions = [], templates = null }) {
  const { h } = A;
  return h('div', { class: 'mg-empty' },
    h('div', { class: 'mg-empty-art' }, ...[fx, 'primary', 'purple'].map((c, i) => h('span', { class: `e${i}` }, cubeTile(c === fx && i === 0 ? fx : c, i === 0 ? glyph : (i === 1 ? 'bolt' : 'file'), 'xl')))),
    h('h3', {}, title), h('p', { class: 'muted' }, text),
    actions.length ? h('div', { class: 'mg-empty-actions' }, ...actions) : null,
    templates ? h('div', { class: 'mg-templates' }, h('div', { class: 'mg-templates-title' }, 'Hızlı başlangıç şablonları'),
      h('div', { class: 'mg-templates-row' }, ...templates)) : null);
}

function matchesQuery(q, ...fields) {
  q = (q || '').trim().toLowerCase();
  return !q || fields.some((f) => String(f || '').toLowerCase().includes(q));
}

function render(root) {
  const main = A.$('#main');
  const old = main.querySelector('.page');
  const top = old ? old.scrollTop : 0;
  main.replaceChildren(root);
  root.scrollTop = top;
}

// switch + etiket
function toggle(checked, label, onChange) {
  const { h } = A;
  return h('label', { class: 'mg-toggle', title: label }, A.switchEl(checked, false, onChange), h('span', {}, label));
}

// profil × kaynak erişim matrisi (MCP ve skill için)
function accessMatrix({ title, desc, profiles, items, getOn, onSet, labelOf, offTitle }) {
  const { h, call } = A;
  if (!profiles.length || !items.length) return null;
  return h('section', { class: 'mg-matrix card' },
    h('h3', {}, title), h('p', { class: 'muted' }, desc),
    h('div', { class: 'mg-matrix-wrap' }, h('table', {},
      h('thead', {}, h('tr', {}, h('th', {}, 'Alt ajan'), ...items.map((it) => h('th', { class: it.enabled ? '' : 'off', title: it.enabled ? '' : offTitle }, labelOf(it))))),
      h('tbody', {}, ...profiles.map((p) => h('tr', {},
        h('td', {}, h('span', { class: 'mg-mat-agent' }, cubeTile(hashFx(p.name), 'agents', 'xs'), h('b', { class: 'mono' }, p.name))),
        ...items.map((it) => h('td', { class: 'c' }, h('input', { type: 'checkbox', class: 'mg-check', checked: getOn(p, it), onchange: async (e) => {
          const next = await onSet(p, it, e.target.checked);
          if (next === false) e.target.checked = !e.target.checked;
        } })))))))));
}

// ================================================================== ALT AJANLAR
const AGENT_TEMPLATES = [
  { name: 'kod-inceleyici', description: 'Kod değişikliklerini inceler; hata, güvenlik ve okunabilirlik sorunlarını raporlar.', instructions: 'Verilen dosya ya da diff\'i dikkatle incele. Hataları, güvenlik açıklarını ve okunabilirlik sorunlarını önem sırasına göre, dosya ve satır numarasıyla listele. Kod yazma; yalnızca bulguları raporla.' },
  { name: 'arastirmaci', description: 'Çalışma dizinindeki belgeleri ve dosyaları tarayıp bir soruya kaynaklı yanıt hazırlar.', instructions: 'Soruyu yanıtlamak için dosyaları oku ve ara. Bulgularını kısa maddeler halinde, hangi dosyadan geldiklerini belirterek özetle. Emin olmadığın yerde bunu açıkça yaz.' },
  { name: 'rapor-yazari', description: 'Bulguları düzenli, okunabilir bir rapora dönüştürür.', instructions: 'Verilen bulguları başlıklı, kısa paragraflı ve tablolu bir rapora dönüştür. Önce yönetici özeti, sonra ayrıntılar. Üslup sade ve nettir.' },
  { name: 'test-yazari', description: 'Verilen kod için test senaryoları yazar ve çalıştırır.', instructions: 'Kodu incele, uç durumları da kapsayan testler yaz, çalıştır ve sonucu özetle. Başarısız test varsa nedenini açıkla.' },
];

export async function viewSubagents() {
  const { h, call, rpc, S } = A;
  const data = await call(() => rpc('subagents', 'list'));
  if (data === undefined) return;
  const agents = data.agents;
  const st = (UI.subagents ||= { q: '', filter: 'all' });
  const restricted = agents.filter((a) => a.tools).length;
  const withModel = agents.filter((a) => a.model).length;
  const withPaths = agents.filter((a) => (a.paths || []).length).length;
  const filters = [{ key: 'all', label: 'Tümü', count: agents.length }, { key: 'restricted', label: 'Kısıtlı araçlı', count: restricted },
    { key: 'model', label: 'Özel model', count: withModel }, { key: 'paths', label: 'Klasör erişimli', count: withPaths }];
  const grid = h('div', { class: 'mg-grid' });
  const draw = () => {
    const list = agents.filter((a) => matchesQuery(st.q, a.name, a.description, a.instructions)
      && (st.filter === 'all' || (st.filter === 'restricted' && a.tools) || (st.filter === 'model' && a.model) || (st.filter === 'paths' && (a.paths || []).length)));
    grid.replaceChildren(...(list.length ? list.map((a, i) => agentCard(a, i)) : [h('div', { class: 'mg-none' }, 'Eşleşen alt ajan yok.')]));
  };
  const agentCard = (a, i) => {
    const fx = hashFx(a.name);
    return h('article', { class: `mg-card fx-${fx}`, style: `--i:${i}` },
      h('div', { class: 'mg-card-top' }, cubeTile(fx, 'agents'),
        h('div', { class: 'mg-card-title' }, h('h3', { class: 'mono' }, a.name), h('span', { class: 'mg-sub' }, a.model ? `model: ${a.model}` : 'ebeveynin modeli')),
        iconBtn('edit', 'Düzenle', () => A.editSubagent(a, data.tools))),
      h('p', { class: 'mg-desc' }, a.description),
      a.instructions ? h('p', { class: 'mg-quote', title: a.instructions }, a.instructions) : null,
      h('div', { class: 'mg-chips' },
        chip('tool', a.tools ? `${a.tools.length} araç` : 'tüm araçlar', { title: a.tools ? a.tools.join(', ') : 'ebeveynin bütün araçlarını kullanabilir' }),
        chip('folder', (a.paths || []).length ? `${a.paths.length} klasör` : 'çalışma dizini', { title: (a.paths || []).map((e) => `${e.write ? 'yaz' : 'oku'}: ${e.path}`).join('\n') || 'yalnızca çalışma dizini' }),
        a.model ? chip('cpu', a.model.split('/').pop()) : null),
      h('div', { class: 'mg-card-foot' },
        textBtn('chat', 'Sohbet aç', () => A.newSession(a.name), 'primary'),
        h('span', { class: 'spacer' }),
        iconBtn('trash', 'Sil', async () => { if (confirm(`'${a.name}' silinsin mi?`) && await call(() => rpc('subagents', 'delete', { name: a.name }), 'Silindi')) viewSubagents(); }, 'danger')));
  };
  const addBtn = h('button', { class: 'btn primary mg-add', onclick: () => A.editSubagent(null, data.tools) }, svgEl('plus'), 'Alt ajan ekle');
  const root = h('div', { class: 'page mg-page' },
    pageHeader({ fx: 'teal', glyph: 'agents', title: 'Alt ajanlar',
      desc: 'Uzman ajan profilleri: ana ajan ve proje orkestratörü gerektiğinde onları adıyla çağırır. Her biri kendi talimatı, araçları ve modeliyle çalışır.',
      stats: agents.length ? [{ value: agents.length, label: 'ajan' }, { value: restricted, label: 'araç kısıtlı' }, { value: withModel, label: 'özel model' }] : [],
      actions: agents.length ? [addBtn] : [] }),
    agents.length ? toolbar('subagents', filters, draw, 'Alt ajan ara…') : null,
    agents.length ? grid : empty({ fx: 'teal', glyph: 'agents', title: 'Henüz alt ajanın yok',
      text: 'Alt ajan, belirli bir iş için hazırlanmış uzman bir profildir. Aşağıdan bir şablonla başla ya da sohbette bir alt ajanı yan panelden "Profil olarak kaydet" ile kaydet.',
      actions: [addBtn],
      templates: AGENT_TEMPLATES.map((t) => h('button', { class: 'mg-tpl', type: 'button', onclick: () => A.editSubagent(null, data.tools, t) },
        cubeTile(hashFx(t.name), 'agents', 'xs'), h('span', {}, h('b', {}, t.name), h('small', {}, t.description)))) }));
  render(root);
  if (agents.length) draw();
}

// ================================================================== ZAMANLANMIŞ GÖREVLER
const CRON_NAMES = { '0 9 * * *': 'Her gün 09:00', '0 9 * * 1-5': 'Hafta içi 09:00', '0 * * * *': 'Saat başı', '*/15 * * * *': '15 dakikada bir', '30 8 * * 1': 'Pazartesi 08:30', '0 18 * * 5': 'Cuma 18:00' };
const DOW = ['Pazar', 'Pazartesi', 'Salı', 'Çarşamba', 'Perşembe', 'Cuma', 'Cumartesi'];
function describeCron(expr) {
  if (!expr) return '';
  if (CRON_NAMES[expr]) return CRON_NAMES[expr];
  const m = /^(\d{1,2}) (\d{1,2}) \* \* (\*|[0-6])$/.exec(expr);
  if (m) {
    const t = `${m[2].padStart(2, '0')}:${m[1].padStart(2, '0')}`;
    return m[3] === '*' ? `Her gün ${t}` : `Her ${DOW[Number(m[3])]} ${t}`;
  }
  const e = /^\*\/(\d+) \* \* \* \*$/.exec(expr);
  if (e) return `${e[1]} dakikada bir`;
  return expr;
}

function relTime(ts) {
  if (!ts) return '';
  const d = ts - Date.now() / 1000;
  const a = Math.abs(d);
  const txt = a < 60 ? 'birkaç saniye' : a < 3600 ? `${Math.round(a / 60)} dk` : a < 86400 ? `${Math.floor(a / 3600)} sa ${Math.round((a % 3600) / 60)} dk` : `${Math.floor(a / 86400)} gün ${Math.floor((a % 86400) / 3600)} sa`;
  return d >= 0 ? `${txt} sonra` : `${txt} önce`;
}

const CRON_PRESETS = [['0 9 * * *', 'Her gün 09:00'], ['0 9 * * 1-5', 'Hafta içi 09:00'], ['0 * * * *', 'Saat başı'], ['*/15 * * * *', '15 dakikada bir'], ['30 8 * * 1', 'Pazartesi 08:30'], ['0 18 * * 5', 'Cuma 18:00']];

export async function viewSchedules() {
  const { h, call, rpc, toast, S } = A;
  const info = await call(() => rpc('schedules', 'info'));
  if (info === undefined) return;
  const st = (UI.schedules ||= { q: '', filter: 'all' });
  const timer = setInterval(() => {
    for (const el of document.querySelectorAll('[data-rel]')) el.textContent = relTime(Number(el.dataset.rel));
  }, 20000);
  S.page = { sid: null, dispose: () => clearInterval(timer), renderApprovals() {} };

  // --- yeni görev çekmecesi
  const err = h('div', { class: 'form-error' });
  const form = h('form', { class: 'mg-form', novalidate: true });
  const cron = h('input', { name: 'cron', placeholder: '0 9 * * 1-5', class: 'mono' });
  const cronHuman = h('span', { class: 'mg-cron-human' });
  const updHuman = () => { cronHuman.textContent = cron.value.trim() ? describeCron(cron.value.trim()) : ''; };
  cron.addEventListener('input', updHuman);
  const runAt = h('input', { name: 'run_at', type: 'text', placeholder: '31.12.2026 14:30', autocomplete: 'off', inputmode: 'numeric', maxlength: 16 });
  const cronWrap = h('div', {},
    h('label', {}, `Cron (${info.timezone})`, cron, cronHuman),
    h('div', { class: 'mg-presets' }, ...CRON_PRESETS.map(([v, l]) => h('button', { type: 'button', class: 'mg-filter', onclick: () => { cron.value = v; updHuman(); } }, l))));
  const runWrap = h('label', { class: 'hidden' }, 'Zaman (GG.AA.YYYY SS:DD, 24 saat; tarayıcının saatine göre)', runAt);
  const kind = h('div', { class: 'mg-seg' });
  let kindVal = 'cron';
  const setKind = (k) => {
    kindVal = k; err.textContent = '';
    cronWrap.classList.toggle('hidden', k !== 'cron'); runWrap.classList.toggle('hidden', k === 'cron');
    kind.replaceChildren(...[['cron', 'repeat', 'Tekrarlayan'], ['once', 'calendar', 'Tek sefer']].map(([v, ic, l]) => h('button', { type: 'button', class: v === k ? 'on' : '', onclick: () => setKind(v) }, svgEl(ic), l)));
  };
  setKind('cron');
  form.append(
    h('div', { class: 'grid2' }, h('label', {}, 'Ad', h('input', { name: 'name', placeholder: 'Sabah raporu' })), h('div', {}, h('div', { class: 'mg-label' }, 'Tür'), kind)),
    cronWrap, runWrap,
    h('label', {}, 'Talimat (ajana verilecek)', h('textarea', { name: 'prompt', rows: 3, placeholder: 'Çalışma dizinindeki logs/ klasörünü incele ve hataları özetle…' })),
    h('div', { class: 'grid2' },
      h('label', {}, 'İzin modu', h('select', { name: 'mode' }, h('option', { value: 'read-only' }, A.MODES['read-only']), h('option', { value: 'auto' }, A.MODES.auto))),
      h('label', {}, 'Model', h('select', { name: 'model' }, h('option', { value: '' }, 'Varsayılan'), ...S.me.models.map((m) => h('option', { value: m.ref }, m.ref))))),
    h('label', { class: 'row' }, h('input', { type: 'checkbox', name: 'reuse_session' }), ' Her çalışmada aynı oturumu sürdür'),
    h('details', { class: 'mg-adv' }, h('summary', {}, svgEl('folder'), 'Klasör erişimi (isteğe bağlı)'),
      h('div', { class: 'grid2' },
        h('label', {}, 'Okuyabileceği klasörler', h('textarea', { name: 'read_paths', rows: 2, placeholder: '/Users/ben/proje/docs' })),
        h('label', {}, 'Yazabileceği klasörler (okuma dahil)', h('textarea', { name: 'write_paths', rows: 2, placeholder: '/Users/ben/proje/raporlar' }))),
      h('p', { class: 'muted' }, `${A.PATH_HELP} Boş bırakırsan görev yalnızca kendi çalışma dizinine erişir.`)),
    err,
    h('div', { class: 'row end' }, h('button', { class: 'btn', type: 'button', onclick: () => drawer.classList.remove('open') }, 'Vazgeç'), h('button', { class: 'btn primary' }, 'Görev ekle')));
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    err.textContent = '';
    const fd = new FormData(form);
    const name = String(fd.get('name') || '').trim();
    const prompt = String(fd.get('prompt') || '').trim();
    if (!name || !prompt) { err.textContent = 'Ad ve talimat zorunlu.'; return; }
    const args = { name, prompt, mode: fd.get('mode'), model: fd.get('model') || null, reuse_session: fd.get('reuse_session') === 'on',
      paths: A.pathEntries(fd.get('read_paths'), fd.get('write_paths')) };
    if (kindVal === 'cron') {
      const c = String(fd.get('cron') || '').trim();
      if (c.split(/\s+/).length !== 5) { err.textContent = 'Cron ifadesi 5 alan olmalı: dakika saat gün ay haftagünü (örn. 0 9 * * 1-5). Hazır seçimlerden birini de kullanabilirsin.'; return; }
      args.cron = c;
    } else {
      const when = A.parseDateTime(fd.get('run_at'));
      if (when === null) { err.textContent = 'Zamanı GG.AA.YYYY SS:DD biçiminde, 24 saatlik yaz (örn. 31.12.2026 14:30).'; return; }
      args.run_at = when;
    }
    try {
      await rpc('schedules', 'create', args);
      toast('Görev eklendi');
      form.reset(); setKind('cron'); updHuman();
      drawer.classList.remove('open');
      refreshScheduleTable();
    } catch (ex) { err.textContent = ex.message; }
  });
  const drawer = h('div', { class: 'mg-drawer' }, h('div', { class: 'mg-drawer-in' }, h('h3', {}, 'Yeni zamanlanmış görev'), form));
  const addBtn = h('button', { class: 'btn primary mg-add', onclick: () => { drawer.classList.toggle('open'); if (drawer.classList.contains('open')) form.querySelector('input[name=name]').focus(); } }, svgEl('plus'), 'Yeni görev');
  const list = h('div', { id: 'sched-table' }, h('div', { class: 'muted' }, 'yükleniyor…'));
  render(h('div', { class: 'page mg-page' },
    pageHeader({ fx: 'green', glyph: 'clock', title: 'Zamanlanmış görevler',
      desc: `Ajanı belirli saatlerde ya da tek seferlik çalıştır. Cron ifadeleri ${info.timezone} saat dilimine göre işler. Görevler etkileşimsizdir: onay gerektiren araçlar "Salt okunur" modda reddedilir; görev yalnızca kendi çalışma dizinine ve tanımladığın klasörlere erişir.`,
      stats: [], actions: [addBtn] }),
    drawer, list));
  list._st = st;
  refreshScheduleTable();
}

export async function refreshScheduleTable() {
  const { h, call, rpc, S } = A;
  const box = A.$('#sched-table');
  if (!box) return;
  const rows = await call(() => rpc('schedules', 'list'));
  if (rows === undefined) return;
  const st = (UI.schedules ||= { q: '', filter: 'all' });
  const active = rows.filter((r) => r.enabled).length;
  const upcoming = rows.filter((r) => r.enabled && r.next_run).sort((a, b) => a.next_run - b.next_run)[0];
  const head = document.querySelector('.mg-head .mg-head-text');
  if (head) {
    head.querySelector('.mg-stats')?.remove();
    head.append(h('div', { class: 'mg-stats' },
      h('span', { class: 'mg-stat' }, h('b', {}, String(rows.length)), ' görev'), h('span', { class: 'mg-stat' }, h('b', {}, String(active)), ' aktif'),
      upcoming ? h('span', { class: 'mg-stat' }, 'sıradaki: ', h('b', {}, upcoming.name), ' ', h('span', { 'data-rel': upcoming.next_run }, relTime(upcoming.next_run))) : null));
  }
  const filters = [{ key: 'all', label: 'Tümü', count: rows.length }, { key: 'cron', label: 'Tekrarlayan', count: rows.filter((r) => r.cron).length },
    { key: 'once', label: 'Tek sefer', count: rows.filter((r) => !r.cron).length }, { key: 'off', label: 'Kapalı', count: rows.length - active }];
  const grid = h('div', { class: 'mg-grid wide' });
  const draw = () => {
    const list = rows.filter((r) => matchesQuery(st.q, r.name, r.prompt, r.cron)
      && (st.filter === 'all' || (st.filter === 'cron' && r.cron) || (st.filter === 'once' && !r.cron) || (st.filter === 'off' && !r.enabled)));
    grid.replaceChildren(...(list.length ? list.map((r, i) => card(r, i)) : [h('div', { class: 'mg-none' }, 'Eşleşen görev yok.')]));
  };
  const statusBadge = (r) => {
    if (!r.last_status) return null;
    const cls = r.last_status === 'stop' ? 'ok' : r.last_status === 'running' ? 'run' : 'err';
    const label = { stop: 'tamamlandı', running: 'çalışıyor', error: 'hata', cancelled: 'durduruldu', max_steps: 'adım sınırı', timeout: 'zaman aşımı' }[r.last_status] || r.last_status;
    return h('span', { class: `mg-pill ${cls}`, title: r.last_status }, h('i'), label.length > 28 ? `${label.slice(0, 28)}…` : label);
  };
  const card = (r, i) => h('article', { class: `mg-card sched fx-green${r.enabled ? '' : ' off'}`, style: `--i:${i}` },
    h('div', { class: 'mg-card-top' }, cubeTile(r.cron ? 'green' : 'teal', r.cron ? 'repeat' : 'calendar'),
      h('div', { class: 'mg-card-title' }, h('h3', {}, r.name), h('span', { class: 'mg-sub' }, r.cron ? describeCron(r.cron) : `Tek sefer · ${A.fmtTime(r.run_at)}`)),
      toggle(!!r.enabled, r.enabled ? 'Açık' : 'Kapalı', (v) => call(() => rpc('schedules', 'update', { schedule_id: r.id, enabled: v }), v ? 'Açıldı' : 'Kapatıldı').then(refreshScheduleTable))),
    h('p', { class: 'mg-quote', title: r.prompt }, r.prompt),
    h('div', { class: 'mg-when' },
      h('div', {}, h('span', { class: 'k' }, 'Sonraki'), h('b', {}, r.enabled && r.next_run ? A.fmtTime(r.next_run) : '—'), r.enabled && r.next_run ? h('small', { 'data-rel': r.next_run }, relTime(r.next_run)) : null),
      h('div', {}, h('span', { class: 'k' }, 'Son çalışma'), h('b', {}, r.last_run ? A.fmtTime(r.last_run) : '—'), statusBadge(r),
        r.last_session_id ? h('a', { class: 'mg-link', href: `#/s/${r.last_session_id}` }, 'oturumu aç') : null)),
    h('div', { class: 'mg-chips' },
      chip(r.mode === 'auto' ? 'bolt' : 'lock', A.MODES[r.mode] || r.mode),
      chip('folder', (r.paths || []).length ? `${r.paths.length} klasör` : 'çalışma dizini', { title: (r.paths || []).map((e) => `${e.write ? 'yaz' : 'oku'}: ${e.path}`).join('\n') }),
      r.cron ? chip('repeat', r.cron, { cls: 'mono', title: 'cron ifadesi' }) : null),
    h('div', { class: 'mg-card-foot' },
      textBtn('play', 'Şimdi çalıştır', async () => { const x = await call(() => rpc('schedules', 'run_now', { schedule_id: r.id }), 'Başlatıldı'); if (x) location.hash = `#/s/${x.session_id}`; }, 'primary'),
      textBtn('folder', 'Klasörler', async () => {
        const res = await A.dialog(`Klasör izinleri: ${r.name}`, [
          { name: 'read_paths', label: 'Okuyabileceği klasörler (her satıra bir yol, altları dahil)', type: 'textarea', rows: 3, value: A.pathLines(r.paths, false) },
          { name: 'write_paths', label: 'Yazabileceği klasörler (okuma dahil, altları dahil)', type: 'textarea', rows: 3, value: A.pathLines(r.paths, true) },
        ], 'Kaydet', h('p', { class: 'muted' }, A.PATH_HELP));
        if (res && await call(() => rpc('schedules', 'update', { schedule_id: r.id, paths: A.pathEntries(res.read_paths, res.write_paths) }), 'Kaydedildi')) refreshScheduleTable();
      }),
      h('span', { class: 'spacer' }),
      iconBtn('trash', 'Sil', async () => { if (confirm(`'${r.name}' silinsin mi?`) && await call(() => rpc('schedules', 'delete', { schedule_id: r.id }), 'Silindi')) refreshScheduleTable(); }, 'danger')));
  box.replaceChildren(...(rows.length ? [toolbar('schedules', filters, draw, 'Görev ara…'), grid]
    : [empty({ fx: 'green', glyph: 'clock', title: 'Henüz zamanlanmış görev yok', text: 'Bir talimatı belirli saatlerde (örn. her sabah 09:00) ya da tek seferlik çalıştırmak için "Yeni görev"i kullan. Örn: "Her hafta içi sabah logs/ klasörünü özetle".' })]));
  if (rows.length) draw();
}

// ================================================================== MCP SUNUCULARI
const MCP_PRESETS = [
  { id: 'filesystem', description: 'Yerel klasörlerde dosya okuma/yazma araçları', transport: 'stdio', command: 'npx', args: ['-y', '@modelcontextprotocol/server-filesystem', '.'] },
  { id: 'fetch', description: 'Web sayfalarını çekip metne çevirir', transport: 'stdio', command: 'uvx', args: ['mcp-server-fetch'] },
  { id: 'uzak-sunucu', description: 'Uzak (HTTP) bir MCP sunucusu', transport: 'http', url: 'https://mcp.ornek.com/mcp' },
];
const MCP_STATE = { connected: ['bağlı', 'ok'], starting: ['bağlanıyor', 'run'], reconnecting: ['yeniden bağlanıyor', 'run'], error: ['hata', 'err'], auth: ['giriş gerekli', 'err'], stopped: ['kullanımda değil', ''] };

export async function viewMcp() {
  const { h, call, rpc } = A;
  const data = await call(() => rpc('mcp', 'list'));
  if (data === undefined) return;
  const pol = data.policy, servers = data.servers;
  const st = (UI.mcp ||= { q: '', filter: 'all' });
  const connected = servers.filter((s) => s.runtime.state === 'connected').length;
  const toolCount = servers.reduce((n, s) => n + (s.runtime.tools?.length || 0), 0);
  const notes = [];
  if (!pol.allow_stdio) notes.push(note('info', 'stdio sunucuları yönetici tarafından kapatılmış; yalnızca HTTP (uzak) sunucu eklenebilir.'));
  else if (pol.stdio_sandboxed) notes.push(note('info', 'stdio sunucuları sandbox içinde çalışır: yalnızca çalışma dizinini ve sunucuya tanımladığın klasörleri görür.'));
  else notes.push(note('warn', pol.stdio_require_sandbox ? 'Sandbox yok: stdio sunucuları başlatılamaz (yönetici ayarı).' : 'Dikkat: sandbox kapalı/yok; stdio sunucuları kısıtsız çalışır ve herhangi bir klasöre erişebilir.'));
  if (pol.allow_stdio && !pol.stdio_allow_network) notes.push(note('info', 'Yönetici stdio sunucularının ağ erişimini kapatmış.'));
  if (pol.allowed_hosts.length) notes.push(note('info', `İzinli adresler: ${pol.allowed_hosts.join(', ')}`));
  const filters = [{ key: 'all', label: 'Tümü', count: servers.length }, { key: 'connected', label: 'Bağlı', count: connected },
    { key: 'error', label: 'Hatalı', count: servers.filter((s) => s.runtime.state === 'error').length }, { key: 'off', label: 'Kapalı', count: servers.filter((s) => !s.enabled).length }];
  const grid = h('div', { class: 'mg-grid wide' });
  const draw = () => {
    const list = servers.filter((s) => matchesQuery(st.q, s.id, s.description, s.command, s.url)
      && (st.filter === 'all' || (st.filter === 'connected' && s.runtime.state === 'connected') || (st.filter === 'error' && s.runtime.state === 'error') || (st.filter === 'off' && !s.enabled)));
    grid.replaceChildren(...(list.length ? list.map((s, i) => serverCard(s, i)) : [h('div', { class: 'mg-none' }, 'Eşleşen sunucu yok.')]));
  };
  const serverCard = (s, i) => {
    const [label, cls] = MCP_STATE[s.runtime.state] || [s.runtime.state, ''];
    const target = s.transport === 'stdio' ? [s.command, ...s.args].join(' ') : s.url;
    const tools = s.runtime.tools || [];
    const toolsBox = h('div', { class: 'mg-tools hidden' }, ...tools.map((t) => h('code', {}, t)));
    return h('article', { class: `mg-card fx-purple${s.enabled ? '' : ' off'}`, style: `--i:${i}` },
      h('div', { class: 'mg-card-top' }, cubeTile('purple', 'plug'),
        h('div', { class: 'mg-card-title' }, h('h3', { class: 'mono' }, s.id), h('span', { class: `mg-pill ${cls}` }, h('i'), label)),
        toggle(s.enabled, s.enabled ? 'Açık' : 'Kapalı', async (v) => { await call(() => rpc('mcp', 'set_enabled', { id: s.id, enabled: v }), v ? 'Açıldı' : 'Kapatıldı'); viewMcp(); })),
      s.description ? h('p', { class: 'mg-desc' }, s.description) : null,
      h('div', { class: 'mg-target', title: target }, svgEl(s.transport === 'stdio' ? 'terminal' : 'globe'), h('code', {}, target)),
      s.runtime.error ? h('div', { class: 'mg-err', title: s.runtime.error }, svgEl('alert'), s.runtime.error.slice(0, 120)) : null,
      h('div', { class: 'mg-chips' },
        h('button', { class: 'mg-chip btn-chip', type: 'button', title: tools.length ? 'Araç listesini göster/gizle' : '', onclick: () => toolsBox.classList.toggle('hidden') }, svgEl('tool'), tools.length ? `${tools.length} araç` : 'araç yok'),
        chip(s.transport === 'stdio' ? 'terminal' : 'globe', s.transport),
        s.transport === 'stdio' && s.runtime.sandboxed != null ? chip(s.runtime.sandboxed ? 'lock' : 'alert', s.runtime.sandboxed ? 'kısıtlı' : 'kısıtsız', { cls: s.runtime.sandboxed ? '' : 'warn', title: s.runtime.sandboxed ? 'Süreç yalnızca çalışma dizinini ve tanımlı klasörleri görür' : 'Sandbox yok: süreç kısıtsız çalışıyor' }) : null,
        s.transport === 'stdio' && (s.paths || []).length ? chip('folder', `${s.paths.length} klasör`, { title: A.pathSummary(s.paths) }) : null),
      toolsBox,
      h('div', { class: 'mg-card-foot' },
        textBtn('play', 'Dene', () => A.testMcp(s.id), 'primary'),
        s.transport === 'http' && !Object.keys(s.headers || {}).some((k) => k.toLowerCase() === 'authorization')
          ? (s.oauth?.logged_in
            ? textBtn('lock', 'Çıkış yap', async () => { if (await call(() => rpc('mcp', 'oauth_logout', { id: s.id }), 'Oturum kapatıldı')) viewMcp(); })
            : textBtn('lock', 'Giriş yap', async () => {
              // açılır pencere engelleyicisine takılmamak için pencere tıklamada açılır, adres sonra yazılır
              const w = window.open('', '_blank');
              const r = await call(() => rpc('mcp', 'oauth_start', { id: s.id, origin: location.origin }));
              if (r?.url) { if (w) w.location.href = r.url; else location.href = r.url; } else if (w) w.close();
            }, s.runtime.state === 'auth' ? 'primary' : undefined))
          : null,
        textBtn('refresh', 'Yeniden bağlan', async () => { await call(() => rpc('mcp', 'reconnect', { id: s.id }), 'Yeniden bağlanıyor'); viewMcp(); }),
        h('span', { class: 'spacer' }),
        iconBtn('edit', 'Düzenle', () => A.editMcp(s, pol)),
        iconBtn('trash', 'Sil', async () => { if (confirm(`'${s.id}' silinsin mi?`) && await call(() => rpc('mcp', 'remove', { id: s.id }), 'Silindi')) viewMcp(); }, 'danger')));
  };
  const addBtn = h('button', { class: 'btn primary mg-add', onclick: () => A.editMcp(null, pol) }, svgEl('plus'), 'Sunucu ekle');
  const matrix = accessMatrix({
    title: 'Alt ajanlara MCP erişimi',
    desc: 'Profilsiz alt ajanlar hiçbir MCP sunucusunu görmez. İşaretlediğin sunucu, o profille çalışan her ajana kalıcı olarak verilir: ana oturumda açık olması ya da onay gerekmez (zamanlanmış görevlerde ve projelerde de çalışır). Sunucunun "Açık" anahtarı kapalıysa izin işlemez.',
    profiles: data.profiles, items: servers, offTitle: 'Tanımda kapalı: profil izni işlemez', labelOf: (s) => s.id,
    getOn: (p, s) => p.servers.includes(s.id),
    onSet: async (p, s, on) => {
      const next = on ? [...p.servers, s.id] : p.servers.filter((x) => x !== s.id);
      if (await call(() => rpc('mcp', 'set_profile', { profile: p.name, servers: next }), 'Kaydedildi')) { p.servers = next; return true; }
      return false;
    },
  });
  const presets = MCP_PRESETS.filter((p) => p.transport === 'http' || pol.allow_stdio).map((p) => h('button', { class: 'mg-tpl', type: 'button', onclick: () => A.editMcp(null, pol, p) },
    cubeTile('purple', p.transport === 'stdio' ? 'terminal' : 'globe', 'xs'), h('span', {}, h('b', {}, p.id), h('small', {}, p.description))));
  render(h('div', { class: 'page mg-page' },
    pageHeader({ fx: 'purple', glyph: 'plug', title: 'MCP sunucuları',
      desc: 'Model Context Protocol sunucuları ajana ek araçlar verir (GitHub, dosya sistemi, veritabanı…). Sunucular yalnızca sana aittir; token\'ların başkalarına görünmez. Ajan bir sunucunun araçlarını, sen o sohbette "MCP" düğmesinden açtıktan sonra görür.',
      stats: servers.length ? [{ value: servers.length, label: 'sunucu' }, { value: connected, label: 'bağlı' }, { value: toolCount, label: 'araç' }] : [],
      actions: servers.length ? [addBtn] : [] }),
    ...notes,
    servers.length ? toolbar('mcp', filters, draw, 'Sunucu ara…') : null,
    servers.length ? grid : empty({ fx: 'purple', glyph: 'plug', title: 'Henüz MCP sunucun yok',
      text: 'Bir sunucu ekleyerek ajana yeni araçlar kazandır. Aşağıdaki şablonlardan biriyle başlayabilir ya da sohbette ajandan öneri isteyebilirsin.', actions: [addBtn], templates: presets }),
    matrix));
  if (servers.length) draw();
}

// ================================================================== SKILL'LER
const SKILL_TEMPLATES = [
  { id: 'kod-inceleme', description: 'Kod incelemesi isteneceği zaman kullan: kontrol listesi ve rapor biçimi.', body: '# Kod inceleme\n\n## Kontrol listesi\n- Doğruluk: uç durumlar, hata yönetimi\n- Güvenlik: girdi doğrulama, gizli bilgi sızıntısı\n- Okunabilirlik: adlandırma, karmaşıklık\n- Testler: yeni davranış test ediliyor mu?\n\n## Rapor biçimi\nBulguları önem sırasına göre, `dosya:satır` ile listele.\n' },
  { id: 'rapor-sablonu', description: 'Rapor yazılacağı zaman kullan: standart başlıklar ve üslup.', body: '# Rapor şablonu\n\n1. Yönetici özeti (3-4 cümle)\n2. Yöntem\n3. Bulgular (tablo ve grafiklerle)\n4. Öneriler\n5. Ekler\n\nÜslup: sade, etken cümleler; kısaltmaları ilk kullanımda aç.\n' },
];

export async function viewSkills() {
  const { h, call, rpc, toast } = A;
  const data = await call(() => rpc('skills', 'list'));
  if (data === undefined) return;
  const skills = data.skills;
  const st = (UI.skills ||= { q: '', filter: 'all' });
  const active = skills.filter((s) => s.enabled).length;
  const total = skills.reduce((n, s) => n + s.size, 0);
  const filters = [{ key: 'all', label: 'Tümü', count: skills.length }, { key: 'on', label: 'Açık', count: active }, { key: 'off', label: 'Kapalı', count: skills.length - active },
    { key: 'files', label: 'Ek dosyalı', count: skills.filter((s) => s.files.length).length }];
  const grid = h('div', { class: 'mg-grid' });
  const draw = () => {
    const list = skills.filter((s) => matchesQuery(st.q, s.id, s.description)
      && (st.filter === 'all' || (st.filter === 'on' && s.enabled) || (st.filter === 'off' && !s.enabled) || (st.filter === 'files' && s.files.length)));
    grid.replaceChildren(...(list.length ? list.map((s, i) => skillCard(s, i)) : [h('div', { class: 'mg-none' }, 'Eşleşen skill yok.')]));
  };
  const skillCard = (s, i) => h('article', { class: `mg-card fx-yellow${s.enabled ? '' : ' off'}`, style: `--i:${i}` },
    h('div', { class: 'mg-card-top' }, cubeTile('yellow', 'book'),
      h('div', { class: 'mg-card-title' }, h('h3', { class: 'mono' }, s.id), h('span', { class: 'mg-sub' }, s.enabled ? 'ajan sistem istemde görür' : 'kapalı: ajan görmez ve okuyamaz')),
      toggle(s.enabled, s.enabled ? 'Açık' : 'Kapalı', async (v) => { await call(() => rpc('skills', 'set_enabled', { id: s.id, enabled: v }), v ? 'Açıldı' : 'Kapatıldı'); viewSkills(); })),
    h('p', { class: 'mg-desc' }, s.description),
    h('div', { class: 'mg-chips' }, chip('file', s.files.length ? `${s.files.length} ek dosya` : 'yalnızca SKILL.md'), chip('info', A.fmtBytes(s.size))),
    h('div', { class: 'mg-card-foot' },
      textBtn('edit', 'Düzenle', () => A.editSkill(s.id), 'primary'),
      textBtn('file', 'Dosyalar', () => A.skillFiles(s.id)),
      h('span', { class: 'spacer' }),
      iconBtn('trash', 'Sil', async () => { if (confirm(`'${s.id}' silinsin mi?`) && await call(() => rpc('skills', 'remove', { id: s.id }), 'Silindi')) viewSkills(); }, 'danger')));
  const fileInput = h('input', { type: 'file', accept: '.zip', class: 'hidden', onchange: async (e) => {
    const f = e.target.files[0];
    e.target.value = '';
    if (!f) return;
    const b64 = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(',')[1] || ''); r.onerror = () => rej(r.error); r.readAsDataURL(f); });
    const r = await call(() => rpc('skills', 'import_zip', { data: b64 }), 'İçe aktarıldı');
    if (r) { if (r.skipped?.length) toast(`Atlanan dosyalar: ${r.skipped.join(', ')}`, true); viewSkills(); }
  } });
  const addBtn = h('button', { class: 'btn primary mg-add', onclick: () => A.editSkill(null) }, svgEl('plus'), 'Skill ekle');
  const zipBtn = h('button', { class: 'btn mg-add', onclick: () => fileInput.click() }, svgEl('upload'), '.zip içe aktar');
  const matrix = accessMatrix({
    title: 'Alt ajanlara skill erişimi',
    desc: 'Profilsiz alt ajanlar hiçbir skill\'i görmez. İşaretlediğin skill, o profille çalışan her ajana kalıcı olarak verilir: ana oturumda açık olması gerekmez (zamanlanmış görevlerde ve projelerde de çalışır). Skill\'in genel "Açık" anahtarı kapalıysa izin işlemez.',
    profiles: data.profiles, items: skills, offTitle: 'Genel anahtar kapalı: profil izni işlemez', labelOf: (s) => s.id,
    getOn: (p, s) => p.skills.includes(s.id),
    onSet: async (p, s, on) => {
      const next = on ? [...p.skills, s.id] : p.skills.filter((x) => x !== s.id);
      if (await call(() => rpc('skills', 'set_profile', { profile: p.name, skills: next }), 'Kaydedildi')) { p.skills = next; return true; }
      return false;
    },
  });
  render(h('div', { class: 'page mg-page' },
    pageHeader({ fx: 'yellow', glyph: 'book', title: 'Skill\'ler',
      desc: 'Skill, ajanın gerektiğinde okuyacağı bir talimat klasörüdür (SKILL.md + yardımcı metin dosyaları). Yalnızca sana aittir. Ajan sistem isteminde yalnızca açık skill\'lerin adını ve açıklamasını görür; içeriği gerektiğinde okur. Skill\'ler yalnızca okunur, çalıştırılmaz.',
      stats: skills.length ? [{ value: skills.length, label: 'skill' }, { value: active, label: 'açık' }, { value: A.fmtBytes(total), label: 'toplam' }] : [],
      actions: [zipBtn, addBtn, fileInput] }),
    skills.length ? toolbar('skills', filters, draw, 'Skill ara…') : null,
    skills.length ? grid : empty({ fx: 'yellow', glyph: 'book', title: 'Henüz skill\'in yok',
      text: 'Skill ile ajana tekrar kullanılabilir bilgi ve yöntemler öğret: kod inceleme listesi, rapor şablonu, kurum kuralları… Bir şablonla başla, .zip içe aktar ya da sohbette ajandan öneri iste.', actions: [addBtn, zipBtn],
      templates: SKILL_TEMPLATES.map((t) => h('button', { class: 'mg-tpl', type: 'button', onclick: () => A.editSkill(null, t) }, cubeTile('yellow', 'book', 'xs'), h('span', {}, h('b', {}, t.id), h('small', {}, t.description))))}),
    matrix));
  if (skills.length) draw();
}

// ================================================================== KARAR MODELLERİ
const DECIDE_TYPES = {
  systemone: { label: 'System One (Jev)', desc: 'TypeSafe Jev / System One (OpenRouter: /api/alpha/decisions). Kalibre olasılıklar, çok hızlı.', icon: 'bolt' },
  decisions: { label: 'Decisions (OpenAI tarzı)', desc: '/decisions uç noktası olan hizmetler.', icon: 'bolt' },
};

const fmtMs = (v) => (v == null ? '—' : v >= 1000 ? `${(v / 1000).toFixed(1)} sn` : `${Math.round(v)} ms`);
const fmtN = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(2)}M` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n || 0));

// Bir test kararının görsel özeti: soru başına olasılık çubukları
function decisionView(r) {
  const { h } = A;
  const body = h('div', { class: 'dc-result' },
    h('div', { class: 'dc-state' }, h('span', { class: 'k' }, 'Durum'), r.state));
  for (const q of r.questions) {
    const a = r.answers[q.name];
    const entries = Object.entries(a.probabilities || {});
    const chosen = q.kind === 'predicate' ? (a.value ? 'true' : 'false') : q.kind === 'choice' ? a.value : null;
    const label = (k) => (q.kind === 'predicate' ? (k === 'true' ? 'evet' : 'hayır') : k);
    body.append(h('div', { class: 'dc-q' },
      h('div', { class: 'dc-q-head' }, h('b', {}, q.name), h('span', { class: 'muted' }, q.instructions),
        a.confidence != null ? h('span', { class: 'mg-chip' }, `güven ${(a.confidence * 100).toFixed(0)}%`) : null,
        q.kind === 'score' && typeof a.value === 'number' ? h('span', { class: 'mg-chip' }, `puan ${a.value.toFixed(2)}`) : null),
      h('div', { class: 'dc-bars' }, ...entries.map(([k, p]) => h('div', { class: 'dc-bar' + (k === chosen ? ' on' : '') },
        h('span', { class: 'n' }, label(k)), h('div', { class: 't' }, h('i', { style: `width:${Math.round(p * 100)}%` })), h('span', { class: 'p' }, `${(p * 100).toFixed(0)}%`))))));
  }
  body.append(h('div', { class: 'dc-foot' },
    h('span', { class: 'mg-pill ok' }, h('i'), fmtMs(r.latency_ms)),
    h('span', { class: `mg-chip ${r.calibrated ? '' : 'warn'}` }, svgEl(r.calibrated ? 'check' : 'alert'), r.calibrated ? 'kalibre olasılıklar' : 'kalibre değil (model beyanı)'),
    r.model ? h('span', { class: 'mg-chip' }, svgEl('cpu'), r.model) : null,
    r.usage?.input_tokens != null ? h('span', { class: 'mg-chip' }, `${fmtN(r.usage.input_tokens)} girdi token`) : null,
    r.usage?.cost != null ? h('span', { class: 'mg-chip' }, `$${Number(r.usage.cost).toFixed(6)}`) : null));
  return body;
}

// Karar modelleri sekmesi: {stats, actions, nodes} döner (sayfa çerçevesini viewModels çizer).
async function decideTab(reload) {
  const { h, call, rpc, toast } = A;
  const st = await call(() => rpc('models', 'decision_list'));
  if (st === undefined) return null;
  const models = st.models;
  const calls = models.reduce((n, m) => n + m.stats.calls, 0);
  const hits = models.reduce((n, m) => n + m.stats.cache_hits, 0);
  const done = async (msg, r) => { if (r === undefined) return false; toast(msg); await refreshMe(); reload(); return true; };
  const save = (m, extra = {}) => ({ id: m.id, protocol: m.protocol, enabled: m.enabled, base_url: m.base_url, path: m.path, model: m.model, api_key_env: m.api_key_env, timeout_s: m.timeout_s, ...extra });

  const card = (m, i) => {
    const kind = DECIDE_TYPES[m.protocol];
    const pill = !m.enabled ? ['', 'pasif'] : m.ready ? ['ok', 'hazır'] : ['err', m.not_ready || 'hazır değil'];
    const s = m.stats;
    return h('article', { class: `mg-card fx-orange${m.enabled ? '' : ' off'}`, style: `--i:${i}` },
      h('div', { class: 'mg-card-top' }, cubeTile('orange', kind.icon),
        h('div', { class: 'mg-card-title' }, h('h3', { class: 'mono' }, m.id), h('span', { class: `mg-pill ${pill[0]}` }, h('i'), pill[1])),
        toggle(m.enabled, m.enabled ? 'Aktif' : 'Pasif', async (v) => { await done(v ? 'Etkinleştirildi' : 'Devre dışı', await call(() => rpc('models', 'decision_save', save(m, { enabled: v })))); })),
      h('p', { class: 'mg-desc' }, kind.desc),
      h('div', { class: 'mg-target', title: m.base_url }, svgEl('globe'), h('code', {}, `${m.base_url}${m.path || ''}`)),
      h('div', { class: 'mg-chips' },
        chip(kind.icon, kind.label),
        m.default ? chip('check', 'varsayılan') : null,
        chip(m.calibrated ? 'check' : 'alert', m.calibrated ? 'kalibre' : 'kalibre değil'),
        m.model ? chip('cpu', m.model) : null,
        chip('lock', m.key_set ? `anahtar ${m.key_hint} (${m.key_source === 'env' ? 'ortam' : 'dosya'})` : 'anahtar yok', { cls: m.key_set ? '' : 'warn' })),
      h('div', { class: 'dc-stats' },
        ...[['çağrı', fmtN(s.calls)], ['hata', fmtN(s.errors)], ['isabet', fmtN(s.cache_hits)], ['gecikme', fmtMs(s.avg_latency_ms)], ['token', fmtN(s.input_tokens + s.output_tokens)], ['maliyet', s.cost ? `$${s.cost}` : '—']]
          .map(([k, v]) => h('div', {}, h('b', {}, v), h('span', {}, k)))),
      s.last_error ? h('div', { class: 'mg-err', title: s.last_error }, svgEl('alert'), s.last_error.slice(0, 140)) : null,
      h('div', { class: 'mg-card-foot' },
        textBtn('play', 'Test et', () => test(m), 'primary'),
        textBtn('edit', 'Düzenle', () => edit(m)),
        m.default ? null : textBtn('check', 'Varsayılan yap', async () => { await done('Varsayılan: ' + m.id, await call(() => rpc('models', 'decision_set_default', { id: m.id }))); }),
        h('span', { class: 'spacer' }),
        iconBtn('trash', 'Sil', async () => { if (confirm(`'${m.id}' silinsin mi? Anahtarı config.yaml'dan da silinir.`)) await done('Silindi', await call(() => rpc('models', 'decision_delete', { id: m.id }))); }, 'danger')));
  };

  async function test(m) {
    toast('Test ediliyor…');
    const r = await call(() => rpc('models', 'decision_test', { id: m.id }));
    if (!r) return;
    await A.dialog(`Test: ${m.id}`, [], null, r.ok ? decisionView(r) : h('div', { class: 'mg-err' }, svgEl('alert'), r.error));
    reload();
  }

  async function edit(m, presetProtocol) {
    let protocol = m ? m.protocol : presetProtocol;
    const defaults = st.defaults[protocol] || {};
    const fields = [];
    if (!m) fields.push({ name: 'id', label: 'Model adı (küçük harf, rakam, - _)', value: protocol === 'systemone' ? 'jev' : 'decisions', required: true });
    fields.push({ name: 'protocol', label: 'Protokol (Jev OpenRouter ucu için System One)', type: 'select', value: protocol,
      options: Object.entries(DECIDE_TYPES).map(([k, d]) => [k, d.label]) });
    fields.push(
      { name: 'base_url', label: 'Adres', value: m?.base_url ?? defaults.base_url, required: true, placeholder: 'https://openrouter.ai/api/alpha' },
      { name: 'path', label: 'Yol', value: m?.path ?? defaults.path },
      { name: 'api_key', label: m?.key_set ? `API anahtarı (boş bırakırsan mevcut ${m.key_hint} korunur)` : 'API anahtarı', type: 'password', placeholder: m?.key_set ? '••••••••' : 'sk-…' },
      { name: 'api_key_env', label: 'ya da ortam değişkeni adı (varsa anahtara üstündür)', value: m?.api_key_env || '', placeholder: 'OPENROUTER_API_KEY' });
    if (m?.key_set && m.key_source !== 'env') fields.push({ name: 'clear_key', label: 'Kayıtlı anahtarı sil', type: 'checkbox', value: false });
    fields.push({ name: 'model', label: 'Model adı (sağlayıcıdaki)', value: m?.model ?? defaults.model },
      { name: 'timeout_s', label: 'Zaman aşımı (sn)', type: 'number', value: m?.timeout_s ?? 10 });
    const hint = h('p', { class: 'muted pj-hint' }, 'Kayıt config.yaml\'ın decision_models bölümüne yazılır ve hemen geçerli olur. Anahtar arayüze geri gösterilmez. Durum metni bu hizmete gönderilir; hassas veriyi göndermeden önce gizlilik şartlarına bakın.');
    const v = await A.dialog(m ? `Düzenle: ${m.id}` : `${DECIDE_TYPES[protocol].label} ekle`, fields, 'Kaydet', null, hint);
    if (!v) return;
    protocol = v.protocol || protocol;
    const args = { id: m?.id || v.id, protocol, enabled: m ? m.enabled : true, base_url: v.base_url || '', path: v.path || '', model: v.model || '', timeout_s: Number(v.timeout_s) || 10, api_key_env: v.api_key_env || null, is_new: !m };
    if (v.api_key) args.api_key = v.api_key;
    if (v.clear_key) args.clear_key = true;
    await done('Kaydedildi', await call(() => rpc('models', 'decision_save', args)));
  }

  async function add() {
    let chosen = null;
    const body = h('div', { class: 'mg-templates-row' }, ...['systemone', 'decisions'].map((t) => h('button', { class: 'mg-tpl', type: 'button',
      onclick: () => { chosen = t; A.$('#dialog').close(); } },
    cubeTile('orange', 'bolt', 'xs'), h('span', {}, h('b', {}, DECIDE_TYPES[t].label), h('small', {}, DECIDE_TYPES[t].desc)))));
    await A.dialog('Karar modeli protokolü', [], null, body);     // diyalog tamamen kapanmadan ikincisi açılmaz (onclose yarışı)
    if (chosen) edit(null, chosen);
  }

  return {
    actions: [h('button', { class: 'btn primary mg-add', onclick: add }, svgEl('plus'), 'Karar modeli ekle')],
    stats: [{ value: models.filter((m) => m.ready).length, label: 'hazır model' }, { value: calls, label: 'çağrı' }, { value: hits, label: 'önbellek isabeti' }],
    nodes: [
      note('info', 'Karar modeli sohbet modelinden farklıdır: metin üretmez; durum girer, önceden tanımlı seçeneklerden olasılıklı kararlar çıkar (güvenilirlik, niyet, öncelik gibi). Ajan bunu "decide" aracıyla çağırır; nasıl kullanacağını "jev-decisions" skill\'inden öğrenir (kullanıcının skill listesine otomatik eklenir). Varsayılan model hata verirse sıradaki hazır model denenir.'),
      models.length ? h('div', { class: 'mg-grid wide' }, ...models.map(card)) : h('div', { class: 'empty' }, 'Henüz karar modeli yok. "Karar modeli ekle" ile protokolü seç, adresi ve API anahtarını gir.')],
  };
}

// ------------------------------------------------------------------ model yönetimi (sohbet modelleri + karar modelleri)
async function refreshMe() {
  try { const me = await A.rpc('me', 'get'); A.S.me = me; } catch { /* eski liste kalır */ }
}

const API_KINDS = { chat: 'Sohbet (/chat/completions)', responses: 'OpenAI Responses (/responses)', claudecode: 'Claude Code CLI (yerel)' };

async function chatModelsTab(reload) {
  const { h, call, rpc, toast } = A;
  const st = await call(() => rpc('models', 'list'));
  if (st === undefined) return null;
  const provs = st.providers;
  const total = provs.reduce((n, p) => n + p.models.length, 0);
  const done = async (msg, r) => { if (r === undefined) return false; toast(msg); await refreshMe(); reload(); return true; };

  async function edit(p) {
    const fields = [];
    if (!p) fields.push({ name: 'id', label: 'Sağlayıcı adı (küçük harf, rakam, - _)', required: true, placeholder: 'openai' });
    fields.push(
      { name: 'api', label: 'API türü', type: 'select', value: p?.api || 'chat', options: Object.entries(API_KINDS) },
      { name: 'base_url', label: 'Adres (OpenAI uyumlu, /v1 ile biter; Claude Code için boş bırakın)', value: p?.base_url || '', placeholder: 'https://api.openai.com/v1' },
      { name: 'api_key', label: p?.key_set ? `API anahtarı (boş bırakırsan mevcut ${p.key_hint} korunur)` : 'API anahtarı', type: 'password', placeholder: p?.key_set ? '••••••••' : 'sk-…' },
      { name: 'api_key_env', label: 'ya da ortam değişkeni adı (varsa anahtara üstündür)', value: p?.api_key_env || '', placeholder: 'OPENAI_API_KEY' },
      { name: 'models', label: 'Modeller (virgülle ya da satır satır)', type: 'textarea', rows: 3, value: (p?.models || []).join('\n'), required: true, placeholder: 'gpt-4o\ngpt-4o-mini' },
      { name: 'windows', label: 'Bağlam pencereleri (isteğe bağlı; satır başı "model=token"). Otomatik sıkıştırma bunu kullanır.', type: 'textarea', rows: 2,
        value: Object.entries(p?.context_windows || {}).map(([m, n]) => `${m}=${n}`).join('\n'), placeholder: 'gpt-4o=128000' },
      { name: 'timeout', label: 'Zaman aşımı (sn)', type: 'number', value: p?.timeout ?? 600 });
    if (p?.key_set && p.key_source !== 'env') fields.push({ name: 'clear_key', label: 'Kayıtlı anahtarı sil', type: 'checkbox', value: false });
    const hint = h('p', { class: 'muted pj-hint' }, 'Kayıt, veri dizinindeki config.yaml dosyasının llm bölümüne yazılır ve yeniden başlatmadan geçerli olur. Anahtar arayüze geri gösterilmez.');
    const v = await A.dialog(p ? `Düzenle: ${p.id}` : 'Model sağlayıcısı ekle', fields, 'Kaydet', null, hint);
    if (!v) return;
    const windows = {};
    for (const line of String(v.windows || '').split(/\n/)) {
      const m = line.trim().match(/^(.+?)\s*[=:]\s*(\d+)$/);
      if (m) windows[m[1].trim()] = Number(m[2]);
    }
    const args = { id: p?.id || v.id, api: v.api || 'chat', base_url: v.base_url || '', models: String(v.models).split(/[\n,]+/).map((x) => x.trim()).filter(Boolean),
      api_key_env: v.api_key_env || null, timeout: Number(v.timeout) || 600, context_windows: windows, is_new: !p };
    if (v.api_key) args.api_key = v.api_key;
    if (v.clear_key) args.clear_key = true;
    await done('Kaydedildi', await call(() => rpc('models', 'save_provider', args)));
  }

  async function test(ref) {
    toast(`Test ediliyor: ${ref}…`);
    const r = await call(() => rpc('models', 'test', { ref }));
    if (!r) return;
    await A.dialog(`Test: ${ref}`, [], null, r.ok
      ? h('div', {}, h('div', { class: 'row', style: 'gap:8px;flex-wrap:wrap;margin-bottom:10px' }, h('span', { class: 'mg-pill ok' }, h('i'), fmtMs(r.latency_ms)),
        r.usage?.total_tokens != null ? h('span', { class: 'mg-chip' }, `${fmtN(r.usage.total_tokens)} token`) : null), h('div', { class: 'log' }, r.reply || '(boş yanıt)'))
      : h('div', { class: 'mg-err' }, svgEl('alert'), r.error));
  }

  const card = (p, i) => {
    const cli = p.api === 'claudecode';       // CLI sağlayıcısında anahtar isteğe bağlıdır (CLI'ın kendi girişi)
    const keyText = p.key_set ? `anahtar ${p.key_hint} (${p.key_source === 'env' ? 'ortam' : 'dosya'})` : (cli ? 'CLI girişi' : 'anahtar yok');
    return h('article', { class: 'mg-card fx-blue', style: `--i:${i}` },
    h('div', { class: 'mg-card-top' }, cubeTile('blue', cli ? 'terminal' : 'cpu'),
      h('div', { class: 'mg-card-title' }, h('h3', { class: 'mono' }, p.id),
        h('span', { class: `mg-pill ${p.key_set || cli ? 'ok' : 'err'}` }, h('i'), p.key_set ? 'anahtar var' : (cli ? 'CLI girişi' : 'anahtar yok')))),
    h('div', { class: 'mg-target', title: cli ? 'claude -p' : p.base_url }, svgEl(cli ? 'terminal' : 'globe'), h('code', {}, cli ? 'claude -p (yerel Claude Code CLI)' : p.base_url)),
    h('div', { class: 'mg-chips' }, chip('lock', keyText, { cls: p.key_set || cli ? '' : 'warn' }),
      chip('cpu', API_KINDS[p.api] || API_KINDS.chat), chip('clock', `${p.timeout} sn`)),
    h('div', { class: 'md-models' }, ...p.models.map((m) => {
      const ref = `${p.id}/${m}`, isDef = st.default === ref;
      return h('div', { class: 'md-model' + (isDef ? ' def' : '') },
        h('span', { class: 'mono md-name', title: ref }, m),
        p.context_windows[m] ? h('span', { class: 'muted md-ctx' }, `${fmtN(p.context_windows[m])} bağlam`) : null,
        h('span', { class: 'spacer' }),
        isDef ? h('span', { class: 'mg-chip' }, svgEl('check'), 'varsayılan')
          : h('button', { class: 'btn small', type: 'button', title: 'Yeni oturumlarda varsayılan model yap', onclick: async () => { await done('Varsayılan: ' + ref, await call(() => rpc('models', 'set_default', { ref }))); } }, 'Varsayılan yap'),
        h('button', { class: 'btn small', type: 'button', title: 'Modele kısa bir mesaj gönder', onclick: () => test(ref) }, 'Test'));
    })),
    h('div', { class: 'mg-card-foot' }, textBtn('edit', 'Düzenle', () => edit(p)), h('span', { class: 'spacer' }),
      iconBtn('trash', 'Sil', async () => {
        if (!confirm(`'${p.id}' sağlayıcısı ve ${p.models.length} modeli silinsin mi? Anahtarı da config.yaml'dan silinir; bu modeli kullanan oturumlar çalışmaz.`)) return;
        await done('Silindi', await call(() => rpc('models', 'delete_provider', { id: p.id })));
      }, 'danger')));
  };

  return {
    actions: [h('button', { class: 'btn primary mg-add', onclick: () => edit(null) }, svgEl('plus'), 'Sağlayıcı ekle')],
    stats: [{ value: provs.length, label: 'sağlayıcı' }, { value: total, label: 'model' }, { value: st.default || '—', label: 'varsayılan' }],
    nodes: [
      note('info', 'Sohbet ve ajanlarda kullanılan modeller. Sağlayıcı = adres + API anahtarı; altında o sağlayıcının modelleri listelenir. Değişiklikler config.yaml\'a yazılır ve hemen geçerli olur.'),
      provs.length ? h('div', { class: 'mg-grid wide' }, ...provs.map(card)) : h('div', { class: 'empty' }, 'Henüz model sağlayıcısı yok. "Sağlayıcı ekle" ile adres ve API anahtarını gir.')],
  };
}

export async function viewModels() {
  const { h } = A;
  const ui = (UI.models ||= { tab: 'chat' });
  const hasDecide = true;
  const reload = () => viewModels();
  const tab = ui.tab === 'decide' ? await decideTab(reload) : await chatModelsTab(reload);
  if (!tab) return;
  const tabs = h('div', { class: 'md-tabs' },
    ...[['chat', 'Sohbet modelleri', 'cpu'], ...(hasDecide ? [['decide', 'Karar modelleri', 'bolt']] : [])].map(([k, label, ic]) =>
      h('button', { type: 'button', class: 'md-tab' + (ui.tab === k ? ' on' : ''), onclick: () => { ui.tab = k; reload(); } }, svgEl(ic), label)));
  render(h('div', { class: 'page mg-page' },
    pageHeader({ fx: ui.tab === 'decide' ? 'orange' : 'blue', glyph: ui.tab === 'decide' ? 'bolt' : 'cpu', title: 'Model yönetimi',
      desc: 'Sohbet modelleri (sağlayıcı, adres, API anahtarı) ve hızlı karar modelleri tek yerden yönetilir.', stats: tab.stats, actions: tab.actions }),
    tabs, ...tab.nodes));
}
