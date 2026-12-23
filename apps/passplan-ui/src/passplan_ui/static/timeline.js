/* passplan-ui: the contact timeline, "Active (beta)" (REQ-066). Between the server's updates
   of the table it moves each active contact's cursor, ticks the "AOS in" and "LOS in"
   countdowns and the now line from the header's simulated clock (app.js), and, while "Keep
   now in view" is ticked, scrolls so the now line stays a little above the middle. The
   ticked box is remembered in this browser. */
(function () {
  "use strict";
  var KEY = "passplan.timeline.follow";
  var follow = document.getElementById("tl-follow");
  if (follow) {
    follow.checked = window.localStorage.getItem(KEY) !== "false";
    follow.addEventListener("change", function () {
      window.localStorage.setItem(KEY, follow.checked ? "true" : "false");
      keepNowInView(true);
    });
  }

  function pad(n) { return (n < 10 ? "0" : "") + n; }

  function left(s) {
    s = Math.max(0, Math.floor(s));
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    return (h ? h + ":" + pad(m) : m) + ":" + pad(r);
  }

  function keepNowInView(always) {
    if (!follow || !follow.checked) { return; }
    var line = document.getElementById("timeline-now");
    if (!line) { return; }
    var top = line.getBoundingClientRect().top;
    var target = window.innerHeight * 0.45;
    if (always || Math.abs(top - target) > window.innerHeight * 0.15) {
      window.scrollTo({ top: window.scrollY + top - target, behavior: "smooth" });
    }
  }

  function tick() {
    var now = window.passplanSimNow ? window.passplanSimNow() : null;
    if (now === null) { return; }
    var d = new Date(now);
    var text = document.querySelector("#timeline-now .now-text");
    if (text) { text.textContent = pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes()) + ":" + pad(d.getUTCSeconds()); }
    var counters = document.querySelectorAll("#timeline .countdown-to[data-to]");
    for (var i = 0; i < counters.length; i++) {
      var to = Date.parse(counters[i].getAttribute("data-to"));
      if (!isNaN(to)) { counters[i].textContent = left((to - now) / 1000); }
    }
    var cursors = document.querySelectorAll("#timeline .track .cursor");
    for (var j = 0; j < cursors.length; j++) {
      var track = cursors[j].parentNode;
      var start = Date.parse(track.getAttribute("data-start"));
      var stop = Date.parse(track.getAttribute("data-stop"));
      if (!isNaN(start) && stop > start) {
        cursors[j].style.left = Math.min(100, Math.max(0, (now - start) / (stop - start) * 100)) + "%";
      }
    }
  }

  document.body.addEventListener("htmx:afterSwap", function (evt) {
    if (evt.detail.target && evt.detail.target.id === "timeline") { tick(); keepNowInView(false); }
  });
  setInterval(tick, 250);
  tick();
  keepNowInView(true);
})();
