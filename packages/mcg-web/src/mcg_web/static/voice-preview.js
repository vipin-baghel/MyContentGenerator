for (const button of document.querySelectorAll("[data-preview]")) {
  const card = button.closest(".voice-card");
  const audio = card.querySelector("audio");
  const status = card.querySelector('[role="status"]');
  const select = card.querySelector("select");
  select.addEventListener("change", () => { audio.pause(); audio.hidden = true; status.textContent = ""; });
  button.addEventListener("click", async () => {
    button.disabled = true;
    const voice = select.value;
    status.textContent = "Preparing sample...";
    try {
      const response = await fetch("/instagram/settings/voices/instagram/preview", {
        method: "POST", body: new URLSearchParams({voice: select.value})
      });
      if (!response.ok) throw Error();
      if (audio.src) URL.revokeObjectURL(audio.src);
      const sample = await response.blob();
      if (select.value !== voice) return;
      audio.src = URL.createObjectURL(sample);
      audio.hidden = false;
      status.textContent = "";
      try {
        await audio.play();
      } catch {
        status.textContent = "Press play to hear the sample.";
      }
    } catch {
      status.textContent = "Preview unavailable. Check Local models.";
    } finally {
      button.disabled = false;
    }
  });
}
