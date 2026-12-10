// Same theme switch as PF PrintFloor: follows the system unless "theme" is set to light or dark.
try { const t = localStorage.getItem("theme"); if (t === "light" || t === "dark") document.documentElement.dataset.theme = t; } catch (_) { /* private mode */ }
