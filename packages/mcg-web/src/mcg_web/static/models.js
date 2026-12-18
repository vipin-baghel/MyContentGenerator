// A download belongs to the server. Closing this page only closes its progress stream.
(() => {
  const panel = document.getElementById("local-models");
  const forms = panel.querySelectorAll("[data-download]");
  const root = panel.dataset.root;
  let refresh;

  function busy(active) {
    for (const control of panel.querySelectorAll("button, input")) control.disabled = active;
    if (active) refresh?.abort();
  }

  async function refreshChecks() {
    // Recheck voices and dependencies without replacing the user's folder input or scroll.
    refresh = new AbortController();
    try {
      const response = await fetch(root + "/settings", {cache: "no-store", signal: refresh.signal});
      if (!response.ok) return;
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      for (const id of ["machine-checks", "voice-list"]) {
        const updated = page.getElementById(id);
        if (updated) document.getElementById(id).replaceWith(updated);
      }
    } catch (error) {
      if (error.name !== "AbortError") console.warn("Could not refresh diagnostics", error);
    }
  }

  function amount(bytes) {
    return bytes >= 1e9 ? (bytes / 1e9).toFixed(2) + " GB" : (bytes / 1e6).toFixed(1) + " MB";
  }

  async function download(form) {
    const row = form.closest("[data-model]");
    const message = row.querySelector("[data-message]");
    const progress = row.querySelector("progress");
    const button = form.querySelector("button");
    busy(true);
    form.hidden = true;
    message.className = "model-transfer";
    message.textContent = "Connecting…";
    progress.removeAttribute("value");
    progress.hidden = false;

    function failure(reason) {
      progress.hidden = true;
      message.className = "bad small";
      message.textContent = reason;
      button.textContent = "Retry";
      button.setAttribute("aria-label", "Retry " + row.querySelector("strong").textContent);
      form.hidden = false;
      busy(false);
    }

    let job = form.dataset.job;
    if (!job) {
      try {
        const response = await fetch(form.action, {method: "POST", headers: {Accept: "application/json"}});
        const data = await response.json();
        if (!response.ok || !data.job) return failure(data.detail || "Could not start download.");
        job = data.job;
      } catch {
        return failure("Could not reach the server. Check again before retrying.");
      }
    }

    const stream = new EventSource(root + "/jobs/" + job + "/events");
    let reason = "";
    stream.onmessage = event => {
      const line = JSON.parse(event.data);
      if (line.startsWith("error: ")) reason = line.slice(7);
      const match = line.match(/^(\d+)% \((\d+)\/(\d+) bytes\)$/);
      if (!match) return;
      const [, percent, received, total] = match;
      progress.value = Number(percent);
      message.textContent = percent === "100" ? "Verifying file…" :
        percent + "% · " + amount(received) + " of " + amount(total);
    };
    stream.onerror = () => {
      if (stream.readyState === EventSource.CLOSED) {
        failure("Progress unavailable. Check again to see the current status.");
      } else {
        message.textContent = "Reconnecting…";
      }
    };
    stream.addEventListener("done", event => {
      stream.close();
      const {status} = JSON.parse(event.data);
      if (status !== "done") return failure(reason || "Download " + status + ".");
      row.dataset.state = "present";
      message.className = "pill st-done";
      message.textContent = "Installed";
      progress.remove();
      form.remove();
      panel.querySelector("[data-installed]").textContent =
        panel.querySelectorAll('[data-state="present"]').length;
      busy(false);
      refreshChecks();
    });
  }

  for (const form of forms) {
    form.addEventListener("submit", event => {
      event.preventDefault();
      download(form);
    });
    if (form.dataset.job) download(form);
  }
})();
