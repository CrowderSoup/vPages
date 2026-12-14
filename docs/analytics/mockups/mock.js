// Mockup scaffolding: the vPages sprite, sidebar and bottombar (copied from the
// real templates), fake data, and the two charts. Nothing here ships as is.
(() => {
  const ICONS = `
<svg xmlns="http://www.w3.org/2000/svg" class="svg-sprite" aria-hidden="true">
  <symbol id="i-more-h" viewBox="0 0 24 24"><circle cx="5.5" cy="12" r="1.2" fill="currentColor"/><circle cx="12" cy="12" r="1.2" fill="currentColor"/><circle cx="18.5" cy="12" r="1.2" fill="currentColor"/></symbol>
  <symbol id="i-close" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6L6 18"/></symbol>
  <symbol id="i-trash" viewBox="0 0 24 24"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></symbol>
  <symbol id="i-chevron" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></symbol>
  <symbol id="i-lock" viewBox="0 0 24 24"><rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/></symbol>
  <symbol id="i-switch" viewBox="0 0 24 24"><path d="M7 9l5-5 5 5M7 15l5 5 5-5"/></symbol>
  <symbol id="i-grid" viewBox="0 0 24 24"><rect x="4" y="4" width="7" height="7" rx="2"/><rect x="13" y="4" width="7" height="7" rx="2"/><rect x="4" y="13" width="7" height="7" rx="2"/><rect x="13" y="13" width="7" height="7" rx="2"/></symbol>
  <symbol id="i-globe" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5a13 13 0 0 1 0 17M12 3.5a13 13 0 0 0 0 17"/></symbol>
  <symbol id="i-shield" viewBox="0 0 24 24"><path d="M12 3l7 3v5c0 4.8-3 8.5-7 10-4-1.5-7-5.2-7-10V6l7-3z"/></symbol>
  <symbol id="i-external" viewBox="0 0 24 24"><path d="M14 4h6v6M10 14L20 4"/><path d="M18 13v5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h5"/></symbol>
  <symbol id="i-people" viewBox="0 0 24 24"><circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.6 3.4-5.5 6.5-5.5s5.7 1.9 6.5 5.5"/><path d="M16 4.5a3.5 3.5 0 0 1 0 7M18.5 14.8c1.6.9 2.6 2.6 3 5.2"/></symbol>
  <symbol id="i-chart" viewBox="0 0 24 24"><path d="M4 20V10M10 20V4M16 20v-7M21 20H3"/></symbol>
  <symbol id="i-settings" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M18.7 5.3l-2.1 2.1M7.4 16.6l-2.1 2.1"/></symbol>
</svg>`;

  // --- fake data ------------------------------------------------------------
  const TODAY = new Date(Date.UTC(2026, 11, 14));
  function rng(seed) { return () => { seed |= 0; seed = (seed + 0x6D2B79F5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }
  function series(seed, base, opts = {}) {
    const r = rng(seed), days = [];
    for (let i = 179; i >= 0; i--) {
      const d = new Date(TODAY); d.setUTCDate(d.getUTCDate() - i);
      if (opts.born != null && i > opts.born) { days.push({ d, views: 0, visits: 0 }); continue; }
      const dow = d.getUTCDay(), weekend = dow === 0 || dow === 6;
      let v = base * (weekend ? 0.7 : 1.1) * (0.6 + r() * 0.8) * (1 + (180 - i) / 400);
      if (opts.spike && i <= opts.spike[0] && i > opts.spike[0] - 4) v *= opts.spike[1] / (1 + (opts.spike[0] - i) * 1.4);
      if (i === 0) v *= 0.42; // today, so far
      const views = Math.round(v), visits = Math.round(views * (0.42 + r() * 0.14));
      days.push({ d, views, visits });
    }
    return days;
  }
  const P = {
    "trail-notes": { title: "Trail notes", visibility: "public", data: series(7, 38, { spike: [11, 9] }), size: "2.4 MB", updated: "Dec 12, 2026, 8:14 PM",
      pages: [["/", 0.41], ["/hardrock-recap.html", 0.22], ["/gear.html", 0.13], ["/2026/silverton.html", 0.09], ["/about.html", 0.05], ["/2025/leadville.html", 0.04]],
      refs: [["news.ycombinator.com", 0.31, "Y"], [null, 0.27], ["strava.com", 0.14, "S"], ["crowdersoup.com", 0.11, "C"], ["google.com", 0.09, "G"], ["mastodon.social", 0.05, "M"]] },
    "year-in-review": { title: "2026 in miles", visibility: "public", data: series(3, 9), size: "640 KB", updated: "Dec 2, 2026, 11:40 AM",
      pages: [["/", 0.92], ["/map.html", 0.08]], refs: [[null, 0.55], ["crowdersoup.com", 0.3, "C"], ["bsky.app", 0.15, "B"]] },
    "family-recipes": { title: "Family recipes", visibility: "private", shared: 3, data: series(11, 1.6), size: "1.1 MB", updated: "Nov 28, 2026, 6:02 PM",
      pages: [["/", 0.5], ["/green-chile-stew.html", 0.3], ["/tamales.html", 0.2]], refs: [[null, 1]] },
    "speaker-docs": { title: "Aura speaker docs", visibility: "public", data: series(5, 0, { born: 0 }).map((x) => ({ ...x, views: 0, visits: 0 })), size: "380 KB", updated: "Today, 9:31 AM", fresh: true,
      pages: [], refs: [] },
  };
  const fmt = (n) => n.toLocaleString("en-US");
  const fmtDay = (d, o = { month: "short", day: "numeric" }) => d.toLocaleDateString("en-US", { ...o, timeZone: "UTC" });
  function window_(slug, days) { const all = P[slug].data; return { cur: all.slice(-days), prev: all.slice(-2 * days, -days) }; }
  function sum(rows, k) { return rows.reduce((a, r) => a + r[k], 0); }
  function delta(cur, prev) {
    if (!prev) return { cls: "flat", text: "new" };
    const p = Math.round(((cur - prev) / prev) * 100);
    if (Math.abs(p) < 2) return { cls: "flat", text: "±0%" };
    return { cls: p > 0 ? "up" : "down", text: (p > 0 ? "↑ " : "↓ ") + Math.abs(p) + "%" };
  }

  // --- sparkline (dashboard) -----------------------------------------------
  function spark(el, rows) {
    const w = 128, h = 32, max = Math.max(1, ...rows.map((r) => r.views));
    const pts = rows.map((r, i) => [(i / (rows.length - 1)) * w, h - 3 - (r.views / max) * (h - 6)]);
    const line = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join("");
    const last = pts[pts.length - 2];
    el.setAttribute("viewBox", `0 0 ${w} ${h}`);
    el.setAttribute("preserveAspectRatio", "none");
    el.innerHTML = `<path class="area" d="${line}L${w} ${h}L0 ${h}Z"/><path class="line" d="${line}" vector-effect="non-scaling-stroke"/>`;
  }

  // --- the stats chart -------------------------------------------------------
  function chart(svg, rows, tip) {
    const W = svg.clientWidth || 700, H = 220, padL = 34, padB = 22, padT = 8;
    const iw = W - padL, ih = H - padB - padT;
    const max = Math.max(1, ...rows.map((r) => r.views));
    const step = Math.pow(10, Math.floor(Math.log10(max))), top = Math.max(4, Math.ceil(max / step) * step);
    const ticks = Number.isInteger(top / 2) ? [0, top / 2, top] : [0, top];
    const bw = iw / rows.length, gap = Math.min(4, bw * 0.25);
    const y = (v) => padT + ih - (v / top) * ih;
    let out = `<g class="grid">${ticks.map((t) => `<line x1="${padL}" x2="${W}" y1="${y(t)}" y2="${y(t)}"/>`).join("")}</g>`;
    out += `<g class="axis">${ticks.map((t) => `<text x="${padL - 8}" y="${y(t) + 4}" text-anchor="end">${t >= 1000 ? t / 1000 + "k" : t}</text>`).join("")}`;
    const every = rows.length <= 7 ? 1 : rows.length <= 31 ? 7 : 30;
    rows.forEach((r, i) => { if ((rows.length - 1 - i) % every === 0) out += `<text x="${padL + i * bw + bw / 2}" y="${H - 4}" text-anchor="middle">${i === rows.length - 1 ? "Today" : fmtDay(r.d)}</text>`; });
    out += `</g>`;
    rows.forEach((r, i) => {
      const x = padL + i * bw + gap / 2, bh = Math.max(r.views ? 2 : 0, padT + ih - y(r.views));
      out += `<rect class="col${i === rows.length - 1 ? " today" : ""}" data-i="${i}" x="${x}" y="${padT + ih - bh}" width="${bw - gap}" height="${bh}" rx="${Math.min(4, (bw - gap) / 2)}"/>`;
    });
    out += `<path class="visits" d="${rows.map((r, i) => (i ? "L" : "M") + (padL + i * bw + bw / 2).toFixed(1) + " " + y(r.visits).toFixed(1)).join("")}"/>`;
    rows.forEach((r, i) => { out += `<rect class="hit" data-i="${i}" x="${padL + i * bw}" y="0" width="${bw}" height="${H}"/>`; });
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.innerHTML = out;
    svg.onmousemove = (e) => {
      const i = e.target.dataset && e.target.dataset.i; if (i == null) return;
      const r = rows[i];
      svg.querySelectorAll(".col").forEach((b) => b.classList.toggle("hot", b.dataset.i === i));
      tip.hidden = false;
      tip.innerHTML = `<div>${i == rows.length - 1 ? "Today, so far" : fmtDay(r.d, { weekday: "short", month: "short", day: "numeric" })}</div><div><b>${fmt(r.views)}</b> views · <b>${fmt(r.visits)}</b> visits</div>`;
      const box = svg.getBoundingClientRect(), card = svg.parentElement.getBoundingClientRect();
      tip.style.left = Math.min(Math.max(70, box.left - card.left + (padL + (+i + 0.5) * bw) * (box.width / W)), card.width - 70) + "px";
      tip.style.top = box.top - card.top + y(r.views) * (box.height / H) - 8 + "px";
    };
    svg.onmouseleave = () => { tip.hidden = true; svg.querySelectorAll(".col.hot").forEach((b) => b.classList.remove("hot")); };
  }

  // --- frame -----------------------------------------------------------------
  function frame(current) {
    document.body.insertAdjacentHTML("afterbegin", ICONS);
    const side = document.getElementById("sidebar");
    if (side) side.innerHTML = `
  <div class="frame-handle"></div>
  <div class="frame-brand">
    <a href="dashboard.html"><img src="static/web/logo.svg" alt="">vPages</a>
    <button class="round ghost frame-phone-only" type="button" data-browse-close aria-label="Close"><svg class="i" aria-hidden="true"><use href="#i-close"/></svg></button>
  </div>
  <div class="frame-sidebar-scroll">
    <div class="frame-places">
      <a class="frame-link" href="dashboard.html"${current === "pages" ? ' aria-current="page"' : ""}><svg class="i sm" aria-hidden="true"><use href="#i-globe"/></svg><span class="name">Pages</span></a>
      <a class="frame-link" href="site.html"${current === "stats" ? ' aria-current="page"' : ""}><svg class="i sm" aria-hidden="true"><use href="#i-chart"/></svg><span class="name">Stats</span></a>
    </div>
    <details class="frame-section" open>
      <summary>Your pages</summary>
      ${Object.entries(P).map(([s, p]) => `<a class="frame-link" href="#"><svg class="i sm ${p.visibility === "private" ? "copper" : "teal"}" aria-hidden="true"><use href="#i-${p.visibility === "private" ? "lock" : "globe"}"/></svg><span class="name">${p.title}</span></a>`).join("")}
    </details>
  </div>
  <div class="frame-account"><details class="frame-account-menu"><summary class="frame-account-trigger" aria-label="Account"><span class="frame-account-avatar" aria-hidden="true">A</span><span class="frame-account-name">Aaron</span><svg class="i sm" aria-hidden="true"><use href="#i-more-h"/></svg></summary></details></div>`;
    const bb = document.querySelector(".bottombar");
    if (bb) bb.innerHTML = `<a href="dashboard.html"${current === "pages" ? ' aria-current="page"' : ""}><svg class="i" aria-hidden="true"><use href="#i-globe"/></svg><span>Pages</span></a><a href="site.html"${current === "stats" ? ' aria-current="page"' : ""}><svg class="i" aria-hidden="true"><use href="#i-chart"/></svg><span>Stats</span></a><a href="#"><svg class="i" aria-hidden="true"><use href="#i-external"/></svg><span>Site</span></a><button type="button" data-browse-open aria-controls="sidebar"><svg class="i" aria-hidden="true"><use href="#i-grid"/></svg><span>Browse</span></button>`;

    // mockup switcher: screens + theme
    const here = location.pathname.split("/").pop() || "index.html";
    const screens = [["index.html", "Overview"], ["dashboard.html", "Dashboard"], ["site.html", "Site stats"], ["list.html?kind=pages", "All pages"], ["stats.html?p=trail-notes", "Project"], ["stats.html?p=family-recipes", "Private"], ["stats.html?p=speaker-docs", "Empty"], ["agent.html", "Agent"]];
    const bar = document.createElement("nav");
    bar.className = "mock-bar";
    bar.innerHTML = screens.map(([h, n]) => `<a href="${h}"${(h === here || h === here + location.search) ? ' aria-current="page"' : ""}>${n}</a>`).join("") +
      `<span class="sep"></span><button data-t="light">Light</button><button data-t="dark">Dark</button>`;
    document.body.append(bar);
    const paint = () => bar.querySelectorAll("[data-t]").forEach((b) => b.setAttribute("aria-pressed", String((document.documentElement.dataset.theme || "light") === b.dataset.t)));
    bar.addEventListener("click", (e) => { const t = e.target.dataset.t; if (t) { window.vpagesTheme.set(t); paint(); } });
    paint();
  }

  window.mock = { P, fmt, fmtDay, window_, sum, delta, spark, chart, frame };
})();
