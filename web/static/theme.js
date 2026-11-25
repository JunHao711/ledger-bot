// Loaded in <head>, before the page is drawn, so the saved theme and language apply with no flash.
// Theme: light | auto | dark (auto follows the phone). Language: en | zh | both. Both live in this browser only.
(function () {
  "use strict";
  var root = document.documentElement;
  function read(key, fallback) { try { return localStorage.getItem(key) || fallback; } catch (e) { return fallback; } }
  function write(key, value) { try { localStorage.setItem(key, value); } catch (e) {} }
  var theme = read("theme", "light"), lang = read("lang", "en");
  var dark = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function apply() {
    var isDark = theme === "dark" || (theme === "auto" && dark && dark.matches);
    root.classList.toggle("dark", isDark);
    root.dataset.lang = lang;
    document.dispatchEvent(new CustomEvent("themechange"));
  }
  apply();
  if (dark && dark.addEventListener) dark.addEventListener("change", function () { if (theme === "auto") apply(); });

  window.Display = {
    theme: function () { return theme; },
    lang: function () { return lang; },
    setTheme: function (value) { theme = value; write("theme", value); apply(); },
    setLang: function (value) { lang = value; write("lang", value); apply(); }
  };
})();
