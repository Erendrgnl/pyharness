// Tema: kayıtlı seçim (yoksa koyu). Sayfa çizilmeden önce çalışır; ilk karede yanlış tema parlaması olmaz.
(function () {
  var t = 'dark';
  try { t = localStorage.getItem('ph.theme') || 'dark'; } catch (e) { /* yok */ }
  document.documentElement.setAttribute('data-theme', t === 'light' ? 'light' : 'dark');
})();
