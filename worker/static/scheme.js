// Light, Dark, or Auto (the device's), kept in this browser. Loaded before the
// page draws so it never flashes the wrong one. Matches vJournal & vTodo.
(() => {
  const KEY = "vpages-theme";
  const choice = () => {
    try { return localStorage.getItem(KEY) || "system"; } catch (_) { return "system"; }
  };
  const apply = () => {
    const root = document.documentElement;
    root.classList.add("js");
    const chosen = choice();
    if (chosen === "light" || chosen === "dark") root.dataset.theme = chosen;
    else delete root.dataset.theme;
    const dark = chosen === "dark" || (chosen !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
    for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
      meta.content = dark ? "#11161D" : "#F2EDE6";
    }
  };
  window.vpagesTheme = {
    choice,
    set(next) {
      try {
        if (next === "light" || next === "dark") localStorage.setItem(KEY, next);
        else localStorage.removeItem(KEY);
      } catch (_) { /* private mode: this page only */ }
      apply();
    },
  };
  apply();
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", apply);

  // Restore collapsed sidebar sections before first paint so navigation never flickers.
  try {
    const raw = localStorage.getItem("vpages-sidebar-sections");
    if (raw) {
      const saved = JSON.parse(raw);
      if (saved && typeof saved === "object") {
        const closed = Object.keys(saved).filter((k) => saved[k] === false);
        if (closed.length) {
          document.documentElement.dataset.sidebarCollapsed = closed.join(" ");
        }
      }
    }
  } catch (_) { /* ignore private mode or corrupt storage */ }

  // Until app.js syncs details.open and drops the attribute, a section listed
  // above renders `open` but looks closed. If it is clicked in that window (or
  // app.js never runs), close it first so the summary's own toggle opens it.
  document.addEventListener("click", (event) => {
    const root = document.documentElement;
    const collapsed = (root.dataset.sidebarCollapsed || "").split(" ").filter(Boolean);
    if (!collapsed.length || !(event.target instanceof Element)) return;
    const summary = event.target.closest("details.frame-section[data-sidebar-section] > summary");
    const section = summary && summary.parentElement;
    const key = section && section.dataset.sidebarSection;
    if (!key || !collapsed.includes(key)) return;
    const rest = collapsed.filter((k) => k !== key);
    if (rest.length) root.dataset.sidebarCollapsed = rest.join(" ");
    else delete root.dataset.sidebarCollapsed;
    section.open = false;
    // Remember the expansion so a late app.js doesn't collapse it again.
    try {
      const saved = JSON.parse(localStorage.getItem("vpages-sidebar-sections") || "{}") || {};
      saved[key] = true;
      localStorage.setItem("vpages-sidebar-sections", JSON.stringify(saved));
    } catch (_) { /* private mode */ }
  }, true);
})();
