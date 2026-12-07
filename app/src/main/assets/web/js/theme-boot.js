/* Applies the saved theme to <html> before the first paint (no light flash in
   dark mode). android-bridge.js stores the choice in localStorage whenever
   the app saves the 'theme' setting. */
try {
  if (localStorage.getItem("abTheme") === "dark") {
    document.documentElement.setAttribute("data-theme", "dark");
  }
} catch (e) { /* storage unavailable: app.js applies the theme a moment later */ }
