// Update 155: the price billboard and the milling queue on one TV. split = side by side; rotate = one at a time,
// full size, every N seconds. Full screen: the button (shows while the pointer moves), double-click or F - also
// from inside either board (they call window.AOICombo.toggle()).
(function () {
  "use strict";
  var wrap = document.getElementById("combo"), btn = document.getElementById("combo-full"), de = document.documentElement;
  var frames = Array.prototype.slice.call(document.querySelectorAll(".combo-frame")), idle = null, cur = 0;
  function isFull() { return !!(document.fullscreenElement || document.webkitFullscreenElement); }
  function toggle() {
    try {
      if (isFull()) { (document.exitFullscreen || document.webkitExitFullscreen).call(document); }
      else if (de.requestFullscreen) { de.requestFullscreen(); } else if (de.webkitRequestFullscreen) { de.webkitRequestFullscreen(); }
    } catch (e) { /* not allowed */ }
  }
  function label() { btn.lastChild.textContent = btn.getAttribute(isFull() ? "data-off" : "data-on"); }
  function wake() {
    document.body.classList.add("awake");
    clearTimeout(idle);
    idle = setTimeout(function () { document.body.classList.remove("awake"); }, 4000);
  }
  window.AOICombo = { toggle: toggle };
  btn.onclick = function (e) { e.stopPropagation(); toggle(); };
  if (!(de.requestFullscreen || de.webkitRequestFullscreen)) btn.hidden = true;
  document.addEventListener("dblclick", toggle);
  document.addEventListener("mousemove", wake);
  document.addEventListener("touchstart", wake);
  document.addEventListener("keydown", function (e) { wake(); if (e.key === "f" || e.key === "F") toggle(); });
  document.addEventListener("fullscreenchange", label);
  document.addEventListener("webkitfullscreenchange", label);
  frames.forEach(function (f) {                  // the pointer over a board wakes the button too
    f.addEventListener("load", function () {
      try { f.contentWindow.document.addEventListener("mousemove", wake); } catch (e) { /* other origin */ }
    });
  });
  if (wrap.getAttribute("data-mode") === "rotate") {
    var every = Math.max(10, Number(wrap.getAttribute("data-seconds")) || 30) * 1000;
    setInterval(function () {
      frames[cur].classList.remove("is-on");
      cur = (cur + 1) % frames.length;
      frames[cur].classList.add("is-on");
    }, every);
  }
  wake();
})();
