// The only script of the website besides the vendored HTMX and Chart.js (and theme.js in <head>). No inline scripts exist
// (the CSP forbids them), so everything the pages do is wired here through data-attributes.
(function () {
  "use strict";

  // 1. Every HTMX request carries the CSRF secret of the session (the server refuses changes without it).
  document.body.addEventListener("htmx:configRequest", function (e) {
    e.detail.headers["X-CSRF-Token"] = document.body.dataset.csrf || "";
  });

  // 2. A failed HTMX request shows its message as a toast instead of silently doing nothing.
  function toast(text) {
    var box = document.getElementById("toast");
    if (!box) return;
    box.textContent = text;                       // textContent: never HTML
    box.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(function () { box.hidden = true; }, 6000);
  }
  document.body.addEventListener("htmx:responseError", function (e) {
    toast((e.detail.xhr.responseText || "Something went wrong. / 出错了。").slice(0, 300));
  });
  document.body.addEventListener("htmx:sendError", function () { toast("Cannot reach the server. / 连不上服务器。"); });

  // 3. Theme and language switches, the phone settings menu, and the quick-add dialog.
  function syncSwitches() {
    document.querySelectorAll("[data-theme-set]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.themeSet === Display.theme())); });
    document.querySelectorAll("[data-lang-set]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.langSet === Display.lang())); });
  }
  syncSwitches();
  document.addEventListener("click", function (e) {
    var theme = e.target.closest("[data-theme-set]"), lang = e.target.closest("[data-lang-set]");
    if (theme) { Display.setTheme(theme.dataset.themeSet); syncSwitches(); return; }
    if (lang) { Display.setLang(lang.dataset.langSet); syncSwitches(); return; }

    var menuButton = e.target.closest("#menu-btn"), menu = document.getElementById("menu");
    if (menu) {
      if (menuButton) { menu.hidden = !menu.hidden; menuButton.setAttribute("aria-expanded", String(!menu.hidden)); }
      else if (!e.target.closest("#menu")) { menu.hidden = true; }
    }

    var open = e.target.closest("[data-open]");
    if (open) { var dialog = document.getElementById(open.dataset.open); if (dialog && dialog.showModal) dialog.showModal(); return; }
    if (e.target.closest("[data-close]")) { var parent = e.target.closest("dialog"); if (parent) parent.close(); return; }
    if (e.target.tagName === "DIALOG") e.target.close();                         // a click on the dimmed background
  });

  // 4. Charts. A <canvas data-chart="daily|meals|weekday" data-config='{...}'> is drawn from its own data and the
  //    colours of the current theme; it is drawn again when the theme changes.
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  var charts = [];

  function draw(canvas) {
    if (typeof Chart === "undefined") return;
    var cfg = JSON.parse(canvas.dataset.config || "{}");
    var text = css("--mute"), grid = css("--line"), bar = css("--c-bar"), coral = css("--coral"), teal = css("--teal");
    Chart.defaults.color = text;
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    var money = function (v) { return "RM " + Number(v).toFixed(2); };
    var tooltip = { backgroundColor: css("--ink"), titleColor: css("--canvas"), bodyColor: css("--canvas"), padding: 10, cornerRadius: 10, displayColors: false };
    var kind = canvas.dataset.chart;
    if (kind === "meals") {
      return new Chart(canvas, {
        type: "doughnut",
        data: { labels: cfg.labels, datasets: [{ data: cfg.values, backgroundColor: [teal, "#f3a63b", "#6c7bff", "#8a9993"], borderWidth: 0, spacing: 2, borderRadius: 4 }] },
        options: { maintainAspectRatio: false, cutout: "72%", plugins: { legend: { display: false },
                   tooltip: Object.assign({}, tooltip, { callbacks: { label: function (c) { return c.label + ": " + money(c.parsed); } } }) } }
      });
    }
    var top = cfg.values.indexOf(Math.max.apply(null, cfg.values));
    var colors = cfg.values.map(function (v, i) { return i === top && v > 0 ? (kind === "daily" ? coral : teal) : bar; });
    return new Chart(canvas, {
      type: "bar",
      data: { labels: cfg.labels, datasets: [{ data: cfg.values, backgroundColor: colors, borderRadius: 5, borderSkipped: false, maxBarThickness: 18 }] },
      options: { maintainAspectRatio: false,
                 plugins: { legend: { display: false }, tooltip: Object.assign({}, tooltip, { callbacks: { label: function (c) { return money(c.parsed.y); } } }) },
                 scales: { x: { grid: { display: false }, border: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 8 } },
                           y: { beginAtZero: true, grid: { color: grid }, border: { display: false }, ticks: { maxTicksLimit: 5 } } } }
    });
  }
  function drawAll() {
    charts.forEach(function (c) { c.destroy(); });
    charts = [];
    document.querySelectorAll("canvas[data-chart]").forEach(function (canvas) { var c = draw(canvas); if (c) charts.push(c); });
  }
  drawAll();
  document.addEventListener("themechange", function () { if (charts.length) drawAll(); });

  // 5. The new-reminder form shows what the other person will receive, as it is typed (the server stays the authority:
  //    this only mirrors core/reminders/schedule.py so you can see the opening words and the date line).
  //    Tab in the message box types a tab (so the layout can use tabs); Esc then Tab moves on, so keyboard users are never stuck.
  var box = document.querySelector("textarea[data-tabs]");
  if (box) {
    var released = false;
    box.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { released = true; return; }
      if (e.key !== "Tab" || e.shiftKey || e.ctrlKey || e.altKey || e.metaKey) { released = false; return; }
      if (released) { released = false; return; }
      e.preventDefault();
      var start = box.selectionStart, end = box.selectionEnd;
      box.value = box.value.slice(0, start) + "\t" + box.value.slice(end);
      box.selectionStart = box.selectionEnd = start + 1;
      box.dispatchEvent(new Event("input", { bubbles: true }));
    });
  }
  var form = document.querySelector("[data-preview-form]");
  if (form) {
    var value = function (name) { var el = form.elements[name]; return el ? el.value : ""; };
    var picked = function (name) { var el = form.querySelector('input[name="' + name + '"]:checked'); return el ? el : null; };
    var update = function () {
      var weekly = form.dataset.kind === "weekly";
      var message = value("message").trim() || "…";
      var mode = (picked("prefix_mode") || { value: "default" }).value;
      var defaults = weekly ? "⏰" : "⏰ 提醒 / Reminder:";
      var prefix = mode === "none" ? "" : (mode === "custom" ? value("prefix_text").trim() : defaults);
      document.getElementById("pv-first").textContent = prefix ? prefix + " " + message : message;
      var second = "";
      var now = new Date(), start = new Date(now.getFullYear(), now.getMonth(), now.getDate()), at = value("when_time") || "09:00";
      var day = !weekly && value("when_date") ? new Date(value("when_date") + "T00:00:00") : null;
      var monthDay = parseInt(value("month_day"), 10);
      if (form.dataset.kind === "monthly" && monthDay >= 1 && monthDay <= 31) {
        // the next time that day comes round (a shorter month: its last day)
        var inMonth = function (ahead) {
          var last = new Date(now.getFullYear(), now.getMonth() + ahead + 1, 0).getDate();
          return new Date(now.getFullYear(), now.getMonth() + ahead, Math.min(monthDay, last));
        };
        var clock = ("0" + now.getHours()).slice(-2) + ":" + ("0" + now.getMinutes()).slice(-2);
        day = inMonth(0);
        if (day < start || (day.getTime() === start.getTime() && at <= clock)) day = inMonth(1);
      }
      if (day) {
        var left = Math.round((day - start) / 86400000);
        var when = left <= 0 ? "today / 就是今天" : (left === 1 ? "tomorrow / 就是明天" : "in " + left + " days / 还有" + left + "天");
        var iso = day.getFullYear() + "-" + ("0" + (day.getMonth() + 1)).slice(-2) + "-" + ("0" + day.getDate()).slice(-2);
        second = "📅 " + iso + " " + at + " — " + when;
      }
      if (form.dataset.kind === "lunar") {
        // the browser has no lunar calendar: the real dates show in the list after saving
        var names = Array.prototype.map.call(form.querySelectorAll('input[name="lunar"]:checked'), function (el) { return el.dataset.label; });
        var head = mode === "none" ? "" : (mode === "custom" ? value("prefix_text").trim() : "🌕 提醒 / Reminder:");
        document.getElementById("pv-first").textContent = (head ? head + " " : "") + "农历" + (names.join("、") || "…") + " (日期)";
        second = message;
      }
      document.getElementById("pv-second").textContent = second;
      var target = picked("target"), where = target ? target.dataset.label : "Telegram → me";
      if (target && target.value === "number") where = "WhatsApp → " + (value("number").trim() || "a number");
      document.getElementById("pv-where").textContent = where;
    };
    form.addEventListener("input", update);
    form.addEventListener("change", update);
    update();
  }
})();
