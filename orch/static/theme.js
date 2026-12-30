// Theme: "system" (default), "light" or "dark", remembered per browser. Loaded in <head> so there is no flash.
(function () {
  var KEY = 'orcaPodTheme';
  function get() { try { return localStorage.getItem(KEY) || 'system'; } catch (e) { return 'system'; } }
  function apply(t) {
    if (t === 'system') document.documentElement.removeAttribute('data-theme');
    else document.documentElement.setAttribute('data-theme', t);
  }
  apply(get());
  var ICONS = {
    system: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg>',
    light: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
    dark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>'
  };
  var NEXT = { system: 'light', light: 'dark', dark: 'system' };
  function paint(btn) { var t = get(); btn.innerHTML = ICONS[t]; btn.title = 'Theme: ' + t + ' (click to change)'; }
  document.addEventListener('DOMContentLoaded', function () {
    document.querySelectorAll('.theme-btn').forEach(function (btn) {
      paint(btn);
      btn.addEventListener('click', function () {
        var t = NEXT[get()];
        try { localStorage.setItem(KEY, t); } catch (e) {}
        apply(t);
        document.querySelectorAll('.theme-btn').forEach(paint);
      });
    });
  });
})();
