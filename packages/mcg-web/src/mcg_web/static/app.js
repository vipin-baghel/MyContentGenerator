// Small progressive enhancements; every page works without this script.
document.addEventListener("DOMContentLoaded", () => {
  // Tabs on the New batch page.
  document.querySelectorAll("[data-tabs]").forEach((tabs) => {
    const panels = document.querySelectorAll("[data-panel]");
    const show = (name) => {
      if (![...panels].some(panel => panel.dataset.panel === name)) return;
      tabs.querySelectorAll(".tab").forEach(t => {
        const active = t.dataset.tab === name;
        t.classList.toggle("active", active);
        t.setAttribute("aria-pressed", String(active));
      });
      panels.forEach((p) => (p.hidden = p.dataset.panel !== name));
    };
    tabs.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => show(t.dataset.tab)));
    const wanted = new URLSearchParams(location.search).get("tab");
    if (wanted) show(wanted);
  });

  // Follow a running job's log; when it ends, go where the job says.
  document.querySelectorAll("[data-follow]").forEach((el) => {
    const id = el.dataset.follow;
    const log = el.matches("[data-log]") ? el : el.querySelector("[data-log]");
    const source = new EventSource(`${el.dataset.root}/jobs/${id}/events`);
    let first = true;
    source.onmessage = (e) => {
      if (first && log && el.matches("[data-log]")) { log.textContent = ""; }
      first = false;
      if (log) {
        log.textContent += JSON.parse(e.data) + "\n";
        log.scrollTop = log.scrollHeight;
      }
    };
    source.addEventListener("done", (e) => {
      source.close();
      const info = JSON.parse(e.data);
      const status = document.querySelector("[data-status]");
      if (status) { status.textContent = info.status; status.className = `pill st-${info.status}`; }
      const then = el.dataset.then;
      setTimeout(() => {
        if (then && info.status === "done") location.href = then;
        else location.reload();
      }, 900);
    });
  });

  // Copy a caption.
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const src = btn.parentElement.querySelector("[data-copy-src]");
      await navigator.clipboard.writeText(src.textContent);
      btn.textContent = "Copied ✓";
      setTimeout(() => (btn.textContent = "Copy caption"), 1500);
    });
  });

  // Show Instagram's UI zones over the reel.
  document.querySelectorAll("[data-toggle-safe]").forEach((box) => {
    box.addEventListener("change", () =>
      document.querySelectorAll("[data-safe]").forEach((p) => p.classList.toggle("show-safe", box.checked)));
  });

  // Confirm before stopping a run.
  document.querySelectorAll("form[data-confirm]").forEach((f) =>
    f.addEventListener("submit", (e) => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
});
