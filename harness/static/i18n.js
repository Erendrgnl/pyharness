// Çok dilli arayüz (Türkçe / İngilizce). Kaynak dil Türkçedir: kodda yazılı Türkçe metinler İngilizce modda
// çeviri tablosuna (i18n/en.js) göre sayfaya basılırken çevrilir. Tablo yoksa metin olduğu gibi kalır.
//  - Düz metin: tam eşleşme; "{1}" yer tutuculu metinler kalıp (regex) olarak eşleşir.
//  - "Ön ek: " ile biten ve " son ek" ile başlayan parçalar ön/son ek olarak eşleşir; kalan kısım yinelemeli çevrilir.
//  - Model çıktısı, kullanıcı mesajı, kod ve araç sonuçları çevrilmez (SKIP).
import EN from '/static/i18n/en.js';

export const LANGS = { tr: 'Türkçe', en: 'English' };
function detect() {
  try { const s = localStorage.getItem('ph.lang'); if (s in LANGS) return s; } catch (e) { /* yok */ }
  return (navigator.language || 'en').toLowerCase().startsWith('tr') ? 'tr' : 'en';
}
export const lang = detect();
document.documentElement.lang = lang;

export function setLang(l) {
  try { localStorage.setItem('ph.lang', l); } catch (e) { /* yok */ }
  location.reload();
}

const exact = new Map(), patterns = [], prefixes = [], suffixes = [];
const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
function fill(out, caps) { return out.replace(/\{(\d)\}/g, (_, n) => (caps[n - 1] !== undefined ? tr(caps[n - 1]) : '')); }
if (lang === 'en') {
  for (const [k, v] of Object.entries(EN)) {
    const core = k.trim();
    if (!core) continue;
    if (/\{\d\}/.test(core)) {
      const order = [];
      const wide = core.replace(/\{\d\}/g, '').trim().length >= 12;   // az sabit metinli kalıplar en çok 4 sözcük yakalar
      const src = esc(core).replace(/\\\{(\d)\\\}/g, (_, n) => { order.push(+n); return wide ? '([\\s\\S]+?)' : '(\\S+(?: \\S+){0,3}?)'; });
      patterns.push({ re: new RegExp('^' + src + '$'), order, out: v.trim(), len: core.length });
    } else {
      exact.set(core, v.trim());
      if (/\s$/.test(k) || /:$/.test(core)) prefixes.push([core, v.trim()]);
      if (/^\s/.test(k)) suffixes.push([core, v.trim()]);
    }
  }
  patterns.sort((a, b) => b.len - a.len);
  prefixes.sort((a, b) => b[0].length - a[0].length);
  suffixes.sort((a, b) => b[0].length - a[0].length);
}
const cache = new Map();
function tr(str) {
  if (lang !== 'en' || typeof str !== 'string') return str;
  const lead = str.match(/^\s*/)[0], trail = str.match(/\s*$/)[0];
  const core = str.trim();
  if (!core || core.length > 600) return str;
  let r = cache.get(core);
  if (r === undefined) {
    r = lookup(core);
    if (cache.size > 5000) cache.clear();
    cache.set(core, r);
  }
  return r === null ? str : lead + r + trail;
}
function lookup(core) {
  if (exact.has(core)) return exact.get(core);
  for (const p of patterns) {
    const m = core.match(p.re);
    if (m) { const caps = []; p.order.forEach((n, i) => { caps[n - 1] = m[i + 1]; }); return fill(p.out, caps); }
  }
  const m = core.match(/^([\s\S]*[^\s,.;!?…])([,.;!?…]+)$/);
  if (m) { const r = lookup(m[1]); if (r !== null) return r + m[2]; }
  for (const [k, v] of prefixes) if (core.startsWith(k) && core.length > k.length) return v + ' ' + (tr(core.slice(k.length).trim()));
  for (const [k, v] of suffixes) if (core.endsWith(k) && core.length > k.length) return tr(core.slice(0, core.length - k.length)) + ' ' + v;
  // birleştirilmiş cümleler: her cümleyi ayrı çevir (en az biri çevrilirse)
  const parts = core.split(/(?<=[.!?])\s+/);
  if (parts.length > 1) {
    const out = parts.map((x) => tr(x));
    if (out.some((x, i) => x !== parts[i])) return out.join(' ');
  }
  return null;
}
// Kodda yazılı metin için: t('Kaydet') · t('{1} dosya', n) — Türkçe modda metin olduğu gibi döner.
export function t(text, ...vars) {
  const base = lang === 'en' ? (exact.get(text.trim()) ?? lookup(text.trim()) ?? text) : text;
  return base.replace(/\{(\d)\}/g, (_, n) => (vars[n - 1] !== undefined ? vars[n - 1] : ''));
}
export { tr };

const SKIP = 'pre, code, textarea, script, style, [data-notr], .assistant-text, .bubble, .reasoning > div, .md, .vw-pad, .fc-note';
const ATTRS = ['placeholder', 'title', 'aria-label', 'alt'];
const done = new WeakMap();
function skipped(el) { return !!(el && el.closest && el.closest(SKIP) && !el.closest('.cb-head, .cb-more, button')); }
const SKIP_ATTR = '[data-notr], .assistant-text, .bubble, .reasoning > div, .md, .vw-pad, .fc-note';
function skippedAttr(el) { return !!(el && el.closest && el.closest(SKIP_ATTR)); }
function node(n) {
  if (n.nodeType === 3) {
    const p = n.parentElement;
    if (!p || skipped(p)) return;
    const v = n.nodeValue, r = tr(v);
    if (r !== v) { done.set(n, r); n.nodeValue = r; }
    return;
  }
  if (n.nodeType !== 1) return;
  if (!skippedAttr(n)) attrs(n);
  if (skipped(n)) return;
  for (const el of n.querySelectorAll('[placeholder],[title],[aria-label],[alt]')) if (!skippedAttr(el)) attrs(el);
  const w = document.createTreeWalker(n, NodeFilter.SHOW_TEXT);
  for (let x = w.nextNode(); x; x = w.nextNode()) node(x);
}
function attrs(el) {
  for (const a of ATTRS) {
    const v = el.getAttribute && el.getAttribute(a);
    if (v) { const r = tr(v); if (r !== v) el.setAttribute(a, r); }
  }
}
if (lang === 'en') {
  const run = () => {
    document.title = tr(document.title);
    node(document.body);
    new MutationObserver((muts) => {
      for (const m of muts) {
        if (m.type === 'childList') m.addedNodes.forEach(node);
        else if (m.type === 'characterData') { if (done.get(m.target) !== m.target.nodeValue) node(m.target); }
        else if (m.type === 'attributes') { if (!skippedAttr(m.target)) attrs(m.target); }
      }
    }).observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS });
  };
  if (document.body) run(); else document.addEventListener('DOMContentLoaded', run);
  // confirm/alert/prompt metinleri de çevrilir
  for (const fn of ['confirm', 'alert', 'prompt']) { const orig = window[fn].bind(window); window[fn] = (m, ...r) => orig(tr(String(m)), ...r); }
}
