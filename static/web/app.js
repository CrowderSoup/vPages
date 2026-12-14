function showUpdated(node, iso) {
  if (iso) node.dateTime = iso;
  const when = new Date(node.dateTime);
  if (Number.isNaN(when.getTime())) return;
  const date = { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" };
  node.textContent = `Updated ${new Intl.DateTimeFormat(undefined, { ...date, timeZoneName: "short" }).format(when)}`;
  node.title = `Updated ${new Intl.DateTimeFormat(undefined, { ...date, timeZone: "UTC", timeZoneName: "short" }).format(when)}`;
}

document.querySelectorAll("time.updated").forEach((node) => showUpdated(node));

/* --- Theme switcher (Auto / Light / Dark) -------------------------------- */

function syncThemeButtons() {
  if (!window.vpagesTheme) return;
  const current = window.vpagesTheme.choice();
  document.querySelectorAll("[data-theme-choice]").forEach((btn) => {
    btn.setAttribute("aria-pressed", btn.dataset.themeChoice === current ? "true" : "false");
  });
}

document.querySelectorAll("[data-theme-choice]").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (!window.vpagesTheme) return;
    window.vpagesTheme.set(btn.dataset.themeChoice);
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

/* --- Waitlist validation scroll ------------------------------------------ */

const waitlist = document.getElementById("waitlist");
if (waitlist && waitlist.querySelector(".error")) {
  waitlist.scrollIntoView();
}

/* --- Inline project title & slug auto-save ------------------------------- */

function applyProject(article, data) {
  const from = article.dataset.slug;
  const to = data.slug;
  if (from && to && from !== to) {
    const prefix = `/projects/${from}/`;
    const next = `/projects/${to}/`;
    article.querySelectorAll("[href], [action]").forEach((node) => {
      const attr = node.hasAttribute("action") ? "action" : "href";
      const value = node.getAttribute(attr);
      if (value && value.startsWith(prefix)) node.setAttribute(attr, next + value.slice(prefix.length));
    });
    const remove = article.querySelector("a.icon.danger");
    if (remove) remove.setAttribute("aria-label", `Delete ${to}`);
  }
  if (to) article.dataset.slug = to;
  const title = article.querySelector("input.title");
  if (title && to) title.placeholder = to;
  article.querySelectorAll("[data-project-url]").forEach((node) => {
    if (node.hasAttribute("href")) node.setAttribute("href", data.url);
    if (node.hasAttribute("data-copy")) node.setAttribute("data-copy", data.url);
    if (node.tagName === "CODE") node.textContent = data.url;
  });
  const former = article.querySelector("[data-former]");
  if (former) {
    const names = data.former_slugs || [];
    former.hidden = names.length === 0;
    former.textContent = names.length ? `Old addresses: ${names.join(", ")}.` : "";
  }
  const time = article.querySelector("time.updated");
  if (time && data.updated_at) showUpdated(time, data.updated_at);
}

document.querySelectorAll("form.names").forEach((form) => {
  const article = form.closest("article");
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
      applyProject(article, data);
      if (form.elements.title.value === sentTitle) form.elements.title.value = data.title;
      if (form.elements.slug.value === sentSlug) form.elements.slug.value = data.slug;
      savedTitle = data.title;
      savedSlug = data.slug;
      if (!queued && !dirty()) setNote("Saved");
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
    const original = button.textContent;
    try {
      await navigator.clipboard.writeText(url);
      button.textContent = "Copied";
    } catch {
      const field = button.parentElement.querySelector("input, code");
      if (field && field.select) {
        field.focus();
        field.select();
      }
      button.textContent = "Select the URL";
    }
    window.setTimeout(() => {
      button.textContent = original;
    }, 1600);
  });
});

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
