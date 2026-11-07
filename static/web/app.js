document.querySelectorAll("time.updated").forEach((node) => {
  const when = new Date(node.dateTime);
  if (Number.isNaN(when.getTime())) return;
  const utc = node.textContent;
  const local = new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
  }).format(when);
  node.textContent = `Updated ${local}`;
  node.title = utc;
});

const waitlist = document.getElementById("waitlist");
if (waitlist && waitlist.querySelector(".error")) {
  waitlist.scrollIntoView();
}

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
