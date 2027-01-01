(function () {
  var valid = [
    "hongmai",
    "crimson-aurora",
    "obsidian-gold",
    "cyber-neon",
    "emerald-abyss",
    "porcelain-light",
    "warm-paper"
  ];
  try {
    var saved = localStorage.getItem("ks_ops_theme");
    var theme = valid.indexOf(saved) !== -1 ? saved : "hongmai";
    document.documentElement.setAttribute("data-theme", theme);
  } catch (e) {
    document.documentElement.setAttribute("data-theme", "hongmai");
  }
})();
