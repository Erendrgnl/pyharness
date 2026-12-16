// Sohbet içi zengin gösterim: markdown, kod, mermaid, görsel/video, belge görüntüleyiciler.
// Ağır kütüphaneler (mermaid, docx, pptx, xlsx) ilk kullanımda tembel yüklenir; hepsi /static/vendor altında yereldir.
import { Marked, DOMPurify, hljs } from '/static/vendor/render.js';

// ------------------------------------------------------------------ yardımcılar
function el(tag, attrs, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return e;
}

const IMG = 'png jpg jpeg gif webp avif bmp ico svg'.split(' ');
const VIDEO = 'mp4 webm mov m4v ogv'.split(' ');
const AUDIO = 'mp3 wav ogg oga m4a flac aac'.split(' ');
const CODE = ('py js mjs ts tsx jsx json yaml yml toml ini cfg conf txt log sh bash zsh sql css scss xml c h cpp hpp cc '
  + 'java kt go rs rb php swift lua r pl diff patch tex env dockerfile makefile gradle properties vue svelte').split(' ');

export function kindOf(path) {
  const name = String(path).split('/').pop().toLowerCase();
  const ext = name.includes('.') ? name.split('.').pop() : name;
  if (IMG.includes(ext)) return 'image';
  if (VIDEO.includes(ext)) return 'video';
  if (AUDIO.includes(ext)) return 'audio';
  if (ext === 'pdf') return 'pdf';
  if (ext === 'docx') return 'docx';
  if (ext === 'pptx') return 'pptx';
  if (ext === 'xlsx' || ext === 'xlsm') return 'xlsx';
  if (ext === 'csv' || ext === 'tsv') return 'table';
  if (ext === 'html' || ext === 'htm') return 'html';
  if (ext === 'md' || ext === 'markdown') return 'markdown';
  if (ext === 'mmd' || ext === 'mermaid') return 'mermaid';
  if (CODE.includes(ext)) return 'code';
  return 'binary';
}
const extOf = (path) => { const n = String(path).split('/').pop(); return n.includes('.') ? n.split('.').pop().toLowerCase() : n.toLowerCase(); };
const nameOf = (path) => String(path).split('/').pop();
const fmtSize = (n) => (n == null ? '' : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);
export const fileUrl = (sid, path, dl = false) => `/files/${sid}?p=${encodeURIComponent(path)}${dl ? '&dl=1' : ''}`;
export const infoFor = (sid, path) => ({ path, name: nameOf(path), kind: kindOf(path), url: fileUrl(sid, path), title: nameOf(path) });

const isLocalHref = (href) => !!href && !/^([a-z][a-z0-9+.-]*:|\/\/|#)/i.test(href);
const stripFileScheme = (href) => decodeURI(String(href).replace(/^file:\/\//i, ''));

const scripts = new Map();
function loadScript(src) {
  if (!scripts.has(src)) {
    scripts.set(src, new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = src; s.onload = resolve; s.onerror = () => reject(new Error(`yüklenemedi: ${src}`));
      document.head.append(s);
    }));
  }
  return scripts.get(src);
}
const V = '/static/vendor/';

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* güvenli olmayan bağlam */ }
  const ta = el('textarea', { style: 'position:fixed;opacity:0' });
  ta.value = text; document.body.append(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove();
  return ok;
}

// ------------------------------------------------------------------ markdown
let currentSid = null;
const marked = new Marked({ gfm: true, breaks: true });
marked.use({
  renderer: {
    image({ href, title, text }) {
      const t = title ? ` title="${escAttr(title)}"` : '';
      if (isLocalHref(href) || /^file:\/\//i.test(href)) {
        const p = stripFileScheme(href);
        return `<img src="${fileUrl(currentSid, p)}" alt="${escAttr(text)}"${t} data-file="${escAttr(p)}" loading="lazy">`;
      }
      return `<img src="${escAttr(href)}" alt="${escAttr(text)}"${t} loading="lazy">`;
    },
    link({ href, title, tokens }) {
      const inner = this.parser.parseInline(tokens);
      const t = title ? ` title="${escAttr(title)}"` : '';
      if (isLocalHref(href) || /^file:\/\//i.test(href)) {
        const p = stripFileScheme(href);
        return `<a href="${fileUrl(currentSid, p)}" data-file="${escAttr(p)}"${t}>${inner}</a>`;
      }
      return `<a href="${escAttr(href)}"${t} target="_blank" rel="noopener noreferrer">${inner}</a>`;
    },
    html({ text }) { return escHtml(text); }, // ham HTML kaçışlanır; sohbet metninde etiket çalışmaz
  },
});
const escHtml = (s) => String(s).replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
const escAttr = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

export function renderMarkdown(text, sid) {
  currentSid = sid;
  const raw = marked.parse(String(text || ''));
  return DOMPurify.sanitize(raw, { ADD_ATTR: ['data-file', 'target'], FORBID_TAGS: ['style', 'form', 'input', 'button'] });
}

// ------------------------------------------------------------------ kod
export function highlightCode(code, lang) {
  const l = String(lang || '').toLowerCase();
  if (l && hljs.getLanguage(l)) return hljs.highlight(code, { language: l, ignoreIllegals: true }).value;
  return escHtml(code);
}

const LANG_LABEL = { py: 'python', js: 'javascript', ts: 'typescript', sh: 'bash', yml: 'yaml', md: 'markdown' };

// Kod kutusu: başlık (dil, kopyala), satır numaraları, uzunsa kısaltma
export function codeBlock(code, lang, { maxLines = 28, filename = '', extra = [] } = {}) {
  const lines = code.replace(/\n$/, '').split('\n');
  const body = el('code', { class: lang ? `hljs language-${lang}` : 'hljs' });
  body.innerHTML = highlightCode(code.replace(/\n$/, ''), lang);
  const gutter = lines.length > 3 ? el('pre', { class: 'gutter', 'aria-hidden': 'true' }, lines.map((_, i) => i + 1).join('\n')) : null;
  const wrap = el('div', { class: 'code-wrap' }, gutter, el('pre', { class: 'code-pre' }, body));
  const copy = el('button', { class: 'cb-btn', type: 'button', onclick: async (e) => {
    const ok = await copyText(code.replace(/\n$/, ''));
    e.target.textContent = ok ? 'Kopyalandı' : 'Kopyalanamadı';
    setTimeout(() => { e.target.textContent = 'Kopyala'; }, 1500);
  } }, 'Kopyala');
  const box = el('div', { class: 'codeblock' },
    el('div', { class: 'cb-head' }, el('span', { class: 'cb-lang' }, filename || LANG_LABEL[lang] || lang || 'metin'),
      el('span', { class: 'cb-spacer' }), ...extra, copy), wrap);
  if (lines.length > maxLines) {
    wrap.classList.add('collapsed');
    const more = el('button', { class: 'cb-more', type: 'button', onclick: () => {
      const open = wrap.classList.toggle('collapsed');
      more.textContent = open ? `Tümünü göster (${lines.length} satır)` : 'Daralt';
    } }, `Tümünü göster (${lines.length} satır)`);
    box.append(more);
  }
  return box;
}

// ------------------------------------------------------------------ mermaid
let mermaidReady = null;
let mermaidSeq = 0;
async function mermaidApi() {
  if (!mermaidReady) {
    mermaidReady = loadScript(`${V}mermaid.min.js`).then(() => window.__mermaid?.default || window.__mermaid);
  }
  const m = await mermaidReady;
  // tema: uygulamanın koyu/açık seçimi (sistem temasına değil)
  const dark = document.documentElement.getAttribute('data-theme') !== 'light';
  m.initialize({ startOnLoad: false, securityLevel: 'strict', theme: dark ? 'dark' : 'default', fontFamily: 'inherit' });
  return m;
}

export function mermaidBlock(code) {
  const out = el('div', { class: 'mermaid-out muted' }, 'Diyagram çiziliyor…');
  const src = el('div', { class: 'hidden' }, codeBlock(code, 'plaintext', { filename: 'mermaid kaynağı', maxLines: 12 }));
  const toggle = el('button', { class: 'cb-btn', type: 'button', onclick: () => {
    const hidden = src.classList.toggle('hidden');
    toggle.textContent = hidden ? 'Kaynak' : 'Diyagram';
    out.classList.toggle('hidden', !hidden);
  } }, 'Kaynak');
  const box = el('div', { class: 'mermaid-box' },
    el('div', { class: 'cb-head' }, el('span', { class: 'cb-lang' }, 'mermaid diyagramı'), el('span', { class: 'cb-spacer' }), toggle), out, src);
  mermaidApi().then(async (m) => {
    try {
      const { svg } = await m.render(`mmd${++mermaidSeq}`, code);
      out.classList.remove('muted');
      out.innerHTML = svg;
    } catch (e) {
      out.className = 'mermaid-out err';
      out.textContent = `Diyagram çizilemedi: ${String(e.message || e).split('\n')[0]}`;
      document.getElementById(`dmmd${mermaidSeq}`)?.remove();
    }
  }, (e) => { out.textContent = e.message; });
  return box;
}

// ------------------------------------------------------------------ sohbet metnini zenginleştirme
export function enhance(root, sid) {
  for (const code of root.querySelectorAll('pre > code')) {
    const pre = code.parentElement;
    const lang = (/language-([\w+-]+)/.exec(code.className) || [])[1] || '';
    const text = code.textContent;
    let node;
    if (lang === 'mermaid') node = mermaidBlock(text);
    else {
      const extra = [];
      if (lang === 'html' || lang === 'svg') {
        extra.push(el('button', { class: 'cb-btn', type: 'button', onclick: () => openHtmlSnippet(text) }, 'Önizle'));
      }
      node = codeBlock(text, lang, { extra });
    }
    pre.replaceWith(node);
  }
  for (const img of root.querySelectorAll('img[data-file]')) {
    const path = img.dataset.file;
    const kind = kindOf(path);
    if (kind === 'video' || kind === 'audio') {
      const m = el(kind === 'video' ? 'video' : 'audio', { controls: true, preload: 'metadata', src: img.src, class: `chat-${kind}` });
      img.replaceWith(m);
    } else if (kind === 'image') {
      img.classList.add('chat-img');
      img.addEventListener('click', () => openViewer(infoFor(sid, path)));
      img.addEventListener('error', () => img.replaceWith(el('span', { class: 'file-missing' }, `görsel yüklenemedi: ${path}`)), { once: true });
    }
  }
  for (const a of root.querySelectorAll('a[data-file]')) {
    const path = a.dataset.file;
    const kind = kindOf(path);
    a.classList.add('file-link');
    if (kind === 'binary') { a.setAttribute('download', nameOf(path)); continue; }
    a.addEventListener('click', (e) => { e.preventDefault(); openViewer(infoFor(sid, path)); });
  }
  for (const t of root.querySelectorAll('table')) {
    if (!t.parentElement.classList.contains('table-wrap')) t.replaceWith(el('div', { class: 'table-wrap' }, t.cloneNode(true)));
  }
}

// ------------------------------------------------------------------ dosya kartı (sohbette)
const BADGE = { image: 'IMG', video: 'VID', audio: 'AUD', pdf: 'PDF', docx: 'DOC', pptx: 'PPT', xlsx: 'XLS', table: 'CSV',
  html: 'HTML', markdown: 'MD', mermaid: 'MMD', code: 'KOD', binary: 'DOSYA' };

export function fileCard(info) {
  const kind = info.kind || kindOf(info.path);
  const title = info.title || info.name || nameOf(info.path);
  const canView = kind !== 'binary';
  const head = el('div', { class: 'fc-head' },
    el('span', { class: `fc-badge k-${kind}` }, BADGE[kind] || 'DOSYA'),
    el('div', { class: 'fc-title' }, el('div', { class: 'fc-name', title: info.path }, title),
      el('div', { class: 'fc-sub' }, [info.display && info.display !== title ? info.display : '', fmtSize(info.size)].filter(Boolean).join(' · '))),
    canView ? el('button', { class: 'fc-btn', type: 'button', onclick: () => openViewer(info) }, 'Aç') : null,
    el('a', { class: 'fc-btn', href: `${info.url}${info.url.includes('?') ? '&' : '?'}dl=1`, download: info.name || title }, 'İndir'));
  const card = el('div', { class: 'file-card' }, head);
  const body = el('div', { class: 'fc-body' });
  if (kind === 'image') {
    const img = el('img', { src: info.url, class: 'chat-img', alt: title, loading: 'lazy' });
    img.addEventListener('click', () => openViewer(info));
    body.append(img);
  } else if (kind === 'video') body.append(el('video', { src: info.url, controls: true, preload: 'metadata', class: 'chat-video' }));
  else if (kind === 'audio') body.append(el('audio', { src: info.url, controls: true, preload: 'metadata', class: 'chat-audio' }));
  else if (kind === 'html') body.append(htmlFrame(info.url, 340));
  else if (kind === 'code' || kind === 'markdown' || kind === 'mermaid') {
    body.append(el('div', { class: 'muted fc-loading' }, 'yükleniyor…'));
    fetchText(info, 200_000).then(({ text, truncated }) => {
      body.replaceChildren();
      if (kind === 'mermaid') body.append(mermaidBlock(text));
      else if (kind === 'markdown') body.append(markdownView(text, info));
      else body.append(codeBlock(text, extOf(info.path), { maxLines: 16, filename: '' }));
      if (truncated) body.append(el('div', { class: 'muted fc-note' }, 'Dosyanın yalnızca başı gösteriliyor.'));
    }).catch((e) => { body.replaceChildren(el('div', { class: 'file-missing' }, e.message)); });
  }
  if (body.childNodes.length) card.append(body);
  return card;
}

function markdownView(text, info) {
  const sid = (/\/files\/([^?]+)/.exec(info.url) || [])[1];
  const wrap = el('div', { class: 'assistant-text md-file' });
  wrap.innerHTML = renderMarkdown(text, sid);
  enhance(wrap, sid);
  return wrap;
}

function htmlFrame(url, height) {
  // sandbox: allow-same-origin yok → sayfa uygulamanın çerezlerine ve API'sine erişemez
  return el('iframe', { class: 'html-frame', src: url, sandbox: 'allow-scripts', style: `height:${height}px`, loading: 'lazy', referrerpolicy: 'no-referrer' });
}

async function fetchText(info, cap = 2_000_000) {
  const r = await fetch(info.url, { headers: cap ? { Range: `bytes=0-${cap - 1}` } : {} });
  if (!r.ok && r.status !== 206) throw new Error(r.status === 404 ? 'Dosya bulunamadı ya da erişim izni yok' : `HTTP ${r.status}`);
  const buf = await r.arrayBuffer();
  const total = Number((/\/(\d+)$/.exec(r.headers.get('content-range') || '') || [])[1] || buf.byteLength);
  return { text: new TextDecoder('utf-8').decode(buf), truncated: total > buf.byteLength };
}

async function fetchBuffer(info) {
  const r = await fetch(info.url);
  if (!r.ok) throw new Error(r.status === 404 ? 'Dosya bulunamadı ya da erişim izni yok' : `HTTP ${r.status}`);
  return r.arrayBuffer();
}

// ------------------------------------------------------------------ tam ekran görüntüleyici
let overlay = null;
function closeViewer() {
  if (!overlay) return;
  overlay.remove(); overlay = null;
  document.removeEventListener('keydown', onKey, true);
  document.body.classList.remove('viewer-open');
}
function onKey(e) { if (e.key === 'Escape') { e.stopPropagation(); closeViewer(); } }

function shell(info, title) {
  closeViewer();
  const body = el('div', { class: 'vw-body' });
  const tools = el('div', { class: 'vw-tools' });
  overlay = el('div', { class: 'viewer', role: 'dialog', 'aria-modal': 'true', onclick: (e) => { if (e.target === overlay) closeViewer(); } },
    el('div', { class: 'vw-box' },
      el('div', { class: 'vw-head' }, el('span', { class: `fc-badge k-${info.kind || kindOf(info.path)}` }, BADGE[info.kind || kindOf(info.path)] || 'DOSYA'),
        el('div', { class: 'vw-title', title: info.path }, title || info.title || info.name), tools,
        info.url ? el('a', { class: 'fc-btn', href: `${info.url}${info.url.includes('?') ? '&' : '?'}dl=1`, download: info.name }, 'İndir') : null,
        el('button', { class: 'fc-btn', type: 'button', onclick: closeViewer, 'aria-label': 'Kapat' }, 'Kapat')),
      body));
  document.body.append(overlay);
  document.body.classList.add('viewer-open');
  document.addEventListener('keydown', onKey, true);
  return { body, tools };
}

export async function openViewer(info) {
  info = { ...info, kind: info.kind || kindOf(info.path), name: info.name || nameOf(info.path) };
  const { body, tools } = shell(info);
  body.append(el('div', { class: 'muted vw-loading' }, 'Yükleniyor…'));
  const done = (...nodes) => { body.replaceChildren(...nodes.filter(Boolean)); };
  try {
    switch (info.kind) {
      case 'image': {
        const img = el('img', { src: info.url, class: 'vw-img', alt: info.name });
        img.addEventListener('click', () => img.classList.toggle('actual'));
        img.addEventListener('error', () => done(el('div', { class: 'file-missing' }, 'Görsel yüklenemedi')));
        done(img);
        break;
      }
      case 'video': done(el('video', { src: info.url, controls: true, autoplay: false, class: 'vw-video' })); break;
      case 'audio': done(el('audio', { src: info.url, controls: true, class: 'vw-audio' })); break;
      case 'pdf': done(el('iframe', { src: info.url, class: 'vw-frame', title: info.name })); break;
      case 'html': {
        const frame = htmlFrame(info.url, 0); frame.classList.add('vw-frame'); frame.removeAttribute('style');
        const toggle = el('button', { class: 'fc-btn', type: 'button' }, 'Kaynak');
        let srcView = null;
        toggle.addEventListener('click', async () => {
          if (!srcView) { const { text } = await fetchText(info); srcView = codeBlock(text, 'xml', { maxLines: 100000 }); srcView.classList.add('vw-code'); body.append(srcView); }
          const showSrc = srcView.classList.contains('hidden');
          srcView.classList.toggle('hidden', !showSrc); frame.classList.toggle('hidden', showSrc);
          toggle.textContent = showSrc ? 'Önizleme' : 'Kaynak';
        });
        tools.append(toggle);
        done(frame);
        break;
      }
      case 'code': case 'mermaid': case 'markdown': {
        const { text, truncated } = await fetchText(info);
        const note = truncated ? el('div', { class: 'muted fc-note' }, 'Dosya büyük: yalnızca ilk 2 MB gösteriliyor.') : null;
        if (info.kind === 'code') { const b = codeBlock(text, extOf(info.path), { maxLines: 100000 }); b.classList.add('vw-code'); done(b, note); }
        else if (info.kind === 'mermaid') done(el('div', { class: 'vw-pad' }, mermaidBlock(text)));
        else {
          const rendered = markdownView(text, info);
          const src = codeBlock(text, 'markdown', { maxLines: 100000 }); src.classList.add('hidden');
          const toggle = el('button', { class: 'fc-btn', type: 'button', onclick: () => {
            const showSrc = src.classList.contains('hidden');
            src.classList.toggle('hidden', !showSrc); rendered.classList.toggle('hidden', showSrc);
            toggle.textContent = showSrc ? 'Önizleme' : 'Kaynak';
          } }, 'Kaynak');
          tools.append(toggle);
          done(el('div', { class: 'vw-pad vw-md' }, rendered, src), note);
        }
        break;
      }
      case 'table': {
        const { text } = await fetchText(info);
        await loadScript(`${V}xlsx.full.min.js`);
        const wb = window.XLSX.read(text, { type: 'string' });
        done(sheetsView(wb));
        break;
      }
      case 'xlsx': {
        const buf = await fetchBuffer(info);
        await loadScript(`${V}xlsx.full.min.js`);
        done(sheetsView(window.XLSX.read(buf, { type: 'array' })));
        break;
      }
      case 'docx': {
        const buf = await fetchBuffer(info);
        await loadScript(`${V}jszip.min.js`); await loadScript(`${V}docx-preview.min.js`);
        const host = el('div', { class: 'vw-docx' });
        done(host);
        await window.docx.renderAsync(buf, host, null, { className: 'docx', inWrapper: true, ignoreWidth: false, ignoreHeight: false,
          breakPages: true, renderHeaders: true, renderFooters: true, renderFootnotes: true, experimental: false });
        break;
      }
      case 'pptx': {
        let buf = await fetchBuffer(info);
        await loadScript(`${V}jszip.min.js`); await loadScript(`${V}pptx-preview.umd.js`);
        buf = await cleanPptx(buf);
        const host = el('div', { class: 'vw-pptx' });
        done(host);
        const width = Math.min(1000, Math.max(320, host.clientWidth - 32));
        const viewer = window.pptxPreview.init(host, { width, height: Math.round(width * 9 / 16), mode: 'list' });
        await viewer.preview(buf);
        if (!host.querySelector('.pptx-preview-slide-wrapper')) {
          done(el('div', { class: 'file-missing vw-pad' }, 'Slaytlar okunamadı. Dosyayı indirip PowerPoint ile açın.'));
        }
        break;
      }
      default:
        done(el('div', { class: 'vw-pad' }, el('p', {}, 'Bu dosya türü tarayıcıda önizlenemiyor.'), el('p', { class: 'muted' }, info.path)));
    }
  } catch (e) {
    console.error(e);
    body.replaceChildren(el('div', { class: 'file-missing vw-pad' }, `Önizleme açılamadı: ${e.message || e}`));
  }
}

// pptx-preview, sunumda kullanılmayan (artık) slayt şablonu kayıtlarında (pptxgenjs çıktısı) slaytları hiç çizmiyor:
// [Content_Types].xml içinde presentation.xml.rels'ten referanslanmayan slideMaster kayıtlarını çıkarır.
async function cleanPptx(buf) {
  try {
    const zip = await window.JSZip.loadAsync(buf);
    const relsFile = zip.file('ppt/_rels/presentation.xml.rels');
    const ctFile = zip.file('[Content_Types].xml');
    if (!relsFile || !ctFile) return buf;
    const rels = await relsFile.async('string');
    const used = new Set([...rels.matchAll(/Target="(?:\/?ppt\/)?(slideMasters\/[^"]+)"/g)].map((m) => m[1]));
    let ct = await ctFile.async('string');
    const cleaned = ct.replace(/<Override\s+PartName="\/ppt\/(slideMasters\/[^"]+)"[^>]*\/>/g, (all, part) => (used.has(part) ? all : ''));
    if (cleaned === ct) return buf;
    zip.file('[Content_Types].xml', cleaned);
    return await zip.generateAsync({ type: 'arraybuffer' });
  } catch { return buf; }
}

function sheetsView(wb) {
  const MAX_ROWS = 2000, MAX_COLS = 60;
  const names = wb.SheetNames;
  const holder = el('div', { class: 'vw-sheet' });
  const tabs = el('div', { class: 'sheet-tabs' });
  const show = (name) => {
    for (const b of tabs.children) b.classList.toggle('active', b.dataset.name === name);
    const rows = window.XLSX.utils.sheet_to_json(wb.Sheets[name], { header: 1, raw: false, defval: '', blankrows: false });
    const cols = Math.min(MAX_COLS, rows.reduce((m, r) => Math.max(m, r.length), 0));
    const table = el('table', { class: 'sheet' });
    const head = el('tr', {}, el('th', { class: 'corner' }));
    for (let c = 0; c < cols; c++) head.append(el('th', {}, window.XLSX.utils.encode_col(c)));
    table.append(el('thead', {}, head));
    const tb = el('tbody');
    rows.slice(0, MAX_ROWS).forEach((r, i) => {
      const tr = el('tr', {}, el('th', { class: 'rown' }, i + 1));
      for (let c = 0; c < cols; c++) tr.append(el('td', {}, r[c] ?? ''));
      tb.append(tr);
    });
    table.append(tb);
    const notes = [];
    if (rows.length > MAX_ROWS) notes.push(`${rows.length} satırdan ilk ${MAX_ROWS} tanesi gösteriliyor`);
    if (rows.reduce((m, r) => Math.max(m, r.length), 0) > MAX_COLS) notes.push(`ilk ${MAX_COLS} sütun gösteriliyor`);
    holder.replaceChildren(...[el('div', { class: 'table-wrap sheet-wrap' }, table), notes.length ? el('div', { class: 'muted fc-note' }, notes.join(' · ')) : null].filter(Boolean));
  };
  for (const n of names) tabs.append(el('button', { class: 'sheet-tab', type: 'button', 'data-name': n, onclick: () => show(n) }, n));
  const box = el('div', { class: 'vw-pad' }, names.length > 1 ? tabs : null, holder);
  show(names[0]);
  return box;
}

// Kod bloğundaki HTML parçası: betik çalışmaz (sohbet sayfasının CSP'si), yalnızca stil/yerleşim önizlenir
function openHtmlSnippet(html) {
  const { body } = shell({ path: 'parça.html', kind: 'html', name: 'parça.html' }, 'HTML önizleme (betikler çalışmaz)');
  body.append(el('iframe', { class: 'vw-frame', sandbox: '', srcdoc: html, title: 'HTML önizleme' }));
}
