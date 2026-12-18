/* Update 176: Daily Attendance - "everyone worked" ticks P for every worker not marked yet; the date box opens that day. */
(function () {
  "use strict";
  document.querySelectorAll("[data-autosubmit]").forEach(function (input) {
    input.addEventListener("change", function () { if (input.form) input.form.submit(); });
  });
  var all = document.querySelector("[data-hr-all]");
  if (all) all.addEventListener("click", function () {
    var status = all.getAttribute("data-hr-all");
    document.querySelectorAll(".hr-att-row").forEach(function (row) {
      var none = row.querySelector('input[type="radio"][value=""]');
      if (none && !none.checked) return;                       // keep what was already ticked
      var pick = row.querySelector('input[type="radio"][value="' + status + '"]');
      if (pick) pick.checked = true;
    });
  });
})();
