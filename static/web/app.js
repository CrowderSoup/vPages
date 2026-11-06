document.querySelectorAll("[data-copy]").forEach((button) => {
  button.addEventListener("click", async () => {
    const url = button.getAttribute("data-copy");
    try {
      await navigator.clipboard.writeText(url);
      button.textContent = "Copied";
    } catch {
      const field = button.parentElement.querySelector("input");
      if (field) {
        field.focus();
        field.select();
      }
      button.textContent = "Select the URL";
    }
  });
});
