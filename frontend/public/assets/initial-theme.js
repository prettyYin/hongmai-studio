(function () {
  var valid = [
    "crimson-aurora",
    "obsidian-gold",
    "cyber-neon",
    "emerald-abyss",
    "porcelain-light",
    "warm-paper"
  ];
  try {
    var saved = localStorage.getItem("ks_ops_theme");
    var theme = valid.indexOf(saved) !== -1 ? saved : "crimson-aurora";
    document.documentElement.setAttribute("data-theme", theme);
  } catch (e) {
    document.documentElement.setAttribute("data-theme", "crimson-aurora");
  }
})();
