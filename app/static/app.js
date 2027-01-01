"use strict";
// PrintLibrary page. No framework; everything is built with DOM calls (no innerHTML with data in it).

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
    else if (k === "style" && typeof v === "object") Object.assign(e.style, v);   // CSP blocks style attributes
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
async function copyText(t, said = "Path copied") {
  try { await navigator.clipboard.writeText(t); toast(said); return; } catch { /* not over plain http: the older way */ }
  // Inside the open popup: everything outside it can't take the focus
  const back = document.activeElement, box = el("textarea", { class: "copy-box", "aria-hidden": "true", tabindex: "-1" });
  box.value = t;
  ([...document.querySelectorAll("dialog[open]")].pop() || document.body).append(box);
  box.focus({ preventScroll: true }); box.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { /* asked below */ }
  box.remove();
  if (back && back.focus) back.focus({ preventScroll: true });
  if (ok) toast(said); else prompt("Copy the path:", t);
}
// Always the folder a file is in, never the file itself (2026-12-31)
const copyFolder = (f) => {
  const p = myPath(f.pc_path) || f.path, dir = p.replace(/[\\/][^\\/]*$/, "");
  copyText(/^[A-Za-z]:$/.test(dir) ? `${dir}\\` : dir || "/", "Folder path copied");
};
// Inside PrintFloor with PrintQueue next to it: a file can go straight to PrintQueue's New form (pre-filled)
function canQueue() {
  try { return inShell && window.top.pfShell.apps().some((a) => a.key === "queue"); } catch (_) { return false; }
}
function toQueue(f) {
  if (!f.pc_path) { toast("This file isn't in a mapped drive (PL_PATHS)."); return; }
  const name = f.name.replace(/\.[^.]+$/, "").replace(/[_]+/g, " ").trim();
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
  window.top.pfShell.open("queue", "#/new?" + new URLSearchParams({ path: f.pc_path, name }).toString());
}
// The same for PrintConvert: it opens with the file already in it (it fetches it from here)
function convertKey() {
  try { return inShell ? window.top.pfShell.apps().find((a) => a.key === "convert" || /convert/i.test(a.name))?.key : null; } catch (_) { return null; }
}
function toConvert(f) {
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
  const url = new URL(`api/files/${f.id}/download`, location.href.split("#")[0]).pathname;
  window.top.pfShell.open(convertKey(), "#/from?" + new URLSearchParams({ url, name: f.name }).toString());
}
const canConvert = (f) => f.ext === "3mf" && f.status !== "missing" && !!convertKey();
// A queue app that knows which filament rolls there are brings its own picker for a file's colors (static/rollpick.js, POST/PUT
// api/pq/rolls): what's picked here is filled in each time the model is queued. One that doesn't: nothing shows.
let rollPicker = null;
function rollsFor(sec, f) {
  sec.hidden = true;
  if (!canQueue() || !f?.pc_path || f.status === "missing" || !["3mf", "stl", "obj"].includes(f.ext)) { sec.at?.clear(); return; }
  const base = `${window.top.location.origin}/queue/`;
  rollPicker ??= new Promise((ok) => {
    const s = el("script", { src: `${base}static/rollpick.js` });
    s.onload = () => ok(window.pfRolls); s.onerror = () => { rollPicker = null; ok(null); };
    document.head.append(el("link", { rel: "stylesheet", href: `${base}static/rollpick.css` }), s);
  });
  sec.file = f;
  rollPicker.then((pick) => {
    if (!pick || sec.file !== f) return;
    let last = Promise.resolve();                              // one after the other, so the newest choice is the one that stays
    sec.at = pick(sec, { base, saved: (rolls) => {
      last = last.then(() => api(`${base}api/pq/rolls`, { method: "PUT", body: JSON.stringify({ pasted: f.pc_path, rolls }) }))
        .then(() => toast("Saved for this model"), () => toast("Couldn't save that. Try again."));
    } });
    sec.at.load(f.pc_path);
  });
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
  } else if (!onSelect) {                    // in a model's own popup there's one button for all its files, above them
    acts.append(el("button", { type: "button", class: "btn sm copy-folder", text: "Copy folder path", onclick: () => copyFolder(f) }));
  }
  if (canQueue() && f.status !== "missing" && ["3mf", "stl", "obj"].includes(f.ext)) {
    acts.append(el("button", { type: "button", class: "btn sm", title: "Add to PrintQueue", text: "+ Queue", onclick: () => toQueue(f) }));
  }
  if (canConvert(f)) acts.append(el("button", { type: "button", class: "btn sm", title: "Open in PrintConvert", text: "Convert", onclick: () => toConvert(f) }));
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
    if (has) img.src = list[i].src || `api/thumbs/${list[i].thumb}`;
    const multi = list.length > 1;
    prev.hidden = next.hidden = label.hidden = !multi;
    const it = list[i] || {};
    const what = it.kind === "photo" ? `Photo ${it.n}` : it.kind === "render" ? "Preview"
      : it.kind === "part" ? "Part" : it.kind === "picture" ? "Picture" : `Plate ${it.n}`;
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
  box.set = (images, at = 0) => { list = images || []; i = Math.min(at, Math.max(0, list.length - 1)); show(); };
  box.items = () => list;
  box.index = () => i;
  if (opts.zoom) {          // click the picture: full-size view
    img.classList.add("zoomable");
    img.addEventListener("click", (e) => { if (!box.dataset.swiped && list.length) { e.stopPropagation(); lightbox(list, i); } });
  }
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
// the name from the files, unless it's junk (download ids, "untitled") and the AI gave a better one
function displayTitle(g) {
  const t = g.title || "";
  const real = t.split(/\s+/).filter((w) => /[a-z]{3,}/i.test(w) && !/^(untitled|model|print|final|new|test|copy|part|file)$/i.test(w));
  return g.ai && g.ai.title && real.length < 2 ? g.ai.title : t;
}
const byDate = () => !!$("q").value.trim() && ["new", "old"].includes($("qsort").value);   // then the card says its date
// "Just tagged by AI": the card says when, and shows the tags, to judge them at a glance
const justTagged = () => !$("q").value.trim() && VIEW === "models" && $("sort").value === "tagged";
const fmtWhen = (t) => new Date(t * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
function card(g) {
  const kind = g.files.some((f) => f.ext === "3mf") ? "3mf" : "other";
  const a = g.ai || {};
  // the whole card opens on a click; for the keyboard and screen readers its title is the button (a card that
  // was itself a button held other buttons, the picture arrows, which screen readers can't reach)
  const c = el("article", { class: "card", "data-kind": kind, onclick: () => showModel(g) },
    (() => { const v = viewer("cover", { lazy: true }); v.set(cardImages(g)); return v; })(),
    el("div", { class: "card-name" },
      el("h3", { title: displayTitle(g) !== g.title ? `From the files: ${g.title}` : null },
        el("button", { type: "button", class: "card-link", text: displayTitle(g), "aria-description": "show files" })),
      a.creator || g.designer ? el("p", { class: "by", text: `by ${a.creator || g.designer}` }) : null,
      a.description ? el("p", { class: "desc", text: a.description, title: a.description }) : null,
      el("p", { class: "where", title: folderText(g), text: folderText(g) }),
      g.families.length ? el("div", { class: "chips" }, g.families.map((f) => famBadge(f))) : null,
      el("p", { class: "count", text: [fileCount(g), ...(byDate() ? dateText(g.newest) : [])].join(" · ") }),
      justTagged() && a.at ? el("div", { class: "tagged" }, el("p", {}, "Holiday: ", el("b", { text: a.holidays.join(", ") || "none" })),
        el("p", { text: `Tags: ${a.tags.filter((t) => !a.holidays.includes(t)).join(", ")}` }), el("p", { text: `Tagged ${fmtWhen(a.at)}` })) : null,
      g.matched && g.matched.length ? el("p", { class: "matched", title: "Found through its tags" },
        "matched: ", el("i", { text: g.matched.join(", ") })) : null));
  return c;
}

// ---------- model sheet (the files of one model) ----------
function aiFacts(a) {
  // small facts line: kind · part of · creator · flags
  if (!a || !a.model) return null;
  const bits = [];
  if (a.category) bits.push(el("span", { class: "chip", text: cap(a.category) }));
  if (a.is_part) bits.push(el("span", { class: "chip", text: a.part_of ? `Part of: ${a.part_of}` : "Part of a model" }));
  if (a.creator) bits.push(el("span", { class: "chip", text: `by ${a.creator}` }));
  if (a.unclear) bits.push(el("span", { class: "chip warn", text: "Unclear to the AI" }));
  if (a.mature) bits.push(el("span", { class: "chip warn", text: "Mature" }));
  return bits.length ? el("div", { class: "chips facts" }, bits) : null;
}
// ---------- full-size pictures ----------
function lightbox(list, start = 0) {
  const d = $("lightbox");
  let i = start;
  const img = d.querySelector("img"), label = d.querySelector(".lb-label");
  const show = () => {
    const it = list[i];
    img.src = it.full || it.src || `api/thumbs/${it.thumb}`;
    label.textContent = `${it.name || (it.kind === "photo" ? `Photo ${it.n}` : it.kind === "render" ? "Preview" : `Plate ${it.n}`)}${list.length > 1 ? ` · ${i + 1}/${list.length}` : ""}`;
    for (const b of d.querySelectorAll(".lb-nav")) b.hidden = list.length < 2;
  };
  d.onkeydown = (e) => {
    if (e.key === "ArrowLeft") { i = (i - 1 + list.length) % list.length; show(); }
    if (e.key === "ArrowRight") { i = (i + 1) % list.length; show(); }
  };
  d.querySelector(".lb-prev").onclick = () => { i = (i - 1 + list.length) % list.length; show(); };
  d.querySelector(".lb-next").onclick = () => { i = (i + 1) % list.length; show(); };
  d.querySelector(".lb-close").onclick = () => d.close();
  d.onclick = (e) => { if (e.target === d) d.close(); };
  show();
  d.showModal();
}

// ---------- files that come with a model (pictures, PDFs, readmes, videos in its folder) ----------
async function loadCompanions(g) {
  const f = g.files[0];
  if (!f) return [];
  try { return (await api(`api/files/${f.id}/companions`)).items; } catch { return []; }
}
const compUrl = (it, view = "file") => `api/companion?${new URLSearchParams({ path: it.path, view })}`;
function companionPictures(items) {
  return items.filter((it) => it.kind === "image").map((it) => ({ kind: "picture", name: it.name, src: compUrl(it, "thumb"), full: compUrl(it) }));
}
function companionsSection(items, onPicture) {
  if (!items.length) return null;
  const pics = items.filter((it) => it.kind === "image");
  const docs = items.filter((it) => it.kind !== "image");
  const icon = { pdf: "PDF", text: "TXT", video: "VID" };
  const rows = docs.map((it) => {
    const extra = el("div", { class: "comp-extra", hidden: true });
    let open = false;
    const toggle = async () => {
      open = !open; extra.hidden = !open; btn.textContent = open ? "Hide" : it.kind === "video" ? "Play" : "Show";
      if (open && !extra.childNodes.length) {
        if (it.kind === "text") {
          try { const r = await api(compUrl(it, "text")); extra.append(el("pre", { class: "comp-text", text: r.text })); }
          catch (e) { extra.append(el("p", { class: "muted small", text: e.message })); }
        } else if (it.kind === "video") {
          extra.append(el("video", { src: compUrl(it), controls: true, preload: "metadata", class: "comp-video" }));
        }
      }
      if (!open) for (const v of extra.querySelectorAll("video")) v.pause();
    };
    const btn = it.kind === "pdf"
      ? el("a", { class: "btn sm", href: compUrl(it), target: "_blank", rel: "noopener", text: "Open" })
      : el("button", { type: "button", class: "btn sm", text: it.kind === "video" ? "Play" : "Show", onclick: toggle });
    return el("li", { class: "comp-row" },
      el("div", { class: "comp-line" },
        el("span", { class: `ext e${it.kind}`, text: icon[it.kind] }),
        el("span", { class: "comp-name", text: it.name, title: it.name }),
        el("span", { class: "muted small", text: fmtSize(it.size) }), btn),
      extra);
  });
  return el("section", { class: "sec companions" },
    el("h3", { text: "With this model" }),
    pics.length ? el("div", { class: "comp-pics" }, pics.map((it, k) => el("button", { type: "button", class: "comp-pic", title: it.name,
      onclick: () => onPicture(k) }, el("img", { src: compUrl(it, "thumb"), alt: it.name, loading: "lazy" })))) : null,
    rows.length ? el("ul", { class: "comp-list" }, rows) : null);
}

// ---------- inside a ZIP ----------
async function zipSection(f, onModel) {
  let r;
  try { r = await api(`api/files/${f.id}/zip`); } catch (e) { return { el: el("section", { class: "sec" }, el("p", { class: "muted small", text: e.message })) }; }
  const url = (m, view = "file") => `api/files/${f.id}/zip/file?${new URLSearchParams({ name: m.name, view })}`;
  const models = r.members.filter((m) => m.kind === "model");
  const pics = r.members.filter((m) => m.kind === "image");
  const rest = r.members.filter((m) => m.kind !== "model" && m.kind !== "image");
  const badge = (m) => el("span", { class: `ext e${m.ext}`, text: (m.ext || "?").toUpperCase().slice(0, 4) });
  const short = (n) => n.split("/").pop();
  // Long names break after _ - and /, not in the middle of a word
  const breaks = (n) => n.split(/(?<=[_\-/])/).flatMap((t) => [t, el("wbr")]);
  const folderOf = (n) => n.includes("/") ? n.slice(0, n.lastIndexOf("/")) : "";
  let picked = null;
  const modelRows = models.map((m) => {
    const li = el("li", { class: "comp-row zip-model" },
      el("div", { class: "comp-line" }, badge(m),
        el("span", { class: "comp-name", title: m.name }, breaks(short(m.name)), folderOf(m.name) ? el("span", { class: "muted small", text: `  ${folderOf(m.name)}` }) : null),
        el("span", { class: "muted small", text: fmtSize(m.size) }),
        el("button", { type: "button", class: "btn sm", text: "3D", title: "Show this model in 3D",
          onclick: () => { mark(li); onModel(m.name, true); } }),
        el("a", { class: "btn sm ghost", href: url(m, "download"), text: "Download", title: "Save this file from the ZIP" })));
    return li;
  });
  const mark = (li) => { if (picked) picked.classList.remove("selected"); picked = li; li.classList.add("selected"); };
  if (modelRows[0]) mark(modelRows[0]);
  const lbList = pics.map((m) => ({ kind: "picture", name: short(m.name), src: url(m, "thumb"), full: url(m) }));
  const restRows = rest.map((m) => {
    const extra = el("div", { class: "comp-extra", hidden: true });
    let open = false;
    const btn = m.kind === "pdf" ? el("a", { class: "btn sm", href: url(m), target: "_blank", rel: "noopener", text: "Open" })
      : m.kind === "text" ? el("button", { type: "button", class: "btn sm", text: "Show", onclick: async () => {
          open = !open; extra.hidden = !open; btn.textContent = open ? "Hide" : "Show";
          if (open && !extra.childNodes.length) {
            try { const t = await api(url(m, "text")); extra.append(el("pre", { class: "comp-text", text: t.text })); }
            catch (e) { extra.append(el("p", { class: "muted small", text: e.message })); }
          }
        } })
      : el("a", { class: "btn sm ghost", href: url(m, "download"), text: "Download" });
    return el("li", { class: "comp-row" }, el("div", { class: "comp-line" }, badge(m),
      el("span", { class: "comp-name", title: m.name }, breaks(m.name)), el("span", { class: "muted small", text: fmtSize(m.size) }), btn), extra);
  });
  const sec = el("section", { class: "sec zip-inside" },
    el("h3", { text: `Inside this ZIP · ${r.members.length} file${r.members.length === 1 ? "" : "s"}` }),
    models.length ? el("ul", { class: "comp-list" }, modelRows) : el("p", { class: "muted small", text: "No 3D models inside." }),
    pics.length ? el("div", { class: "comp-pics" }, pics.map((m, k) => el("button", { type: "button", class: "comp-pic", title: m.name,
      onclick: () => lightbox(lbList, k) }, el("img", { src: url(m, "thumb"), alt: short(m.name), loading: "lazy" })))) : null,
    restRows.length ? el("ul", { class: "comp-list" }, restRows) : null,
    !r.indexed ? el("p", { class: "muted small", text: "Still reading this ZIP in the background: its picture and search words come shortly." }) : null);
  return { el: sec, firstModel: models[0] ? models[0].name : null };
}

// ---------- 3D view (one WebGL viewer, reused; three.js loads on first use) ----------
const VIEW3D_EXTS = ["stl", "obj", "3mf"];
let V3 = null;
async function viewer3d() {
  if (V3) return V3;
  const mod = await import(`./viewer3d.js?v=${encodeURIComponent(document.documentElement.dataset.v || "")}`);
  const box = el("div", { class: "v3d-canvas" });
  V3 = { box, api: mod.create(box) };
  $("modelDlg").addEventListener("close", () => { V3.api.stop(); V3.api.clear(); });
  return V3;
}
const fmtTime = (s) => { const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? `${h}h ${m}m` : `${m}m`; };
const want3d = () => { try { return localStorage.getItem("pl.view3d") === "1"; } catch { return false; } };
function make3dPanel() {
  // wrapper for the shared canvas + this panel's own controls
  const status = el("div", { class: "v3d-status" });
  const plates = el("div", { class: "v3d-plates" });
  const wireBtn = el("button", { type: "button", class: "v3d-btn", text: "Wire", title: "Show the triangles", "aria-pressed": "false" });
  const fullBtn = el("button", { type: "button", class: "v3d-btn", text: "⤢", title: "Bigger view", "aria-label": "Bigger view" });
  const smoothBtn = el("button", { type: "button", class: "v3d-btn", text: "Smooth", title: "Smooth shading (off = flat facets)", "aria-pressed": "false" });
  const viewBtn = (name, label) => el("button", { type: "button", class: "v3d-btn", text: label, title: `${label} view`,
    onclick: () => V3 && V3.api.view(name) });
  const bar = el("div", { class: "v3d-bar" }, viewBtn("iso", "3/4"), viewBtn("front", "Front"), viewBtn("right", "Side"),
    viewBtn("top", "Top"), smoothBtn, wireBtn, fullBtn);
  const wrap = el("div", { class: "cover big v3d" }, plates, bar, status);
  const info = el("div", { class: "v3d-info" });
  let wire = false, ctl = null, file = null, member = null;
  wireBtn.addEventListener("click", () => { wire = !wire; wireBtn.setAttribute("aria-pressed", String(wire)); V3 && V3.api.wireframe(wire); });
  smoothBtn.addEventListener("click", () => { if (!V3) return; V3.api.setSmooth(!V3.api.isSmooth()); smoothBtn.setAttribute("aria-pressed", String(V3.api.isSmooth())); });
  fullBtn.addEventListener("click", () => { wrap.classList.toggle("full"); V3 && V3.api.resize(); });
  wrap.addEventListener("keydown", (e) => { if (e.key === "Escape" && wrap.classList.contains("full")) { e.stopPropagation(); e.preventDefault(); wrap.classList.remove("full"); } });
  const say = (text, bad = false) => { status.hidden = !text; status.textContent = text || ""; status.classList.toggle("bad", bad); };
  async function load(f, plate, mem = null) {
    if (V3 && (f !== file || mem !== member)) V3.api.clear();      // the viewer is shared: never the last model while this one loads
    file = f; member = mem;
    if (ctl) ctl.abort();
    ctl = new AbortController();
    const mine = ctl;
    say("Preparing the 3D view… (big files take a few seconds the first time)");
    info.replaceChildren();
    let v;
    try { v = await viewer3d(); } catch (e) { say(`The 3D viewer couldn't start: ${e.message}`, true); return; }
    if (v.box.parentNode !== wrap) wrap.prepend(v.box);
    v.api.wireframe(wire);
    v.api.start();
    try {
      const base = mem ? `api/files/${f.id}/zip/mesh?${new URLSearchParams({ name: mem })}` : `api/files/${f.id}/mesh`;
      const h = await v.api.load(`${base}${plate ? `${mem ? "&" : "?"}plate=${plate}` : ""}`, mine.signal);
      if (mine !== ctl) return;
      say("");
      smoothBtn.setAttribute("aria-pressed", String(v.api.isSmooth()));
      plates.replaceChildren(...(h.plates.length > 1 ? h.plates.map((p) => el("button", {
        type: "button", class: "v3d-btn" + (p.n === h.plate ? " on" : ""), text: p.name || `Plate ${p.n}`,
        onclick: () => load(file, p.n, member) })) : []));
      const [w, d, ht] = h.size.map((x) => (Math.round(x * 10) / 10).toString());
      const facts = [`${w} × ${d} × ${ht} mm`, `${h.volume_cm3} cm³`, `≈ ${Math.round(h.solid_pla_g)} g if printed solid in PLA`];
      if (h.sliced && (h.sliced.weight_g || h.sliced.time_s)) facts.push(`slicer: ${[h.sliced.weight_g && `${h.sliced.weight_g} g`, h.sliced.time_s && fmtTime(h.sliced.time_s)].filter(Boolean).join(", ")}`);
      info.replaceChildren(...[
        el("p", { text: facts.join(" · ") }),
        h.groups.length > 1 ? el("div", { class: "chips" }, h.groups.map((g) => el("span", { class: "chip" },
          el("span", { class: "dot", style: { background: g.color } }), g.filament ? `Filament ${g.filament}` : "Unassigned"))) : null,
        h.original_tris > h.tris ? el("p", { class: "muted small", text: `Simplified for viewing: ${(h.original_tris / 1e6).toFixed(1)}M → ${(h.tris / 1e6).toFixed(1)}M triangles. Sizes and volume are from the full model.` }) : null].filter(Boolean));
    } catch (e) {
      if (e.name === "AbortError") return;
      say(e.message || "Couldn't show this model in 3D", true);
      if (V3) V3.api.clear();
    }
  }
  return { wrap, info, load, stop: () => { if (ctl) ctl.abort(); } };
}
function showModel(g) {
  $("modelTitle").textContent = displayTitle(g);
  const where = el("p", { class: "where", text: folderText(g) });
  const searchFolder = el("button", { type: "button", class: "btn sm ghost", text: "Search this folder",
    onclick: () => { $("modelDlg").close(); everywhere = true; $("q").value = g.folder.split("/").pop() || ""; runSearch(); } });
  const v = viewer("cover big", { zoom: true });
  const p3 = make3dPanel();
  let compPics = [];
  const picBtn = el("button", { type: "button", text: "Pictures" });
  const d3Btn = el("button", { type: "button", text: "3D" });
  const modeSeg = el("div", { class: "seg mode-seg", role: "group", "aria-label": "Pictures or 3D view" }, picBtn, d3Btn);
  let selected = null, cur = null, mode3d = want3d(), curMember = null, zipSec = null;
  const applyMode = () => {
    const isZip = cur && cur.ext === "zip";
    const can = cur && cur.status !== "missing" && (isZip ? !!curMember : VIEW3D_EXTS.includes(cur.ext));
    const on = mode3d && can;
    d3Btn.disabled = !can;
    d3Btn.title = can ? "Turn it around, zoom, measure" : isZip ? "Pick a model inside the ZIP" : "No 3D view for this kind of file";
    picBtn.setAttribute("aria-pressed", String(!on)); d3Btn.setAttribute("aria-pressed", String(on));
    v.hidden = on; p3.wrap.hidden = !on; p3.info.hidden = !on;
    pictureOf.textContent = cur ? (isZip && on && curMember ? `${cur.name} › ${curMember}` : cur.name) : "";
    if (on) p3.load(cur, null, isZip ? curMember : null); else { p3.stop(); if (V3) V3.api.stop(); }
  };
  const setMode = (on) => { mode3d = on; try { localStorage.setItem("pl.view3d", on ? "1" : "0"); } catch {} applyMode(); };
  picBtn.addEventListener("click", () => setMode(false));
  d3Btn.addEventListener("click", () => setMode(true));
  const select = (f, li) => {
    if (selected) selected.classList.remove("selected");
    selected = li; li.classList.add("selected");
    cur = f;
    rollsFor(rollSec, f);
    curMember = null;
    v.set([...plateImages(f), ...compPics]);
    pictureOf.textContent = f.name;
    if (zipSec) { zipSec.remove(); zipSec = null; }
    if (f.ext === "zip" && f.status !== "missing") {
      zipSection(f, (name, show3d) => { curMember = name; if (show3d) setMode(true); else applyMode(); }).then((sec) => {
        if (cur !== f || !sec) return;
        zipSec = sec.el;
        if (sec.firstModel && !curMember) curMember = sec.firstModel;
        $("modelBody").children[0].after(zipSec);
        applyMode();
      });
    }
    applyMode();
  };
  const pictureOf = el("p", { class: "picture-of" }), rollSec = el("section", { class: "sec rp" });
  const rows = g.files.map((f) => fileRow(f, select));
  $("modelBody").replaceChildren(
    el("div", { class: "sec" }, modeSeg, v, p3.wrap, p3.info, pictureOf, tagsBlock(g, { editable: true }), aiFacts(g.ai)),
    el("div", { class: "sec" },
      where,
      g.families.length ? el("div", { class: "chips" }, g.families.map((f) => famBadge(f))) : null,
      el("div", { class: "row-actions" },
        el("button", { type: "button", class: "btn sm open-folder", text: "Open folder", onclick: () => { $("modelDlg").close(); openFolder(g.root + (g.folder ? `/${g.folder}` : "")); } }),
        el("button", { type: "button", class: "btn sm copy-folder", text: "Copy folder path", onclick: () => copyText(folderText(g), "Folder path copied") }),
        searchFolder)),
    rollSec,
    el("section", { class: "sec" },
      el("h3", { text: `${g.files.length} file${g.files.length > 1 ? "s" : ""}` }),
      el("ul", { class: "files" }, rows)));
  const first = g.files.indexOf(defaultFile(g));
  select(g.files[first], rows[first]);
  $("modelDlg").showModal();
  const token = (showModel.token = (showModel.token || 0) + 1);
  loadCompanions(g).then((items) => {
    if (token !== showModel.token || !items.length) return;
    compPics = companionPictures(items);
    const at = v.index();
    v.set([...plateImages(cur), ...compPics], at);
    const sec = companionsSection(items, (k) => {
      if (mode3d) setMode(false);
      v.set([...plateImages(cur), ...compPics], plateImages(cur).length + k);
      v.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
    if (sec) $("modelBody").append(sec);
  });
}
// ---------- AI tags (description + tag chips; one row until "+N more") ----------
function searchFor(text) {
  for (const d of document.querySelectorAll("dialog[open]")) d.close();
  $("q").value = text;
  if (VIEW !== "models") setView("models", { keepSearch: true });
  runSearch();
}
function tagsBlock(g, { editable = false } = {}) {
  const wrap = el("div", { class: "ai-tags" });
  let expanded = false, adding = false;
  async function edit(add, remove) {
    try {
      const r = await api("api/tags", { method: "PUT", body: JSON.stringify({ file_ids: g.files.map((f) => f.id), add, remove }) });
      g.ai = r.ai;
      render();
    } catch (e) { toast(e.message); }
  }
  function collapse(chips) {
    // keep one row; replace whatever doesn't fit with "+N more"
    const kids = [...chips.children].filter((c) => c.classList.contains("tag"));
    if (!kids.length) return;
    const top = kids[0].offsetTop;
    let hidden = kids.filter((c) => c.offsetTop > top);
    if (!hidden.length) { chips.classList.remove("collapsed"); return; }
    const more = el("button", { type: "button", class: "chip more-tags", onclick: () => { expanded = true; render(); } });
    chips.insertBefore(more, kids[kids.length - hidden.length]);
    for (const h of hidden) h.hidden = true;
    let shown = kids.filter((c) => !c.hidden);
    more.textContent = `+${hidden.length} more`;
    while (more.offsetTop > top && shown.length > 1) {
      const last = shown.pop(); last.hidden = true; hidden.push(last);
      more.textContent = `+${hidden.length} more`;
    }
  }
  function render() {
    const a = g.ai;
    const mine = new Set(a ? a.mine : []);
    const chips = el("div", { class: "chips tags" + (expanded ? "" : " collapsed") });
    for (const t of a ? a.tags : []) {
      chips.append(el("span", { class: "chip tag" + (mine.has(t) ? " mine" : ""), title: `Search for “${t}”`,
        onclick: () => searchFor(t) }, t,
        editable ? el("button", { type: "button", class: "tag-x", "aria-label": `Remove tag ${t}`, title: "Remove this tag", text: "×",
          onclick: (e) => { e.stopPropagation(); edit([], [t]); } }) : null));
    }
    if (editable) {
      if (adding) {
        const inp = el("input", { class: "add-tag-input", placeholder: "new tag, Enter", "aria-label": "New tag",
          onkeydown: (e) => {
            if (e.key === "Enter") { e.preventDefault(); const v = inp.value.trim(); adding = false; if (v) edit(v.split(",").map((x) => x.trim()).filter(Boolean), []); else render(); }
            if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); adding = false; render(); }
          } });
        chips.append(inp);
        setTimeout(() => inp.focus(), 0);
      } else {
        chips.append(el("button", { type: "button", class: "chip add-tag", text: "+ tag", title: "Add your own tag",
          onclick: () => { adding = true; expanded = true; render(); } }));
      }
    }
    wrap.replaceChildren(...[a && a.description ? el("p", { class: "ai-desc", text: a.description }) : null,
      (a && a.tags.length) || editable ? chips : null].filter(Boolean));
    if (!expanded) requestAnimationFrame(() => collapse(chips));
  }
  render();
  return wrap;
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

// With a folder open, the search box searches that folder and every folder below it
let inside = false;          // that folder shows every file in it and below it, instead of its folders
let everywhere = false;      // "Search everything" was pressed, or the search came from somewhere else
const scope = () => (VIEW === "folders" && folderPath && !everywhere ? folderPath : "");
const scopeName = () => scope().replace(/\/+$/, "").split("/").pop();
function searchHint() {
  $("q").placeholder = scope() ? `Search in ${scopeName()} and its folders…` : "Search: part of a name, a designer, a folder…";
}

async function runSearch() {
  const q = $("q").value.trim();
  if (!q) everywhere = false;
  const all = !q && inside && !!scope(), under = q || all ? scope() : "";
  const family = $("family").value, ext = $("ext").value, sort = $("sort").value, kind = $("kind").value, designer = $("designer").value, qsort = $("qsort").value;
  const key = JSON.stringify([q, family, ext, sort, qsort, kind, designer, under]);
  lastQuery = key;
  const on = [family, ext, kind, designer].filter(Boolean).length;
  $("moreDot").hidden = !on;
  $("phMore").setAttribute("aria-label", on ? `View and filter (${on} filter${on === 1 ? "" : "s"} on)` : "View and filter");
  if (!q && VIEW !== "models" && !all) { refresh(); return; }
  $("order").hidden = true;
  $("sort").hidden = !!q; $("qsort").hidden = !q;   // search results have their own order
  $("results").hidden = false; $("tree").hidden = true; $("dupes").hidden = true; $("crumbs").hidden = !under;
  for (const id of ["family", "ext", "kind", "designer"]) $(id).hidden = false;
  urlState();
  const url = q ? `api/search?${new URLSearchParams({ q, family, ext, kind, designer, under, sort: qsort })}`
                : `api/browse?${new URLSearchParams({ sort, family, ext, kind, designer, under })}`;
  try {
    const r = await api(`${url}&offset=0&limit=${PAGE}`);
    if (under && $("crumbs").dataset.path !== under) drawCrumbs(await api(`api/tree?${new URLSearchParams({ path: under })}`));
    if (lastQuery !== key) return;
    page = { key, url, offset: r.groups.length, total: r.total_groups || 0, loading: false };
    $("results").replaceChildren(...r.groups.map(card));
    $("empty").hidden = r.groups.length > 0;
    if (q) {
      $("emptyTitle").textContent = under ? `Nothing in ${scopeName()} matches “${q}”` : `Nothing matches “${q}”`;
      $("emptyText").textContent = "Try part of a word, or check the printer and type filters.";
    } else if (sort === "tagged" && !(family || ext || kind || designer)) {
      $("emptyTitle").textContent = "Nothing tagged yet";
      $("emptyText").textContent = "Settings, AI tags, Tag 50.";
    } else if (family || ext || kind || designer) {
      $("emptyTitle").textContent = "No models match these filters";
      $("emptyText").textContent = "Try All printers / All types / All kinds / All designers.";
    } else {
      $("emptyTitle").textContent = "Nothing cataloged yet";
      $("emptyText").textContent = EMPTY_HOW;
    }
    $("summary").replaceChildren(...(r.groups.length ? summaryFor(r, q) : []), ...(all ? [r.groups.length ? ` in ${scopeName()} and its folders ` : "",
      el("button", { type: "button", class: "btn sm", id: "showFolders", text: "Show folders", onclick: () => { inside = false; refresh(); } })] : under ? [r.groups.length ? ` in ${scopeName()} and its folders ` : "",
      el("button", { type: "button", class: "btn sm", id: "searchAll", text: "Search everything", onclick: () => { everywhere = true; runSearch(); } })] : []));
    updateMore();
  } catch (e) { toast(e.message); }
}

// Settings > AI tags > See what it tagged. Inside PrintFloor the settings are a page of their own, so it opens the app: #/tagged
function seeTagged() {
  if (SET) {
    // PrintFloor's own function, called by PrintFloor: this page is gone as soon as its settings close, and what it still had to do with it
    try { window.top.setTimeout(window.top.pfShell.open, 0, location.pathname.split("/")[1], "#/tagged"); } catch (_) { /* not inside PrintFloor */ }
    return;
  }
  document.querySelectorAll("dialog[open]").forEach((d) => d.close());
  for (const id of ["q", "family", "ext", "kind", "designer"]) $(id).value = "";
  $("sort").value = "tagged";
  setView("models");
}
// PrintFloor's search sends you to one model: #/model/12?q=owl
async function modelFromLink() {
  if (location.hash === "#/tagged") {
    history.replaceState(null, "", location.pathname + location.search);
    window.dispatchEvent(new HashChangeEvent("hashchange"));
    seeTagged();
    return;
  }
  const m = /^#\/model\/(\d+)(?:\?(.*))?$/.exec(location.hash);
  if (!m) return;
  const q = new URLSearchParams(m[2] || "").get("q") || "";
  history.replaceState(null, "", location.pathname + location.search);
  window.dispatchEvent(new HashChangeEvent("hashchange"));       // PrintFloor's address follows
  document.querySelectorAll("dialog[open]").forEach((d) => d.close());
  try {
    const r = await api(`api/search?${new URLSearchParams({ q })}`);
    const g = r.groups.find((x) => x.files.some((f) => f.id === Number(m[1])));
    if (g) showModel(g); else showFile(Number(m[1]));
  } catch (e) { toast(e.message); }
}

// ---------- file detail ----------
async function showFile(id) {
  let f;
  try { f = await api(`api/files/${id}`); } catch (e) { toast(e.message); return; }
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
  add("Designer", f.designer || (f.ai && f.ai.creator ? `${f.ai.creator} (from the folder, by AI)` : null) ||
    (f.designer_id ? `MakerWorld user ${f.designer_id}` : null));
  if (f.ai && f.ai.title) add("AI title", f.ai.title);
  add("Saved by", f.application ? `${f.application} (as recorded in the file)` : null);
  add("Size", fmtSize(f.size));
  add("Modified", fmtDate(f.mtime));
  add("Status", f.status === "ok" ? f.error : f.status + (f.error ? `: ${f.error}` : ""));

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
  if (canConvert(f)) acts.prepend(el("button", { type: "button", class: "btn", text: "Convert", onclick: () => toConvert(f) }));
  if (canQueue() && f.status !== "missing" && ["3mf", "stl", "obj"].includes(f.ext)) {
    acts.prepend(el("button", { type: "button", class: "btn", text: "Add to PrintQueue", onclick: () => toQueue(f) }));
  }
  acts.append(el("button", { type: "button", class: "btn copy-folder", text: "Copy folder path", onclick: () => copyFolder(f) }));
  acts.append(el("a", { class: "btn", href: `api/files/${f.id}/download`, download: f.name, text: "Download" }));

  const body = [];
  if (plateImages(f).length) { const v = viewer("cover big"); v.set(plateImages(f)); body.push(el("div", { class: "sec" }, v)); }
  if (f.ai) body.push(el("div", { class: "sec" }, tagsBlock({ ai: f.ai, files: [f] }), aiFacts(f.ai),
    f.ai.model_name ? el("p", { class: "ai-by", text: `Description and tags by ${f.ai.model_name}${f.ai.mine.length ? " · dashed tags added by you" : ""}` }) : null));
  const rollSec = el("section", { class: "sec rp" });
  body.push(acts, rollSec, dl);
  rollsFor(rollSec, f);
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
    const s = await api("api/status");
    const p = s.progress || {};
    const btn = $("statusBtn");
    const total = Object.values(s.counts).reduce((a, b) => a + b, 0) - (s.counts.missing || 0);
    btn.classList.remove("off");
    btn.title = `PrintLibrary v${s.version}: scan status`;
    if (p.running) {
      $("statusText").textContent = `Scanning… ${p.seen.toLocaleString()} found, ${(p.added + p.changed).toLocaleString()} read`;
      btn.classList.add("busy");
    } else if (s.ai && s.ai.running) {
      $("statusText").textContent = `Tagging… ${(s.ai.done || 0).toLocaleString()} / ${(s.ai.total || 0).toLocaleString()}`;
      btn.classList.add("busy");
    } else {
      const last = s.scans[0];
      $("statusText").textContent = `${total.toLocaleString()} files${last && last.finished ? " · scanned " + fmtAgo(last.finished) : ""} · v${s.version}`;
      btn.classList.remove("busy");
    }
    renderScanInfo(s);
    if ($("settings").open && (s.ai.running || window.__aiWasRunning)) refreshAi();
    window.__aiWasRunning = !!s.ai.running;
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

// ---------- AI settings ----------
const money = (x) => x < 0.01 && x > 0 ? "<$0.01" : "$" + x.toFixed(2);
let AI = null;
function aiSay(text, bad = false, live = false) {
  const m = $("aiMsg");
  m.hidden = !text; m.textContent = text || ""; m.classList.toggle("bad", bad);
  m.dataset.live = live ? "1" : "";   // live: follows the run's progress until it ends
}
async function refreshAi() {
  let a;
  try { a = await api("api/ai"); } catch (e) { $("aiInfo").textContent = e.message; return; }
  AI = a;
  if ($("aiMsg").dataset.live) {
    const q = a.progress || {};
    if (q.running) aiSay(`${q.label === "compare" ? "Comparing with" : "Tagging with"} ${q.model_name}: ${q.done} / ${q.total}…`, false, true);
    else if (q.status === "failed" || (q.errors && q.errors === q.total)) aiSay(`${q.model_name} run failed: ${q.message || "no reason given"}`, true);
    else aiSay(q.label === "compare" ? "Done: press Show comparison." : `Done: ${q.done} pictures tagged.`);
  }
  const name = (id) => (a.models.find((m) => m.id === id) || { name: id }).name;
  const p = a.progress || {};
  const parts = [];
  const spent = Object.values(a.spent).reduce((x, y) => x + y, 0);
  parts.push(el("p", {}, `${a.tagged.toLocaleString()} picture${a.tagged === 1 ? "" : "s"} tagged by ${name(a.model)} · `,
    el("b", { text: a.pending.toLocaleString() }), ` to go (about ${money(a.estimate[a.model] || 0)})`,
    a.redo ? `. ${a.redo === a.pending ? "All" : a.redo.toLocaleString()} of those have older tags, which stay until they're redone with Tag everything` : "",
    a.failed ? ` · ${a.failed} couldn't be tagged` : "", spent ? ` · spent so far ${money(spent)}` : ""));
  if (p.running) {
    parts.push(el("p", {}, el("b", { text: `${p.label === "compare" ? "Comparing" : "Tagging"} with ${p.model_name}: ` }),
      `${p.done.toLocaleString()} / ${p.total.toLocaleString()}`, p.errors ? ` · ${p.errors} problems` : "", ` · ${money(p.cost || 0)}`));
  } else if (p.status) {
    parts.push(el("p", { text: `Last run (${p.model_name}): ${p.status}, ${p.done} of ${p.total} pictures, ${money(p.cost || 0)}${p.errors ? `, ${p.errors} problems` : ""}.` }));
  }
  if (p.message && (p.status === "failed" || p.errors)) parts.push(el("p", { class: "cur", text: p.message }));
  if (!a.key_set) parts.push(el("p", { class: "cur", text: "Add an API key above to start." }));
  $("aiInfo").replaceChildren(...parts);
  for (const id of ["aiRun50", "aiRunAll"]) $(id).disabled = !a.key_set || !!p.running;
  $("aiStop").disabled = !p.running;
  $("aiSee").disabled = !a.tagged && !a.redo;
  const base = name($("aiModel").value || a.model);
  $("aiCmpBase").textContent = base; $("aiCmpBase2").textContent = base;
  const canCmp = a.key_set && !p.running && a.tagged > 0 && ($("aiModel").value || a.model) === a.model;
  $("aiCmp").disabled = !canCmp;
  const note = !a.key_set ? "" : ($("aiModel").value && $("aiModel").value !== a.model) ? "Save first: the AI model above changed."
    : !a.tagged ? `Nothing to compare yet: tag some pictures with ${base} first (Tag 50).`
    : p.running ? "Wait for the current run to finish." : "";
  $("aiCmpNote").hidden = !note; $("aiCmpNote").textContent = note;
}
// the "compare with" list: every model except the one tagging; keeps your pick when the list is rebuilt
function fillCmpModels(base) {
  const keep = $("aiCmpModel").value;
  const opts = (SETTINGS.ai_models || []).filter((m) => m.id !== base);
  $("aiCmpModel").replaceChildren(...opts.map((m) => el("option", { value: m.id, text: m.name })));
  if (opts.some((m) => m.id === keep)) $("aiCmpModel").value = keep;
}
function fillAiSettings() {
  const models = SETTINGS.ai_models || [];
  const opt = (m) => el("option", { value: m.id, text: `${m.name} ($${m.in} / $${m.out} per M tokens)` });
  $("aiModel").replaceChildren(...models.map(opt));
  $("aiModel").value = SETTINGS.ai_model;
  fillCmpModels(SETTINGS.ai_model);
  $("aiAuto").checked = !!SETTINGS.ai_auto;
  $("hideMature").checked = !!SETTINGS.hide_mature;
  $("aliases").value = (SETTINGS.search_aliases || []).map(([a, b]) => `${a} = ${b}`).join("\n");
  $("aiKey").value = "";
  if (SETTINGS.ai_key_from_env) {
    $("aiKey").disabled = true; $("aiKey").placeholder = "set by ANTHROPIC_API_KEY on the server";
  } else {
    $("aiKey").disabled = false;
    $("aiKey").placeholder = SETTINGS.ai_key_hint ? `saved (${SETTINGS.ai_key_hint}); type a new one to replace it` : "sk-ant-…";
  }
  $("aiClear").hidden = !SETTINGS.ai_key_hint || SETTINGS.ai_key_from_env;
  aiSay("");
  refreshAi();
}
async function aiRun(limit) {
  if (!(await saveSettings())) return;
  try { await api("api/ai/run", { method: "POST", body: JSON.stringify({ limit }) }); aiSay("Tagging started…", false, true); refreshAi(); refreshStatus(); }
  catch (e) { aiSay(e.message, true); }
}
async function showCompare() {
  const model = $("aiCmpModel").value;
  const mname = $("aiCmpModel").selectedOptions[0] ? $("aiCmpModel").selectedOptions[0].textContent : model;
  let r;
  try { r = await api(`api/ai/compare?${new URLSearchParams({ model })}`); } catch (e) { aiSay(e.message, true); return; }
  if (!r.rows.length) {
    const p = (AI && AI.progress) || {};
    if (p.running && p.label === "compare") aiSay(`Still comparing with ${p.model_name}: ${p.done} / ${p.total}…`, false, true);
    else if (p.label === "compare" && p.model === model && p.errors) aiSay(`The ${p.model_name} run failed on every picture: ${p.message || "no reason given"}`, true);
    else aiSay(`No ${mname} results yet: press Run on 20 pictures first.`);
    return;
  }
  aiSay("");
  const sum = (k) => r.rows.reduce((x, row) => x + row[k].cost, 0);
  const cell = (c) => el("td", {}, c.title ? el("div", {}, el("b", { text: c.title })) : null,
    el("div", { class: "ai-by", text: [c.category && cap(c.category), c.is_part && `part of ${c.part_of || "?"}`,
      c.creator && `by ${c.creator}`, c.unclear && "unclear", c.mature && "mature"].filter(Boolean).join(" · ") }),
    el("div", { text: c.description }),
    el("div", { class: "chips tags" }, c.tags.map((t) => el("span", { class: "chip tag", text: t }))));
  const t = el("table", { class: "cmp-table" },
    el("tr", {}, el("th", { text: "Picture" }), el("th", { text: `${r.a.name} · ${money(sum("a"))}` }), el("th", { text: `${r.b.name} · ${money(sum("b"))}` })),
    r.rows.map((row) => el("tr", {},
      el("td", {}, el("img", { src: `api/thumbs/${row.image}`, alt: "", loading: "lazy" }), el("div", { class: "ai-by", text: row.file || "" })),
      cell(row.a), cell(row.b))));
  $("cmpTitle").textContent = `${r.a.name} vs ${r.b.name}`;
  $("cmpBody").replaceChildren(el("p", { class: "note", text: `${r.rows.length} pictures. Search keeps using the model picked in Settings.` }), t);
  $("cmpDlg").showModal();
}

// ---------- settings ----------
let pickCurrent = "";
let draftRoots = [];
// in PrintFloor the gear is gone: Settings is in PrintFloor's menu (PrintLibrary)
const EMPTY_HOW = (inShell ? "Open Settings → PrintLibrary → Settings" : "Open Settings (gear, top right)") + ", pick the folders to scan, and press Scan now.";
// One part of the settings on its own, inside PrintFloor's Settings page (?set=folders): it saves by itself
const SET = new URLSearchParams(location.search).get("set");
async function setSave() { if (SET && await saveSettings()) toast("Saved"); }
async function openSettings() {
  SETTINGS = await api("api/settings");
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
  fillAiSettings();
  await pick("");
  await refreshStatus();
  if (SET) { $("settings").show(); document.activeElement?.blur(); } else $("settings").showModal();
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
    el("button", { type: "button", class: "btn sm", text: "Remove", onclick: () => { draftRoots = draftRoots.filter((x) => x !== r); renderRoots(); setSave(); } }))));
  if (!draftRoots.length) ul.append(el("li", { class: "none", text: "No folders yet. Pick one below." }));
}
async function pick(path) {
  try {
    const r = await api(`api/folders?${new URLSearchParams({ path })}`);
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
    SETTINGS = { ...SETTINGS, ...(await api("api/settings", { method: "PUT", body: JSON.stringify({
      scan_roots: draftRoots, scan_interval_min: Number($("interval").value || 0), slicer_for_family: slicer,
      show_other_files: $("showOther").checked, ai_model: $("aiModel").value || undefined,
      ai_auto: $("aiAuto").checked, hide_mature: $("hideMature").checked,
      search_aliases: $("aliases").value.split("\n").map((l) => l.split("=")).filter((p) => p.length === 2 && p[0].trim() && p[1].trim()).map((p) => [p[0].trim(), p[1].trim()]),
      ai_api_key: $("aiKey").disabled ? "" : $("aiKey").value.trim() }) })) };
    fillAiSettings();
    syncTypeFilter();
    refresh();
    $("saveMsg").textContent = "Saved.";
    return true;
  } catch (e) { $("saveMsg").textContent = e.message; return false; }
}

// ---------- views: Models (cards per model) · Folders (drill-down cards) · List (tree) ----------
let VIEW = localStorage.getItem("pl.view") || "models";
let folderPath = "";

function setView(v, { path = null, keepSearch = false } = {}) {
  VIEW = v;
  try { localStorage.setItem("pl.view", v); } catch { /* private mode */ }
  for (const b of $("viewSeg").querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.view === v));
  if (v !== "models" && !keepSearch) $("q").value = "";
  if (path !== null) { folderPath = path; inside = false; }
  refresh();
}
// From a model to its folder in the Folders view. The browser's Back goes back to what was there, search and all
function openFolder(path) {
  history.pushState(null, "", location.href);
  setView("folders", { path });
}
window.addEventListener("popstate", () => {
  if (location.hash.startsWith("#/")) return;                  // a link into the app, not Back: modelFromLink reads it
  const sp = new URLSearchParams(location.search);
  $("q").value = sp.get("q") || "";
  folderPath = sp.get("path") || ""; inside = sp.get("all") === "1";
  setView(sp.get("view") || "models", { keepSearch: true });
});
function refresh() {
  const models = VIEW === "models" || !!$("q").value.trim() || (inside && !!scope());
  for (const id of ["family", "ext", "kind", "designer"]) $(id).hidden = !models;
  $("sort").hidden = !models || !!$("q").value.trim();
  $("qsort").hidden = !$("q").value.trim();
  searchHint();
  $("order").hidden = models || VIEW === "dupes";
  $("crumbs").hidden = VIEW !== "folders" || models;
  $("tree").hidden = VIEW !== "list" || models;
  $("dupes").hidden = VIEW !== "dupes" || models;
  $("results").hidden = (VIEW === "list" || VIEW === "dupes") && !models;
  $("summary").hidden = false;
  if (models) { runSearch(); return; }
  page = null; updateMore();
  $("empty").hidden = true;
  if (VIEW === "folders") showFolder(folderPath);
  else if (VIEW === "dupes") showDupes();
  else showTree();
}
function urlState() {
  const p = new URLSearchParams();
  const q = $("q").value.trim();
  if (q) p.set("q", q);
  if ((!q || scope()) && VIEW !== "models") p.set("view", VIEW);
  if ((!q || scope()) && VIEW === "folders" && folderPath) p.set("path", folderPath);
  if (inside && scope()) p.set("all", "1");
  history.replaceState(null, "", p.toString() ? `?${p}` : location.pathname);
}
const countText = (f) => [f.folders ? `${f.folders} folder${f.folders > 1 ? "s" : ""}` : null,
  `${f.files.toLocaleString()} file${f.files === 1 ? "" : "s"}`].filter(Boolean).join(" · ");

// Folders and files by name or by date (a folder's date is that of its newest file); the choice is remembered
const byName = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" }).compare;
function ordered(list, date) {
  const by = $("order").value, name = (a, b) => byName(a.name, b.name);
  if (by === "name-") return [...list].sort((a, b) => name(b, a));
  if (by === "new" || by === "old") return [...list].sort((a, b) => (by === "new" ? 1 : -1) * ((b[date] || 0) - (a[date] || 0)) || name(a, b));
  return [...list].sort(name);
}
const inOrder = (r, folder, file) => [...ordered(r.folders, "newest").map(folder), ...ordered(r.files, "mtime").map(file)];
const dateText = (t) => (t ? [fmtDate(t)] : []);

function folderCard(f) {
  return el("article", { class: "card folder-card", onclick: () => showFolder(f.path) },
    el("div", { class: "cover folder-pic" }, el("img", { src: "static/folder.svg", alt: "" })),
    el("div", { class: "card-name" }, el("h3", {}, el("button", { type: "button", class: "card-link", text: f.name, "aria-description": "open folder" })),
      el("p", { class: "count", title: "Date of its newest file", text: [countText(f), ...dateText(f.newest)].join(" · ") })));
}
function fileCard(f) {
  const v = viewer("cover", { lazy: true });
  v.set(plateImages(f));
  const meta = [f.ext.toUpperCase()];
  if (f.ext === "3mf" && f.plates) meta.push(`${f.plates} plate${f.plates > 1 ? "s" : ""}`);
  meta.push(fmtSize(f.size), ...dateText(f.mtime));
  return el("article", { class: "card file-card", "data-kind": f.ext === "3mf" ? "3mf" : "other", onclick: () => showFile(f.id) },
    v,
    el("div", { class: "card-name" }, el("h3", {}, el("button", { type: "button", class: "card-link", text: f.name, "aria-description": "details" })),
      f.ext === "3mf" ? el("div", { class: "chips" }, famBadge(f.printer_family, f.printer_source === "name")) : null,
      el("p", { class: "count", text: meta.join(" · ") })));
}
function drawCrumbs(r) {
  const go = (path) => () => { $("q").value = ""; folderPath = path; inside = false; refresh(); };
  const crumbs = [el("button", { type: "button", text: "Library", onclick: go("") })];
  for (const c of r.crumbs) {
    crumbs.push(el("span", { class: "sep", text: "›" }), el("button", { type: "button", text: c.name, title: c.pc_path || c.path, onclick: go(c.path) }));
  }
  $("crumbs").replaceChildren(...crumbs);
  $("crumbs").dataset.path = r.path;
}
async function showFolder(path) {
  folderPath = path || "";
  everywhere = false;
  searchHint();
  urlState();
  let r;
  try { r = await api(`api/tree?${new URLSearchParams({ path: folderPath })}`); }
  catch (e) { toast(e.message); if (folderPath) return showFolder(""); return; }
  if (VIEW !== "folders" || $("q").value.trim()) return;
  drawCrumbs(r);
  $("results").replaceChildren(...inOrder(r, folderCard, fileCard));
  const nf = r.files.length, nd = r.folders.length;
  $("summary").replaceChildren(...(folderPath
    ? [el("b", { text: String(nd) }), ` folder${nd === 1 ? "" : "s"} · `, el("b", { text: String(nf) }), ` file${nf === 1 ? "" : "s"} here `,
      nd ? el("button", { type: "button", class: "btn sm", id: "showInside", text: `Show all ${r.total.toLocaleString()} files inside`, onclick: () => { inside = true; refresh(); window.scrollTo(0, 0); } }) : ""]
    : [nd ? "Scan folders" : ""]));
  $("empty").hidden = nd + nf > 0;
  $("emptyTitle").textContent = folderPath ? "Nothing here" : "Nothing cataloged yet";
  $("emptyText").textContent = folderPath ? "" : EMPTY_HOW;
  window.scrollTo(0, 0);
}

// ---------- List view: folders you can open in place ----------
function treeFolderRow(f) {
  const kids = el("ul", { hidden: true });
  const caret = el("button", { type: "button", class: "caret", "aria-expanded": "false", "aria-label": `Open ${f.name}`, text: "▶" });
  let loaded = false;
  const toggle = async () => {
    const open = caret.getAttribute("aria-expanded") !== "true";
    caret.setAttribute("aria-expanded", String(open));
    kids.hidden = !open;
    if (open && !loaded) {
      loaded = true;
      kids.replaceChildren(el("li", { class: "loading", text: "Loading…" }));
      try {
        const r = await api(`api/tree?${new URLSearchParams({ path: f.path })}`);
        kids.replaceChildren(...inOrder(r, treeFolderRow, treeFileRow));
        if (!r.folders.length && !r.files.length) kids.replaceChildren(el("li", { class: "loading", text: "Empty" }));
      } catch (e) { loaded = false; kids.replaceChildren(el("li", { class: "loading", text: e.message })); }
    }
  };
  caret.addEventListener("click", (e) => { e.stopPropagation(); toggle(); });
  const row = el("div", { class: "trow", onclick: toggle },
    caret, el("img", { class: "tpic icon", src: "static/folder.svg", alt: "" }),
    el("span", { class: "tname" }, el("b", { text: f.name }), el("span", { text: [countText(f), ...dateText(f.newest)].join(" · ") })),
    el("span", { class: "acts" }));
  const li = el("li", {}, row, kids);
  li.expand = toggle;
  return li;
}
function treeFileRow(f) {
  const pics = plateImages(f);
  const pic = pics.length ? el("button", { type: "button", class: "tpic", title: "See it bigger", "aria-label": `Picture of ${f.name}`, onclick: () => lightbox(pics, 0) },
    el("img", { src: `api/thumbs/${pics[0].thumb}`, alt: "", loading: "lazy" })) : el("span", { class: "tpic" });
  const row = fileRow(f);  // reuse buttons from the file rows
  const acts = row.querySelector(".acts");
  const meta = el("span", {},
    el("span", { class: `ext e${f.ext}`, text: f.ext.toUpperCase() }),
    f.ext === "3mf" ? famBadge(f.printer_family, f.printer_source === "name") : null,
    el("span", { text: [f.ext === "3mf" && f.plates ? `${f.plates} plate${f.plates > 1 ? "s" : ""}` : null, fmtSize(f.size), ...dateText(f.mtime)].filter(Boolean).join(" · ") }));
  return el("li", {}, el("div", { class: "trow file-row" },
    el("span"), pic,
    el("span", { class: "tname" }, el("b", { text: f.name, title: `${f.name}: details`, onclick: () => showFile(f.id) }), meta),
    acts));
}
// ---------- duplicate review (never deletes: points at files so you can tidy up) ----------
const DUPE_LABELS = { bytes: "Same file", mesh: "Same mesh", scaled: "Scaled copy", folder: "Same folder", moved: "Moved", zipped: "Zipped copy" };
let dupeFilter = "", dupeShown = 60, dupeData = null;
async function showDupes(reload = true) {
  urlState();
  if (reload || !dupeData) {
    $("summary").textContent = "Looking for duplicates…";
    try { dupeData = await api("api/duplicates"); } catch (e) { toast(e.message); return; }
    if (VIEW !== "dupes" || $("q").value.trim()) return;
  }
  const r = dupeData;
  const all = [...r.groups, ...r.folders, ...r.moved];
  const count = (k) => all.filter((g) => g.reason === k).length;
  const fp = r.fingerprints || {};
  $("summary").replaceChildren(
    el("b", { text: `${r.totals.groups.toLocaleString()} group${r.totals.groups === 1 ? "" : "s"}` }),
    ` · about ${fmtSize(r.totals.freeable)} in extra copies. PrintLibrary never deletes or moves anything: open the folder or copy the path to tidy up yourself.`,
    ...(fp.running ? [el("span", { class: "muted" }, ` Checking STL/OBJ shapes: ${fp.done.toLocaleString()} / ${fp.total.toLocaleString()}.`)] : []));
  const chips = el("div", { class: "chips dupe-filter" },
    [["", `All (${all.length})`], ...Object.keys(DUPE_LABELS).filter((k) => count(k)).map((k) => [k, `${DUPE_LABELS[k]} (${count(k)})`])]
      .map(([k, label]) => el("button", { type: "button", class: "chip" + (dupeFilter === k ? " on" : ""), text: label,
        onclick: () => { dupeFilter = k; dupeShown = 60; showDupes(false); } })));
  const list = all.filter((g) => !dupeFilter || g.reason === dupeFilter);
  const cards = list.slice(0, dupeShown).map((g) => dupeCard(g, r.files));
  const more = list.length > dupeShown ? el("div", { class: "more" }, el("button", { type: "button", class: "btn",
    text: `Show more (${(list.length - dupeShown).toLocaleString()} left)`, onclick: () => { dupeShown += 60; showDupes(false); } })) : null;
  $("dupes").replaceChildren(chips, ...cards, ...(more ? [more] : []));
  $("empty").hidden = all.length > 0;
  $("emptyTitle").textContent = "No duplicates found";
  $("emptyText").textContent = fp.running ? "Still checking STL/OBJ shapes; look again in a while." : "Nothing in the library is a copy of something else.";
}
function dupeCard(g, files) {
  const head = el("div", { class: "dupe-head" },
    el("span", { class: `chip reason r-${g.reason}`, text: g.label || DUPE_LABELS[g.reason] }),
    g.note ? el("span", { class: "muted small", text: g.note }) : null,
    g.freeable ? el("span", { class: "dupe-free", text: `${fmtSize(g.freeable)} in extra copies` }) : null);
  let body;
  if (g.reason === "folder") {
    body = el("ul", { class: "dupe-rows" }, g.folders.map((x, k) => el("li", { class: "dupe-row folder-row" },
      el("img", { class: "dupe-thumb", src: "static/folder.svg", alt: "" }),
      el("div", { class: "dupe-main" }, el("div", { class: "comp-name", text: myPath(x.pc_folder) || x.folder, title: myPath(x.pc_folder) || x.folder }),
        el("div", { class: "muted small", text: `${x.files} files · ${fmtSize(x.size)}` })),
      k === 0 ? el("span", { class: "keep", text: "Suggested keep" }) : null,
      LS.helper && myPath(x.pc_folder) ? el("button", { type: "button", class: "btn sm", text: "Folder",
        onclick: () => { window.location.href = helperLink("folder", myPath(x.pc_folder)); } }) : null,
      el("button", { type: "button", class: "btn sm ghost", text: "Copy folder path", onclick: () => copyText(myPath(x.pc_folder) || x.folder, "Folder path copied") }))));
  } else if (g.reason === "moved") {
    const was = files[g.missing], now = files[g.now];
    body = el("p", { class: "dupe-moved" }, el("b", { text: was.name }), " was in ", el("span", { class: "mono", text: myPath(was.pc_folder) || was.folder }),
      " and is now in ", el("span", { class: "mono", text: myPath(now.pc_folder) || now.folder }), ". The old entry stays in the catalog marked missing.");
  } else {
    body = el("ul", { class: "files dupe-rows" }, g.files.map((id) => {
      const f = files[id];
      const li = fileRow(f);
      const pic = plateImages(f)[0];
      li.prepend(pic ? el("img", { class: "dupe-thumb", src: `api/thumbs/${pic.thumb}`, alt: "", loading: "lazy" }) : el("span", { class: "dupe-thumb" }));
      const extra = el("span", { class: "muted small dupe-where", text: `${myPath(f.pc_folder) || f.folder || "/"} ${f.first_seen ? ` · added ${fmtDate(f.first_seen)}` : ""}` });
      li.querySelector(".info").append(extra);
      if (g.scales) li.querySelector(".info").append(el("span", { class: "chip", text: `${g.scales[id]}% size` }));
      if (g.inside && g.inside[id]) li.querySelector(".info").append(el("span", { class: "chip", text: `also in the ZIP as ${g.inside[id].split("/").pop()}` }));
      if (g.zip === id) li.querySelector(".info").append(el("span", { class: "chip", text: "the ZIP" }));
      if (id === g.keep) li.append(el("span", { class: "keep", text: "Suggested keep" }));
      return li;
    }));
  }
  return el("article", { class: "dupe-card" }, head, body);
}

async function showTree() {
  urlState();
  let r;
  try { r = await api("api/tree"); } catch (e) { toast(e.message); return; }
  if (VIEW !== "list" || $("q").value.trim()) return;
  const rows = ordered(r.folders, "newest").map(treeFolderRow);
  $("tree").replaceChildren(...rows);
  $("summary").replaceChildren(rows.length ? "Scan folders" : "");
  $("empty").hidden = rows.length > 0;
  $("emptyTitle").textContent = "Nothing cataloged yet";
  $("emptyText").textContent = EMPTY_HOW;
  if (rows.length === 1) rows[0].expand();
}

// file-type filter: only 3MF / STL / OBJ unless other files are shown
const cap = (t) => t ? t[0].toUpperCase() + t.slice(1) : t;
function fillKinds() {
  const k = $("kind");
  if (k.options.length > 1) return;
  for (const c of SETTINGS.ai_categories || []) k.append(el("option", { value: c, text: cap(c) }));
  k.append(el("option", { disabled: true, text: "──────" }),
    el("option", { value: "part", text: "Parts of a model" }),
    el("option", { value: "unclear", text: "Unclear to the AI" }),
    el("option", { value: "untagged", text: "Not tagged yet" }),
    el("option", { value: "mature", text: "Marked mature" }),
    el("optgroup", { label: "Holidays" }, el("option", { value: "holiday:", text: "Any holiday" }),
      (SETTINGS.ai_holidays || []).map((h) => el("option", { value: `holiday:${h}`, text: h }))));
}
// Everybody whose models are here, A to Z, with how many; the ones nobody knows are under Unknown
async function fillDesigners() {
  let r;
  try { r = await api("api/designers"); } catch (_) { return; }
  const d = $("designer"), keep = d.value, n = (x) => x.toLocaleString();
  d.replaceChildren(el("option", { value: "", text: "All designers" }), el("option", { value: "?", text: `Unknown (${n(r.unknown)})` }),
    ...r.designers.map((x) => el("option", { value: x.key, text: `${x.name} (${n(x.n)})` })));
  d.value = [...d.options].some((o) => o.value === keep) ? keep : "";
}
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
  const sp = new URLSearchParams(location.search);
  const q = sp.get("q");
  if (q) $("q").value = q;
  if (sp.get("view")) VIEW = sp.get("view");
  if (sp.get("path")) folderPath = sp.get("path");
  inside = sp.get("all") === "1";
  if (!["models", "folders", "list", "dupes"].includes(VIEW)) VIEW = "models";
  for (const b of $("viewSeg").querySelectorAll("button")) {
    b.setAttribute("aria-pressed", String(b.dataset.view === VIEW));
    b.addEventListener("click", () => setView(b.dataset.view, { path: b.dataset.view === "folders" ? folderPath : null }));
  }
  const more = pfMore($("phMore"), [$("viewSeg"), $("family"), $("ext"), $("kind"), $("designer"), $("sort"), $("qsort"), $("order"), $("statusBtn")], { title: "View and filter" });
  $("viewSeg").addEventListener("click", (e) => { if (e.target.closest("button")) more.close(); });
  $("searchForm").addEventListener("submit", (e) => { e.preventDefault(); runSearch(); });
  $("q").addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(runSearch, 250); });
  $("family").addEventListener("change", runSearch);
  $("ext").addEventListener("change", runSearch);
  $("kind").addEventListener("change", runSearch);
  $("designer").addEventListener("change", runSearch);
  $("sort").addEventListener("change", runSearch);
  try { $("qsort").value = localStorage.getItem("pl.qsort") || "match"; } catch { /* private mode */ }
  if (!$("qsort").value) $("qsort").value = "match";
  $("qsort").addEventListener("change", () => {
    try { localStorage.setItem("pl.qsort", $("qsort").value); } catch { /* private mode */ }
    runSearch();
  });
  try { $("order").value = localStorage.getItem("pl.order") || "name"; } catch { /* private mode */ }
  if (!$("order").value) $("order").value = "name";
  $("order").addEventListener("change", () => {
    try { localStorage.setItem("pl.order", $("order").value); } catch { /* private mode */ }
    refresh();
  });
  $("moreBtn").addEventListener("click", loadMore);
  new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) loadMore(); },
    { rootMargin: "800px 0px" }).observe($("more"));
  $("settingsBtn").addEventListener("click", openSettings);
  if (SET) {
    document.documentElement.classList.add("pl-set");
    for (const sec of $("settings").querySelectorAll("[data-sec]")) sec.hidden = sec.dataset.sec !== SET;
    $("settings").addEventListener("change", (e) => { if (!["aiKey", "aiCmpModel"].includes(e.target.id)) setSave(); });
    openSettings().catch((e) => toast(e.message));
  }
  // Inside PrintFloor: Settings lives in PrintFloor's Settings menu (PrintLibrary flyout), like PrintFloor's own
  try {
    if (inShell && !SET && window.top.pfShell.setMenu?.(window, [{ label: "Settings", run: () => openSettings() }]) === true) {
      $("settingsBtn").hidden = true;
    }
  } catch (_) { /* older PrintFloor: keep the gear */ }
  for (const d of document.querySelectorAll("dialog")) {
    d.addEventListener("click", (e) => { if (e.target === d || e.target.closest("[data-close]")) d.close(); });
  }
  $("statusBtn").addEventListener("click", openSettings);
  $("pickAdd").addEventListener("click", () => { if (pickCurrent && !draftRoots.includes(pickCurrent)) { draftRoots.push(pickCurrent); renderRoots(); setSave(); } });
  $("saveSettings").addEventListener("click", saveSettings);
  $("scanNow").addEventListener("click", async () => {
    if (!(await saveSettings())) return;
    try { await api("api/scan", { method: "POST" }); toast("Scan started"); refreshStatus(); } catch (e) { toast(e.message); }
  });
  $("scanStop").addEventListener("click", async () => { await api("api/scan/stop", { method: "POST" }); toast("Stopping…"); });
  $("aiRun50").addEventListener("click", () => aiRun(50));
  $("aiRunAll").addEventListener("click", () => aiRun(null));
  $("aiSee").addEventListener("click", seeTagged);
  $("aiStop").addEventListener("click", async () => { await api("api/ai/stop", { method: "POST" }); aiSay("Stopping…"); });
  $("aiTest").addEventListener("click", async () => {
    if (!(await saveSettings())) return;
    try { const r = await api("api/ai/test", { method: "POST" }); aiSay(`The key works (${r.model}).`); } catch (e) { aiSay(e.message, true); }
  });
  $("aiClear").addEventListener("click", async () => {
    try { SETTINGS = { ...SETTINGS, ...(await api("api/settings", { method: "PUT", body: JSON.stringify({ ai_clear_key: true }) })) }; fillAiSettings(); aiSay("Key removed."); }
    catch (e) { aiSay(e.message, true); }
  });
  $("aiModel").addEventListener("change", () => { refreshAi(); fillCmpModels($("aiModel").value); });
  $("aiCmp").addEventListener("click", async () => {
    if (!(await saveSettings())) return;
    try { await api("api/ai/compare", { method: "POST", body: JSON.stringify({ model: $("aiCmpModel").value, n: 20 }) }); aiSay("Comparing…", false, true); refreshAi(); refreshStatus(); }
    catch (e) { aiSay(e.message, true); }
  });
  $("aiCmpShow").addEventListener("click", showCompare);

  for (const fam of ["Bambu", "Elegoo", "Snapmaker", "Flashforge", "Anycubic"]) $("family").append(el("option", { value: fam, text: fam }));
  api("api/settings").then((s) => { SETTINGS = s; fillKinds(); syncTypeFilter(); refresh(); fillDesigners(); }).catch((e) => toast(e.message));
  window.addEventListener("hashchange", modelFromLink);
  modelFromLink();
  refreshStatus();
  setInterval(async () => {
    const s = await refreshStatus();
    if (s && s.progress && s.progress.running === false && s.progress.status && !$("q").value.trim()) {
      // a scan just finished while showing "newest": refresh once
      if (window.__lastScanId !== s.progress.scan_id) { window.__lastScanId = s.progress.scan_id; if (VIEW !== "models" || !page || page.offset <= PAGE) refresh(); }
    }
  }, 4000);
}
document.addEventListener("DOMContentLoaded", init);
