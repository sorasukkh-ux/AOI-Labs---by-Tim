/* Update 161: speak to fill Customer Registration and Milling Registration.
   The phone's speech recognition (Safari / Chrome) writes what was said into the box; without it the operator can use
   the keyboard's mic. "Fill in" sends the words to the server (models/voice.py), which returns the fields. The page fills
   them and marks them; nothing is saved until the operator checks and saves as usual. */
(function () {
  "use strict";
  var box = document.querySelector("[data-voice]");
  if (!box) return;
  var text = JSON.parse(box.getAttribute("data-text"));
  var kind = box.getAttribute("data-voice-kind");
  var form = document.getElementById(box.getAttribute("data-voice-form"));
  var q = function (sel) { return box.querySelector(sel); };
  var panel = q(".voice-panel"), mic = q(".voice-mic"), status = q(".voice-status"), area = q(".voice-text");
  var errorEl = q(".voice-error"), fillBtn = q(".voice-fill");
  var Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
  var rec = null, listening = false, before = "";

  function showError(message) { errorEl.textContent = message || ""; errorEl.classList.toggle("show", !!message); }
  function setStatus(message) { status.textContent = message; }

  q(".voice-open").addEventListener("click", function () {
    panel.hidden = !panel.hidden;
    if (!panel.hidden && !Speech) { setStatus(text.noMic); mic.hidden = true; area.focus(); }
  });
  q(".voice-close").addEventListener("click", function () { stop(); panel.hidden = true; });
  q(".voice-clear").addEventListener("click", function () { area.value = ""; showError(""); area.focus(); });

  // ----- listening -----
  function stop() { if (rec && listening) { try { rec.stop(); } catch (e) { /* already stopped */ } } }
  function start() {
    rec = new Speech();
    rec.lang = box.getAttribute("data-lang") || "th-TH";
    rec.continuous = true;
    rec.interimResults = true;
    before = area.value.trim();
    rec.onresult = function (event) {
      var finals = "", interim = "";
      for (var i = 0; i < event.results.length; i++) {
        var part = event.results[i][0].transcript;
        if (event.results[i].isFinal) finals += part + " "; else interim += part;
      }
      area.value = ((before ? before + " " : "") + finals + interim).replace(/\s+/g, " ").trim();
    };
    rec.onerror = function (event) {
      if (event.error === "not-allowed" || event.error === "service-not-allowed") setStatus(text.micDenied);
    };
    rec.onend = function () {
      listening = false; mic.classList.remove("on");
      if (status.textContent === text.listening) setStatus(text.stopped);
    };
    try { rec.start(); } catch (e) { setStatus(text.noMic); return; }
    listening = true; mic.classList.add("on"); setStatus(text.listening); showError("");
  }
  mic.addEventListener("click", function () { if (listening) stop(); else start(); });

  // ----- filling the form -----
  function mark(field) {
    field.classList.add("voice-filled");
    var clear = function () { field.classList.remove("voice-filled"); field.removeEventListener("focus", clear); };
    field.addEventListener("focus", clear);
  }
  function setField(name, value) {
    var field = form.elements[name];
    if (!field || field.disabled) return false;
    if (field.tagName === "SELECT" && !Array.prototype.some.call(field.options, function (o) { return o.value === value; })) return false;
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
    mark(field);
    return true;
  }
  // the order matters on Milling Registration: the delivery type shows the address / distance rows, the variety sets the
  // default priority, so those go first
  var ORDER = ["ORDER_TYPE", "RICE_VARIETY", "MILL_PRIORITY", "DELIVERY_ADDRESS", "DELIVERY_DISTANCE", "REGIST_PADDY", "BRAN_ORDER",
               "BROKE_ORDER", "CUST_NAME", "MOBILE_NO", "LINE_ID", "ADDRESS", "DISTANCE_KM"];
  function fill(res) {
    var count = 0, note = "";
    if (kind === "milling" && window.AOIRegister) {
      var list = res.customers || [];
      if (list.length === 1) { window.AOIRegister.choose(list[0]); count++; }
      else if (list.length > 1) { window.AOIRegister.results(list, res.name); note = text.pickCustomer; }
      else if (res.name || res.mobile) {
        window.AOIRegister.results([], res.name);
        var link = document.getElementById("reg-new-customer");
        if (link) {                                   // register the new customer with the name / phone that were heard
          var url = new URL(link.href, window.location.href);
          url.searchParams.set("name", res.name || ""); url.searchParams.set("mobile", res.mobile || "");
          link.href = url.pathname + url.search;
        }
        note = text.newCustomer;
      }
    }
    var fields = res.fields || {};
    ORDER.forEach(function (name) { if (fields[name] !== undefined && setField(name, String(fields[name]))) count++; });
    setStatus(text.filled.replace("{n}", count) + (note ? " " + note : ""));
  }

  fillBtn.addEventListener("click", function () {
    stop();
    var said = area.value.trim();
    if (!said) { area.focus(); return; }
    var data = new FormData();
    data.set("text", said); data.set("kind", kind); data.set("csrf_token", box.getAttribute("data-csrf"));
    fillBtn.disabled = true; showError(""); setStatus(text.working);
    fetch(box.getAttribute("data-voice-url"), { method: "POST", body: data, credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRF-Token": box.getAttribute("data-csrf") } })
      .then(function (r) { return r.json(); })
      .then(function (res) {
        fillBtn.disabled = false;
        if (!res.ok) { setStatus(""); showError(res.error || text.server); return; }
        fill(res);
      })
      .catch(function () { fillBtn.disabled = false; setStatus(""); showError(text.server); });
  });
})();
