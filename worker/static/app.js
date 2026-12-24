function showUpdated(node, iso) {
  if (iso) node.dateTime = iso;
  const when = new Date(node.dateTime);
  if (Number.isNaN(when.getTime())) return;
  const date = { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" };
  if (node.hasAttribute("data-compact")) {
    const short = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(when);
    node.textContent = short;
  } else {
    node.textContent = `Updated ${new Intl.DateTimeFormat(undefined, { ...date, timeZoneName: "short" }).format(when)}`;
  }
  node.title = `Updated ${new Intl.DateTimeFormat(undefined, { ...date, timeZone: "UTC", timeZoneName: "short" }).format(when)}`;
}

document.querySelectorAll("time.updated").forEach((node) => showUpdated(node));

/* --- Theme switcher (Auto / Light / Dark) -------------------------------- */

const THEME_ORDER = ["system", "light", "dark"];
const THEME_LABELS = { system: "Auto", light: "Light", dark: "Dark" };

function syncThemeButtons() {
  if (!window.vpagesTheme) return;
  const current = window.vpagesTheme.choice();
  const label = THEME_LABELS[current] || "Auto";
  document.querySelectorAll("[data-theme-choice]").forEach((btn) => {
    btn.setAttribute("aria-pressed", btn.dataset.themeChoice === current ? "true" : "false");
  });
  document.querySelectorAll("[data-theme-cycle]").forEach((btn) => {
    btn.setAttribute("aria-label", `Theme: ${label}`);
    btn.title = `Theme: ${label} (click to switch)`;
    btn.querySelectorAll("[data-theme-icon]").forEach((icon) => {
      icon.toggleAttribute("hidden", icon.dataset.themeIcon !== current);
    });
  });
}

document.querySelectorAll("[data-theme-choice]").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (!window.vpagesTheme) return;
    window.vpagesTheme.set(btn.dataset.themeChoice);
    syncThemeButtons();
  });
});
document.querySelectorAll("[data-theme-cycle]").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (!window.vpagesTheme) return;
    const current = window.vpagesTheme.choice();
    const next = THEME_ORDER[(THEME_ORDER.indexOf(current) + 1) % THEME_ORDER.length];
    window.vpagesTheme.set(next);
    syncThemeButtons();
  });
});
syncThemeButtons();

/* --- Mobile Browse sheet & menus ----------------------------------------- */

const root = document.documentElement;
function setBrowse(open) {
  root.classList.toggle("frame-browse-open", open);
}
document.querySelectorAll("[data-browse-open]").forEach((btn) => {
  btn.addEventListener("click", () => setBrowse(true));
});
document.querySelectorAll("[data-browse-close]").forEach((btn) => {
  btn.addEventListener("click", () => setBrowse(false));
});

/* --- Sidebar collapsible section state ----------------------------------- */

const SIDEBAR_SECTIONS_KEY = "vpages-sidebar-sections";
const sidebarSections = document.querySelectorAll("details.frame-section[data-sidebar-section]");

function readSidebarState() {
  try {
    const parsed = JSON.parse(localStorage.getItem(SIDEBAR_SECTIONS_KEY) || "{}");
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function writeSidebarState(state) {
  try {
    localStorage.setItem(SIDEBAR_SECTIONS_KEY, JSON.stringify(state));
  } catch {
    /* private mode */
  }
}

function syncSidebarSections() {
  const state = readSidebarState();
  sidebarSections.forEach((section) => {
    const key = section.dataset.sidebarSection;
    if (key && Object.prototype.hasOwnProperty.call(state, key)) {
      section.open = state[key] !== false;
    }
  });
  delete root.dataset.sidebarCollapsed;
}

// Always runs, so the pre-paint attribute from scheme.js never outlives app.js.
syncSidebarSections();
if (sidebarSections.length) {
  sidebarSections.forEach((section) => {
    section.addEventListener("toggle", () => {
      const key = section.dataset.sidebarSection;
      if (!key) return;
      const state = readSidebarState();
      if (state[key] === section.open) return;
      state[key] = section.open;
      writeSidebarState(state);
    });
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) syncSidebarSections();
  });
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  setBrowse(false);
  document.querySelectorAll("details.app-switcher[open], details.frame-account-menu[open], details.sheet[open]").forEach((el) => {
    el.open = false;
  });
});

document.addEventListener("click", (event) => {
  document.querySelectorAll("details.app-switcher[open], details.frame-account-menu[open]").forEach((el) => {
    if (!el.contains(event.target)) el.open = false;
  });
});

/* --- Waitlist validation scroll & live handle preview -------------------- */

const waitlist = document.getElementById("waitlist");
if (waitlist && waitlist.querySelector(".error")) {
  waitlist.scrollIntoView();
}

document.querySelectorAll("[data-handle-input]").forEach((input) => {
  const form = input.closest("form") || document;
  const targets = form.querySelectorAll("[data-handle-preview]");
  const update = () => {
    const clean = input.value.trim().toLowerCase().replace(/[^a-z0-9-]/g, "");
    const display = clean || "your-handle";
    targets.forEach((el) => {
      el.textContent = display;
    });
  };
  input.addEventListener("input", update);
  update();
});

/* --- Hero handle-claim shortcut -> waitlist form ------------------------- */

const heroClaim = document.querySelector("[data-hero-claim]");
if (heroClaim && waitlist) {
  const claimInput = heroClaim.querySelector("[data-hero-claim-input]");
  const waitlistUser = waitlist.querySelector('input[name="username"]');
  const waitlistEmail = waitlist.querySelector('input[name="email"]');
  heroClaim.addEventListener("submit", (event) => {
    event.preventDefault();
    const typed = claimInput ? claimInput.value.trim().toLowerCase().replace(/[^a-z0-9-]/g, "") : "";
    if (waitlistUser && typed) {
      waitlistUser.value = typed;
      waitlistUser.dispatchEvent(new Event("input", { bubbles: true }));
    }
    waitlist.scrollIntoView({ behavior: "smooth", block: "start" });
    const target = typed && waitlistEmail ? waitlistEmail : waitlistUser;
    if (target) {
      setTimeout(() => target.focus({ preventScroll: true }), 260);
    }
  });
}

/* --- Landing hero showcase switcher -------------------------------------- */

// The domain people's pages are under, and live examples where the site has some, come with the page.
const heroDomain = document.querySelector("[data-hero-domain]")?.dataset.heroDomain || "";
const heroDemo = (name) => document.querySelector(`[data-hero-tab="${name}"]`)?.dataset.demo || "";
const heroExamples = {
  strava: {
    app: "Claude · Connected via MCP",
    tool: "Published",
    prompt: "“Update my Strava training log with this morning's 10K and publish it to vPages.”",
    replyPrefix: "Live at ",
    replyUrl: `you.${heroDomain}/strava/`,
    slug: "strava",
    isPrivate: false,
    badge: "Public",
    badgeClass: "chip",
    kicker: "Week 12 · Marathon Block",
    title: "Strava Training Log",
    stat: "48.2 mi",
    visual: "bars",
    footLeft: `Listed on you.${heroDomain}`,
    footRight: "Built-in privacy-first stats",
    demoUrl: heroDemo("strava"),
  },
  bingo: {
    app: "ChatGPT · Connected via MCP",
    tool: "Published",
    prompt: "“Turn this Nature Bingo card into a phone-friendly web game and put it on vPages.”",
    replyPrefix: "Live at ",
    replyUrl: `you.${heroDomain}/nature-bingo/`,
    slug: "nature-bingo",
    isPrivate: false,
    badge: "Public",
    badgeClass: "chip",
    kicker: "Family Hike · Tap to mark",
    title: "Nature Bingo",
    stat: "4 / 6",
    visual: "bingo",
    footLeft: "Playable on any phone",
    footRight: "Zero setup",
    demoUrl: heroDemo("bingo"),
  },
  finance: {
    app: "Cursor · Connected via MCP",
    tool: "Published",
    prompt: "“Publish this week's budget dashboard to vPages and keep it private for me and Alex.”",
    replyPrefix: "Live at ",
    replyUrl: `you.${heroDomain}/weekly-finance/`,
    slug: "weekly-finance",
    isPrivate: true,
    badge: "Private",
    badgeClass: "chip copper",
    kicker: "Private · Shared with Alex",
    title: "Weekly Finance Report",
    stat: "On track",
    visual: "ledger",
    footLeft: "Only you & alex@example.com",
    footRight: "Private link",
    demoUrl: "",
  },
};

function syncBingoStat() {
  const bingo = document.querySelector('[data-hero-visual="bingo"]');
  const stat = document.querySelector("[data-hero-stat]");
  if (!bingo || !stat || bingo.hidden) return;
  const tiles = bingo.querySelectorAll(".bingo-tile");
  const found = bingo.querySelectorAll(".bingo-tile.found").length;
  stat.textContent = `${found} / ${tiles.length}`;
}

document.querySelectorAll(".bingo-tile").forEach((tile) => {
  tile.addEventListener("click", () => {
    const isFound = tile.classList.toggle("found");
    tile.setAttribute("aria-pressed", isFound ? "true" : "false");
    syncBingoStat();
  });
});

document.querySelectorAll("[data-hero-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const data = heroExamples[btn.dataset.heroTab];
    if (!data) return;
    document.querySelectorAll("[data-hero-tab]").forEach((b) => {
      b.setAttribute("aria-selected", b === btn ? "true" : "false");
    });
    const set = (sel, val) => {
      const el = document.querySelector(sel);
      if (el) el.textContent = val;
    };
    set("[data-hero-app]", data.app);
    set("[data-hero-tool]", data.tool);
    set("[data-hero-prompt]", data.prompt);
    set("[data-hero-slug]", data.slug);
    set("[data-hero-kicker]", data.kicker);
    set("[data-hero-title]", data.title);
    set("[data-hero-stat]", data.stat);
    set("[data-hero-foot-left]", data.footLeft);
    set("[data-hero-foot-right]", data.footRight);
    const reply = document.querySelector("[data-hero-reply]");
    if (reply) {
      reply.replaceChildren(document.createTextNode(data.replyPrefix));
      const strong = document.createElement("strong");
      strong.textContent = data.replyUrl;
      reply.append(strong);
    }
    const badge = document.querySelector("[data-hero-badge]");
    if (badge) {
      badge.textContent = data.badge;
      badge.className = data.badgeClass;
    }
    const lock = document.querySelector("[data-hero-lock]");
    const globe = document.querySelector("[data-hero-globe]");
    if (lock) lock.toggleAttribute("hidden", !data.isPrivate);
    if (globe) globe.toggleAttribute("hidden", data.isPrivate);
    const demoLink = document.querySelector("[data-hero-demo-link]");
    const footRight = document.querySelector("[data-hero-foot-right]");
    if (demoLink && footRight) {
      if (data.demoUrl) {
        demoLink.href = data.demoUrl;
        demoLink.hidden = false;
        footRight.hidden = true;
      } else {
        demoLink.hidden = true;
        footRight.hidden = false;
      }
    }
    document.querySelectorAll("[data-hero-visual]").forEach((el) => {
      el.hidden = el.dataset.heroVisual !== data.visual;
    });
    syncBingoStat();
  });
});

/* --- Inline project title & slug auto-save ------------------------------- */

function applyProject(scope, data) {
  if (!scope) return;
  const from = scope.dataset.slug;
  const to = data.slug;
  if (from && to && from !== to) {
    const prefix = `/projects/${from}/`;
    const next = `/projects/${to}/`;
    scope.querySelectorAll("[href], [action]").forEach((node) => {
      const attr = node.hasAttribute("action") ? "action" : "href";
      const value = node.getAttribute(attr);
      if (value && value.startsWith(prefix)) node.setAttribute(attr, next + value.slice(prefix.length));
    });
    const remove = scope.querySelector("a.danger, a.icon.danger");
    if (remove) remove.setAttribute("aria-label", `Delete ${to}`);
    if (window.location.pathname.startsWith(prefix)) {
      const updatedUrl = next + window.location.pathname.slice(prefix.length) + window.location.search;
      window.history.replaceState(null, "", updatedUrl);
    }
  }
  if (to) scope.dataset.slug = to;
  const heading = scope.querySelector("[data-project-title]");
  if (heading) heading.textContent = data.title || data.slug;
  const title = scope.querySelector("input.title");
  if (title && to) title.placeholder = to;
  scope.querySelectorAll("[data-project-url]").forEach((node) => {
    if (node.hasAttribute("href")) node.setAttribute("href", data.url);
    if (node.hasAttribute("data-copy")) node.setAttribute("data-copy", data.url);
    if (node.tagName === "CODE") node.textContent = data.url.replace(/^https?:\/\//, "");
  });
  const former = scope.querySelector("[data-former]");
  if (former) {
    const names = data.former_slugs || [];
    former.hidden = names.length === 0;
    former.textContent = names.length ? `Old addresses: ${names.join(", ")}.` : "";
  }
  const time = scope.querySelector("time.updated");
  if (time && data.updated_at) showUpdated(time, data.updated_at);
}

document.querySelectorAll("form.names").forEach((form) => {
  const scope = form.closest("[data-slug]");
  const note = form.querySelector(".save-note");
  let savedTitle = form.elements.title.value;
  let savedSlug = form.elements.slug.value;
  let timer = 0;
  let noteTimer = 0;
  // "idle" -> "saving" -> "idle". A save asked for while saving waits in `queued`
  // (one slot; a slug commit sticks) and runs when the request ends.
  let phase = "idle";
  let queued = null;

  const dirty = () => form.elements.title.value !== savedTitle || form.elements.slug.value !== savedSlug;

  function setNote(text, isError) {
    if (!note) return;
    window.clearTimeout(noteTimer);
    note.textContent = text;
    note.classList.toggle("error", Boolean(isError));
    if (text && !isError) {
      noteTimer = window.setTimeout(() => {
        note.textContent = "";
        note.classList.remove("error");
      }, 1600);
    }
  }

  async function save(commitSlug) {
    window.clearTimeout(timer);
    if (!form.checkValidity() || !dirty()) return;
    if (!commitSlug && form.elements.slug.value !== savedSlug) return;
    if (phase === "saving") {
      queued = { commit: commitSlug || Boolean(queued && queued.commit) };
      return;
    }
    phase = "saving";
    const sentTitle = form.elements.title.value;
    const sentSlug = form.elements.slug.value;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new FormData(form),
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      let data = {};
      try {
        data = await response.json();
      } catch {
        data = {};
      }
      if (!response.ok || !data.slug) {
        if (`${form.elements.title.value}\n${form.elements.slug.value}` === `${sentTitle}\n${sentSlug}`) {
          setNote(data.error || "Could not save.", true);
        }
        return;
      }
      applyProject(scope, data);
      if (form.elements.title.value === sentTitle) form.elements.title.value = data.title;
      if (form.elements.slug.value === sentSlug) form.elements.slug.value = data.slug;
      savedTitle = data.title;
      savedSlug = data.slug;
      if (data.warnings && data.warnings.length) {
        // Sticky: a hidden folder on the profile page needs a decision, not a flash.
        window.clearTimeout(noteTimer);
        if (note) {
          note.textContent = `Saved. ${data.warnings.join(" ")}`;
          note.classList.add("error");
        }
      } else if (!queued && !dirty()) setNote("Saved");
    } catch {
      if (`${form.elements.title.value}\n${form.elements.slug.value}` === `${sentTitle}\n${sentSlug}`) {
        setNote("Could not save.", true);
      }
    } finally {
      phase = "idle";
      const next = queued;
      queued = null;
      if (next) save(next.commit);
    }
  }

  form.addEventListener("input", (event) => {
    setNote("");
    window.clearTimeout(timer);
    if (event.target === form.elements.slug || form.elements.slug.value !== savedSlug) return;
    timer = window.setTimeout(() => save(false), 400);
  });
  form.addEventListener("focusout", (event) => {
    if (form.contains(event.relatedTarget)) return;
    if (!form.reportValidity()) return;
    save(true);
  });
  form.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    if (form.reportValidity()) save(true);
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    save(true);
  });
});

/* --- Copy buttons -------------------------------------------------------- */

document.querySelectorAll("[data-copy]").forEach((button) => {
  button.addEventListener("click", async () => {
    const url = button.getAttribute("data-copy");
    const isIconOnly = button.classList.contains("btn-icon");
    const original = button.textContent;
    const originalTitle = button.getAttribute("title") || "";
    try {
      await navigator.clipboard.writeText(url);
      if (isIconOnly) {
        button.classList.add("copied");
        button.setAttribute("title", "Copied!");
      } else {
        button.textContent = "Copied";
      }
    } catch {
      const field = button.parentElement.querySelector("input, code");
      if (field && field.select) {
        field.focus();
        field.select();
      }
      if (!isIconOnly) button.textContent = "Select the URL";
    }
    window.setTimeout(() => {
      if (isIconOnly) {
        button.classList.remove("copied");
        if (originalTitle) button.setAttribute("title", originalTitle);
      } else {
        button.textContent = original;
      }
    }, 1600);
  });
});

/* --- Workspace Shelf filter, search & sort ------------------------------- */

const shelfGrid = document.querySelector("[data-shelf-grid]");
if (shelfGrid) {
  const cards = Array.from(shelfGrid.querySelectorAll(".shelf-card"));
  const filterBtns = document.querySelectorAll("[data-shelf-toolbar] [data-filter]");
  const searchInput = document.querySelector("[data-shelf-search]");
  const sortSelect = document.querySelector("[data-shelf-sort]");
  const emptyMsg = document.querySelector("[data-shelf-empty]");
  let activeFilter = "all";

  function updateShelf() {
    const query = (searchInput ? searchInput.value : "").trim().toLowerCase();
    const sortBy = sortSelect ? sortSelect.value : "updated";
    const sorted = [...cards].sort((a, b) => {
      if (sortBy === "views") return Number(b.dataset.views) - Number(a.dataset.views);
      if (sortBy === "name") return (a.dataset.title || "").localeCompare(b.dataset.title || "");
      return Number(b.dataset.updated) - Number(a.dataset.updated);
    });
    let visible = 0;
    for (const card of sorted) {
      const visOk = activeFilter === "all" || card.dataset.visibility === activeFilter;
      const textOk =
        !query ||
        (card.dataset.title || "").includes(query) ||
        (card.dataset.slug || "").includes(query);
      const show = visOk && textOk;
      card.hidden = !show;
      if (show) visible += 1;
      shelfGrid.appendChild(card);
    }
    if (emptyMsg) emptyMsg.hidden = visible > 0;
  }

  filterBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      activeFilter = btn.dataset.filter || "all";
      filterBtns.forEach((b) => b.setAttribute("aria-pressed", b === btn ? "true" : "false"));
      updateShelf();
    });
  });
  if (searchInput) searchInput.addEventListener("input", updateShelf);
  if (sortSelect) sortSelect.addEventListener("change", updateShelf);
}

/* --- Stats chart tooltip -------------------------------------------------- */
/* The SVG is drawn on the server; data-days is "date,views,visits;…". */

document.querySelectorAll("svg.chart[data-days]").forEach((svg) => {
  const plot = svg.parentElement;
  const tip = plot.querySelector(".tip");
  if (!tip) return;
  const today = svg.dataset.today;
  const days = svg.dataset.days.split(";").map((row) => {
    const [date, views, visits] = row.split(",");
    return { date, views: Number(views), visits: Number(visits) };
  });
  const fmt = new Intl.NumberFormat();
  const label = (iso) =>
    iso === today
      ? "Today, so far"
      : new Intl.DateTimeFormat(undefined, { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`));
  const plural = (n, word) => `${fmt.format(n)} ${word}${n === 1 ? "" : "s"}`;
  let hot = null;
  const clear = () => {
    tip.hidden = true;
    if (hot) hot.classList.remove("hot");
    hot = null;
  };
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const i = Math.min(days.length - 1, Math.max(0, Math.floor(((event.clientX - box.left) / box.width) * days.length)));
    const day = days[i];
    if (hot) hot.classList.remove("hot");
    hot = svg.querySelector(`.col[data-i="${i}"]`);
    if (hot) hot.classList.add("hot");
    tip.replaceChildren();
    const when = document.createElement("div");
    when.textContent = label(day.date);
    const what = document.createElement("div");
    what.textContent = `${plural(day.views, "view")} · ${plural(day.visits, "visit")}`;
    tip.append(when, what);
    tip.hidden = false;
    const x = ((i + 0.5) / days.length) * box.width;
    const half = tip.offsetWidth / 2;
    tip.style.left = `${Math.min(Math.max(x, half), box.width - half)}px`;
    const peak = hot ? hot.getBoundingClientRect().top - box.top : box.height;
    tip.style.top = `${Math.max(peak, 0)}px`;
  });
  svg.addEventListener("pointerleave", clear);
});

/* --- Stats list filter: submit as you type ---------------------------------- */

document.querySelectorAll("input[data-autosubmit]").forEach((input) => {
  let timer = null;
  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => input.form.requestSubmit(), 350);
  });
  // Back in the box after the page reloads, with the cursor at the end.
  if (input.value && document.activeElement === document.body && new URLSearchParams(location.search).has("q")) {
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }
});
