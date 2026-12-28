/* update 199: leave page - quota bars (widths from data-w; inline styles are blocked by the CSP), worker picker */
(function () {
  "use strict";
  document.querySelectorAll(".lv-bar span[data-w], .hc-type-bar span[data-w]").forEach(function (s) { s.style.width = (parseFloat(s.getAttribute("data-w")) || 0) + "%"; });
  var pick = document.querySelector("select[data-autosubmit]");
  if (pick) pick.addEventListener("change", function () { pick.form.submit(); });
  var from = document.getElementById("lv-from"), to = document.getElementById("lv-to"), part = document.getElementById("lv-part");
  function sync() {
    if (!from || !to) return;
    if (!to.value || to.value < from.value) to.value = from.value;
    if (part && part.value !== "FULL") to.value = from.value;
    to.min = from.value;
  }
  if (from) { from.addEventListener("change", sync); if (part) part.addEventListener("change", sync); }
  var sc = document.getElementById("hc-scroll"), td = sc && sc.querySelector("th.hc-today");   // update 203: today in view
  if (sc && td) sc.scrollLeft = Math.max(0, td.offsetLeft - sc.clientWidth / 2);
})();
