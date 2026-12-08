// Update 160: posters (hiring notice, promotion ...) full screen on the TV now and then: every N seconds the posters
// that are on are shown one after another, each for its own seconds, then the board comes back. The list is read
// again every 5 minutes, so a poster switched on / off on Milling Maintenance shows without touching the TV.
// Inside the prices + queue screen the boards are frames: only the outer page shows posters.
(function () {
  "use strict";
  var conf = document.getElementById("tv-posters");
  if (!conf || window.self !== window.top || !window.fetch) return;
  var url = conf.getAttribute("data-url"), list = [], every = 60, timer = null, showing = false;
  var layer = document.createElement("div");
  layer.className = "tv-poster-layer";
  var img = document.createElement("img");
  img.alt = "";
  layer.appendChild(img);
  document.body.appendChild(layer);
  function load() {
    fetch(url, { cache: "no-store", credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d) return;
        list = d.posters || []; every = Math.max(20, Number(d.every) || 60);
        list.forEach(function (p) { var pre = new Image(); pre.src = p.url; });     // ready before it is shown
        if (!showing) schedule();
      }).catch(function () { /* offline: try again later */ });
  }
  function schedule() {
    clearTimeout(timer);
    if (list.length) timer = setTimeout(function () { show(0); }, every * 1000);
  }
  function show(i) {
    if (i >= list.length) { layer.classList.remove("on"); showing = false; schedule(); return; }
    showing = true;
    img.src = list[i].url;
    layer.classList.add("on");
    timer = setTimeout(function () { show(i + 1); }, Math.max(5, Number(list[i].seconds) || 15) * 1000);
  }
  layer.addEventListener("click", function () { clearTimeout(timer); layer.classList.remove("on"); showing = false; schedule(); });
  load();
  setInterval(load, 5 * 60 * 1000);
})();
