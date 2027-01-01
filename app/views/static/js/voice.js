/* Update 163: the mic records and the AOI server turns the voice into text (Whisper); the browser's own recognition
   is used only when the server cannot.
   Update 161: speak to fill Customer Registration and Milling Registration.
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
  var rec = null, listening = false, before = "", lastBy = "";

  function showError(message) { errorEl.textContent = message || ""; errorEl.classList.toggle("show", !!message); }
  function setStatus(message) { status.textContent = message; }

  q(".voice-open").addEventListener("click", function () {
    panel.hidden = !panel.hidden;
    if (!panel.hidden && !Speech && !canRecord) { setStatus(text.noMic); mic.hidden = true; area.focus(); }
  });
  q(".voice-close").addEventListener("click", function () { if (listening) { if (canRecord) recordStop(); else stop(); } panel.hidden = true; });
  // update 209 (Tim): "ล้าง" empties the spoken text AND the form below (back to its starting values) - after a question
  q(".voice-clear").addEventListener("click", function () {
    var go = function () {
      area.value = ""; showError(""); setStatus("");
      if (form) {
        form.reset();
        Array.prototype.forEach.call(form.elements, function (f) {
          if (f.classList) f.classList.remove("voice-filled", "voice-check");
          if (f.type !== "hidden" && f.type !== "submit" && f.type !== "button") f.dispatchEvent(new Event("change", { bubbles: true }));
        });
        if (kind === "milling" && window.AOIRegister && window.AOIRegister.clear) window.AOIRegister.clear();
      }
      area.focus();
    };
    if (window.AOIModal && text.clearAsk) window.AOIModal.confirm(text.clearAsk).then(function (ok) { if (ok) go(); }); else go();
  });

  // ----- listening -----
  // update 162: iPhone Safari stalls with continuous recognition (it says "listening" and nothing comes back), so on
  // iOS each tap listens to one sentence and stops by itself; a guard stops it when nothing is heard for 12 s.
  var IOS = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  var guard = null, heard = false;
  function finish(message) {
    clearTimeout(guard); guard = null;
    listening = false; mic.classList.remove("on");
    if (message) setStatus(message);
  }
  function stop() {
    if (!rec) return;
    var current = rec;
    try { current.stop(); } catch (e) { /* already stopped */ }      // stop() still delivers the last sentence
    setTimeout(function () {                                          // ... but if Safari never ends, end it here
      if (listening && rec === current) {
        try { current.abort(); } catch (e) { /* ignore */ }
        finish(heard ? text.stopped : text.noSpeech);
      }
    }, 1500);
  }
  function start() {
    rec = new Speech();
    rec.lang = box.getAttribute("data-lang") || "th-TH";
    rec.continuous = !IOS;
    rec.interimResults = !IOS;
    rec.maxAlternatives = 1;
    before = area.value.trim(); heard = false;
    rec.onresult = function (event) {
      var finals = "", interim = "";
      for (var i = 0; i < event.results.length; i++) {
        var part = event.results[i][0].transcript;
        if (event.results[i].isFinal) finals += part + " "; else interim += part;
      }
      heard = true;
      clearTimeout(guard); guard = setTimeout(stop, 12000);
      area.value = ((before ? before + " " : "") + finals + interim).replace(/\s+/g, " ").trim();
    };
    rec.onerror = function (event) {
      var denied = event.error === "not-allowed" || event.error === "service-not-allowed";
      finish(denied ? text.micDenied : (event.error === "no-speech" ? text.noSpeech : text.noMic));
    };
    rec.onend = function () { if (listening) finish(heard ? text.stopped : text.noSpeech); };
    try { rec.start(); } catch (e) { finish(text.noMic); return; }
    listening = true; mic.classList.add("on"); setStatus(text.listening); showError("");
    guard = setTimeout(stop, 12000);
  }

  // ----- update 163: record and let the AOI server (Whisper) turn the voice into text: works on every phone -----
  var sttUrl = box.getAttribute("data-stt-url");
  var canRecord = !!(sttUrl && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  var recorder = null, chunks = [], recTimer = null, recStart = 0, MAX_REC = 45;
  function recType() {
    var types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
    for (var i = 0; i < types.length; i++) { if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(types[i])) return types[i]; }
    return "";
  }
  function recordStart() {
    showError("");
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      var type = recType();
      chunks = [];
      recorder = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream);
      recorder.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
      recorder.onstop = function () {
        stream.getTracks().forEach(function (tr) { tr.stop(); });
        clearInterval(recTimer); listening = false; mic.classList.remove("on");
        upload(new Blob(chunks, { type: recorder.mimeType || type || "audio/webm" }), (Date.now() - recStart) / 1000);
      };
      recorder.start();
      listening = true; mic.classList.add("on"); recStart = Date.now();
      setStatus(text.recording.replace("{s}", "0"));
      recTimer = setInterval(function () {
        var sec = Math.round((Date.now() - recStart) / 1000);
        setStatus(text.recording.replace("{s}", sec));
        if (sec >= MAX_REC) recordStop();
      }, 500);
    }).catch(function () { setStatus(text.micDenied); });
  }
  function recordStop() { if (recorder && recorder.state !== "inactive") recorder.stop(); }

  // update 166: a progress bar while the server turns the voice into text. The server cannot say how far it is, so the
  // bar follows an estimate - seconds of speech x the time per second the last recordings took on this phone.
  var bar = q(".voice-progress"), barTimer = null, RATE_KEY = "aoi-stt-rate";
  function sttRate() {
    try { var r = parseFloat(window.localStorage.getItem(RATE_KEY)); if (r > 0.05 && r < 10) return r; } catch (e) { /* no storage */ }
    return 0.6;
  }
  function barStart(speechSec, fixedEstimate, label) {
    var started = Date.now(), estimate = fixedEstimate || (1.5 + speechSec * sttRate());
    label = label || text.converting;
    bar.value = 0; bar.hidden = false;
    clearInterval(barTimer);
    barTimer = setInterval(function () {
      var t = (Date.now() - started) / 1000;
      // straight up to 90 % at the estimate, then creeping towards 99 % if it takes longer
      var pct = t <= estimate ? 90 * t / estimate : 90 + 9 * (1 - Math.exp(-(t - estimate) / estimate));
      bar.value = Math.round(pct);
      setStatus(label + " " + Math.round(pct) + "%");
    }, 150);
    return function done(ok) {
      clearInterval(barTimer);
      if (ok && !fixedEstimate && speechSec > 0.5) {
        var took = (Date.now() - started) / 1000, rate = Math.max(0.05, (took - 1.5) / speechSec);
        try { window.localStorage.setItem(RATE_KEY, String((sttRate() + rate) / 2)); } catch (e) { /* no storage */ }
      }
      bar.value = 100;
      setTimeout(function () { bar.hidden = true; }, 500);
    };
  }
  function upload(blob, speechSec) {
    if (!blob.size) { setStatus(text.noSpeech); return; }
    var data = new FormData();
    var ext = /mp4/.test(blob.type) ? "m4a" : (/ogg/.test(blob.type) ? "ogg" : "webm");
    data.set("audio", blob, "voice." + ext); data.set("kind", kind); data.set("csrf_token", box.getAttribute("data-csrf"));
    data.set("lang", (box.getAttribute("data-lang") || "th").slice(0, 2));
    mic.disabled = true; fillBtn.disabled = true; setStatus(text.converting);
    var barDone = barStart(speechSec || 0);
    fetch(sttUrl, { method: "POST", body: data, credentials: "same-origin",
      headers: { "Accept": "application/json", "X-CSRF-Token": box.getAttribute("data-csrf") } })
      .then(function (r) { return r.json(); })
      .then(function (res) {
        mic.disabled = false; fillBtn.disabled = false; barDone(res.ok);
        if (!res.ok) {
          setStatus(""); showError(res.error || text.server);
          area.focus();                                 // update 181: no offline reader - type it in
          return;
        }
        area.value = ((area.value.trim() ? area.value.trim() + " " : "") + res.text).trim();
        lastBy = res.by || "";                          // update 178: show which reader heard it
        runFill();                                      // fill at once; the operator can correct the text and fill again
      })
      .catch(function () { mic.disabled = false; fillBtn.disabled = false; barDone(false); setStatus(""); showError(text.server); });
  }

  mic.addEventListener("click", function () {
    if (canRecord) { if (listening) recordStop(); else recordStart(); return; }
    if (!Speech) { setStatus(text.noMic); area.focus(); return; }
    if (listening) stop(); else start();
  });

  // ----- filling the form -----
  function mark(field) {
    field.classList.remove("voice-check");
    field.classList.add("voice-filled");
    var clear = function () { field.classList.remove("voice-filled", "voice-check"); field.removeEventListener("focus", clear); };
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
  var ORDER = ["ORDER_TYPE", "RICE_VARIETY", "MILL_PRIORITY", "DELIVERY_ADDRESS", "DELIVERY_DISTANCE",
               "SACK_QTY_1", "SACK_QTY_2", "SACK_QTY_3", "SACK_QTY_4", "SACK_QTY_5", "REGIST_PADDY", "BRAN_ORDER",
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
    var fields = res.fields || {}, check = res.check || [];
    ORDER.forEach(function (name) { if (fields[name] !== undefined && setField(name, String(fields[name]))) count++; });
    // update 175: fields to check (read by the NUC's small model, or a phone number without 10 digits) turn orange
    check.forEach(function (name) {
      var field = form.elements[name];
      if (field && field.classList) { field.classList.remove("voice-filled"); field.classList.add("voice-check"); }
    });
    if (check.length) note = (note ? note + " " : "") + text.checkOrange;
    var by = (lastBy || res.by || "").replace("photo-", "");
    lastBy = "";
    var byText = { openai: text.byOpenai, gemini: text.byGemini, ai: text.byAi, local: text.byLocal }[by];
    setStatus(text.filled.replace("{n}", count) + (note ? " " + note : "") + (byText ? " · " + byText : ""));
  }

  function runFill() {
    if (listening && !canRecord) stop();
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
  }
  fillBtn.addEventListener("click", runFill);

  // ----- update 172: a photo of a handwritten note, read by the AI service on the server -----
  var photoCancel = null;
  q(".voice-close").addEventListener("click", function () { if (photoCancel) photoCancel(); });   // ปิด stops a slow photo
  var photoBtn = q(".voice-photo-btn"), photoInput = q(".voice-photo-input"), photoUrl = box.getAttribute("data-photo-url");
  function shrink(file, maxSide) {
    // a phone photo is several MB: send it at most 1600 px wide/high as JPEG (enough to read handwriting)
    return new Promise(function (resolve) {
      var img = new Image(), url = URL.createObjectURL(file);
      img.onload = function () {
        var scale = Math.min(1, (maxSide || 1600) / Math.max(img.naturalWidth, img.naturalHeight));
        var canvas = document.createElement("canvas");
        canvas.width = Math.round(img.naturalWidth * scale); canvas.height = Math.round(img.naturalHeight * scale);
        canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
        URL.revokeObjectURL(url);
        canvas.toBlob(function (blob) { resolve(blob || file); }, "image/jpeg", 0.85);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(file); };
      img.src = url;
    });
  }
  if (photoBtn && photoInput && photoUrl) {
    photoBtn.addEventListener("click", function () { photoInput.value = ""; photoInput.click(); });
    photoInput.addEventListener("change", function () {
      var file = photoInput.files && photoInput.files[0];
      if (!file) return;
      panel.hidden = false; showError("");
      if (listening) { if (canRecord) recordStop(); else stop(); }
      var local = Number(box.getAttribute("data-photo-secs")) > 15;   // update 174: read on the NUC: a smaller picture
      var ctrl = window.AbortController ? new AbortController() : null, cancelled = false;
      var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 170000) : null;
      photoCancel = function () { cancelled = true; if (ctrl) ctrl.abort(); };
      shrink(file, local ? 960 : 1600).then(function (blob) {
        var data = new FormData();
        data.set("photo", blob, "note.jpg"); data.set("kind", kind); data.set("csrf_token", box.getAttribute("data-csrf"));
        photoBtn.disabled = true; mic.disabled = true; fillBtn.disabled = true;
        var barDone = barStart(0, Number(box.getAttribute("data-photo-secs")) || 8, text.reading);
        return fetch(photoUrl, { method: "POST", body: data, credentials: "same-origin", signal: ctrl ? ctrl.signal : undefined,
          headers: { "Accept": "application/json", "X-CSRF-Token": box.getAttribute("data-csrf") } })
          .then(function (r) { return r.json(); })
          .then(function (res) {
            clearTimeout(timer); photoCancel = null;
            barDone(res.ok);
            photoBtn.disabled = false; mic.disabled = false; fillBtn.disabled = false;
            if (!res.ok) { setStatus(""); showError(res.error || text.server); return; }
            area.value = res.text || area.value;
            fill(res);                                  // the AI's own reading of the note fills the fields
          });
      }).catch(function (error) {
        clearTimeout(timer); photoCancel = null;
        photoBtn.disabled = false; mic.disabled = false; fillBtn.disabled = false;
        bar.hidden = true; setStatus("");
        if (cancelled) return;
        showError(error && error.name === "AbortError" ? text.photoSlow : text.server);
      });
    });
  }
})();
