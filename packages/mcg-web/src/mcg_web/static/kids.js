const editor = document.querySelector("#story-editor");
if (editor) {
  const { text, seconds, idea } = editor.elements;
  const estimate = document.querySelector("#estimate");
  const wpm = Number(editor.dataset.wpm);
  function updateEstimate() {
    const words = text.value.trim().split(/\s+/).filter(Boolean).length;
    const target = Math.round(seconds.value * wpm / 60);
    const time = Math.round(words * 60 / wpm);
    const duration = Math.floor(time / 60) + ":" + String(time % 60).padStart(2, "0");
    estimate.textContent = words + " words · Estimated reading time " + duration +
      " · Aim for about " + target + " words";
  }
  updateEstimate();
  text.addEventListener("input", updateEstimate);
  seconds.addEventListener("change", updateEstimate);
  editor.addEventListener("submit", event => {
    const button = event.submitter;
    if (!button) return;
    const path = new URL(button.formAction || editor.action).pathname;
    const draft = path.endsWith("/draft");
    if (draft && !idea.value.trim()) {
      event.preventDefault();
      idea.focus();
      idea.setCustomValidity("Enter a story idea first.");
      idea.reportValidity();
      idea.setCustomValidity("");
      return;
    }
    if (draft && text.value.trim() && !confirm("Replace the title and story with a new draft?")) {
      event.preventDefault();
      return;
    }
    button.textContent = draft || path.endsWith("/revise") ? "Writing the story..." : "Starting video production...";
  });
}
