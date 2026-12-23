/* update 193: TMS maps (Leaflet + OpenStreetMap). Trip page: the route and the truck, refreshed every 30 s while
   the trip runs. Live map: every running truck, refreshed every 30 s. Without internet the map stays empty. */
(function () {
  "use strict";
  var KK = [16.4419, 102.8360];   // Khon Kaen
  function base(el) {
    if (!window.L) { el.textContent = "Map not available (no internet)"; return null; }
    var map = L.map(el).setView(KK, 11);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, attribution: "&copy; OpenStreetMap contributors",
      referrerPolicy: "strict-origin-when-cross-origin"     // update 196: OSM needs the Referer (else 403)
    }).addTo(map);
    return map;
  }
  function getJSON(url, done) {
    var x = new XMLHttpRequest();
    x.open("GET", url);
    x.onload = function () { if (x.status === 200) { try { done(JSON.parse(x.responseText)); } catch (e) { /* ignore */ } } };
    x.send();
  }
  function tripMap(el) {
    var map = base(el); if (!map) return;
    var line = L.polyline([], { color: "#2563eb", weight: 4 }).addTo(map), truck = null, fitted = false;
    function draw(route, last) {
      line.setLatLngs(route || []);
      if (last && last[0] !== null) {
        if (!truck) truck = L.circleMarker(last, { radius: 9, color: "#fff", weight: 3, fillColor: "#dc2626", fillOpacity: 1 }).addTo(map);
        truck.setLatLng(last);
      }
      if (!fitted && route && route.length > 1) { map.fitBounds(line.getBounds(), { padding: [20, 20] }); fitted = true; }
      else if (!fitted && last && last[0] !== null) { map.setView(last, 14); fitted = true; }
    }
    var home = JSON.parse(el.getAttribute("data-home") || "null");      // update 197: the mill area of a truck
    if (home) L.circle([home[0], home[1]], { radius: home[2], color: "#16a34a", weight: 2, fillOpacity: 0.08 }).addTo(map);
    draw(JSON.parse(el.getAttribute("data-route") || "[]"), JSON.parse(el.getAttribute("data-last") || "null"));
    if (el.getAttribute("data-live") === "1") {
      setInterval(function () { getJSON(el.getAttribute("data-route-url"), function (d) { draw(d.route, d.last); }); }, 30000);
    }
  }
  function liveMap(el) {
    var map = base(el); if (!map) return;
    var text = JSON.parse(el.getAttribute("data-text") || "{}"), marks = {}, fitted = false;
    function draw(trucks) {
      var pts = [];
      trucks.forEach(function (x) {
        if (x.lat === null || x.lat === undefined) return;
        var pos = [x.lat, x.lng]; pts.push(pos);
        var key = x.id || x.veh;
        var label = "<b>" + x.plate + "</b><br>" + x.driver + "<br>" + (text.stops || "") + " " + x.stops + " · " + x.km + " km" +
          (x.time ? "<br>" + x.time : "") + (x.speed !== null ? " · " + x.speed + " km/h" : "") +
          (x.ign === true ? "<br>&#128273; ON" : (x.ign === false ? "<br>&#128273; OFF" : "")) +
          (x.id ? '<br><a href="' + el.getAttribute("data-trip-url").replace("TRIPID", x.id) + '">' + x.id + "</a>"
                : '<br><a href="' + el.getAttribute("data-veh-url").replace("VEHID", x.veh) + '">' + x.plate + "</a>");
        if (!marks[key]) {
          marks[key] = L.circleMarker(pos, { radius: 10, color: "#fff", weight: 3, fillColor: x.ign === false ? "#64748b" : "#dc2626", fillOpacity: 1 }).addTo(map)
            .bindTooltip(x.plate, { permanent: true, direction: "top", offset: [0, -10] });
        }
        marks[key].setLatLng(pos).bindPopup(label);
      });
      if (!fitted && pts.length) { map.fitBounds(L.latLngBounds(pts).pad(0.3), { maxZoom: 14 }); fitted = true; }
    }
    draw(JSON.parse(el.getAttribute("data-trucks") || "[]"));
    setInterval(function () { getJSON(el.getAttribute("data-url"), function (d) { draw(d.trucks || []); }); }, 30000);
  }
  function init() {
    var a = document.getElementById("tm-map"), b = document.getElementById("tm-live-map");
    if (a) tripMap(a);
    if (b) liveMap(b);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
