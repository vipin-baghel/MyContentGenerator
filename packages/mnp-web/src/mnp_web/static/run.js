/* The Run screen, live. PRD 12.4, 12.5.
 *
 * The page is complete without this: it is rendered from the run's event
 * file. This follows /api/runs/{id}/events from the last line the page
 * rendered (?after=N), appends each event to the log, and redraws the live
 * panel from /runs/{id}/live — the server renders it, so nothing about a
 * run is worked out twice. A dropped connection is reopened by the browser,
 * which sends the last event id it saw (Last-Event-ID), so nothing is shown
 * twice or missed. mnp-story sends a `heartbeat` at least every minute while
 * a run goes — the pass and call in flight, the projected finish — and each
 * redraws the panel like any other event. The panel is also redrawn every
 * 30 s, event or not: Elapsed moves through a call from an mnp-story older
 * than the heartbeat, and a run that has gone quiet for longer than a
 * heartbeat may take is shown as possibly stalled (progress.stall) without
 * waiting for an event that is not coming. On `end` the page reloads, to
 * show the outcome and the controls the finished run has.
 */
(function () {
  "use strict";
  var box = document.getElementById("run-live");
  if (!box || !window.EventSource) return;
  var eventsUrl = box.getAttribute("data-run-events");
  var liveUrl = box.getAttribute("data-run-live");
  if (!eventsUrl || !liveUrl) return;
  var log = document.getElementById("run-log");
  var names = [
    "run.start", "progress", "spend", "heartbeat", "run.finish", "run.error", "log", "output"
  ];
  var timer = null;
  var REFRESH_MS = 30000;

  // Mirrors progress.line_of: the same three tones as the server renders.
  function tone(rec) {
    var level = String(rec.level || "").toUpperCase();
    if (rec.event === "run.error" || level === "ERROR" || level === "CRITICAL") return "error";
    if (level === "WARNING" || rec.event === "output") return "warning";
    return "info";
  }

  function clock(ts) {
    var m = /T(\d\d:\d\d:\d\d)/.exec(String(ts || ""));
    return m ? m[1] : "";
  }

  function span(cls, text) {
    var s = document.createElement("span");
    s.className = cls;
    s.textContent = text; // text, never markup: the stream is the child's words
    return s;
  }

  function append(id, rec) {
    if (!log) return;
    var empty = log.querySelector(".log-empty");
    if (empty) empty.remove();
    if (id && log.querySelector('li[data-n="' + id + '"]')) return;
    var li = document.createElement("li");
    li.className = "log-" + tone(rec);
    if (id) li.setAttribute("data-n", id);
    li.appendChild(span("log-when", clock(rec.ts)));
    li.appendChild(document.createTextNode(" "));
    li.appendChild(span("log-kind", rec.event || String(rec.level || "log").toLowerCase()));
    li.appendChild(document.createTextNode(" "));
    li.appendChild(span("log-msg", String(rec.message || "")));
    log.appendChild(li);
  }

  function redraw() {
    if (timer) return;
    timer = setTimeout(function () {
      timer = null;
      fetch(liveUrl, { headers: { "HX-Request": "true" }, cache: "no-store" })
        .then(function (r) { return r.ok ? r.text() : null; })
        .then(function (html) { if (html !== null) box.innerHTML = html; })
        .catch(function () {});
    }, 500);
  }

  var source = new EventSource(eventsUrl);
  names.forEach(function (name) {
    source.addEventListener(name, function (e) {
      var rec;
      try { rec = JSON.parse(e.data); } catch (err) { rec = { event: "output", message: e.data }; }
      append(e.lastEventId, rec);
      redraw();
    });
  });
  // And on a slow clock, event or not. A chapter's prose is one call of ten
  // minutes or more; an mnp-story older than the heartbeat sends nothing
  // through it, and a panel redrawn only on events froze Elapsed for all of
  // it — which reads exactly like a hung run. A run that really has gone
  // quiet sends nothing either, and only a redraw says so. It also shows a
  // queued run that has just been given a slot as running.
  // Not called `clock`: that is the timestamp formatter above, and a `var`
  // of the same name would replace it with a number before the first event.
  var ticker = setInterval(redraw, REFRESH_MS);
  source.addEventListener("end", function () {
    clearInterval(ticker);
    source.close();
    window.location.reload();
  });
})();
