/* update 193: the driver's page - sends the phone's GPS position to AOI every 30 s while the trip runs and the
   page is open (keeps the screen on when the phone allows it); fills the position into "delivered". */
(function () {
  "use strict";
  var box = document.getElementById("tm-drv");
  if (!box) return;
  var text = JSON.parse(box.getAttribute("data-text") || "{}"), status = box.getAttribute("data-status");
  var info = document.getElementById("tm-gps"), last = null, lastSent = 0, lock = null;
  document.querySelectorAll("input[data-public-base]").forEach(function (i) { i.value = window.location.origin; });
  function say(t, bad) { if (info) { info.textContent = t; info.className = "notice " + (bad ? "warn" : "ok"); } }
  var truckGps = box.getAttribute("data-truck-gps") === "1";   // update 197: the truck's own GPS box tracks it
  function send(force) {
    if (!last || status !== "R" || truckGps) return;
    var now = Date.now();
    if (!force && now - lastSent < 30000) return;
    lastSent = now;
    var x = new XMLHttpRequest();
    x.open("POST", box.getAttribute("data-pos-url"));
    x.setRequestHeader("Content-Type", "application/json");
    x.onload = function () { if (x.status === 200) say((text.sent || "") + " " + new Date().toTimeString().slice(0, 5)); };
    x.send(JSON.stringify({ lat: last.latitude, lng: last.longitude, acc: last.accuracy, speed: last.speed }));
  }
  function keepAwake() {
    if (!("wakeLock" in navigator) || document.visibilityState !== "visible") return;
    navigator.wakeLock.request("screen").then(function (l) { lock = l; }).catch(function () {});
  }
  if (!navigator.geolocation) { say(text.noGps || "", true); return; }
  navigator.geolocation.watchPosition(function (p) {
    last = p.coords;
    document.querySelectorAll(".tm-done-form").forEach(function (f) {
      f.querySelector('input[name="lat"]').value = last.latitude; f.querySelector('input[name="lng"]').value = last.longitude;
    });
    send(false);
  }, function (err) { say(err.code === 1 ? (text.denied || "") : (text.noGps || ""), true); },
     { enableHighAccuracy: true, maximumAge: 15000, timeout: 30000 });
  if (status === "R" && !truckGps) {
    keepAwake();
    setInterval(function () { send(false); }, 30000);
    document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") { keepAwake(); send(true); } });
  }
})();
