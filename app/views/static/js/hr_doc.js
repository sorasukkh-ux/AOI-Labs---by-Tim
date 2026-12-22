/* Update 182: the photo of the ID card / passport / work permit is read online as soon as it is chosen; the name,
   document number, birthday, expiry and address are filled (green) - check them, then Save (the photo is kept too). */
(function () {
  "use strict";
  var box = document.getElementById("hr-doc-box"), input = document.getElementById("hr-doc-photo");
  if (!box || !input) return;
  var text = JSON.parse(box.getAttribute("data-text")), status = document.getElementById("hr-doc-status");
  var errorEl = document.getElementById("hr-doc-error"), form = document.getElementById("hr-emp-form");
  function show(msg, bad) { (bad ? errorEl : status).textContent = msg || ""; if (bad) errorEl.classList.toggle("show", !!msg); }
  function shrink(file) {
    return new Promise(function (resolve) {
      var img = new Image(), url = URL.createObjectURL(file);
      img.onload = function () {
        var scale = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight)), c = document.createElement("canvas");
        c.width = Math.round(img.naturalWidth * scale); c.height = Math.round(img.naturalHeight * scale);
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height); URL.revokeObjectURL(url);
        c.toBlob(function (b) { resolve(b || file); }, "image/jpeg", 0.85);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(file); };
      img.src = url;
    });
  }
  function set(name, value) {
    var f = form.elements[name];
    if (!f || value === undefined || value === null || value === "") return false;
    if (f.tagName === "SELECT" && !Array.prototype.some.call(f.options, function (o) { return o.value === value; })) return false;
    f.value = value; f.classList.add("voice-filled");
    f.addEventListener("focus", function () { f.classList.remove("voice-filled"); }, { once: true });
    return true;
  }
  input.addEventListener("change", function () {
    var file = input.files && input.files[0];
    if (!file) return;
    show("", true); show(text.reading);
    shrink(file).then(function (blob) {
      var data = new FormData();
      data.set("photo", blob, "doc.jpg"); data.set("csrf_token", box.getAttribute("data-csrf"));
      return fetch(box.getAttribute("data-read-url"), { method: "POST", body: data, credentials: "same-origin",
        headers: { "Accept": "application/json", "X-CSRF-Token": box.getAttribute("data-csrf") } }).then(function (r) { return r.json(); });
    }).then(function (res) {
      if (!res.ok) { show(""); show(res.error || text.server, true); return; }
      var n = 0, f = res.fields || {};
      ["EMP_NAME", "NAME_EN", "DOC_TYPE", "DOC_NO", "BIRTH_DATE", "DOC_EXPIRY", "NATIONALITY", "ADDRESS"].forEach(function (k) { if (set(k, f[k])) n++; });
      if (f.DOC_TYPE) { var pt = document.getElementById("hr-doc-ptype"); if (pt) pt.value = f.DOC_TYPE; }
      var by = { gemini: text.byGemini, openai: text.byOpenai, ai: text.byAi }[res.by];
      show(text.filled.replace("{n}", n) + (by ? " · " + by : ""));
    }).catch(function () { show(""); show(text.server, true); });
  });
})();

/* update 188: preview of the worker's photo before saving */
(function () {
  var input = document.getElementById("hr-face-photo"), box = document.getElementById("hr-face-img");
  if (!input || !box) { return; }
  input.addEventListener("change", function () {
    var f = input.files && input.files[0];
    if (!f) { return; }
    var img = document.createElement("img");
    img.className = "hr-face"; img.id = "hr-face-img"; img.alt = "";
    img.src = URL.createObjectURL(f);
    var old = document.getElementById("hr-face-img");
    var holder = old.parentNode.tagName === "A" ? old.parentNode : old;
    holder.parentNode.replaceChild(img, holder);
  });
})();
