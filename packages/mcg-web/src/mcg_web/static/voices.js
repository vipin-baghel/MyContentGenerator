// Delegated handlers also cover cards refreshed after a model download.
(() => {
  let latest;
  const clear = audio => {
    audio.pause();
    if (audio.src) URL.revokeObjectURL(audio.src);
    audio.removeAttribute("src");
    audio.hidden = true;
  };

  document.addEventListener("change", event => {
    const card = event.target.closest("[data-narrator]");
    if (!card) return;
    clear(card.querySelector("audio"));
    card.querySelector("[data-feedback]").textContent = "";
  });

  document.addEventListener("play", event => {
    if (!event.target.closest("[data-narrator]")) return;
    for (const audio of document.querySelectorAll("[data-narrator] audio")) {
      if (audio !== event.target) audio.pause();
    }
  }, true);

  document.addEventListener("click", async event => {
    const button = event.target.closest("[data-listen], [data-save-voice]");
    if (!button) return;
    const card = button.closest("[data-narrator]");
    const choice = card.querySelector("select");
    const status = card.querySelector("[data-feedback]");
    const audio = card.querySelector("audio");
    const voice = choice.value;
    if (!voice) {
      status.textContent = "Choose a voice first.";
      return;
    }
    const preview = button.hasAttribute("data-listen");
    if (preview) {
      latest = audio;
      if (audio.src) {
        audio.currentTime = 0;
        await audio.play().catch(() => { status.textContent = "Press play to listen."; });
        return;
      }
    }
    const controls = [...card.querySelectorAll("button, select")];
    const submit = card.closest("form")?.querySelector('button[type="submit"]');
    if (submit && !submit.disabled) controls.push(submit);
    controls.forEach(control => control.disabled = true);
    status.textContent = preview ? "Generating local audio…" : "Saving…";
    try {
      const action = preview ? "preview" : "save";
      const response = await fetch(card.dataset.narrator + "/" + action, {
        method: "POST", body: new URLSearchParams({ voice })
      });
      if (!response.ok) {
        const error = await response.json();
        status.textContent = error.detail || "Check your narration settings.";
      } else if (preview) {
        const blob = await response.blob();
        if (!card.isConnected) return;
        audio.src = URL.createObjectURL(blob);
        audio.hidden = false;
        status.textContent = "";
        if (latest === audio) {
          await audio.play().catch(() => { status.textContent = "Press play to listen."; });
        }
      } else {
        card.querySelector("[data-current]").textContent = voice;
        status.textContent = "Voice saved.";
      }
    } catch {
      status.textContent = "Could not reach the studio. Try again.";
    } finally {
      controls.forEach(control => control.disabled = false);
    }
  });
})();
