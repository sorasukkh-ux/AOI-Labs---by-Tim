/* update 193: TMS maps. Trip page: the route and the truck, refreshed every 30 s while the trip runs. Live map:
   every truck, refreshed every 30 s. Truck page: the day's route and the mill area.
   update 208: Google Maps when AOI has AOI_GOOGLE_MAPS_KEY (the page loads it and calls AOIMapsReady), else Leaflet +
   OpenStreetMap. The pages below use only the small adapter M, so both libraries draw the same things. */
(function () {
  "use strict";
  var KK = [16.4419, 102.8360];   // Khon Kaen

  function leaflet() {
    return {
      create: function (el) {
        var map = L.map(el).setView(KK, 11);
        L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
          maxZoom: 19, attribution: "&copy; OpenStreetMap contributors",
          referrerPolicy: "strict-origin-when-cross-origin"     // update 196: OSM needs the Referer (else 403)
        }).addTo(map);
        return map;
      },
      line: function (map) { return L.polyline([], { color: "#2563eb", weight: 4 }).addTo(map); },
      setLine: function (line, pts) { line.setLatLngs(pts || []); },
      dot: function (map, pos, colour, label) {
        var m = L.circleMarker(pos, { radius: 7, color: "#fff", weight: 3, fillColor: colour, fillOpacity: 1 }).addTo(map);
        if (label) m.bindTooltip("\uD83D\uDE9A " + label, { permanent: true, direction: "top", offset: [0, -8], className: "tm-lf-label" });
        return m;
      },
      move: function (m, pos, colour) { m.setLatLng(pos); if (colour) m.setStyle({ fillColor: colour }); },
      popup: function (m, html) { m.bindPopup(html); },
      area: function (map, c, r) { L.circle(c, { radius: r, color: "#16a34a", weight: 2, fillOpacity: 0.08 }).addTo(map); },
      fit: function (map, pts) { if (pts.length > 1) map.fitBounds(L.latLngBounds(pts).pad(0.2), { maxZoom: 15 }); else if (pts.length) map.setView(pts[0], 14); }
    };
  }

  function google_() {
    var g = window.google.maps, open = null;
    var ll = function (p) { return { lat: p[0], lng: p[1] }; };
    return {
      create: function (el) {
        return new g.Map(el, { center: ll(KK), zoom: 11, mapTypeControl: true, streetViewControl: false, fullscreenControl: true,
                              mapTypeControlOptions: { mapTypeIds: ["roadmap", "hybrid"] } });
      },
      line: function (map) { return new g.Polyline({ map: map, path: [], strokeColor: "#2563eb", strokeWeight: 4 }); },
      setLine: function (line, pts) { line.setPath((pts || []).map(ll)); },
      dot: function (map, pos, colour, label) {
        return new g.Marker({ map: map, position: ll(pos),
          // update 212: the plate in a white tag above the dot, so several trucks can be told apart
          icon: { path: g.SymbolPath.CIRCLE, scale: 7, fillColor: colour, fillOpacity: 1, strokeColor: "#fff", strokeWeight: 3,
                  labelOrigin: new g.Point(0, -3.4) },
          label: label ? { text: "\uD83D\uDE9A " + label, color: "#0f172a", fontWeight: "700", fontSize: "13px", className: "tm-gm-label" } : null,
          zIndex: 10 });
      },
      move: function (m, pos, colour) {
        m.setPosition(ll(pos));
        if (colour) { var i = m.getIcon(); i.fillColor = colour; m.setIcon(i); }
      },
      popup: function (m, html) {
        if (!m._info) {
          m._info = new g.InfoWindow();
          m.addListener("click", function () { if (open) open.close(); m._info.open({ anchor: m, map: m.getMap() }); open = m._info; });
        }
        m._info.setContent(html);
      },
      area: function (map, c, r) {
        new g.Circle({ map: map, center: ll(c), radius: r, strokeColor: "#16a34a", strokeWeight: 2, fillColor: "#16a34a", fillOpacity: 0.08 });
      },
      fit: function (map, pts) {
        if (pts.length > 1) { var b = new g.LatLngBounds(); pts.forEach(function (p) { b.extend(ll(p)); }); map.fitBounds(b, 40); }
        else if (pts.length) { map.setCenter(ll(pts[0])); map.setZoom(14); }
      }
    };
  }

  function getJSON(url, done) {
    var x = new XMLHttpRequest();
    x.open("GET", url);
    x.onload = function () { if (x.status === 200) { try { done(JSON.parse(x.responseText)); } catch (e) { /* ignore */ } } };
    x.send();
  }

  function tripMap(M, el) {
    var map = M.create(el), line = M.line(map), truck = null, fitted = false;
    var home = JSON.parse(el.getAttribute("data-home") || "null");      // update 197: the mill area of a truck
    if (home) M.area(map, [home[0], home[1]], home[2]);
    function draw(route, last) {
      M.setLine(line, route);
      if (last && last[0] !== null) {
        if (!truck) truck = M.dot(map, last, "#dc2626", el.getAttribute("data-plate") || ""); else M.move(truck, last);
      }
      if (!fitted && route && route.length > 1) { M.fit(map, route); fitted = true; }
      else if (!fitted && last && last[0] !== null) { M.fit(map, [last]); fitted = true; }
    }
    draw(JSON.parse(el.getAttribute("data-route") || "[]"), JSON.parse(el.getAttribute("data-last") || "null"));
    if (el.getAttribute("data-live") === "1") {
      setInterval(function () { getJSON(el.getAttribute("data-route-url"), function (d) { draw(d.route, d.last); }); }, 30000);
    }
  }

  function liveMap(M, el) {
    var map = M.create(el), text = JSON.parse(el.getAttribute("data-text") || "{}"), marks = {}, fitted = false;
    function draw(trucks) {
      var pts = [];
      trucks.forEach(function (x) {
        if (x.lat === null || x.lat === undefined) return;
        var pos = [x.lat, x.lng], key = x.id || x.veh, colour = x.ign === false ? "#64748b" : "#dc2626";
        pts.push(pos);
        var label = "<b>" + x.plate + "</b>" + (x.driver ? "<br>" + x.driver : "") + "<br>" + (text.stops || "") + " " + x.stops + " · " + x.km + " km" +
          (x.time ? "<br>" + x.time : "") + (x.speed !== null && x.speed !== undefined ? " · " + x.speed + " km/h" : "") +
          (x.ign === true ? "<br>&#128273; ON" : (x.ign === false ? "<br>&#128273; OFF" : "")) +
          (x.id ? '<br><a href="' + el.getAttribute("data-trip-url").replace("TRIPID", x.id) + '">' + x.id + "</a>"
                : '<br><a href="' + el.getAttribute("data-veh-url").replace("VEHID", x.veh) + '">' + x.plate + "</a>");
        if (!marks[key]) marks[key] = M.dot(map, pos, colour, x.plate); else M.move(marks[key], pos, colour);
        M.popup(marks[key], label);
      });
      if (!fitted && pts.length) { M.fit(map, pts); fitted = true; }
    }
    draw(JSON.parse(el.getAttribute("data-trucks") || "[]"));
    setInterval(function () { getJSON(el.getAttribute("data-url"), function (d) { draw(d.trucks || []); }); }, 30000);
  }

  function start(M) {
    var a = document.getElementById("tm-map"), b = document.getElementById("tm-live-map");
    if (a) tripMap(M, a);
    if (b) liveMap(M, b);
  }

  function noMap() {
    ["tm-map", "tm-live-map"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el && !el.children.length) el.textContent = "Map not available (no internet or map key)";
    });
  }

  // Google Maps calls this when its script has loaded (callback=AOIMapsReady)
  window.AOIMapsReady = function () { start(google_()); };
  window.gm_authFailure = noMap;                       // a wrong / not allowed Google key
  function init() {
    if (window.L) start(leaflet());
    else if (!document.querySelector('script[src*="maps.googleapis.com"]')) noMap();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
