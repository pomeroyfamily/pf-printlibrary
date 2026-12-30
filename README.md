# PrintLibrary (PL)

Find any 3MF or STL you own, wherever it ended up. PrintLibrary catalogs the model files on your NAS, groups the
per-printer versions of each model together, and opens them in the right slicer with one click.

Sibling of [PF PrintFloor](https://github.com/pomeroyfamily/pf-printfloor) and Print Queue.

## What it does

- **Search that finds things.** Any part of a name works: `coon` finds `something_something_raccoon.3mf`. Typos
  are caught (`racoon` → raccoon). Searching `dice tower` shows dice towers only, not display towers; `tower`
  shows both.
- **One card per model.** `Border_Collie_Bambu.3mf`, `Border_Collie_CC.3mf` and `Border_Collie_U1.3mf` show up
  as one model with a Bambu, an Elegoo and a Snapmaker version, with the plate picture from the file.
- **The printer comes from inside the 3MF**, not the file name (the slicer name recorded in a 3MF isn't reliable;
  converted files keep the original's). Files with no printer inside fall back to the name (`_u1`, `_cc`, ...).
- **Exact copies** are spotted by content (`dragon (1).3mf` = `dragon.3mf` → "×2 copies"). Nothing is deleted.
- **Edited files show what's different:** plates, colours, print settings, and the file they were built from
  (when the slicer recorded it).
- **Open in slicer / Show in folder** from the browser on your Windows PCs (with the small helper below).
  Everywhere else: Copy path, Copy folder path and Download.
- **Never changes your files.** Model folders are mounted read-only. Files that disappear are marked missing;
  a share that's offline is left alone.

Also: a 3D view, what's inside ZIPs, duplicates by shape, and AI descriptions of every picture (so "dice tower" finds
`DT_v3_final.3mf`); see below. On a phone, search stays at the top and **Filter** holds the views, printer, file type and sort.

In Folders you can sort by name or age, **Show all files inside** lists everything in a folder and below it (with the printer, type and kind filters), and with a folder open the search box looks in that folder and everything below it
(**Search everything** goes wider).

Not there yet: matching STLs to the 3MFs they belong to, and an organize mode.

## Install on TrueNAS

1. **Apps → Discover Apps → ⋮ → Install via YAML.** Name it `pf-printlibrary` and paste
   [`docker-compose.yml`](docker-compose.yml).
2. Check the model folder line. It must be the dataset behind your `Y:` drive, mounted read-only:
   ```yaml
   - /mnt/bulkpool/media:/models:ro
   ```
   and `PL_PATHS: 'Y:\=/models'` says "what the PCs call `Y:\` is `/models` in here". Several drives:
   `'Y:\=/models;Z:\=/media'` (add a matching volume line for each).
3. Save. Open `http://<NAS IP>:8770`.
4. Press **⚙**, pick the folders to scan (e.g. `Y:\3DPrint\Patreon`), **Save**, **Scan now**.

Update: Apps → pf-printlibrary → Update (or `docker compose pull && docker compose up -d`). The catalog lives in the
`printlibrary-data` volume and survives updates.

The container runs as user 568 (TrueNAS `apps`); it only needs read access to the model dataset.

## The Windows helper (Open / Show in folder)

A web page can't start programs, so each Windows PC gets a tiny helper:

1. In PrintLibrary: ⚙ → *This device* → **download the helper installer**.
2. Right-click `Install-PrintLibraryHelper.ps1` → **Run with PowerShell**. No admin needed. It lists the slicers it
   found.
3. Back in ⚙: tick **The PrintLibrary helper is installed on this PC**, and make sure the names under **Slicers**
   match what the installer listed (e.g. `Bambu Studio`, `ElegooSlicer`, `Snapmaker Orca`).
4. The first click on **Open** asks to allow `printlibrary` links; tick *Always allow*.

What the helper will do, and nothing else: open `.3mf .stl .obj .step .stp` files that are inside the drives
PrintLibrary knows about (`PL_PATHS`), with a slicer from its own list, or open Explorer at a file. Its slicer list
is `%LOCALAPPDATA%\PrintLibrary\config.json` (name + exe); run the installer again after installing a new slicer.
Log: `%LOCALAPPDATA%\PrintLibrary\helper.log`. Remove: run the installer with `-Uninstall`.

A PC that maps the NAS under a different letter: ⚙ → *My drive is* `X:\`.

## Settings (compose file)

| Variable | Default | |
|---|---|---|
| `PL_PATHS` | — | `PC path=server path` pairs, `;`-separated. Required for paths and the helper. |
| `PL_PORT` | `8770` | Port inside the container. |
| `PL_ALLOWED_HOSTS` | — | Extra host names allowed (e.g. a Cloudflare Tunnel name). IPs, single names, `*.local`, `*.lan`, `*.ts.net` always work. |
| `PL_SCAN_WORKERS` | `2` | Files read in parallel during a scan. |
| `PL_DATA` | `/data` | Where the catalog lives. |
| `ANTHROPIC_API_KEY` | — | Optional: the AI tags key. Otherwise paste it in ⚙ → AI tags. |

Scan folders, rescan interval, slicer names and file types are set in the page (⚙).

## 3D view

In a model's panel, switch **Pictures | 3D** to turn the selected STL / OBJ / 3MF around: drag to rotate,
right-drag or two fingers to pan, wheel or pinch to zoom; 3/4, Front, Side and Top views; Smooth / flat shading;
Wire; ⤢ for a bigger view. 3MF projects show each plate with its objects in place, in their filament colours,
including paint-on colours. Under the view: size (W × D × H mm), volume, weight if printed solid in PLA, and the
slicer's weight and time when the 3MF was sliced. The server prepares each file once (a few seconds for big
painted 3MFs) and caches it under `/data/mesh` (`PL_MESH_CACHE_MB`, default 4096). Plates over 1.2M triangles
(`PL_VIEW_TRIS`) are simplified for the browser with quadric decimation; size and volume come from the full model.
three.js (MIT) is bundled in `app/static/vendor`.

## Files with a model

A model's panel lists the pictures, PDFs, readmes and videos in its folder (**With this model**): pictures join
the picture viewer, readmes open inline, PDFs open in a new tab, videos play in place. Click any picture for a
full-size view (← → to step). In a folder that mixes different models, only files whose name shares a word with
the model are shown. Only files inside the scan folders, of those kinds, are ever served.

## Inside ZIPs

ZIPs are read in place, never unpacked into the model folders. Each ZIP is read once in the background: the
names inside become searchable, the ZIP gets a picture (a 3MF's plate, a picture inside, or a drawn STL), and a ZIP
holding 3D models shows up as a model. Its panel lists what's inside: **3D** shows a model member in the 3D view,
**Download** hands a member to the browser, pictures open full size, readmes and PDFs open in place. RAR and 7z
are not read yet.

## Duplicates

The **Duplicates** view groups files that are the same thing and says why: *Same file* (identical bytes),
*Same mesh* (STL/OBJ with the same triangles, volume and area: re-exported, renamed or turned), *Scaled copy*
(same shape, different size), *Same folder* / *Folder copy* (a folder whose files are all in another one) and
*Moved*, *Zipped copy* (a loose file that's also inside a ZIP) and *Unpacked ZIP* (every model in a ZIP is
also unpacked somewhere). Each group suggests one to keep (not in a downloads/dump folder, no "(1)"/"copy" in the name, oldest).
PrintLibrary never deletes or moves anything; open the folder or copy the path to tidy up. STL/OBJ shape
fingerprints are taken during scans; files scanned by older versions get one in a slow background pass.

## AI tags

⚙ → **AI tags**: paste an Anthropic API key (console.anthropic.com), then **Tag 50** to try it or **Tag everything**.
Claude looks at each unique picture once and writes a one-sentence description and 5–15 search tags (with
synonyms, so "dice roller" finds a dice tower). Cards show no tags; a search hit found only through tags shows one
"matched: …" line. The model panel shows the description and tags (one row, "+N more"); × removes a tag, "+ tag"
adds your own, and your edits survive later AI runs. Pick Haiku (cheap, default) or Sonnet; **Compare on 20** runs
the other model on recent pictures and shows both side by side. Haiku costs about $0.50 per 1,000 pictures (measured on the first 100)
(estimate shown before you start; actual spend shown as it runs). Only the picture, file name and folder path are sent.

The same request also records a clean title (shown when the file name is junk), category (the "All kinds" filter),
whether it's a part and of what, the creator when the folder path names one, and "unclear" / "mature" flags
(⚙ → Hide mature models).

**Search shortcuts** (⚙): `HTTYD = How to Train Your Dragon` — either form finds both.

## Security

No login: keep it on your home network or Tailscale. Other websites can't use it (host check, cross-site writes
refused, strict content security policy). It reads model folders and nothing else.

## Development

```sh
pip install -r requirements-dev.txt
python -m pytest -q
PL_DATA=./data PL_PATHS='Y:\=/path/to/models' python -m app     # http://localhost:8770
```

Releases: publish a GitHub release `vX.Y.Z` → tests, container smoke test, then
`ghcr.io/pomeroyfamily/pf-printlibrary:X.Y.Z` and `:latest`.
