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

## Hosting on a website (same code)

The `kairns` package is a Flask blueprint that works at any mount point, so a
website can serve this very program — no copy to keep in sync. Every page and
API URL is built from the mount point (`KAIRNS_BASE` in the JS, `{{ base }}` in
the templates), and the templates live under `templates/kairns/` so they can't
collide with the host site's own. To mount it:

```python
import os, sys
os.environ.setdefault("KAIRNS_DATA_ROOT", "/path/to/site/data")  # the site's experiment folders
os.environ.setdefault("KAIRNS_HOSTED", "1")      # fixed data folder: no Data Directory picker, server paths never shown
os.environ.setdefault("KAIRNS_READONLY", "1")    # optional: visitors can't change anything on the server (below)
os.environ.setdefault("KAIRNS_HOME_URL", "/")    # optional "back to the site" link on the landing page
os.environ.setdefault("KAIRNS_HOME_LABEL", "My Site")
sys.path.insert(0, "/path/to/this/repo")
from kairns.routes import kairns
app.register_blueprint(kairns, url_prefix="/kairns")
```

Set the env vars before the import (`routes.py` reads them at import time).

**Read-only data (`KAIRNS_READONLY=1`)** — for a public site: nobody can
permanently change configuration or experiment files through the app, yet
visitors can still use everything. Onboarding, slice-order saves, session
saves and uploads are refused (HTTP 403; the onboarding page shows the setup
for reference, the upload page explains why it's off). The wizard keeps each
visitor's progress in their own browser (`localStorage`, per experiment).
The home page offers each experiment two ways in: **View results** opens the
server's saved session (the outputs chosen for it) as a sandbox
(`?view=site` — explorable, nothing kept, so it never overwrites the
visitor's own work), and **Walk through it yourself** starts the wizard at
Step 1, saved in their browser (then **Continue your walkthrough** /
**Start over**). Alignment reports for a visitor are computed
from the session their browser sends (every path in it checked like any
request path), writing nothing. A pen-tool touch-up is saved as a scratch copy
in `<data>/.kairns_scratch/` (hidden from experiment discovery, named by a hash
of the photo + strokes, capped at 1 GB, least recently used dropped first)
that only that visitor's session refers to — never into an experiment folder.
Derived caches (recording summaries, expression matrices, image previews) are
still written; they never change a result.
Remote ARC mounts it this way at `/kairns` (`routes/kairns.py` there). The
landing page's **Upload data** page (`/upload/st/`) works in both modes; it's
how visitors to a hosted copy add an experiment, which then needs setting up
on the onboarding page like any other.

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
  static/           Wizard SPA: browser.html / browser.css / browser.js, shared theme.css
  templates/kairns/ Landing, onboarding and upload pages
kairns.spec         PyInstaller build spec
```

## Security

All file paths in API requests are resolved and checked to be descendants of
`KAIRNS_DATA_ROOT` before being opened — path traversal attempts return
HTTP 403. This app binds to `127.0.0.1` only and is intended for local,
single-user use; it is not hardened for exposure on a network. A website that
hosts it is responsible for access control, and should note that saved
sessions and onboarding choices are stored per experiment, not per visitor —
everyone using a hosted copy shares them, unless it runs with
`KAIRNS_READONLY=1` (each visitor's changes then stay in their own browser).

---

## Methods

### Implementation

#### Input data formats

The tool requires at least one complete spatial transcriptomics output in the form of a .cloupe file, the output of the Visium HD assay produced by 10x Genomics. This .cloupe file must also be paired with a reference image in the form of an associated .tiff file.

The user can also provide MEA (multi-electrode array) assay results, specifically in the form of .brw files produced by the 3Brain BioCAM series of MEA instruments. 3Brain output also provides a reference image, this one a jpeg photo of the sample inside the MEA cartridge.

With this input data, the user provides the full results of both the genetic and electrical assays, along with the reference images that will be used to connect them.

#### Tissue sample shape extraction

It is unreasonable to expect the MEA electrode grid and the ST spot array to align with each other in scale, arrangement, or precise angle. The primary data element used to bring the two datasets (electrical activity and gene expression) into parity with one another, therefore, is the reference images used by each. Both the MEA data and spatial transcriptomics output include a reference image of the tissue sample inside the machine that performed the analysis, and all spatial measurements for the electrical activity and the gene expression are linked to pixel sites on the JPEG and TIFF respectively. Therefore, a method to map a pixel position on one reference image to the corresponding position on the other is necessary.

The tissue slice will occupy only some of the area of each image, at a different scale and rotation in each. The scale and rotation differences between the tissue slice sections of each image, if derived mathematically, can approximately map the pixel position on one sample to the correct one on the other. First, however, the tool must isolate tissue shape on each image from the background as an image mask. The reference images for each data type have very different coloration, composition, and scale, so distinct algorithms have been developed to extract a mask from each.

For the MEA data, the reference image is first subjected to an edge detection filter that uses a Di Zenzo color gradient to identify the 15% of pixels that are most different from their neighbors. These are interpreted as the "edges" of the most distinct shapes found within the images.

Next, a cellular automaton approach is used to smooth and expand these "edges" and help them to connect to each other and become more realistic object boundaries.

Third, the algorithm detects the largest contiguous portion of the image made of non-edge pixels. This is referred to as the "largest component" and is likely to be the largest well-connected, uniformly covered shape.

Fourth, the largest component undergoes a "morphological trim". Every component pixel that is less than 30 pixels from a background pixel becomes a component pixel, shrinking and smoothing the shape. The reduced shape is then dilated back out but in a uniform fashion, producing a shape of the same size but with extreme protrusions or indentations removed.

Finally, any "background" regions that are surrounded by the component are considered "holes in the mask" and filled. The final mask is the convex hull of the complete shape.

To isolate the tissue sample in the spatial transcriptomics reference TIFF with such a mask, a different procedure is needed. Fortunately, these images display tissue anatomy after H&E staining. This makes the tissue slice a pink-and-purple shape on a mostly white field, allowing for much more precise isolation of the mask using color-based processing rather than edge gradients.

First, the reference images often have points of very deep black. These marks are small but contrast extremely with the white background, while the tissue region will be large but contrast less. They can distract the color-based shape detection of the later steps, so the masking algorithm replaces pure black pixels with white.

Second, the algorithm selects nonwhite pixels as the inclusion group so that the white background can be excluded.

Third, the largest contiguous section of the nonwhite mask is selected, and, fourth, it is smoothed with the morphological erosion-dilation method.

Finally, a variation on the convex hull technique called the "closing hull", which allows for small concavities, gives a complete mask of the spatial transcriptomics reference image that shows where the background ends and the actual tissue begins.

#### Reference image tissue mask alignment

To align the spatial maps of MEA and transcriptomics data, the tissue masks for each need to be aligned so that they overlap and a point on one corresponds to a point on the other. This way, the position of a MEA electrode can be understood in reference to the arrangement of the spatial transcriptomic samples and vice versa. This transformation is expressed as a scale and a rotation.

To align adjacent ST-analyzed slices to each other (before aligning them to a MEA grid), the existing General Procrustes Alignment algorithm (Gower et al., 1975) can be applied. No new or custom alignment approach is needed because the reference images of 10x Genomics ST outputs (.tiff files showing an H+E stain of the tissue) are very similar to each other and can easily be lined up using this existing algorithm.

Next comes the more complex task of aligning a MEA reference image to an ST one. Since rotation of grid-based bitmapped images has some inherent imprecision when rotations are not exactly 90 degrees, the MEA data is chosen to receive the transformation to align with a non-modified spatial transcriptomic map. This is because the electrode array data is more spatially sparse, making its arrangement far less fragile.

Potential alignments are scored by the equations below. "Spatial" is the area of the ST tissue slice, "MEA" is that of the MEA slice, and "Intersection" is the spatial area of the overlap. Containment and coverage scores must be calculated and each optimized because the goal is to find an alignment where the MEA slice entirely overlaps and surrounds the entire ST slice, while leaving minimal un-overlapped space within itself.

**Eq. 1-3.** Containment, coverage, and the combined alignment score used to rank candidate MEA to ST registrations.

With a method of scoring potential alignments in place, a search space can be defined and explored. The centroid of each mask is calculated (and can be assumed to be approximately the same in each, since the masks are approximately the same shape in theory) and the algorithm tests the 37 5-degree increments from -90 to 90 degrees, as well as a chosen set of 7 potential scale values. This is a large but coarse search space, seeking to optimize the scoring metric above. This rotation and scale are then used to determine 13 more candidate rotations -- one degree increments reaching from 6 degrees less than the current best to 6 degrees more.

Then the algorithm tests a few translational modifications -- small x and y offsets of the mask being projected onto the other. A grid of 9 by 9 are tested with the scoring metric above, and if any outperforms the initial choice, it becomes the new candidate alignment.

Finally, the scale, angle, and translation found by the grid searches are used as an initial guess for an optimization with the Nelder-Mead simplex, seeking to optimize the scoring metric. This results in a scale, rotation, and translational offset that can translate a point on the MEA reference image to a point on the spatial reference image.

### User interface

With these principles of data alignment established, the user of this tool needs only to define inputs and examine outputs. This is accomplished in three steps.

In **Phase 1** of the interactive wizard, the user selects the paired MEA-spatial experiment to examine and selects the right reference image for each half of the data. For some datasets, the reference images may be flipped relative to one another, requiring that the user apply that transformation to the image with a check box. In addition, to seed the alignment algorithms with a good starting point, the user is required to align the reference images to roughly the same 90-degree orientation by rotating them with quarter turns. This reflects or rotates the actual electrode or transcriptomic data downstream as well.

MEA reference images show the tissue, often a light pink color, inside a backlit analysis tray filled with other light colors. This often confuses the mask extraction algorithm, which makes use of large amounts of pixel-difference calculations and edge-detection sub-algorithms. Therefore, Phase 1 of the wizard provides a pen tool where the user can draw lines on the MEA reference image to draw clearer lines in any ambiguously colored regions. The color of the pen is a single solid color calculated to have maximum contrast with the average pixel value of the reference image, so it is often a deep blue that contrasts the flesh tones of a tissue sample and defines clearer edges.

**Phase 2** displays the various steps of the image masking pipeline in an intuitive slideshow. It culminates in an animation of the search for an ideal alignment and an animation of the tissue samples sliding over each other. If the proposed alignment does not match the reality of the tissue, the user can manually define scale, rotation, and translation. This provides a useful fallback in case the algorithms fail to properly align the tissue images.

In **Phase 3**, the user can browse the aligned datasets together. The right sidebar contains the original reference images and data output as well as a small animation of the rotation and scaling that aligns the tissue masks. In a central unified panel, Visium gene expression spots show up as circles, color coded by the clusters that the Visium output sorts them into. MEA electrode locations are squares, color coded by magnitude of their electrical signals. This magnitude varies over time, as electrical activity does, so the browser includes a slider and a play button to traverse the period of recorded electrical activity. Clicking on a transcriptomics dot or electrode square pulls up a small panel that displays its findings in more detail. If multiple transcriptomic outputs were provided and aligned, there is a slider to change which slice is shown (effectively exploring the z-axis). Additionally, there is an option to upload an image (MEA reference, ST reference, or perhaps an entirely unrelated photograph of the tissue being examined) to serve as a background to the spatial explorer view. It must be aligned manually with scale and rotation sliders and manual positioning with clicking and dragging but can serve a useful purpose to apply findings beyond the algorithms and tools already provided.

The interface additionally includes a dual-region selection tool. Users use a lasso tool to define a pair of regions to compare in three different ways: "Subset Comparison" (larger reference region containing a smaller comparison region), "Zone vs Zone" (two regions of any size and location), and "Slice vs Slice" (a single lasso but used to compare its selected region across two adjacent tissue slices, when multiple transcriptomic outputs are aligned). Gene expression is compared between the two user-identified areas, allowing identification of transcripts that exhibit localized enrichment or depletion relative to neighboring tissue. Once a lasso comparison has been made in the UI, its results (the expression levels of all genes in each capture area) can be downloaded as a .csv file.

The initial alignment and findings of the primary alignment, as well as the state of all exploration and annotation tools provided by the browser, can be saved to a JSON file and downloaded to save the current session. Such a JSON file can also be provided to restore such a session.

---

## Scratch notes (not part of the README proper)

Backup copy of a suggested tightened rewrite for the tool paper's "Input data
formats" section, discussed 2026-08-13 — kept here only so it isn't lost, not
part of the manuscript itself, and not to be copied into the paper verbatim
by anyone but Alex:

> Kairns accepts two paired input types. Spatial transcriptomics data are
> provided as one or more 10x Genomics Visium .cloupe files, each containing
> per-spot gene expression and paired with a reference H&E .tiff image;
> multiple .cloupe–.tiff pairs are supported and assumed to represent
> anatomically adjacent slices. Electrophysiology data are provided as 3Brain
> BioCAM .brw files (HDF5, storing per-electrode voltage traces over time
> across a defined spatial grid), paired with a reference JPEG photo of the
> tissue inside the MEA cartridge. Users manually match each dataset to its
> reference image ("onboarding") before alignment or analysis.
