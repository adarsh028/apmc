/* APMC e-Seal - small progressive-enhancement helpers (no framework). */
(function () {
  "use strict";
  const csrf = () => (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  window.APMC = window.APMC || {};

  // fetch wrapper that sends CSRF token and JSON
  APMC.post = function (url, data) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf(), "Accept": "application/json" },
      body: JSON.stringify(data || {}),
    }).then(async (r) => { const j = await r.json().catch(() => ({})); if (!r.ok) throw j; return j; });
  };

  // theme
  window.toggleTheme = function () {
    const root = document.documentElement;
    const next = root.getAttribute("data-theme") === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    try { localStorage.setItem("apmc-theme", next); } catch (e) { /* ignore */ }
  };
  try { const t = localStorage.getItem("apmc-theme"); if (t) document.documentElement.setAttribute("data-theme", t); } catch (e) { /* ignore */ }

  // responsive: off-canvas sidebar (mobile / tablet)
  const sidebar = document.getElementById("sidebar");
  const backdrop = document.querySelector(".sidebar-backdrop");
  const toggles = document.querySelectorAll("[data-sidebar-toggle]");
  function setSidebar(open) {
    if (!sidebar) return;
    sidebar.classList.toggle("open", open);
    document.body.classList.toggle("nav-open", open);
    if (backdrop) backdrop.hidden = !open;
    toggles.forEach((b) => b.setAttribute("aria-expanded", open ? "true" : "false"));
  }
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-sidebar-toggle]")) { setSidebar(!sidebar.classList.contains("open")); return; }
    if (e.target.closest("[data-sidebar-close]") || (e.target.closest(".sidebar a.nav") && window.matchMedia("(max-width: 900px)").matches)) setSidebar(false);
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && sidebar && sidebar.classList.contains("open")) setSidebar(false); });
  window.matchMedia("(min-width: 901px)").addEventListener("change", (m) => { if (m.matches) setSidebar(false); });

  // responsive: make every data table horizontally scrollable instead of overflowing the page
  function wrapTables(root) {
    (root || document).querySelectorAll("table.t").forEach((t) => {
      const p = t.parentElement;
      if (!p || p.classList.contains("table-wrap")) return;
      const w = document.createElement("div");
      w.className = "table-wrap";
      p.insertBefore(w, t); w.appendChild(t);
    });
  }
  APMC.wrapTables = wrapTables;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => wrapTables()); else wrapTables();

  // dropdowns
  document.addEventListener("click", function (e) {
    const dd = e.target.closest("[data-dropdown]");
    document.querySelectorAll("[data-dropdown].open").forEach((x) => { if (x !== dd) x.classList.remove("open"); });
    if (dd && e.target.closest("button") && e.target.closest("button").parentElement === dd) dd.classList.toggle("open");
  });

  // confirm on forms
  document.addEventListener("submit", function (e) {
    const f = e.target;
    const msg = f.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
    const btn = f.querySelector("button[type=submit]");
    if (btn && !f.hasAttribute("data-no-lock")) setTimeout(() => { btn.disabled = true; }, 0);
  });

  // geolocation capture: <button data-geo="latField,lngField">
  document.addEventListener("click", function (e) {
    const b = e.target.closest("[data-geo]");
    if (!b) return;
    const [la, ln] = b.getAttribute("data-geo").split(",");
    const form = b.closest("form") || document;
    if (!navigator.geolocation) { alert("Geolocation not supported on this device"); return; }
    b.disabled = true; const old = b.textContent; b.textContent = "Locating…";
    navigator.geolocation.getCurrentPosition(function (p) {
      form.querySelector(`[name="${la}"]`).value = p.coords.latitude.toFixed(6);
      form.querySelector(`[name="${ln}"]`).value = p.coords.longitude.toFixed(6);
      b.disabled = false; b.textContent = "✓ Located";
    }, function (err) { alert("Could not get location: " + err.message); b.disabled = false; b.textContent = old; },
    { enableHighAccuracy: true, timeout: 15000 });
  });

  // auto geo-fill hidden fields marked data-autogeo
  const auto = document.querySelectorAll("form[data-autogeo]");
  if (auto.length && navigator.geolocation) {
    navigator.geolocation.getCurrentPosition(function (p) {
      auto.forEach((f) => {
        const la = f.querySelector('[name="lat"]'), ln = f.querySelector('[name="lng"]');
        if (la && !la.value) la.value = p.coords.latitude.toFixed(6);
        if (ln && !ln.value) ln.value = p.coords.longitude.toFixed(6);
      });
    }, () => {}, { timeout: 10000 });
  }

  // countdown: <span data-countdown="ISO">
  function tick() {
    document.querySelectorAll("[data-countdown]").forEach((el) => {
      const end = new Date(el.getAttribute("data-countdown")).getTime();
      const s = Math.max(0, Math.floor((end - Date.now()) / 1000));
      const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
      el.textContent = (h ? h + "h " : "") + String(m).padStart(2, "0") + "m " + String(sec).padStart(2, "0") + "s";
      if (s === 0 && !el.dataset.done) { el.dataset.done = "1"; el.dispatchEvent(new CustomEvent("countdown-end", { bubbles: true })); }
    });
  }
  setInterval(tick, 1000); tick();

  // signature pad: <canvas class="sig-pad" data-target="fieldName">
  document.querySelectorAll("canvas.sig-pad").forEach(function (c) {
    const ctx = c.getContext("2d"); let drawing = false;
    const resize = () => { const r = c.getBoundingClientRect(); c.width = r.width; c.height = r.height; ctx.lineWidth = 2; ctx.lineCap = "round"; ctx.strokeStyle = "#111"; };
    resize();
    const pos = (e) => { const r = c.getBoundingClientRect(); const t = e.touches ? e.touches[0] : e; return [t.clientX - r.left, t.clientY - r.top]; };
    const start = (e) => { drawing = true; const [x, y] = pos(e); ctx.beginPath(); ctx.moveTo(x, y); e.preventDefault(); };
    const move = (e) => { if (!drawing) return; const [x, y] = pos(e); ctx.lineTo(x, y); ctx.stroke(); e.preventDefault(); };
    const end = () => { if (!drawing) return; drawing = false; const tgt = document.querySelector(`[name="${c.dataset.target}"]`); if (tgt) tgt.value = c.toDataURL("image/png"); };
    c.addEventListener("mousedown", start); c.addEventListener("mousemove", move); window.addEventListener("mouseup", end);
    c.addEventListener("touchstart", start); c.addEventListener("touchmove", move); c.addEventListener("touchend", end);
    const clr = document.querySelector(`[data-clear-sig="${c.dataset.target}"]`);
    if (clr) clr.addEventListener("click", () => { ctx.clearRect(0, 0, c.width, c.height); const t = document.querySelector(`[name="${c.dataset.target}"]`); if (t) t.value = ""; });
  });

  // PWA service worker
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
  }
})();
