/* The Edit screen: say so on the card when a save was not answered.
 *
 * A refused save (400, 404, 409, 422) answers with its card, saying why and
 * keeping what was typed, and HTMX swaps it in (the page's htmx-config). An
 * answer HTMX does not swap — a 5xx, a 413 for a body too large to read — or
 * no answer at all (the server stopped, the network dropped) used to change
 * nothing on the page: the button looked as if it had done nothing, and the
 * text read as saved. This marks the card as not saved, keeps the text where
 * it is, and says what happened. The page works without it.
 */
(function () {
  "use strict";

  function card(event) {
    var from = event.detail && event.detail.elt;
    return from && from.closest ? from.closest(".scene-card, .chapter-head") : null;
  }

  function say(event, text) {
    var found = card(event);
    if (!found) return;
    found.classList.add("refused");
    var note = found.querySelector(".unsaved");
    if (!note) {
      note = document.createElement("p");
      note.className = "banner problem unsaved";
      note.setAttribute("role", "alert");
      var form = found.querySelector("form");
      found.insertBefore(note, form || null);
    }
    note.textContent = text;
  }

  document.addEventListener("htmx:responseError", function (event) {
    var status = event.detail && event.detail.xhr ? event.detail.xhr.status : 0;
    say(
      event,
      "Not saved: the server answered " + status + " and changed nothing. What you " +
        "typed is still in the box. Reload the page to see script.json as it is, and " +
        "copy your text first."
    );
  });

  document.addEventListener("htmx:sendError", function (event) {
    say(
      event,
      "Not saved: the server could not be reached. What you typed is still in the " +
        "box; save again once it is back."
    );
  });
})();
