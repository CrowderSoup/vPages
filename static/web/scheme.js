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
})();
