# Kairns

MEA × Spatial browser — co-registration and exploration tools for
electrophysiology (3Brain BRW) and spatial transcriptomics (10x Visium
`.cloupe`) data from the same tissue section.

A 3-step wizard walks through: tissue segmentation, alignment (automated
"snug-fit" search, Generalized Procrustes, or manual), and interactive
exploration — electrode activity overlaid on spatial gene expression, voltage
traces, and lasso-based region comparison.

This is a standalone version of the tool: a local Flask server backing the
wizard SPA, displayed in its own native app window (via
[pywebview](https://pywebview.flowrl.com/), not the system browser) rather
than a tab in your regular browser.

## Running from source (recommended)

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python app.py
```

This starts a local server on an available port and opens the wizard in a
native app window. Stop it by closing the window (or Ctrl+C from the
terminal).

This is the primary, supported way to run Kairns — a normal `pip install`
into a venv, same as any other Python tool. A one-file packaged executable is
also possible (see below) but isn't the main focus right now; bundling a Qt
web view + full Python runtime into a single binary is a heavier, more
fragile build than most users of this tool actually need.

**Linux only:** the native window uses Qt's X11 backend, which needs
`libxcb-cursor0` on the system (a small, common library — present on most
desktop installs already; if the window fails to open with a "Could not load
the Qt platform plugin" error, install it via your package manager, e.g.
`sudo apt install libxcb-cursor0`). Windows and macOS use their OS's own
native web view and don't need anything extra.

### Experiment data

Kairns never bundles or expects experiment data inside the repo. Point it at
wherever your data actually lives:

```bash
KAIRNS_DATA_ROOT=/path/to/your/data ./venv/bin/python app.py
```

If unset, it defaults to a `data/` folder next to the project (created
automatically on first run). Each experiment is a subfolder — internally it
can be laid out however you like; Kairns recursively discovers `.brw`
recordings, `.cloupe` files, and candidate tissue photos, and classifies
which photo goes with which by directory proximity:

```
<experiment>/
    ... any files, in any sub-layout ...
```

New experiments only need `<KAIRNS_DATA_ROOT>/<experiment name>/` as a
top-level folder — nothing else about the internal layout is required.
Before an experiment shows up in Step 1 of the wizard, though, it needs to be
**onboarded**: open the "Onboard Experiments" page from the landing page (or
`/onboard/` directly) and confirm which photo pairs with the MEA recording
and which pairs with the Spatial data for each experiment (two-capture
experiments — more than one `.cloupe` — need a photo confirmed per capture).
This is a one-time, per-experiment step; the choice is saved next to the data
and only needs to be redone if you want to change it.

Other env vars: `KAIRNS_PORT` (fixed port instead of an auto-picked free
one), `KAIRNS_NO_BROWSER=1` (run headless — plain HTTP, no window — for a
remote/headless machine or for debugging with a real browser's devtools).

## Building the standalone executable (optional, experimental)

```bash
./venv/bin/pip install -r requirements-dev.txt
./venv/bin/pyinstaller kairns.spec
./dist/kairns
```

Produces a single-file executable at `dist/kairns` (~270MB — it bundles a
full Python runtime plus Qt/WebEngine) with the wizard's HTML/CSS/JS baked
in. Experiment data still comes from `KAIRNS_DATA_ROOT` (or a `data/` folder
created next to wherever the executable is run from) — it's never bundled
into the executable.

`kairns.spec` is set up for Linux, using pywebview's Qt backend
(`requirements.txt` pins `pywebview[qt]`, which pulls in PyQt6 + QtWebEngine)
— a self-contained pip wheel rather than depending on system GTK/WebKit
packages being present on the target machine. Building on macOS or Windows
needs the `hiddenimports` entry in `kairns.spec` swapped to that OS's
pywebview backend module (`webview.platforms.cocoa` / `.winforms`) — see the
comment at the top of the spec file — and hasn't been tested from this repo.

This path is not the recommended way to run Kairns right now (see "Running
from source" above) — freezing a Qt-based GUI app with PyInstaller is
noticeably more fragile than running from a venv. In particular, building
from a Python installed via conda/mamba can bundle a mismatched OpenSSL
(`_ssl` import fails with an `OPENSSL_x.x.x not found` error at runtime) —
build from a plain `python3 -m venv` using your system Python, not a conda
environment, if you go this route.

## Project layout

```
app.py              Entry point: starts the Flask server, opens the wizard in a pywebview window
kairns/
  routes.py         Flask blueprint: all HTTP/API routes
  browser.py        Route-backing helpers (image serving, pipeline streaming, caching, onboarding)
  tissue_mask.py    Tissue segmentation + MEA<->Spatial alignment
  mea_reader.py     3Brain .brw reader (electrode positions, RMS, traces)
  cloupe_reader.py  10x Visium .cloupe reader (spot coords, clusters, gene expression)
  static/           Wizard SPA: browser.html / browser.css / browser.js
  templates/        Landing page + onboarding page
kairns.spec         PyInstaller build spec
```

## Security

All file paths in API requests are resolved and checked to be descendants of
`KAIRNS_DATA_ROOT` before being opened — path traversal attempts return
HTTP 403. This app binds to `127.0.0.1` only and is intended for local,
single-user use; it is not hardened for exposure on a network.
