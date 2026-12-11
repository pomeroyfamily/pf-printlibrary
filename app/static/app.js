"use strict";
// Print Library page. No framework; everything is built with DOM calls (no innerHTML with data in it).

const $ = (id) => document.getElementById(id);
const LS = {
  get helper() { return localStorage.getItem("pl.helper") === "1"; },
  set helper(v) { localStorage.setItem("pl.helper", v ? "1" : "0"); },
  get prefix() { return localStorage.getItem("pl.prefix") || ""; },
  set prefix(v) { localStorage.setItem("pl.prefix", v || ""); },
};
let SETTINGS = null;
let lastQuery = null;

// ---------- small helpers ----------
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null) e.append(k.nodeType ? k : document.createTextNode(k));
  return e;
}
async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) {
    let msg = r.statusText;
    try { const j = await r.json(); msg = j.detail || msg; } catch { /* not json */ }
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return r.json();
}
let toastTimer;
function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3500);
}
const fmtSize = (n) => n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB";
const fmtDate = (t) => new Date(t * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
const fmtAgo = (t) => {
  const s = Date.now() / 1000 - t;
  if (s < 90) return "just now";
  if (s < 5400) return Math.round(s / 60) + " min ago";
  if (s < 129600) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " days ago";
};

// The PC path as THIS device sees it (optional drive-letter override per device).
function myPath(pcPath) {
  if (!pcPath) return null;
  const pre = LS.prefix.trim();
  const server = (SETTINGS && SETTINGS.path_maps[0] && SETTINGS.path_maps[0].pc) || "";
  if (pre && server && pcPath.toLowerCase().startsWith(server.toLowerCase())) {
    const a = pre.replace(/[\\/]+$/, ""), rest = pcPath.slice(server.replace(/[\\/]+$/, "").length);
    return a + rest;
  }
  return pcPath;
}
function helperLink(action, pcPath, slicer) {
  const p = new URLSearchParams({ path: pcPath });
  if (slicer) p.set("slicer", slicer);
  return `printlibrary://${action}?${p.toString()}`;
}
function launch(action, f, slicer) {
  const p = myPath(f.pc_path);
  if (!p) { toast("This file isn't in a mapped drive (PL_PATHS)."); return; }
  window.location.href = helperLink(action, p, slicer);
}
async function copyPath(f) {
  const p = myPath(f.pc_path) || f.path;
  try { await navigator.clipboard.writeText(p); toast("Path copied"); }
  catch { prompt("Copy the path:", p); }
}
function slicerNames() {
  const m = (SETTINGS && SETTINGS.slicer_for_family) || {};
  return [...new Set(Object.values(m).filter(Boolean))];
}

// ---------- results ----------
function famBadge(fam, guessed) {
  return el("span", { class: `chip f-${fam || "none"}${guessed ? " guess" : ""}`,
    title: guessed ? "Guessed from the file name" : null }, el("i"), fam || "Unknown printer");
}
function fileRow(f, onSelect) {
  const acts = el("span", { class: "acts" });
  if (LS.helper && f.status !== "missing") {
    if (["3mf", "stl", "obj", "step", "stp"].includes(f.ext)) {
      acts.append(el("button", { type: "button", class: "btn sm primary", title: f.slicer ? `Open in ${f.slicer}` : "Open",
        text: "Open", onclick: () => launch("open", f, f.slicer) }));
    }
    acts.append(el("button", { type: "button", class: "btn sm", title: "Show in Explorer", text: "Folder", onclick: () => launch("folder", f) }));
  } else {
    acts.append(el("button", { type: "button", class: "btn sm", title: "Copy path", text: "Copy path", onclick: () => copyPath(f) }));
  }
  const meta = [];
  if (f.ext === "3mf" && f.plates) meta.push(`${f.plates} plate${f.plates > 1 ? "s" : ""}`);
  meta.push(fmtSize(f.size));
  for (const b of acts.querySelectorAll("button")) b.addEventListener("click", (e) => e.stopPropagation());
  const li = el("li", { class: `file${f.status === "missing" ? " missing" : ""}${onSelect ? " selectable" : ""}`,
      onclick: onSelect ? () => onSelect(f, li) : null },
    el("span", { class: `ext e${f.ext}`, text: f.ext.toUpperCase() }),
    el("span", { class: "fname", title: `${f.name}: details`, text: f.name,
      onclick: (e) => { e.stopPropagation(); if (onSelect) onSelect(f, li); showFile(f.id); } }),
    el("span", { class: "info" },
      f.ext === "3mf" ? famBadge(f.printer_family, f.printer_source === "name") : null,
      el("span", { text: meta.join(" · ") }),
      f.copies > 1 ? el("span", { class: "copies", title: "Exact copies of this file exist elsewhere", text: `×${f.copies} copies` }) : null),
    acts);
  return li;
}
function folderText(g) { return g.pc_folder ? myPath(g.pc_folder) : (g.folder || "/"); }
// Plate pictures of one file, with ‹ › to step through plates. images: [{plate, thumb}]
function viewer(cls, opts = {}) {
  const img = el("img", { alt: "", loading: opts.lazy ? "lazy" : null, draggable: "false" });
  const none = el("span", { class: "none", text: "No picture" });
  const label = el("span", { class: "plate-label" });
  const prev = el("button", { type: "button", class: "nav prev", "aria-label": "Previous plate", text: "‹" });
  const next = el("button", { type: "button", class: "nav next", "aria-label": "Next plate", text: "›" });
  const box = el("div", { class: `${cls} viewer` }, img, none, prev, next, label);
  let list = [], i = 0;
  const show = () => {
    const has = list.length > 0;
    img.hidden = !has; none.hidden = has;
    if (has) img.src = `/api/thumbs/${list[i].thumb}`;
    const multi = list.length > 1;
    prev.hidden = next.hidden = label.hidden = !multi;
    const it = list[i] || {};
    const what = it.kind === "photo" ? `Photo ${it.n}` : it.kind === "render" ? "Preview"
      : it.kind === "part" ? "Part" : `Plate ${it.n}`;
    label.textContent = multi ? `${what} · ${i + 1}/${list.length}` : "";
  };
  const step = (d, e) => { if (e) { e.stopPropagation(); e.preventDefault(); } if (list.length > 1) { i = (i + d + list.length) % list.length; show(); } };
  prev.addEventListener("click", (e) => step(-1, e));
  next.addEventListener("click", (e) => step(1, e));
  box.addEventListener("keydown", (e) => { if (e.key === "ArrowLeft") step(-1, e); if (e.key === "ArrowRight") step(1, e); });
  let x0 = null;  // swipe on phones
  box.addEventListener("touchstart", (e) => { x0 = e.touches[0].clientX; }, { passive: true });
  box.addEventListener("touchend", (e) => {
    if (x0 === null) return;
    const dx = e.changedTouches[0].clientX - x0; x0 = null;
    if (Math.abs(dx) > 40 && list.length > 1) { step(dx < 0 ? 1 : -1); box.dataset.swiped = "1"; setTimeout(() => delete box.dataset.swiped, 300); }
  });
  box.addEventListener("click", (e) => { if (box.dataset.swiped) { e.stopPropagation(); e.preventDefault(); } }, true);
  box.set = (images) => { list = images || []; i = 0; show(); };
  return box;
}
function plateImages(f) {
  if (!f) return [];
  if (f.thumbs && f.thumbs.length) return f.thumbs;
  return f.thumb ? [{ kind: "plate", n: 1, thumb: f.thumb }] : [];
}
// card pictures: a folder of parts shows every part; otherwise the first file's plates and photos
function cardImages(g) {
  if (g.folder_group) return (g.images || []).map((im) => ({ ...im, kind: "part", label: im.file }));
  return plateImages(defaultFile(g));
}
// the file a model opens on: first file with pictures (3MFs sort first)
function defaultFile(g) { return g.files.find((f) => plateImages(f).length) || g.files[0]; }
function fileCount(g) {
  const by = {};
  for (const f of g.files) by[f.ext] = (by[f.ext] || 0) + 1;
  return Object.entries(by).map(([e, n]) => `${n} ${e.toUpperCase()}`).join(" · ");
}
function card(g) {
  const kind = g.files.some((f) => f.ext === "3mf") ? "3mf" : "other";
  const c = el("article", { class: "card", "data-kind": kind, tabindex: "0", role: "button", "aria-label": `${g.title}: show files`,
    onclick: () => showModel(g),
    onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); showModel(g); } } },
    (() => { const v = viewer("cover", { lazy: true }); v.set(cardImages(g)); return v; })(),
    el("div", { class: "card-name" },
      el("h3", { text: g.title }),
      el("p", { class: "where", title: folderText(g), text: folderText(g) }),
      g.families.length ? el("div", { class: "chips" }, g.families.map((f) => famBadge(f))) : null,
      el("p", { class: "count", text: fileCount(g) })));
  return c;
}

// ---------- model sheet (the files of one model) ----------
function showModel(g) {
  $("modelTitle").textContent = g.title;
  const where = el("p", { class: "where", text: folderText(g) });
  const searchFolder = el("button", { type: "button", class: "btn sm ghost", text: "Search this folder",
    onclick: () => { $("modelDlg").close(); $("q").value = g.folder.split("/").pop() || ""; runSearch(); } });
  const v = viewer("cover big");
  let selected = null;
  const select = (f, li) => {
    if (selected) selected.classList.remove("selected");
    selected = li; li.classList.add("selected");
    v.set(plateImages(f));
    pictureOf.textContent = f.name;
  };
  const pictureOf = el("p", { class: "picture-of" });
  const rows = g.files.map((f) => fileRow(f, select));
  $("modelBody").replaceChildren(
    el("div", { class: "sec" }, v, pictureOf),
    el("div", { class: "sec" },
      where,
      g.families.length ? el("div", { class: "chips" }, g.families.map((f) => famBadge(f))) : null,
      el("div", { class: "row-actions" }, searchFolder)),
    el("section", { class: "sec" },
      el("h3", { text: `${g.files.length} file${g.files.length > 1 ? "s" : ""}` }),
      el("ul", { class: "files" }, rows)));
  const first = g.files.indexOf(defaultFile(g));
  select(g.files[first], rows[first]);
  $("modelDlg").showModal();
}
// ---------- results (a page at a time; more load as you scroll) ----------
const PAGE = 60;
let page = null;   // { key, url, offset, total, loading }

function summaryFor(r, q) {
  const s = [];
  if (r.corrected) s.push("No exact match: showing results for ", el("b", { text: r.corrected }), ". ");
  s.push(el("b", { text: (r.total_groups || 0).toLocaleString() }), ` model${r.total_groups === 1 ? "" : "s"} · `,
    el("b", { text: (r.total_files || 0).toLocaleString() }), ` file${r.total_files === 1 ? "" : "s"}`);
  return s;
}
function updateMore() {
  const left = page ? page.total - page.offset : 0;
  $("more").hidden = !(left > 0);
  $("moreBtn").textContent = `Show more (${left.toLocaleString()} left)`;
}
async function loadMore() {
  if (!page || page.loading || page.offset >= page.total) return;
  page.loading = true;
  const key = page.key;
  try {
    const r = await api(`${page.url}&offset=${page.offset}&limit=${PAGE}`);
    if (!page || page.key !== key) return;
    $("results").append(...r.groups.map(card));
    page.offset += r.groups.length;
    if (!r.groups.length) page.offset = page.total;
  } catch (e) { toast(e.message); }
  finally { if (page && page.key === key) { page.loading = false; updateMore(); } }
}

async function runSearch() {
  const q = $("q").value.trim();
  const family = $("family").value, ext = $("ext").value, sort = $("sort").value;
  const key = JSON.stringify([q, family, ext, sort]);
  lastQuery = key;
  $("sort").hidden = !!q;   // search results are ordered by how well they match
  history.replaceState(null, "", q ? `?${new URLSearchParams({ q })}` : location.pathname);
  const url = q ? `/api/search?${new URLSearchParams({ q, family, ext })}`
                : `/api/browse?${new URLSearchParams({ sort, family, ext })}`;
  try {
    const r = await api(`${url}&offset=0&limit=${PAGE}`);
    if (lastQuery !== key) return;
    page = { key, url, offset: r.groups.length, total: r.total_groups || 0, loading: false };
    $("results").replaceChildren(...r.groups.map(card));
    $("empty").hidden = r.groups.length > 0;
    if (q) {
      $("emptyTitle").textContent = `Nothing matches “${q}”`;
      $("emptyText").textContent = "Try part of a word, or check the printer and type filters.";
    } else if (family || ext) {
      $("emptyTitle").textContent = "No models match these filters";
      $("emptyText").textContent = "Try All printers / All types.";
    } else {
      $("emptyTitle").textContent = "Nothing cataloged yet";
      $("emptyText").textContent = "Open Settings (⚙), pick the folders to scan, and press Scan now.";
    }
    $("summary").replaceChildren(...(r.groups.length ? summaryFor(r, q) : []));
    updateMore();
  } catch (e) { toast(e.message); }
}

// ---------- file detail ----------
async function showFile(id) {
  let f;
  try { f = await api(`/api/files/${id}`); } catch (e) { toast(e.message); return; }
  $("fileTitle").textContent = f.name;
  const dl = el("dl", { class: "kv" });
  const add = (k, v) => { if (v != null && v !== "" && !(Array.isArray(v) && !v.length)) dl.append(el("dt", { text: k }), el("dd", {}, v)); };
  add("Where", myPath(f.pc_path) || f.path);
  add("Printer", f.printer_model ? `${f.printer_model}` : f.printer_family ? `${f.printer_family} (guessed from the file name)` : null);
  add("Print settings", f.process);
  add("Plates", f.plates ? String(f.plates) : null);
  if (f.colors && f.colors.length) {
    const sw = el("span", { class: "swatches" });
    for (const c of f.colors) { const s = el("span", { class: "swatch", title: c }); s.style.background = c; sw.append(s); }
    add("Colors", sw);
  }
  add("Built from", f.source_files.length ? f.source_files.join(", ") : null);
  add("Designer", f.designer || (f.designer_id ? `MakerWorld user ${f.designer_id}` : null));
  add("Saved by", f.application ? `${f.application} (as recorded in the file)` : null);
  add("Size", fmtSize(f.size));
  add("Modified", fmtDate(f.mtime));
  add("Status", f.status === "ok" ? null : f.status + (f.error ? `: ${f.error}` : ""));

  const acts = el("div", { class: "row-actions" });
  if (LS.helper && f.status !== "missing") {
    if (["3mf", "stl", "obj", "step", "stp"].includes(f.ext)) {
      acts.append(el("button", { type: "button", class: "btn primary", text: f.slicer ? `Open in ${f.slicer}` : "Open",
        onclick: () => launch("open", f, f.slicer) }));
      for (const s of slicerNames().filter((s) => s !== f.slicer)) {
        acts.append(el("button", { type: "button", class: "btn", text: `Open in ${s}`, onclick: () => launch("open", f, s) }));
      }
    }
    acts.append(el("button", { type: "button", class: "btn", text: "Show in folder", onclick: () => launch("folder", f) }));
  }
  acts.append(el("button", { type: "button", class: "btn", text: "Copy path", onclick: () => copyPath(f) }));
  acts.append(el("a", { class: "btn", href: `/api/files/${f.id}/download`, download: f.name, text: "Download" }));

  const body = [];
  if (plateImages(f).length) { const v = viewer("cover big"); v.set(plateImages(f)); body.push(v); }
  body.push(acts, dl);
  if (f.copies_at.length) {
    body.push(el("section", { class: "sec" },
      el("h3", { text: `Same file in ${f.copies_at.length} other place${f.copies_at.length > 1 ? "s" : ""}` }),
      el("ul", { class: "files" }, f.copies_at.map((c) => fileRow({ ...c, copies: 1 })))));
  }
  $("fileBody").replaceChildren(...body);
  $("fileDlg").showModal();
}

// ---------- status ----------
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    const p = s.progress || {};
    const btn = $("statusBtn");
    const total = Object.values(s.counts).reduce((a, b) => a + b, 0) - (s.counts.missing || 0);
    btn.classList.remove("off");
    btn.title = `Print Library v${s.version}: scan status`;
    if (p.running) {
      $("statusText").textContent = `Scanning… ${p.seen.toLocaleString()} found, ${(p.added + p.changed).toLocaleString()} read`;
      btn.classList.add("busy");
    } else {
      const last = s.scans[0];
      $("statusText").textContent = `${total.toLocaleString()} files${last && last.finished ? " · scanned " + fmtAgo(last.finished) : ""} · v${s.version}`;
      btn.classList.remove("busy");
    }
    renderScanInfo(s);
    return s;
  } catch {
    $("statusBtn").classList.add("off");
    $("statusText").textContent = "Not connected";
  }
}
function renderScanInfo(s) {
  const p = s.progress || {};
  const parts = [];
  if (p.running) parts.push(el("p", { text: `Scanning: ${p.seen} files found, ${p.added} new, ${p.changed} changed, ${p.errors} unreadable.` }),
    el("p", { class: "cur", text: p.current || "" }));
  const exts = Object.entries(s.by_ext).map(([k, v]) => `${v} ${k.toUpperCase()}`).join(", ");
  parts.push(el("p", { text: `In the catalog: ${exts || "nothing yet"}${s.counts.missing ? ` · ${s.counts.missing} missing` : ""}${s.counts.error ? ` · ${s.counts.error} unreadable` : ""}` }));
  if (s.scans.length) {
    const t = el("table", { class: "usage-table" }, el("tr", {}, ["Started", "Status", "Found", "New", "Changed", "Missing", "Note"].map((h) => el("th", { text: h }))));
    for (const r of s.scans) {
      t.append(el("tr", {}, [fmtAgo(r.started), r.status, r.seen, r.added, r.changed, r.missing, r.message || ""].map((v) => el("td", { text: String(v) }))));
    }
    parts.push(t);
  }
  $("scanInfo").replaceChildren(...parts);
}

// ---------- settings ----------
let pickCurrent = "";
let draftRoots = [];
async function openSettings() {
  SETTINGS = await api("/api/settings");
  draftRoots = [...SETTINGS.scan_roots];
  renderRoots();
  $("interval").value = SETTINGS.scan_interval_min;
  const map = $("slicerMap");
  map.replaceChildren();
  const fams = Object.keys({ ...SETTINGS.defaults.slicer_for_family, ...SETTINGS.slicer_for_family });
  for (const fam of fams) {
    map.append(el("label", { text: fam, for: `sl-${fam}` }),
      el("input", { id: `sl-${fam}`, "data-fam": fam, value: SETTINGS.slicer_for_family[fam] || "" }));
  }
  $("helperOn").checked = LS.helper;
  $("showOther").checked = !!SETTINGS.show_other_files;
  $("myPrefix").value = LS.prefix;
  $("serverPrefix").textContent = (SETTINGS.path_maps[0] && SETTINGS.path_maps[0].pc) || "(no PL_PATHS set)";
  $("saveMsg").textContent = SETTINGS.path_maps.length ? "" : "No drives mapped: set PL_PATHS and mount your model folder in the compose file.";
  await pick("");
  await refreshStatus();
  $("settings").showModal();
}
function rootLabel(server) {
  const m = (SETTINGS.path_maps || []).find((x) => server === x.server || server.startsWith(x.server.replace(/\/$/, "") + "/"));
  if (!m) return server;
  const rest = server.slice(m.server.replace(/\/$/, "").length).replace(/^\//, "");
  const base = m.pc.replace(/[\\/]+$/, "");
  return /^[A-Za-z]:|^\\\\/.test(m.pc) ? base + "\\" + rest.replaceAll("/", "\\") : base + "/" + rest;
}
function renderRoots() {
  const ul = $("roots");
  ul.replaceChildren(...draftRoots.map((r) => el("li", {},
    el("span", { text: rootLabel(r) }),
    el("button", { type: "button", class: "btn sm", text: "Remove", onclick: () => { draftRoots = draftRoots.filter((x) => x !== r); renderRoots(); } }))));
  if (!draftRoots.length) ul.append(el("li", { class: "none", text: "No folders yet. Pick one below." }));
}
async function pick(path) {
  try {
    const r = await api(`/api/folders?${new URLSearchParams({ path })}`);
    pickCurrent = r.path;
    $("pickPath").textContent = r.pc_path || "Drives this server can see";
    $("pickUp").disabled = !r.path;
    $("pickUp").onclick = () => pick(r.parent || "");
    $("pickAdd").disabled = !r.path;
    $("pickList").replaceChildren(...r.folders.map((f) => el("li", { text: (f.pc_path || f.path).split(/[\\/]/).filter(Boolean).pop() || f.pc_path, title: f.pc_path, onclick: () => pick(f.path) })));
    if (!r.folders.length) $("pickList").append(el("li", { class: "none", text: r.path ? "No folders inside." : "No mapped drives (PL_PATHS)." }));
  } catch (e) { toast(e.message); }
}
async function saveSettings() {
  const slicer = {};
  for (const i of $("slicerMap").querySelectorAll("input")) slicer[i.dataset.fam] = i.value.trim();
  LS.helper = $("helperOn").checked;
  LS.prefix = $("myPrefix").value.trim();
  try {
    SETTINGS = { ...SETTINGS, ...(await api("/api/settings", { method: "PUT", body: JSON.stringify({
      scan_roots: draftRoots, scan_interval_min: Number($("interval").value || 0), slicer_for_family: slicer,
      show_other_files: $("showOther").checked }) })) };
    syncTypeFilter();
    $("saveMsg").textContent = "Saved.";
    runSearch();
    return true;
  } catch (e) { $("saveMsg").textContent = e.message; return false; }
}

// file-type filter: only 3MF / STL / OBJ unless other files are shown
function syncTypeFilter() {
  const other = !!(SETTINGS && SETTINGS.show_other_files);
  for (const o of $("ext").options) {
    if (o.value && !["3mf", "stl", "obj"].includes(o.value)) o.hidden = !other;
  }
  if (!other && $("ext").selectedOptions[0] && $("ext").selectedOptions[0].hidden) $("ext").value = "";
}

// ---------- wire up ----------
let debounce;
function init() {
  const q = new URLSearchParams(location.search).get("q");
  if (q) $("q").value = q;
  $("searchForm").addEventListener("submit", (e) => { e.preventDefault(); runSearch(); });
  $("q").addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(runSearch, 250); });
  $("family").addEventListener("change", runSearch);
  $("ext").addEventListener("change", runSearch);
  $("sort").addEventListener("change", runSearch);
  $("moreBtn").addEventListener("click", loadMore);
  new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) loadMore(); },
    { rootMargin: "800px 0px" }).observe($("more"));
  $("settingsBtn").addEventListener("click", openSettings);
  for (const d of document.querySelectorAll("dialog")) {
    d.addEventListener("click", (e) => { if (e.target === d || e.target.closest("[data-close]")) d.close(); });
  }
  $("statusBtn").addEventListener("click", openSettings);
  $("pickAdd").addEventListener("click", () => { if (pickCurrent && !draftRoots.includes(pickCurrent)) { draftRoots.push(pickCurrent); renderRoots(); } });
  $("saveSettings").addEventListener("click", saveSettings);
  $("scanNow").addEventListener("click", async () => {
    if (!(await saveSettings())) return;
    try { await api("/api/scan", { method: "POST" }); toast("Scan started"); refreshStatus(); } catch (e) { toast(e.message); }
  });
  $("scanStop").addEventListener("click", async () => { await api("/api/scan/stop", { method: "POST" }); toast("Stopping…"); });

  for (const fam of ["Bambu", "Elegoo", "Snapmaker", "Flashforge", "Anycubic"]) $("family").append(el("option", { value: fam, text: fam }));
  api("/api/settings").then((s) => { SETTINGS = s; syncTypeFilter(); runSearch(); }).catch((e) => toast(e.message));
  refreshStatus();
  setInterval(async () => {
    const s = await refreshStatus();
    if (s && s.progress && s.progress.running === false && s.progress.status && !$("q").value.trim()) {
      // a scan just finished while showing "newest": refresh once
      if (window.__lastScanId !== s.progress.scan_id) { window.__lastScanId = s.progress.scan_id; if (!page || page.offset <= PAGE) runSearch(); }
    }
  }, 4000);
}
document.addEventListener("DOMContentLoaded", init);
