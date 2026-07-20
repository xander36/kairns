# Kairns

MEA × Spatial browser — co-registration and exploration tools for
electrophysiology (3Brain BRW) and spatial transcriptomics (10x Visium
`.cloupe`) data from the same tissue section.

A 3-step wizard walks through: tissue segmentation, alignment (automated
"snug-fit" search, Generalized Procrustes, or manual), and interactive
exploration — electrode activity overlaid on spatial gene expression, voltage
traces, and lasso-based region comparison.

This is a standalone version of the tool: a local Flask server serving the
wizard as a single-page app, packaged into a single executable so it can run
without a separate Python install.

## Running from source

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python app.py
```

This starts a local server on an available port and opens the wizard in your
default browser. Stop it with Ctrl+C.

### Experiment data

Kairns never bundles or expects experiment data inside the repo. Point it at
wherever your data actually lives:

```bash
KAIRNS_DATA_ROOT=/path/to/your/data ./venv/bin/python app.py
```

If unset, it defaults to a `kairns/data/` folder next to the source (created
automatically on first run). Each experiment is a subfolder shaped like:

```
<experiment>/
    MEA/Images/*.{jpg,tif,...}
    MEA/Spots/Processed/*.brw       # 3Brain HDF5 electrophysiology
    Spatial/Images/*.{jpg,tif,...}
    Spatial/Spots/cloupe.cloupe     # 10x Visium binary (optional)
```

New experiments can also be added through the "Upload ST" page in the app
itself, without touching the filesystem directly.

Other env vars: `KAIRNS_PORT` (fixed port instead of an auto-picked free
one), `KAIRNS_NO_BROWSER=1` (don't auto-open a browser tab).

## Building the standalone executable

```bash
./venv/bin/pip install -r requirements-dev.txt
./venv/bin/pyinstaller kairns.spec
./dist/kairns
```

Produces a single-file executable at `dist/kairns` with the wizard's HTML/
CSS/JS bundled in. Experiment data still comes from `KAIRNS_DATA_ROOT` (or a
`data/` folder created next to wherever the executable is run from) — it's
never bundled into the executable.

## Project layout

```
app.py              Entry point: starts the Flask server, opens a browser tab
kairns/
  routes.py         Flask blueprint: all HTTP/API routes
  browser.py        Route-backing helpers (image serving, pipeline streaming, caching)
  tissue_mask.py    Tissue segmentation + MEA<->Spatial alignment
  mea_reader.py     3Brain .brw reader (electrode positions, RMS, traces)
  cloupe_reader.py  10x Visium .cloupe reader (spot coords, clusters, gene expression)
  static/           Wizard SPA: browser.html / browser.css / browser.js
  templates/        Landing page + upload form
kairns.spec         PyInstaller build spec
```

## Security

All file paths in API requests are resolved and checked to be descendants of
`KAIRNS_DATA_ROOT` before being opened — path traversal attempts return
HTTP 403. This app binds to `127.0.0.1` only and is intended for local,
single-user use; it is not hardened for exposure on a network.
