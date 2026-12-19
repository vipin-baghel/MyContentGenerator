const script = document.querySelector('[name="script"]');
function showHosts() {
  const names = new Map();
  for (const line of script.value.split("\n")) {
    const name = line.split(":")[0].trim();
    if (line.includes(":") && name && !names.has(name.toLowerCase())) {
      names.set(name.toLowerCase(), name);
      if (names.size === 2) break;
    }
  }
  document.querySelectorAll("[data-host]").forEach((label, index) => {
    label.textContent = [...names.values()][index] || "Host " + (index + 1);
  });
}
if (script) {
  showHosts();
  script.addEventListener("input", showHosts);
}
for (const button of document.querySelectorAll("[data-working]")) {
  button.form.addEventListener("submit", event => {
    if (button.form.action.endsWith("/draft") && script.value.trim() &&
        !confirm("Replace the current conversation with a new draft?")) {
      event.preventDefault();
      return;
    }
    button.disabled = true;
    button.textContent = button.dataset.working;
  });
}
