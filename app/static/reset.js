// Live check of the password rules on the set / reset password page. The server still checks on submit.
(function () {
  var pw = document.getElementById("password"), form = pw && pw.form, btn = form && form.querySelector("button[type=submit]");
  if (!pw || !btn) return;
  var rules = {
    len: function (p) { return p.length >= 8; },
    lower: function (p) { return p.toUpperCase() !== p; },
    upper: function (p) { return p.toLowerCase() !== p; },
    digit: function (p) { return /[0-9]/.test(p); }
  };
  function update() {
    var ok = true;
    Object.keys(rules).forEach(function (k) {
      var li = document.querySelector('[data-rule="' + k + '"]'), met = rules[k](pw.value);
      li.className = met ? "met" : "";
      li.firstChild.nodeValue = (met ? "\u2713 " : "\u2022 ");
      ok = ok && met;
    });
    btn.disabled = !ok;
  }
  pw.addEventListener("input", update);
  update();
})();
