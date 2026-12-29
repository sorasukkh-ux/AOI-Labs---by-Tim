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
      line: function (map) { return L.polyline([], { color: "#0f172a", weight: 4, opacity: 0.7 }).addTo(map); },
      planLine: function (map) { return L.polyline([], { color: "#16a34a", weight: 4, dashArray: "8 8", opacity: 0.8 }).addTo(map); },
      setLine: function (line, pts) { line.setLatLngs(pts || []); },
      routeLine: function (map) { return L.polyline([], { color: "#4f46e5", weight: 6, opacity: 0.85 }).addTo(map); },
      // update 214: start / stops / last stop with their names, like Google Maps directions
      place: function (map, pos, text, kind) {
        var m;
        if (kind === "dest") {
          m = L.marker(pos, { icon: L.divIcon({ className: "tm-arrow-icon", iconSize: [26, 36], iconAnchor: [13, 34],
            html: '<svg width="26" height="36" viewBox="0 0 26 36"><path d="M13 1C6.4 1 1 6.2 1 12.8 1 22 13 35 13 35S25 22 25 12.8C25 6.2 19.6 1 13 1Z" fill="#ea4335" stroke="#b31412" stroke-width="1.5"/><circle cx="13" cy="13" r="4.5" fill="#7a0c0c"/></svg>' }) }).addTo(map);
        } else {
          m = L.circleMarker(pos, { radius: kind === "start" ? 8 : 6, color: "#0f172a", weight: 3, fillColor: kind === "done" ? "#94a3b8" : "#fff", fillOpacity: 1 }).addTo(map);
        }
        if (text) m.bindTooltip(text, { permanent: true, direction: "right", offset: [kind === "dest" ? 10 : 8, kind === "dest" ? -18 : 0], className: "tm-lf-place" });
        return m;
      },
      pin: function (map, pos, label, done) {
        return L.circleMarker(pos, { radius: 6, color: "#fff", weight: 2, fillColor: done ? "#94a3b8" : "#16a34a", fillOpacity: 1 }).addTo(map)
          .bindTooltip(String(label), { permanent: true, direction: "right", offset: [6, 0], className: "tm-lf-pin" });
      },
      // update 213: an arrow pointing the way the truck drives (a dot when the direction is not known)
      dot: function (map, pos, colour, label, course) {
        var m = L.marker(pos, { icon: arrowIcon(colour, course), zIndexOffset: 1000 }).addTo(map);
        if (label) m.bindTooltip("\uD83D\uDE9A " + label, { permanent: true, direction: "top", offset: [0, -14], className: "tm-lf-label" });
        return m;
      },
      move: function (m, pos, colour, course) { m.setLatLng(pos); m.setIcon(arrowIcon(colour || "#dc2626", course)); },
      popup: function (m, html) { m.bindPopup(html); },
      area: function (map, c, r) { L.circle(c, { radius: r, color: "#16a34a", weight: 2, fillOpacity: 0.08 }).addTo(map); },
      fit: function (map, pts) { if (pts.length > 1) map.fitBounds(L.latLngBounds(pts).pad(0.2), { maxZoom: 15 }); else if (pts.length) map.setView(pts[0], 14); }
    };
  }

  function arrowIcon(colour, course) {
    var svg = course === null || course === undefined
      ? '<svg width="22" height="22" viewBox="0 0 22 22"><circle cx="11" cy="11" r="8" fill="' + colour + '" stroke="#fff" stroke-width="3"/></svg>'
      : '<svg width="30" height="30" viewBox="0 0 30 30"><g transform="rotate(' + Math.round(course) + ' 15 15)">' +
        '<path d="M15 2 L25 26 L15 20 L5 26 Z" fill="' + colour + '" stroke="#fff" stroke-width="2.5" stroke-linejoin="round"/></g></svg>';
    var size = course === null || course === undefined ? 22 : 30;
    return L.divIcon({ html: svg, className: "tm-arrow-icon", iconSize: [size, size], iconAnchor: [size / 2, size / 2] });
  }

  function google_() {
    var g = window.google.maps, open = null;
    function gIcon(colour, course) {
      if (course === null || course === undefined) {
        return { path: g.SymbolPath.CIRCLE, scale: 7, fillColor: colour, fillOpacity: 1, strokeColor: "#fff", strokeWeight: 3,
                 labelOrigin: new g.Point(0, -3.4) };
      }
      return { path: g.SymbolPath.FORWARD_CLOSED_ARROW, scale: 6, rotation: course, fillColor: colour, fillOpacity: 1,
               strokeColor: "#fff", strokeWeight: 2, anchor: new g.Point(0, 2.5), labelOrigin: new g.Point(0, -4.5) };
    }
    var ll = function (p) { return { lat: p[0], lng: p[1] }; };
    return {
      create: function (el) {
        return new g.Map(el, { center: ll(KK), zoom: 11, mapTypeControl: true, streetViewControl: false, fullscreenControl: true,
                              mapTypeControlOptions: { mapTypeIds: ["roadmap", "hybrid"] } });
      },
      line: function (map) { return new g.Polyline({ map: map, path: [], strokeColor: "#0f172a", strokeOpacity: 0.7, strokeWeight: 4, zIndex: 3 }); },
      planLine: function (map) {
        return new g.Polyline({ map: map, path: [], strokeOpacity: 0, zIndex: 1,
          icons: [{ icon: { path: "M 0,-1 0,1", strokeOpacity: 0.85, strokeColor: "#16a34a", strokeWeight: 4, scale: 3 }, offset: "0", repeat: "16px" }] });
      },
      setLine: function (line, pts) { line.setPath((pts || []).map(ll)); },
      routeLine: function (map) { return new g.Polyline({ map: map, path: [], strokeColor: "#4f46e5", strokeWeight: 6, strokeOpacity: 0.85, zIndex: 2 }); },
      place: function (map, pos, text, kind) {
        var icon = kind === "dest"
          ? { path: "M0 0C0 0-12-13-12-22.2-12-28.8-6.6-34 0-34S12-28.8 12-22.2C12-13 0 0 0 0Z", fillColor: "#ea4335", fillOpacity: 1,
              strokeColor: "#b31412", strokeWeight: 1.5, scale: 1, labelOrigin: new g.Point(16, -22), anchor: new g.Point(0, 0) }
          : { path: g.SymbolPath.CIRCLE, scale: kind === "start" ? 8 : 6, fillColor: kind === "done" ? "#94a3b8" : "#fff", fillOpacity: 1,
              strokeColor: "#0f172a", strokeWeight: 3, labelOrigin: new g.Point(2.4, 0) };
        return new g.Marker({ map: map, position: ll(pos), icon: icon, zIndex: kind === "dest" ? 8 : 6,
          label: text ? { text: text, color: "#0f172a", fontWeight: "700", fontSize: "12px", className: "tm-gm-place" } : null });
      },
      pin: function (map, pos, label, done) {
        return new g.Marker({ map: map, position: ll(pos), zIndex: 5,
          icon: { path: g.SymbolPath.CIRCLE, scale: 11, fillColor: done ? "#94a3b8" : "#16a34a", fillOpacity: 1, strokeColor: "#fff", strokeWeight: 2 },
          label: { text: String(label), color: "#fff", fontWeight: "700", fontSize: "12px" } });
      },
      // update 212: the plate in a white tag above the truck; update 213: an arrow the way it drives
      dot: function (map, pos, colour, label, course) {
        return new g.Marker({ map: map, position: ll(pos), icon: gIcon(colour, course),
          label: label ? { text: "\uD83D\uDE9A " + label, color: "#0f172a", fontWeight: "700", fontSize: "13px", className: "tm-gm-label" } : null,
          zIndex: 10 });
      },
      move: function (m, pos, colour, course) { m.setPosition(ll(pos)); m.setIcon(gIcon(colour || "#dc2626", course)); },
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
        if (pts.length > 1) {
          var b = new g.LatLngBounds(); pts.forEach(function (p) { b.extend(ll(p)); }); map.fitBounds(b, 40);
          g.event.addListenerOnce(map, "idle", function () { if (map.getZoom() > 15) map.setZoom(15); });   // points close together
        }
        else if (pts.length) { map.setCenter(ll(pts[0])); map.setZoom(14); }
      }
    };
  }

  function esc(v) { return String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); }

  function getJSON(url, done) {
    var x = new XMLHttpRequest();
    x.open("GET", url);
    x.onload = function () { if (x.status === 200) { try { done(JSON.parse(x.responseText)); } catch (e) { /* ignore */ } } };
    x.send();
  }

  // update 213: the next stops card (distance, drive time, arrival) refreshed with the map
  function etaRows(eta) {
    var box = document.getElementById("tm-eta-rows"), card = document.getElementById("tm-eta");
    if (!box || !card || !eta) return;
    var text = JSON.parse(card.getAttribute("data-text") || "{}");
    box.textContent = "";
    if (!eta.rows.length) { var p = document.createElement("p"); p.className = "hint"; p.textContent = text.none; box.appendChild(p); }
    eta.rows.forEach(function (r, i) {
      var row = document.createElement("div"), b = document.createElement("b"), s = document.createElement("span"), at = document.createElement("b");
      row.className = "tm-eta-row" + (i ? "" : " next");
      b.textContent = r.seq + ". " + r.name;
      s.textContent = "\uD83D\uDCCF " + r.km.toFixed(1) + " km \u00B7 \u23F1\uFE0F " + r.min + " " + text.min + " \u00B7 " + text.arrive + " ";
      at.textContent = r.arrive; s.appendChild(at);
      row.appendChild(b); row.appendChild(s); box.appendChild(row);
    });
    var by = document.getElementById("tm-eta-by");
    if (by) by.textContent = (eta.by === "google" ? text.by_google : (eta.by === "line" ? text.by_line : "")) + (eta.made && eta.rows.length ? (eta.by === "none" ? "" : " \u00B7 ") + text.made + " " + eta.made : "");
  }

  function tripMap(M, el) {
    var map = M.create(el), line = M.line(map), plan = M.planLine ? M.planLine(map) : null, truck = null, fitted = false, pins = {};
    var home = JSON.parse(el.getAttribute("data-home") || "null");      // update 197: the mill area of a truck
    if (home) M.area(map, [home[0], home[1]], home[2]);
    var course = JSON.parse(el.getAttribute("data-course") || "null");
    var road = M.routeLine ? M.routeLine(map) : null, places = {}, havePlan = false, ptext = JSON.parse(el.getAttribute("data-ptext") || "{}");
    function short(s) { s = String(s || ""); return s.length > 24 ? s.slice(0, 23) + "\u2026" : s; }
    function drawPlan(p) {
      if (!p || !road) return [];
      var pts = [];
      havePlan = (p.poly || []).length > 1;
      M.setLine(road, p.poly || []);
      pts = pts.concat(p.poly || []);
      if (p.start) {
        if (!places.start) places.start = M.place(map, p.start, ptext[p.start_kind] || "", "start");
        pts.push(p.start);
      }
      (p.places || []).forEach(function (x) {
        var k = x.seq + (x.done ? "d" : "");
        if (!places[k]) places[k] = M.place(map, [x.lat, x.lng], x.seq + ". " + short(x.name) + (x.done ? " \u2705" : ""),
                                             x.last && !x.done ? "dest" : (x.done ? "done" : "stop"));
        pts.push([x.lat, x.lng]);
      });
      return pts;
    }
    function drawEta(eta) {
      if (!eta) return;
      if (plan) M.setLine(plan, havePlan ? [] : (eta.poly || []));
      if (!havePlan) (eta.pins || []).forEach(function (p) { var k = p[2] + (p[3] ? "d" : ""); if (!pins[k]) pins[k] = M.pin(map, [p[0], p[1]], p[2], p[3]); });
      etaRows(eta);
    }
    function draw(route, last) {
      M.setLine(line, route);
      if (last && last[0] !== null) {
        if (!truck) truck = M.dot(map, last, "#dc2626", el.getAttribute("data-plate") || "", course); else M.move(truck, last, "#dc2626", course);
      }
      if (!fitted && planPts.length > 1) { M.fit(map, planPts.concat(last && last[0] !== null ? [last] : [])); fitted = true; }
      else if (!fitted && route && route.length > 1) { M.fit(map, route); fitted = true; }
      else if (!fitted && last && last[0] !== null) { M.fit(map, [last]); fitted = true; }
    }
    var planPts = drawPlan(JSON.parse(el.getAttribute("data-plan") || "null"));
    drawEta(JSON.parse(el.getAttribute("data-eta") || "null"));
    draw(JSON.parse(el.getAttribute("data-route") || "[]"), JSON.parse(el.getAttribute("data-last") || "null"));
    if (el.getAttribute("data-live") === "1") {
      setInterval(function () {
        getJSON(el.getAttribute("data-route-url"), function (d) {
          if (d.course !== undefined) course = d.course;
          if (d.plan && !havePlan) planPts = drawPlan(d.plan);
          drawEta(d.eta); draw(d.route, d.last);
        });
      }, 30000);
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
        var label = "<b>" + esc(x.plate) + "</b>" + (x.driver ? "<br>" + esc(x.driver) : "") + "<br>" + (text.stops || "") + " " + x.stops + " · " + x.km + " km" +
          (x.time ? "<br>" + x.time : "") + (x.speed !== null && x.speed !== undefined ? " · " + x.speed + " km/h" : "") +
          (x.ign === true ? "<br>&#128273; ON" : (x.ign === false ? "<br>&#128273; OFF" : "")) +
          (x.next ? "<br>&#10145;&#65039; " + (text.next || "") + ": " + esc(x.next.name) + " · " + x.next.km.toFixed(1) + " km · " +
                    x.next.min + " " + (text.min || "") + " · " + (text.arrive || "") + " <b>" + x.next.arrive + "</b>" : "") +
          (x.id ? '<br><a href="' + el.getAttribute("data-trip-url").replace("TRIPID", x.id) + '">' + x.id + "</a>"
                : '<br><a href="' + el.getAttribute("data-veh-url").replace("VEHID", x.veh) + '">' + esc(x.plate) + "</a>");
        if (!marks[key]) marks[key] = M.dot(map, pos, colour, x.plate, x.course); else M.move(marks[key], pos, colour, x.course);
        M.popup(marks[key], label);
      });
      if (!fitted && pts.length) { M.fit(map, pts); fitted = true; }
    }
    draw(JSON.parse(el.getAttribute("data-trucks") || "[]"));
    setInterval(function () { getJSON(el.getAttribute("data-url"), function (d) { draw(d.trucks || []); }); }, 30000);
  }

  // ----- update 217: check the route of a new trip before creating it -----
  var MAPS = null;
  function preview() {
    var box = document.getElementById("tm-preview"), btn = document.getElementById("tm-preview-btn");
    var form = document.getElementById("tm-trip-form");
    if (!box || !btn || !form) return;
    var text = JSON.parse(box.getAttribute("data-text") || "{}"), checked = false, busy = false, map = null, layers = [];
    var sum = document.getElementById("tm-prev-sum"), msg = document.getElementById("tm-prev-msg"), rows = document.getElementById("tm-prev-rows");
    // update 218: manual order (▲ ▼ ✕) and Google's shortest order
    var orderEl = document.getElementById("tm-stop-order"), optBtn = document.getElementById("tm-opt-btn");
    var optMsg = document.getElementById("tm-opt-msg"), undoBtn = document.getElementById("tm-opt-undo");
    var order = [], undoOrder = null;
    function setOrder(list) { order = list.slice(); orderEl.value = order.join(","); }
    function mini(label, title, fn) {
      var b = document.createElement("button"); b.type = "button"; b.className = "action small tm-mini"; b.textContent = label; b.title = title;
      b.setAttribute("aria-label", title); b.addEventListener("click", fn); return b;
    }
    function say(t) { msg.textContent = t || ""; msg.hidden = !t; }
    function hm(min) { return min >= 60 ? Math.floor(min / 60) + " " + text.hours + " " + (min % 60) + " " + text.min : min + " " + text.min; }
    function short(s) { s = String(s || ""); return s.length > 24 ? s.slice(0, 23) + "\u2026" : s; }
    function draw(d) {
      var M = MAPS, el = document.getElementById("tm-prev-map");
      if (!M) { el.hidden = true; return; }
      el.hidden = false;
      if (!map) map = M.create(el);
      layers.forEach(function (x) { if (x.setMap) x.setMap(null); else if (x.remove) x.remove(); });
      layers = [];
      var pts = [];
      if (d.poly && d.poly.length > 1) { var line = M.routeLine(map); M.setLine(line, d.poly); layers.push(line); pts = pts.concat(d.poly); }
      if (d.start) { layers.push(M.place(map, d.start, text[d.start_kind] || "", "start")); pts.push(d.start); }
      (d.places || []).forEach(function (x) {
        layers.push(M.place(map, [x.lat, x.lng], x.seq + ". " + short(x.name), x.last ? "dest" : "stop"));
        pts.push([x.lat, x.lng]);
      });
      if (pts.length) { M.fit(map, pts); setTimeout(function () { M.fit(map, pts); }, 400); }   // again once the box has its size
    }
    function show(d) {
      rows.textContent = "";
      if (d.order) setOrder(d.order);
      d.rows.forEach(function (r, i) {
        var row = document.createElement("div"), b = document.createElement("b"), s = document.createElement("span");
        var tools = document.createElement("span");
        row.className = "tm-eta-row" + (r.found ? "" : " tm-prev-bad");
        b.textContent = r.seq + ". " + r.name;
        if (r.km !== null) s.textContent = "\uD83D\uDCCF " + r.km.toFixed(1) + " km \u00B7 \u23F1\uFE0F " + hm(r.min) + " \u00B7 +" + hm(r.after);
        else s.textContent = "\u26A0\uFE0F " + text.notFound;
        tools.className = "tm-row-tools";
        if (i > 0) tools.appendChild(mini("\u25B2", text.up, function () { var o = order.slice(); o.splice(i - 1, 0, o.splice(i, 1)[0]); setOrder(o); hideOpt(); run(); }));
        if (i < d.rows.length - 1) tools.appendChild(mini("\u25BC", text.down, function () { var o = order.slice(); o.splice(i + 1, 0, o.splice(i, 1)[0]); setOrder(o); hideOpt(); run(); }));
        if (d.rows.length > 1) tools.appendChild(mini("\u2715", text.remove, function () { var o = order.slice(); o.splice(i, 1); setOrder(o); hideOpt(); run(); }));
        row.appendChild(b); row.appendChild(s); row.appendChild(tools); rows.appendChild(row);
      });
      optBtn.hidden = d.rows.length < 2;
      if (d.km !== null) {
        sum.textContent = "\uD83D\uDE9A " + text.total + ": " + hm(d.min) + " \u00B7 " + d.km.toFixed(1) + " km (" + text.wait.replace("{n}", d.wait) + ": " +
          hm(d.rows.length ? d.rows[d.rows.length - 1].after : d.min) + ")";
        sum.hidden = false;
      } else sum.hidden = true;
      say(!d.start ? text.noStart : (d.err ? text.err + " " + d.err : (!d.has_key ? text.noKey : "")));
      draw(d);
    }
    function hideOpt() { optMsg.hidden = true; undoOrder = null; }
    function run(optimize) {
      if (busy) return;
      busy = true; btn.disabled = true; optBtn.disabled = true; box.hidden = false; say(text.working); sum.hidden = true;
      var data = new FormData(form), before = order.slice();
      if (optimize) data.set("OPTIMIZE", "1");
      fetch(box.getAttribute("data-url"), { method: "POST", body: data, credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          busy = false; btn.disabled = false; optBtn.disabled = false;
          if (!d.ok) { say(d.error || text.server); return; }
          var first = !checked;
          checked = true; show(d);
          if (optimize) {
            var span = optMsg.querySelector("span");
            if (!d.optimized) { span.textContent = text.optNo; undoBtn.hidden = true; }
            else if (d.order.join(",") === before.join(",") || !d.saved || d.saved.km <= 0) { span.textContent = text.optSame; undoBtn.hidden = true; }
            else { span.textContent = text.optDone.replace("{km}", d.saved.km.toFixed(1)).replace("{min}", Math.max(0, d.saved.min)); undoOrder = before; undoBtn.hidden = false; }
            optMsg.hidden = false;
          }
          if (first) box.scrollIntoView({ behavior: "smooth", block: "start" });
        })
        .catch(function () { busy = false; btn.disabled = false; optBtn.disabled = false; checked = true; say(text.server); });
    }
    btn.addEventListener("click", function () { run(false); });
    optBtn.addEventListener("click", function () { run(true); });
    undoBtn.addEventListener("click", function () { if (undoOrder) { setOrder(undoOrder); hideOpt(); run(false); } });
    form.addEventListener("submit", function (e) { if (!checked) { e.preventDefault(); run(false); } });   // look first, then create
    form.addEventListener("input", function (e) {
      if (e.target.name === "NOTE" || e.target.name === "STOP_ORDER") return;
      if (e.target.name === "EXTRA_STOPS" || e.target.name === "ORD_ID") { setOrder([]); hideOpt(); }   // the stops changed
      if (!checked) return;
      checked = false; say(text.changed);
    });
  }

  function start(M) {
    MAPS = M;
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
  function boot() { preview(); init(); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();
