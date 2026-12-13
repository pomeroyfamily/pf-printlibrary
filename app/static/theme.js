// Same theme switch as PF PrintFloor: follows the system unless "theme" is set to light or dark.
try { const t = localStorage.getItem("theme"); if (t === "light" || t === "dark") document.documentElement.dataset.theme = t; } catch (_) { /* private mode */ }
// Inside PrintFloor's one-tab shell: PrintFloor shows the title and the app switch, and theme changes apply live.
const inShell = (() => { try { return window.top !== window && !!window.top.pfShell; } catch (_) { return false; } })();
document.documentElement.classList.toggle("in-shell", inShell);
window.addEventListener("storage", (e) => {
  if (e.key !== "theme") return;
  if (e.newValue === "light" || e.newValue === "dark") document.documentElement.dataset.theme = e.newValue;
  else delete document.documentElement.dataset.theme;
});
