// The History tab with dialogs in place of pages, and times the way the reader has them. Without this, everything in it
// still works as links and forms.
const byId = (id) => document.getElementById(id);

/** "Today, 4:12 PM", "today, 4:12 PM" or, for the middle of a sentence, "today at 4:12 PM". */
function sayWhen(iso, how) {
  const at = new Date(iso), now = new Date();
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(now) - day(at)) / 86400000);
  const time = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(at);
  const date = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", ...(at.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }) }).format(at);
  const near = days === 0 ? "Today" : days === 1 ? "Yesterday" : "";
  if (how === "at") return near ? `${near.toLowerCase()} at ${time}` : `on ${date} at ${time}`;
  return `${near ? (how === "small" ? near.toLowerCase() : near) : date}, ${time}`;
}
function setWhen(node, iso) {
  node.dateTime = iso;
  node.textContent = sayWhen(iso, node.dataset.when);
}
document.querySelectorAll("time[data-when][datetime]").forEach((node) => setWhen(node, node.dateTime));
document.querySelectorAll(".ver").forEach((row) => row.querySelector("[data-look]")?.setAttribute("aria-label", `Preview the version from ${sayWhen(row.dataset.iso, "big")}`));

document.querySelectorAll("dialog").forEach((dialog) => {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog || event.target.closest("[data-close]")) dialog.close();
  });
});

function ask(dialog, action, iso) {
  const form = dialog.querySelector("form");
  form.setAttribute("action", action);
  form.reset();
  const when = dialog.querySelector("time");
  if (when) setWhen(when, iso);
  dialog.showModal();
}

const look = byId("look");
if (look) {
  const frame = look.querySelector("iframe");
  let shown = null;
  look.addEventListener("close", () => frame.removeAttribute("src"));
  look.querySelector("[data-look-restore]").addEventListener("click", () => ask(byId("ask-restore"), shown.querySelector("[data-restore]").getAttribute("action"), shown.dataset.iso));

  byId("history").addEventListener("click", async (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
    const link = event.target.closest("[data-look], [data-keep], [data-drop]");
    if (!link) return;
    event.preventDefault();
    const row = link.closest(".ver");
    if (link.matches("[data-keep]")) return ask(byId("ask-keep"), link.getAttribute("href"), row.dataset.iso);
    if (link.matches("[data-drop]")) return ask(byId("ask-drop"), link.getAttribute("href"), row.dataset.iso);
    const live = Boolean(row.dataset.live);
    try {
      const response = await fetch(link.href, { headers: { Accept: "application/json" }, credentials: "same-origin" });
      if (!response.ok) throw new Error("no version");
      const { url } = await response.json();
      shown = row;
      setWhen(look.querySelector("time"), row.dataset.iso);
      look.querySelector("[data-words]").textContent = live ? "This is the version that's live now." : "Only you can see this preview. The live page hasn't changed.";
      look.querySelector("[data-look-restore]").hidden = live;
      frame.src = url;
      look.showModal();
    } catch {
      // The page for it says what is wrong.
      window.location.href = link.href;
    }
  });
  byId("history").addEventListener("submit", (event) => {
    if (!event.target.matches("[data-restore]")) return;
    event.preventDefault();
    ask(byId("ask-restore"), event.target.getAttribute("action"), event.target.closest(".ver").dataset.iso);
  });
}
