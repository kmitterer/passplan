/* passplan-ui: the header clock and the LOS countdowns tick between server updates, and the
   page reloads when the event stream reconnects (it may have missed events). The server's
   clock (data-sim-time, data-speed, data-paused on #sim-time) is the only source of time.
   An operator request's refusal (403, 404, 409, 422, 502) is shown in #action-status like
   its success: HTMX swaps no error answer by default. */
(function () {
  "use strict";
  var base = null; // {el, sim (ms), at (performance.now()), speed, paused}

  function clockBase() {
    var el = document.getElementById("sim-time");
    if (!el) { return null; }
    if (base && base.el === el) { return base; }
    var sim = Date.parse(el.getAttribute("data-sim-time") || "");
    base = {
      el: el,
      sim: isNaN(sim) ? null : sim,
      at: performance.now(),
      speed: parseFloat(el.getAttribute("data-speed") || "1") || 1,
      paused: el.getAttribute("data-paused") === "true"
    };
    return base;
  }

  function simNow() {
    var b = clockBase();
    if (!b || b.sim === null) { return null; }
    if (b.paused) { return b.sim; }
    return b.sim + (performance.now() - b.at) * b.speed;
  }

  function pad(n) { return (n < 10 ? "0" : "") + n; }

  function show(ms) {
    var d = new Date(ms);
    return d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1) + "-" + pad(d.getUTCDate()) +
      " " + pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes()) + ":" + pad(d.getUTCSeconds()) + " UTC";
  }

  function left(s) {
    s = Math.max(0, Math.floor(s));
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return (h ? h + ":" + pad(m) : m) + ":" + pad(r);
  }

  function tick() {
    var now = simNow();
    if (now === null) { return; }
    var text = document.getElementById("sim-time-text");
    if (text) { text.textContent = show(now); }
    var counters = document.querySelectorAll(".countdown[data-los]");
    for (var i = 0; i < counters.length; i++) {
      var los = Date.parse(counters[i].getAttribute("data-los"));
      if (!isNaN(los)) { counters[i].textContent = left((los - now) / 1000); }
    }
  }

  document.body.addEventListener("htmx:beforeSwap", function (evt) {
    if (evt.detail.target && evt.detail.target.id === "action-status") {
      evt.detail.shouldSwap = true;
      evt.detail.isError = false;
    }
  });

  var opened = false;
  document.body.addEventListener("htmx:sseOpen", function () {
    if (opened) { window.location.reload(); }
    opened = true;
  });
  window.passplanSimNow = simNow; // for the timeline's script (timeline.js)
  setInterval(tick, 250);
  tick();
})();
