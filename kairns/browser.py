#!/usr/bin/env python3
"""
Kairns — MEA × Spatial browser.

Architecture
------------
This module provides the helper/`serve_*` functions backing the wizard SPA's
API. The SPA itself (markup/CSS/JS) lives in kairns/static/; `routes/kairns.py`
registers both the API and the SPA on a Flask blueprint (see that file for the
actual route definitions).

Data layout expected under DATA_ROOT (default: same directory as this file)::

    <experiment>/
        ... any files, in any sub-layout ...

Only the top-level `<experiment>/` folder name is imposed. Everything inside
it — MEA tissue photos, the .brw electrophysiology recording, the Spatial
tissue photo(s), the .cloupe file — is discovered recursively and classified
by role via directory co-location (see _classify_images below), not by a
required folder name. Images the classifier can't confidently assign to
either side are still surfaced (to both the MEA and Spatial pickers) rather
than hidden, so the user can resolve the ambiguity themselves.

Modules
-------
tissue_mask.py   Tissue segmentation (Di Zenzo gradient → hull) + MEA→Spatial
                 alignment via masked shape matching.
mea_reader.py    3Brain BRW reader: electrode positions, RMS, traces.
cloupe_reader.py 10x Visium .cloupe reader: spot coords, clusters, gene expr.
browser.py       serve_* helpers backing the SPA's API (SPA itself: kairns/static/).

API routes (registered by routes/kairns.py)
--------------------------------------------
GET  /                                   SPA HTML
GET  /img?path=&flip_x=&flip_y=          Image (JPEG/PNG), optionally reflected
GET  /pipeline_stream?mea=&spatial=&...  NDJSON: pipeline steps + final alignment
GET  /api/experiments                   Experiment list (JSON)
GET  /api/experiment_images?exp=        Every image file under an experiment dir (JSON)
GET  /api/brw_summary?path=             Electrode positions + full-recording RMS
GET  /api/brw_trace?path=&ch=&t=&dur=   Voltage trace for one channel
GET  /api/brw_window_rms?path=&t=&window= Per-channel RMS around time t
GET  /api/electrode_spatial_coords?mea=&spatial=&brw=  Aligned electrode coords
GET  /api/cloupe_spots?path=            Spot coords + cluster assignments
GET  /api/cloupe_gene_expr?path=&spot=  Top genes for one spot (raw UMI)
GET  /api/cloupe_gene_compare?path=&uni=&loc=       Gene enrichment: Local vs Universe
                     &path_b=&uni_b=&loc_b=          (optional: two-capture "A vs B" lasso mode)
GET  /api/cloupe_align_stream?a=&b=     NDJSON: two-capture footprint alignment (cloupe × cloupe)
GET  /api/cloupe_merge_spots?a=&b=      Both captures' spots combined into capture A's pixel space
                                          (no clustering — see cloupe_reader.py's Two-capture note)

Security
--------
All file path parameters are resolved and checked to be descendants of
DATA_ROOT before opening.  Path traversal attempts return HTTP 403.
"""

import json
import io
import base64
import numpy as np
from pathlib import Path

from .tissue_mask import (
    get_animation_data, compute_pipeline_photos, compute_mask,
    _find_alignment, _find_alignment_gpa, manual_alignment_from_canvas,
    mat_off_from_alignment, compose_similarity,
    alignment_numbers, decompose_similarity_numbers,
)
from .mea_reader import find_brw_files
from .cloupe_reader import (
    find_cloupes, pick_cloupe_image as _pick_cloupe_image, load_spots as _load_cloupe_spots,
    _is_tiff_png_cache, IMAGE_EXTS, TIFF_CACHE_SUFFIX,
)

import os
DATA_ROOT = Path(os.environ.get("KAIRNS_DATA_ROOT", Path(__file__).parent))
ROOT = DATA_ROOT   # alias used throughout this file
SERVER_VERSION = str(int(__import__("time").time()))


# ── experiment discovery ──────────────────────────────────────────────────────
#
# No folder layout is imposed inside an experiment directory beyond its own
# name under DATA_ROOT — MEA vs. Spatial images, the .brw recording, and the
# .cloupe file are all discovered recursively and classified by role via
# directory co-location (which discovered .brw/.cloupe file each image sits
# closest to), not by required folder names like "MEA"/"Spatial". Images that
# can't be confidently classified this way are still surfaced to the user
# (in both the MEA and Spatial pickers) rather than hidden or guessed —
# it's exactly this ambiguity that the onboarding step (below) exists to
# resolve, with a human picking the role rather than the app guessing.

def _discover_images(exp_dir: Path) -> list[Path]:
    """Every real (non-cache, non-generated) candidate image anywhere under
    exp_dir, recursively.

    Excludes _is_tiff_png_cache() re-encodes (lazily-generated same-stem
    jpg/png previews of a .tif/.tiff source, not independent candidates) and
    anything under a path component literally named "SpaceRangerOuts" — that
    directory is a raw Space Ranger CLI `outs/` dump (see find_cloupes) full
    of auto-generated QC images (tissue_lowres_image.png, aligned_fiducials.jpg,
    deconvolution dendrograms, etc.) that are never the actual tissue
    reference photo — that one lives in a curated sibling Images/ folder.
    Surfacing the QC images as pickable candidates would be pure noise, not
    a real ambiguity for the user to resolve.
    """
    out = []
    for p in sorted(exp_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        if _is_tiff_png_cache(p):
            continue
        if any(part in (".cache", "__pycache__") for part in p.parts):
            continue
        if any(part.lower() == "spacerangerouts" for part in p.parts):
            continue
        out.append(p)
    return out


def _nca_depth(a: Path, b: Path) -> int:
    """Number of leading path components a and b's parent directories share
    ("nearest common ancestor depth") -- larger means the two files sit
    together in a more specific shared subdirectory. Both are resolved first
    so relative vs. absolute inputs can't skew the comparison."""
    a_parts = a.resolve().parent.parts
    b_parts = b.resolve().parent.parts
    n = 0
    for x, y in zip(a_parts, b_parts):
        if x != y:
            break
        n += 1
    return n


def _classify_images(images: list[Path], brw_files: list[Path],
                      cloupe_files: list[Path]) -> tuple[list[Path], list[Path], list[Path]]:
    """Bucket every candidate image into (mea_images, spatial_images,
    ambiguous) using directory co-location as the only signal — no image
    content inspection.

    For each image, compare how deeply it shares a subdirectory with the
    nearest .brw file vs. the nearest .cloupe file (_nca_depth) — whichever
    is deeper wins that image for its side. A tie (including "neither a .brw
    nor a .cloupe exists in this experiment at all", or the fully-flat
    single-folder layout where every file is a direct sibling of exp_dir)
    means the image can't be confidently assigned, so it's reported
    ambiguous and left for the user to resolve via the mea/spatial pickers.
    """
    mea, spatial, ambiguous = [], [], []
    for img in images:
        brw_depth    = max((_nca_depth(img, b) for b in brw_files),    default=-1)
        cloupe_depth = max((_nca_depth(img, c) for c in cloupe_files), default=-1)
        if brw_depth > cloupe_depth:
            mea.append(img)
        elif cloupe_depth > brw_depth:
            spatial.append(img)
        else:
            ambiguous.append(img)
    return mea, spatial, ambiguous


def find_experiments(root: Path | None = None):
    """root defaults to the module-level ROOT (same directory as this file)
    for standalone/CLI use; routes/kairns.py always passes _DATA_ROOT
    explicitly — this used to be done by mutating the module-level ROOT
    around the call (easy to forget; caused a real bug once), so every
    ROOT-dependent function here now just takes it as a parameter instead."""
    root = root or ROOT
    experiments = []
    # Every direct child of root is a candidate experiment folder — this is
    # the one structural rule the whole discovery model still imposes (see
    # module docstring). Deliberately NOT recursing into subdirectories
    # looking for more candidates: since the "looks like an experiment" bar
    # below is just "contains a recognized file anywhere inside it", doing
    # so would make every experiment's own MEA/Spatial subfolder register as
    # a second, bogus nested "experiment" in its own right.
    for item in sorted(root.iterdir()):
        if not item.is_dir() or item.name.startswith('.') or item.name == '__pycache__':
            continue
        brw_files    = find_brw_files(item)
        cloupe_files = find_cloupes(item)
        all_images   = _discover_images(item)
        if not (brw_files or cloupe_files or all_images):
            continue  # nothing recognizable here at all — not an experiment folder

        mea_imgs, spatial_imgs, ambiguous_imgs = _classify_images(all_images, brw_files, cloupe_files)
        # Soft preference, not a hard filter: "cropped" MEA photos correlate
        # correctly with the tissue-mask/alignment pipeline (uncropped photos
        # include extra background that throws off the bounding box used by
        # align_electrodes_to_spatial) — but an experiment that doesn't follow
        # that naming convention must still list its real MEA images rather
        # than coming back empty, so this only affects ordering/default-pick.
        mea_imgs = sorted(mea_imgs, key=lambda p: (0 if "cropped" in p.stem.lower() else 1, str(p)))
        spatial_imgs   = sorted(spatial_imgs, key=str)
        ambiguous_imgs = sorted(ambiguous_imgs, key=str)

        experiments.append({
            "name":    item.name,
            "mea":     [str(p.relative_to(root)) for p in mea_imgs + ambiguous_imgs],
            "spatial": [str(p.relative_to(root)) for p in spatial_imgs + ambiguous_imgs],
            "brw":     [str(p.relative_to(root)) for p in brw_files],
            # "cloupe": first/primary cloupe, kept for back-compat with single-capture
            # experiments. "cloupes": the full list — >1 triggers the wizard's
            # two-capture cross-alignment prompt (see serve_cloupe_align_stream).
            "cloupe":  str(cloupe_files[0].relative_to(root)) if cloupe_files else None,
            "cloupes": [str(p.relative_to(root)) for p in cloupe_files],
            # Images co-location couldn't confidently assign to either side
            # (deliberately duplicated into both "mea" and "spatial" above) —
            # the frontend flags these so the user can pick the right one.
            "ambiguous": [str(p.relative_to(root)) for p in ambiguous_imgs],
        })
    return experiments


# ── onboarding ─────────────────────────────────────────────────────────────
#
# find_experiments() above discovers and classifies candidates automatically,
# but a human still has to confirm which photo actually pairs with the MEA
# recording and which pairs with the Spatial data before that experiment is
# trusted enough to appear in the wizard's Step 1 dropdown — see
# find_onboarded_experiments(). The decision is persisted per-experiment so
# it only has to be made once.

_MANIFEST_NAME = ".kairns_onboard.json"


def _manifest_path(exp_dir: Path) -> Path:
    return exp_dir / _MANIFEST_NAME


def _load_manifest(exp_dir: Path) -> dict:
    """{"mea_image": <root-relative str or None>, "spatial_image": ...,
    "cloupe_images": {<cloupe root-relative path>: <image root-relative
    path>, ...}, "cloupe_order": [<cloupe root-relative path>, ...]} —
    always all four keys present, defaulting to None/None/{}/[] if the file
    is missing or unparseable (e.g. hand-edited into garbage; treated as
    "not onboarded" rather than a hard error).

    "spatial_image" is the single reference photo for the common case of
    zero or one .cloupe file. "cloupe_images" is only used for experiments
    with more than one .cloupe (the multi-capture case) — each capture is a
    physically distinct photograph, so a single spatial_image can't cover
    all of them; every cloupe needs its own confirmed pairing (see
    _is_onboarded). "cloupe_order" is the human-confirmed anatomical
    sequence of those captures (e.g. adjacent tissue slices) — an empty list
    means "not yet confirmed, fall back to discovery order" (see
    ordered_cloupes()); it's deliberately not required for _is_onboarded,
    so existing single/two-capture experiments never need re-onboarding."""
    p = _manifest_path(exp_dir)
    if p.exists():
        try:
            data = json.loads(p.read_text())
            return {
                "mea_image": data.get("mea_image"),
                "spatial_image": data.get("spatial_image"),
                "cloupe_images": data.get("cloupe_images") or {},
                "cloupe_order": data.get("cloupe_order") or [],
            }
        except (json.JSONDecodeError, OSError):
            pass
    return {"mea_image": None, "spatial_image": None, "cloupe_images": {}, "cloupe_order": []}


def ordered_cloupes(exp: dict, manifest: dict) -> list[str]:
    """The experiment's cloupe list in confirmed anatomical sequence.

    manifest["cloupe_order"] wins when it's a valid permutation of
    exp["cloupes"] (same set, no dupes/missing); otherwise falls back to
    exp["cloupes"]'s own (filesystem-discovery) order — covers both "never
    confirmed an order" and a stale order left over after cloupe files were
    added/removed since it was last saved."""
    order = manifest.get("cloupe_order") or []
    if order and set(order) == set(exp["cloupes"]) and len(order) == len(exp["cloupes"]):
        return order
    return list(exp["cloupes"])


def set_cloupe_order(root: Path, exp_name: str, cloupe_order: list[str]) -> None:
    """Update just the confirmed anatomical slice order for an already-
    onboarded experiment, leaving mea_image/spatial_image/cloupe_images
    untouched — lets the wizard's Step 1 slice cards (browser.js) fix
    ordering in place without needing to resupply the full onboarding
    payload the way onboard.html's save_onboarding() call does.

    Silently no-ops (rather than raising) if cloupe_order isn't a valid
    permutation of the experiment's current cloupe_images keys — same
    "stale, not malformed" treatment as save_onboarding()'s cloupe_order
    handling."""
    exp_dir = (root / exp_name).resolve()
    manifest = _load_manifest(exp_dir)
    valid_order = (
        cloupe_order
        if cloupe_order
        and set(cloupe_order) == set(manifest["cloupe_images"])
        and len(cloupe_order) == len(manifest["cloupe_images"])
        else []
    )
    manifest["cloupe_order"] = valid_order
    _manifest_path(exp_dir).write_text(json.dumps(manifest))


def save_onboarding(root: Path, exp_name: str, mea_image: str | None, spatial_image: str | None,
                     cloupe_images: dict[str, str] | None = None,
                     cloupe_order: list[str] | None = None) -> None:
    """Persist the human-confirmed MEA/Spatial reference photo choice (and,
    for multi-capture experiments, the confirmed anatomical slice order) for
    one experiment. mea_image/spatial_image/cloupe_images values are
    root-relative paths, matching find_experiments()'s candidate lists (and
    every other path field in this API) — each non-null one must resolve to
    a real file that's a descendant of this specific experiment's directory
    (same boundary check as routes._validate_path). The caller
    (routes.api_onboard) also constrains these to that experiment's own
    discovered candidates before calling this, but this is the last line of
    defense against a malformed request writing an unrelated path into the
    manifest.

    cloupe_order, if given, must be a permutation of cloupe_images' keys —
    anything else is silently ignored (falls back to discovery order via
    ordered_cloupes()) rather than raising, since an order that doesn't
    match the current cloupe set just means it's stale, not malformed."""
    exp_dir = (root / exp_name).resolve()
    cloupe_images = cloupe_images or {}

    def _check(rel: str) -> None:
        abs_path = (root / rel).resolve()
        if not abs_path.is_relative_to(exp_dir) or not abs_path.is_file():
            raise ValueError(f"not a valid file under {exp_dir}: {rel!r}")

    for rel in (mea_image, spatial_image):
        if rel is not None:
            _check(rel)
    for cloupe_rel, img_rel in cloupe_images.items():
        _check(cloupe_rel)
        if img_rel is not None:
            _check(img_rel)

    valid_order = (
        cloupe_order
        if cloupe_order and set(cloupe_order) == set(cloupe_images) and len(cloupe_order) == len(cloupe_images)
        else []
    )

    _manifest_path(exp_dir).write_text(json.dumps({
        "mea_image": mea_image, "spatial_image": spatial_image,
        "cloupe_images": cloupe_images, "cloupe_order": valid_order,
    }))


def update_onboarding_reference(root: Path, exp_name: str, old_image: str, new_image: str) -> None:
    """Policy: touching up an onboarded reference photo (currently: the MEA
    edge-sharpening pen tool's "save" — see routes.api_save_edited_image)
    promotes the edited result to be the new default reference for
    whichever data file old_image was assigned to. Without this, an edit
    would only affect the current session and silently revert to the
    un-edited photo next time the experiment loads, defeating the point of
    touching it up.

    Updates whichever manifest field(s) currently equal old_image
    (mea_image, spatial_image, or a cloupe_images entry) to new_image
    instead. A no-op if old_image isn't the current reference for anything
    — e.g. the experiment isn't onboarded yet, or the edited photo wasn't
    actually the assigned one — an edit only ever promotes an existing
    assignment, it doesn't create one out of nowhere."""
    exp_dir = root / exp_name
    manifest = _load_manifest(exp_dir)
    changed = False
    if manifest["mea_image"] == old_image:
        manifest["mea_image"] = new_image
        changed = True
    if manifest["spatial_image"] == old_image:
        manifest["spatial_image"] = new_image
        changed = True
    for cloupe, img in manifest["cloupe_images"].items():
        if img == old_image:
            manifest["cloupe_images"][cloupe] = new_image
            changed = True
    if changed:
        _manifest_path(exp_dir).write_text(json.dumps(manifest))


# ── session persistence ──────────────────────────────────────────────────
#
# Separate from the onboarding manifest above by design — onboarding is a
# rarely-changed, carefully-confirmed decision; this is a continuously
# autosaved, frequently-rewritten blob (see browser.js's scheduleAutosave()).
# Mixing the two into one file would mean a bug in autosave could corrupt
# the onboarding decisions too.

_SESSION_NAME = ".kairns_session.json"


def _session_path(exp_dir: Path) -> Path:
    return exp_dir / _SESSION_NAME


def load_session(root: Path, exp_name: str) -> dict | None:
    """Raw saved session dict — the exact shape browser.js's
    serializeSessionState() produces, plus a top-level "stage" field
    ("select" | "explore") the frontend adds before POSTing. Returns None if
    no session file exists or it's unparseable (e.g. hand-edited into
    garbage), rather than a defaulted skeleton — unlike the onboarding
    manifest, this module doesn't own or interpret this schema (the
    frontend's SESSION_FILE_VERSION does); this is a dumb store."""
    p = _session_path((root / exp_name).resolve())
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def save_session(root: Path, exp_name: str, payload: dict) -> None:
    """Overwrites this experiment's session file with payload as-is —
    already JSON-serializable, no interpretation of its internal shape. The
    only boundary enforced is that exp_name resolves to a real directory
    under root, same as every other path field in this API."""
    exp_dir = (root / exp_name).resolve()
    if not exp_dir.is_dir():
        raise ValueError(f"no such experiment directory: {exp_name!r}")
    _session_path(exp_dir).write_text(json.dumps(payload))


def delete_session(root: Path, exp_name: str) -> None:
    """Explicit progress reset. No-ops if there's nothing to delete."""
    p = _session_path((root / exp_name).resolve())
    if p.exists():
        p.unlink()


def _is_onboarded(exp: dict, manifest: dict) -> bool:
    """An experiment is onboarded once every dense data type it actually has
    has a confirmed, still-existing reference photo:
    - mea_image required iff any .brw files exist.
    - with 0 or 1 .cloupe, spatial_image is required.
    - with 2+ .cloupe (multi-capture), every cloupe needs its own entry in
      cloupe_images — one shared spatial_image can't cover multiple distinct
      capture photographs. Slice order (cloupe_order) is deliberately not
      required here — an unconfirmed order just falls back to discovery
      order (see ordered_cloupes()), it doesn't block onboarding.
    (An experiment with neither brw nor cloupe is a degenerate case — stray
    images only — and trivially onboards.)"""
    if exp["brw"] and not manifest["mea_image"]:
        return False
    if len(exp["cloupes"]) > 1:
        return all(manifest["cloupe_images"].get(c) for c in exp["cloupes"])
    if exp["cloupes"] and not manifest["spatial_image"]:
        return False
    return True


def onboarding_status(root: Path | None = None) -> list[dict]:
    """find_experiments()'s output, each entry additionally annotated with
    its current manifest (possibly all-None), onboarded status, and saved-
    session progress (session_stage: "select" | "explore" | None,
    session_saved_at: ISO timestamp or None). Feeds both the onboarding page
    (manifest/onboarded) and the landing page's per-experiment status
    (session_stage/session_saved_at) — reuses find_experiments()'s candidate
    lists directly rather than re-deriving them."""
    root = root or ROOT
    out = []
    for exp in find_experiments(root):
        manifest = _load_manifest(root / exp["name"])
        session = load_session(root, exp["name"])
        out.append({
            **exp, "manifest": manifest, "onboarded": _is_onboarded(exp, manifest),
            "session_stage": session.get("stage") if session else None,
            "session_saved_at": session.get("savedAt") if session else None,
        })
    return out


def find_onboarded_experiments(root: Path | None = None) -> list[dict]:
    """find_experiments()'s entries, filtered to onboarded-only, with the
    multi-candidate "mea"/"spatial"/"ambiguous" fields replaced by the
    singular resolved "mea_image"/"spatial_image" the user confirmed during
    onboarding — there's nothing left to pick in Step 1. "brw"/"cloupe"/
    "cloupes" pass through unchanged: which .brw slice or capture to use
    remains a live, per-run choice, not something onboarding decides.

    For a multi-capture experiment, "spatial_image" is set to the anchor
    (first, per ordered_cloupes()) capture's onboarded photo and "cloupes"
    is replaced with that confirmed order (find_cloupe_image() resolves
    each capture's own image from the manifest's cloupe_images once the
    wizard's multi-capture flow is active — see routes.py) — the anchor
    photo is just the sensible single default to show before that flow
    kicks in."""
    root = root or ROOT
    out = []
    for exp in find_experiments(root):
        manifest = _load_manifest(root / exp["name"])
        if not _is_onboarded(exp, manifest):
            continue
        exp = dict(exp)
        del exp["mea"], exp["spatial"], exp["ambiguous"]
        exp["mea_image"] = manifest["mea_image"]
        if len(exp["cloupes"]) > 1:
            exp["cloupes"] = ordered_cloupes(exp, manifest)
            exp["spatial_image"] = manifest["cloupe_images"].get(exp["cloupes"][0])
        else:
            exp["spatial_image"] = manifest["spatial_image"]
        out.append(exp)
    return out


def list_experiment_images(exp_name: str, root: Path | None = None) -> list[str]:
    """Every image file anywhere under an experiment's directory.

    Used to populate the explore view's optional background-image layer
    (drawn behind the ST dot map for aesthetic framing or as a manual
    alignment reference for a foreign data format).
    """
    root = root or ROOT
    exp_dir = root / exp_name
    try:
        exp_dir.resolve().relative_to(root.resolve())
    except ValueError:
        return []
    if not exp_dir.is_dir():
        return []
    return [str(p.relative_to(root)) for p in _discover_images(exp_dir)]


def find_cloupe_image(cloupe_path: Path, root: Path | None = None) -> Path | None:
    """The tissue reference photo for one cloupe file. Derives that cloupe's
    experiment directory (the one structural rule that stays fixed: root /
    <experiment_name> / ...) and first checks whether onboarding (see
    save_onboarding) already recorded an explicit choice for this exact
    cloupe (two-capture experiments: manifest["cloupe_images"][this cloupe])
    or for the experiment overall (single-capture: manifest["spatial_image"])
    — an onboarded choice is authoritative, since it's a human decision, not
    a guess. Falls back to automatic co-location classification + stem/
    positional pairing (cloupe_reader.pick_cloupe_image) only when nothing
    was onboarded for this cloupe, e.g. an experiment not yet fully onboarded
    but already being probed by the wizard. Used directly by routes.py
    wherever a cloupe's paired image is needed outside the main
    /api/experiments listing (cloupe_spots image dimensions, the two-capture
    cross-alignment flow)."""
    root = root or ROOT
    exp_name  = cloupe_path.resolve().relative_to(root.resolve()).parts[0]
    exp_dir   = root / exp_name
    cloupe_rel = str(cloupe_path.resolve().relative_to(root.resolve()))

    manifest = _load_manifest(exp_dir)
    onboarded_choice = manifest["cloupe_images"].get(cloupe_rel) or manifest["spatial_image"]
    if onboarded_choice:
        abs_path = (root / onboarded_choice).resolve()
        if abs_path.is_file():
            return abs_path

    brw_files    = find_brw_files(exp_dir)
    cloupe_files = find_cloupes(exp_dir)
    all_images   = _discover_images(exp_dir)
    _, spatial_imgs, ambiguous_imgs = _classify_images(all_images, brw_files, cloupe_files)
    return _pick_cloupe_image(cloupe_path, spatial_imgs or ambiguous_imgs)


# ── TIFF → JPEG cache ─────────────────────────────────────────────────────────
#
# TIFF decoding is slow and PIL's TIFF plugin is finicky for some of the source
# files we get, and these are large photographic (H&E) images where a lossless
# PNG re-encode is still tens of MB — slow to transfer to the browser. The first
# time a .tif/.tiff is opened, re-encode it as JPEG and write it next to the
# source file (same name, .jpg extension); subsequent loads (and flips) read
# that JPEG instead. The cache entry is invalidated if the source file's mtime
# moves past the cached copy's.

_TIFF_CACHE_QUALITY = 90


def _source_path(path: Path) -> Path:
    """Return a fast-loading path for `path`: the original, or for TIFFs, a
    same-name JPEG re-encode created next to it on first access."""
    if path.suffix.lower() not in (".tif", ".tiff"):
        return path
    cache_path = path.with_suffix(TIFF_CACHE_SUFFIX)
    if cache_path.exists() and cache_path.stat().st_mtime >= path.stat().st_mtime:
        return cache_path
    from PIL import Image
    img = Image.open(path)
    img.load()
    img = img.convert("RGB")
    tmp_path = cache_path.with_suffix(TIFF_CACHE_SUFFIX + ".tmp")
    img.save(tmp_path, format="JPEG", quality=_TIFF_CACHE_QUALITY)
    tmp_path.replace(cache_path)
    return cache_path


def serve_image(path: Path, rotation: int = 0, flip_x: bool = False, flip_y: bool = False) -> tuple[bytes, str]:
    if not rotation and not flip_x and not flip_y:
        suffix = path.suffix.lower()
        if suffix in (".tif", ".tiff"):
            return _source_path(path).read_bytes(), "image/jpeg"
        mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                ".bmp": "image/bmp", ".gif": "image/gif"}.get(suffix, "application/octet-stream")
        return path.read_bytes(), mime
    img = _load_flipped(path, rotation, flip_x, flip_y).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=_TIFF_CACHE_QUALITY)
    return buf.getvalue(), "image/jpeg"


# ── pen-tool edited images (Step 1 "sharpen edges" tool) ───────────────────────

def edited_image_path(orig: Path) -> Path:
    """Where a pen-tool edited copy of `orig` should be saved. If `orig` is
    already an edited copy (stem ends in "_edited"), overwrite it in place
    rather than chaining "..._edited_edited..." suffixes on repeat saves."""
    if orig.stem.endswith("_edited"):
        return orig
    return orig.with_name(orig.stem + "_edited.png")


def _clamp_channel(v) -> int:
    try:
        return max(0, min(255, int(v)))
    except (TypeError, ValueError):
        return 0


def _draw_strokes(img, strokes: list[dict]) -> None:
    """Draw pen-tool strokes onto img in place. Strokes arrive as vector data
    (points + RGB color + width) rather than a rasterized image — a
    full-resolution flattened PNG can be several MB (blowing through a
    reverse proxy's default request body cap), while even a heavily-edited
    session's points list is a few KB. A circle at every point plus a
    joint="curve" polyline approximates the browser canvas's round line
    caps/joins, which PIL's line() doesn't do on its own."""
    from PIL import ImageDraw
    draw = ImageDraw.Draw(img)
    w, h = img.size
    for s in strokes:
        if not isinstance(s, dict):
            continue
        color = s.get("color") or {}
        fill = (_clamp_channel(color.get("r")), _clamp_channel(color.get("g")), _clamp_channel(color.get("b")))
        size = max(1, min(64, int(s.get("size") or 4)))
        pts = []
        for p in (s.get("pts") or []):
            if not (isinstance(p, (list, tuple)) and len(p) == 2):
                continue
            x = max(0.0, min(float(w), float(p[0])))
            y = max(0.0, min(float(h), float(p[1])))
            pts.append((x, y))
        if not pts:
            continue
        rad = size / 2
        for (x, y) in pts:
            draw.ellipse([x - rad, y - rad, x + rad, y + rad], fill=fill)
        if len(pts) >= 2:
            draw.line(pts, fill=fill, width=size, joint="curve")


# Read-only hosting (KAIRNS_READONLY — see routes.py): a visitor's pen-tool
# touch-up must not write into (or overwrite anything in) an experiment
# folder, yet the edited photo has to exist on the server because
# segmentation/alignment read it by path. So it goes to a scratch area
# instead: <data root>/.kairns_scratch/<content hash>/<name>_edited.png —
# hidden from experiment discovery (dot-folder), still inside the data root
# so the routes' path check accepts it, named by a hash of the source path +
# strokes (repeating the same edit reuses the file). Only that visitor's
# session refers to it. Bounded: oldest-used copies are dropped past the cap.
SCRATCH_DIR_NAME = ".kairns_scratch"
SCRATCH_CAP_BYTES = 1024 ** 3


def scratch_edited_image_path(root: Path, orig_rel: str, strokes: list[dict]) -> Path:
    import hashlib
    digest = hashlib.sha1(json.dumps([orig_rel, strokes], sort_keys=True).encode()).hexdigest()[:20]
    stem = Path(orig_rel).stem
    if stem.endswith("_edited"):
        stem = stem[: -len("_edited")]
    return root / SCRATCH_DIR_NAME / digest / f"{stem}_edited.png"


def prune_scratch(root: Path, cap_bytes: int = SCRATCH_CAP_BYTES) -> None:
    """Drop the least recently used scratch copies until the area fits the cap
    (routes touch a scratch file's mtime whenever a request uses it)."""
    scratch = root / SCRATCH_DIR_NAME
    if not scratch.is_dir():
        return
    files = sorted((f.stat().st_mtime, f.stat().st_size, f) for f in scratch.glob("*/*") if f.is_file())
    total = sum(size for _, size, _ in files)
    for _, size, f in files:
        if total <= cap_bytes:
            break
        try:
            f.unlink()
            f.parent.rmdir()
        except OSError:
            pass
        total -= size


def save_edited_image(orig_path: Path, strokes: list[dict], target: Path | None = None) -> Path:
    """Draw pen-tool strokes (see _draw_strokes) onto a copy of orig_path and
    write the result to disk — next to the original (see edited_image_path for
    the naming rule) or, for a read-only host, to `target` (a scratch path)."""
    from PIL import Image
    img = Image.open(_source_path(orig_path))
    img.load()
    img = img.convert("RGB")
    _draw_strokes(img, strokes)
    target = target or edited_image_path(orig_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    img.save(tmp, format="PNG")
    tmp.replace(target)
    return target


# ── flip/rotate helpers ─────────────────────────────────────────────────────
#
# rotation is one of 0/90/180/270, meaning degrees CLOCKWISE — the public
# convention used everywhere (UI button, wizardState, query params). PIL's
# Image.Transpose.ROTATE_90 is actually 90° COUNTER-clockwise, so the public
# "rotate 90° CW" maps to PIL's ROTATE_270 and vice versa — get this backwards
# and every rotated image comes out mirrored across the diagonal instead of
# rotated. Composition order is always rotate-first-then-flip, applying flip
# to the already-rotated canvas — every coordinate-transform helper below
# (_rotate_point/_transform_point) must use this exact same order or the
# server-computed pixels and the server-computed coordinates (electrode
# positions, spot positions) would silently diverge.

_ROTATE_CW_TO_PIL = None  # populated lazily in _load_flipped (needs PIL.Image imported first)


def _load_flipped(path: Path, rotation: int = 0, flip_x: bool = False, flip_y: bool = False):
    """Open an image and apply session-only rotation + X/Y reflections.

    rotation is degrees clockwise (0/90/180/270), applied first; flip_x
    mirrors left-right and flip_y mirrors top-bottom, both applied to the
    already-rotated canvas. flip_x/flip_y order relative to each other
    doesn't matter (independent axes); rotation must come first.
    """
    from PIL import Image
    global _ROTATE_CW_TO_PIL
    if _ROTATE_CW_TO_PIL is None:
        _ROTATE_CW_TO_PIL = {
            90: Image.Transpose.ROTATE_270,
            180: Image.Transpose.ROTATE_180,
            270: Image.Transpose.ROTATE_90,
        }
    img = Image.open(_source_path(path))
    img.load()
    if rotation:
        img = img.transpose(_ROTATE_CW_TO_PIL[rotation])
    if flip_x:
        img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip_y:
        img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return img


def _rotate_point(x: float, y: float, w: int, h: int, rotation: int) -> tuple[float, float, int, int]:
    """Rotate point (x,y) in a WxH canvas clockwise by rotation (0/90/180/270),
    returning (x2, y2, w2, h2) for the new (possibly axis-swapped) canvas.
    Top-left origin, y-down — matches this codebase's existing pixel
    convention (see _transform_point below)."""
    if rotation == 90:
        return h - y, x, h, w
    if rotation == 180:
        return w - x, h - y, w, h
    if rotation == 270:
        return y, w - x, h, w
    return x, y, w, h


def _transform_point(x: float, y: float, w: int, h: int,
                      rotation: int, flip_x: bool, flip_y: bool) -> tuple[float, float]:
    """Rotate-then-flip a point in an image's own pixel space to match
    _load_flipped()'s pixel transform of that same image — same convention
    as the single-capture explore view's client-side mirror in browser.js's
    loadExploreSpots(), just computed server-side here since two spot sets
    are being merged."""
    x, y, w, h = _rotate_point(x, y, w, h, rotation)
    if flip_x:
        x = w - x
    if flip_y:
        y = h - y
    return x, y


_STEP_MAX_PX = 520  # max side length for step images sent to browser


def _step_b64(pil_img) -> str:
    from PIL import Image
    im = pil_img.convert("RGB")
    w, h = im.size
    sc = min(1.0, _STEP_MAX_PX / max(w, h))
    if sc < 1.0:
        im = im.resize((int(w * sc), int(h * sc)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=83)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _rgba_b64(pil_img) -> str:
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


_CACHE_MAX_ENTRIES = 12  # see _cache_put()


def _cache_put(cache: dict, key, value) -> None:
    """Insert into a bounded, FIFO-evicting cache. Both alignment caches below
    hold full-resolution boolean tissue masks (tens of MB each at a typical
    ~3000×3000 photo) keyed by every distinct (image, flip-combo) a session
    tries — with a plain dict that grows for the lifetime of the gunicorn
    worker, across every user, forever. This gunicorn arbiter is shared with
    every other blueprint on the box, so unbounded growth here degrades more
    than just kairns. Dicts preserve insertion order (Python 3.7+), so
    evicting the oldest entry is just popping the first key."""
    if key not in cache and len(cache) >= _CACHE_MAX_ENTRIES:
        cache.pop(next(iter(cache)))
    cache[key] = value


# Cache of masks + alignment transform computed by the Step 2 pipeline, keyed by
# the exact (path, flip) combination, so Step 3 (align_electrodes_to_spatial) can
# reuse them directly instead of re-running the segmentation/alignment pipeline.
_align_cache: dict[tuple, dict] = {}


def _align_cache_key(mea_path: Path, spatial_path: Path,
                      mea_rotation: int, mea_flip_x: bool, mea_flip_y: bool,
                      spatial_rotation: int, spatial_flip_x: bool, spatial_flip_y: bool) -> tuple:
    return (
        str(mea_path.resolve()), int(mea_rotation), bool(mea_flip_x), bool(mea_flip_y),
        str(spatial_path.resolve()), int(spatial_rotation), bool(spatial_flip_x), bool(spatial_flip_y),
    )


def get_cached_alignment(mea_path: Path, spatial_path: Path,
                          mea_rotation: int, mea_flip_x: bool, mea_flip_y: bool,
                          spatial_rotation: int, spatial_flip_x: bool, spatial_flip_y: bool,
                          method: str = "snug") -> dict | None:
    cached = _align_cache.get(_align_cache_key(
        mea_path, spatial_path, mea_rotation, mea_flip_x, mea_flip_y,
        spatial_rotation, spatial_flip_x, spatial_flip_y
    ))
    if cached is None:
        return None
    return {
        "mea_mask":     cached["mea_mask"],
        "spatial_mask": cached["spatial_mask"],
        "alignment":    cached["alignments"].get(method),
    }


def save_manual_alignment(mea_path: Path, spatial_path: Path,
                           mea_rotation: int, mea_flip_x: bool, mea_flip_y: bool,
                           spatial_rotation: int, spatial_flip_x: bool, spatial_flip_y: bool,
                           angle: float, scale_t1: float,
                           canvas_tx: float, canvas_ty: float) -> tuple:
    """Compute and cache a user-driven manual alignment (see
    manual_alignment_from_canvas) under _align_cache's "manual" slot,
    alongside "snug"/"gpa". Normally reuses the masks Step 2's pipeline
    already cached for this exact (path, rotation, flip) combination, but
    recomputes them fresh if that entry isn't resident — this app runs
    multiple gunicorn workers with independent memory, so "Step 2 ran" and
    "this worker's _align_cache has the masks" aren't the same thing; without
    this, a manual-alignment POST landing on a worker that didn't serve
    Step 2's pipeline would fail with a misleading "run Step 2 first" even
    though it just was. Returns the (angle, scale, tx, ty, fit) tuple written.
    """
    key = _align_cache_key(mea_path, spatial_path, mea_rotation, mea_flip_x, mea_flip_y,
                            spatial_rotation, spatial_flip_x, spatial_flip_y)
    entry = _align_cache.get(key)
    if entry is None:
        mea_mask = compute_mask(_load_flipped(mea_path, mea_rotation, mea_flip_x, mea_flip_y), image_type="mea") > 0.5
        spatial_mask = compute_mask(_load_flipped(spatial_path, spatial_rotation, spatial_flip_x, spatial_flip_y), image_type="spatial") > 0.5
        entry = {"mea_mask": mea_mask, "spatial_mask": spatial_mask, "alignments": {}}
        _cache_put(_align_cache, key, entry)
    alignment = manual_alignment_from_canvas(
        entry["mea_mask"], entry["spatial_mask"], angle, scale_t1, canvas_tx, canvas_ty
    )
    entry["alignments"]["manual"] = alignment
    return alignment


def get_alignment_animation(mea_path: Path, spatial_path: Path,
                             mea_rotation: int, mea_flip_x: bool, mea_flip_y: bool,
                             spatial_rotation: int, spatial_flip_x: bool, spatial_flip_y: bool,
                             method: str = "snug",
                             manual_params: tuple[float, float, float, float] | None = None) -> dict:
    """Rebuilds just the small alignment-preview animation (mea_photo,
    spatial_photo, anim dict) for one already-decided method, without
    re-running the full step-by-step segmentation stream serve_pipeline_data_stream
    yields. Used to repopulate Explore's "MEA -> Spatial Alignment" panel when a
    saved session is resumed straight into Explore — the pipeline view (the only
    place that normally produces this data) is never revisited on that path.

    Reuses this worker's _align_cache entry when resident (same-process resume),
    else recomputes masks fresh — same cache-miss fallback as save_manual_alignment,
    since "the pipeline ran at some point" and "this worker still has it cached"
    aren't the same thing (multiple gunicorn workers, independent memory).

    manual_params (angle, scale_t1, canvas_tx, canvas_ty) is required iff
    method == "manual" — those 4 numbers are client-held state (see
    save_manual_alignment's docstring), never derivable from the cache alone.
    """
    key = _align_cache_key(mea_path, spatial_path, mea_rotation, mea_flip_x, mea_flip_y,
                            spatial_rotation, spatial_flip_x, spatial_flip_y)
    entry = _align_cache.get(key)
    mea_img = _load_flipped(mea_path, mea_rotation, mea_flip_x, mea_flip_y).convert("RGB")
    spatial_img = _load_flipped(spatial_path, spatial_rotation, spatial_flip_x, spatial_flip_y).convert("RGB")
    if entry is None:
        mea_mask = compute_mask(mea_img, image_type="mea") > 0.5
        spatial_mask = compute_mask(spatial_img, image_type="spatial") > 0.5
        entry = {"mea_mask": mea_mask, "spatial_mask": spatial_mask, "alignments": {}}
        _cache_put(_align_cache, key, entry)
    mea_mask, spatial_mask = entry["mea_mask"], entry["spatial_mask"]

    if method == "manual":
        if manual_params is None:
            raise ValueError("manual_params required when method='manual'")
        alignment = manual_alignment_from_canvas(mea_mask, spatial_mask, *manual_params)
        entry["alignments"]["manual"] = alignment
    else:
        alignment = entry["alignments"].get(method)
        if alignment is None:
            alignment = _find_alignment_gpa(mea_mask, spatial_mask) if method == "gpa" else _find_alignment(mea_mask, spatial_mask)
            entry["alignments"][method] = alignment

    _, _, mea_photo, spatial_photo, anims = get_animation_data(
        mea_img, spatial_img, mea_mask=mea_mask, spatial_mask=spatial_mask,
        alignments={method: alignment},
    )
    return {
        "mea_photo": _rgba_b64(mea_photo),
        "spatial_photo": _rgba_b64(spatial_photo),
        "alignment": anims[method],
    }


def serve_pipeline_data_stream(mea_path: Path | None, spatial_path: Path,
                                 mea_rotation: int = 0, mea_flip_x: bool = False, mea_flip_y: bool = False,
                                 spatial_rotation: int = 0, spatial_flip_x: bool = False, spatial_flip_y: bool = False):
    """Yield NDJSON lines for the incremental pipeline view.

    MEA's pipeline steps are streamed first (so the user can review them
    while Spatial computes), then Spatial's, then a final message with the
    side-by-side tissue masks and alignment data.

    mea_path may be None for ST-only mode (Spatial + Visium analysis with no
    MEA/electrophysiology data at all) — in that case only the Spatial
    pipeline runs and the final message carries no alignment/trace data.
    """
    try:
        if mea_path is not None:
            mea_img = _load_flipped(mea_path, mea_rotation, mea_flip_x, mea_flip_y).convert("RGB")
            mea_steps, mea_mask = compute_pipeline_photos(mea_img, image_type="mea")
            for i, (label, im) in enumerate(mea_steps):
                yield json.dumps({
                    "type": "step", "side": "mea", "label": label,
                    "image": _step_b64(im), "index": i, "total": len(mea_steps),
                }) + "\n"
            yield json.dumps({"type": "side_done", "side": "mea"}) + "\n"

        spatial_img = _load_flipped(spatial_path, spatial_rotation, spatial_flip_x, spatial_flip_y).convert("RGB")
        spatial_steps, spatial_mask = compute_pipeline_photos(spatial_img, image_type="spatial")
        for i, (label, im) in enumerate(spatial_steps):
            yield json.dumps({
                "type": "step", "side": "spatial", "label": label,
                "image": _step_b64(im), "index": i, "total": len(spatial_steps),
            }) + "\n"
        yield json.dumps({"type": "side_done", "side": "spatial"}) + "\n"

        if mea_path is None:
            yield json.dumps({
                "type": "final",
                "mea_mask_img":     None,
                "spatial_mask_img": _step_b64(spatial_steps[-1][1]),
                "mea_photo":        None,
                "spatial_photo":    None,
                "alignment":        None,
                "trace":            [],
            }) + "\n"
            return

        # compute_pipeline_photos returns float32 masks (0.0/1.0) — _find_alignment*
        # need boolean masks for the bitwise mask ops in _fit_score/_warp_mask.
        mea_mask     = mea_mask > 0.5
        spatial_mask = spatial_mask > 0.5

        snug_trace = []
        align_snug = _find_alignment(mea_mask, spatial_mask, trace=snug_trace)
        align_gpa  = _find_alignment_gpa(mea_mask, spatial_mask)

        # Every candidate (angle, scale, tx, ty, fit) the snug search actually
        # evaluated, in order — converted to canvas-animation params alongside
        # "snug"/"gpa" in a single get_animation_data call (the expensive part,
        # warping mea/spatial photos onto the display canvas, runs once; the
        # per-entry conversion to anim params is cheap arithmetic).
        trace_keys = [f"trace_{i}" for i in range(len(snug_trace))]
        all_alignments = {"snug": align_snug, "gpa": align_gpa,
                           **dict(zip(trace_keys, snug_trace))}
        mea_c, spatial_c, mea_photo, spatial_photo, anims = get_animation_data(
            mea_img, spatial_img, mea_mask=mea_mask, spatial_mask=spatial_mask,
            alignments=all_alignments,
        )
        trace_anims = [anims[k] for k in trace_keys]

        # Hand the exact masks + transforms computed above forward to Step 3, so
        # align_electrodes_to_spatial reuses them rather than recomputing.
        _cache_put(_align_cache, _align_cache_key(
            mea_path, spatial_path, mea_rotation, mea_flip_x, mea_flip_y,
            spatial_rotation, spatial_flip_x, spatial_flip_y
        ), {
            "mea_mask":     mea_mask,
            "spatial_mask": spatial_mask,
            "alignments":   {"snug": align_snug, "gpa": align_gpa},
        })

        yield json.dumps({
            "type": "final",
            "mea_mask_img":     _step_b64(mea_steps[-1][1]),
            "spatial_mask_img": _step_b64(spatial_steps[-1][1]),
            "mea_photo":        _rgba_b64(mea_photo),
            "spatial_photo":    _rgba_b64(spatial_photo),
            "alignment":        anims["snug"],
            "trace":            trace_anims,
        }) + "\n"
    except Exception as e:
        yield json.dumps({"type": "error", "message": str(e)}) + "\n"


# ── Multi-capture (cloupe × cloupe chain) footprint alignment ─────────────────
#
# An experiment with N .cloupe files (independent Space Ranger runs over
# anatomically adjacent tissue slices, in a user-confirmed sequence — see
# ordered_cloupes()) has N unrelated spot pixel-coordinate spaces. This
# chain-aligns each capture's tissue-mask footprint onto the previous one's —
# every mask extracted with the same color-detection method as the existing
# Spatial↔MEA pipeline's "spatial" side — via generalized Procrustes shape
# matching (no containment assumption, unlike the MEA→Spatial "snug" search:
# two Visium captures are comparable in size, not one nested in the other),
# then composes each pairwise transform into capture 0's (the anchor's)
# frame via compose_similarity. Confirming the result re-expresses every
# capture's spots in the anchor's pixel space, so the rest of the wizard
# (including MEA alignment) treats the merged result exactly like a single
# Spatial image/spot set.
#
# Note this is chain-pairwise, not a literal joint N-way Procrustes fit:
# each pair is registered independently and composed, so alignment error
# can compound down a long chain — each pair's own "fit" score (below) is
# reported individually rather than collapsed into one number, so where a
# chain degrades stays visible rather than hidden in an average.

_cloupe_align_cache: dict[tuple, dict] = {}


def _cloupe_align_cache_key(entries: list[dict]) -> tuple:
    """entries: ordered list of {"img_path": Path, "rotation": int,
    "flip_x": bool, "flip_y": bool}, anchor (capture 0) first. Order-
    sensitive by design — reordering slices changes which pairs are
    adjacent, so it must invalidate any cached chain result."""
    return tuple(
        (str(e["img_path"].resolve()), int(e["rotation"]), bool(e["flip_x"]), bool(e["flip_y"]))
        for e in entries
    )


def serve_cloupe_align_stream(entries: list[dict]):
    """Yield NDJSON lines for the chain footprint-alignment pipeline across
    N ordered captures (entries[0] is the anchor, never itself warped).

    Mirrors serve_pipeline_data_stream's step-by-step shape for each
    capture's own mask-extraction steps (every entry uses
    image_type="spatial" color detection, since all are Spatial reference
    photos), then reports one "pair_result" per adjacent pair (k-1, k) —
    its own mask images, alignment animation, and fit score — as the chain
    is registered pairwise and composed into the anchor's frame.

    entries: ordered list of {"img_path": Path, "rotation": int,
    "flip_x": bool, "flip_y": bool} — rotation/flip applied per-entry before
    mask extraction (independent captures can be scanned in different
    orientations), same as the old two-capture a_rotation/b_rotation controls.
    """
    try:
        imgs, masks, mask_step_imgs = [], [], []
        for k, e in enumerate(entries):
            img = _load_flipped(e["img_path"], e["rotation"], e["flip_x"], e["flip_y"]).convert("RGB")
            steps, mask = compute_pipeline_photos(img, image_type="spatial")
            for i, (label, im) in enumerate(steps):
                yield json.dumps({
                    "type": "step", "side": k, "label": label,
                    "image": _step_b64(im), "index": i, "total": len(steps),
                }) + "\n"
            yield json.dumps({"type": "side_done", "side": k}) + "\n"
            imgs.append(img)
            masks.append(mask > 0.5)
            mask_step_imgs.append(_step_b64(steps[-1][1]))

        mats, offs, pairwise_aligns = [np.eye(2)], [np.zeros(2)], []
        for k in range(1, len(entries)):
            # k is the domain (moving) side, k-1 the target — matches
            # get_animation_data's (mea=domain, spatial=target) animation
            # roles, so passing k in the "mea" slot below animates it
            # turning/scaling onto k-1 exactly as the alignment describes.
            align_k = _find_alignment_gpa(masks[k], masks[k - 1])
            pairwise_aligns.append(align_k)
            mat_k, off_k = mat_off_from_alignment(align_k, masks[k], masks[k - 1])
            mat_chain, off_chain = compose_similarity(mat_k, off_k, mats[k - 1], offs[k - 1])
            mats.append(mat_chain)
            offs.append(off_chain)

            _, _, cur_photo, prev_photo, anims = get_animation_data(
                imgs[k], imgs[k - 1], mea_mask=masks[k], spatial_mask=masks[k - 1],
                alignments={"gpa": align_k},
            )
            yield json.dumps({
                "type": "pair_result", "pair": [k - 1, k],
                "mask_imgs": [mask_step_imgs[k - 1], mask_step_imgs[k]],
                "photos":    [_rgba_b64(prev_photo), _rgba_b64(cur_photo)],
                "alignment": anims["gpa"],
                "fit":       round(float(align_k[4]), 3),
                "numbers":   alignment_numbers(align_k),
            }) + "\n"

        _cache_put(_cloupe_align_cache, _cloupe_align_cache_key(entries), {
            "masks": masks, "mats": mats, "offs": offs,
            "pairwise_fits": [a[4] for a in pairwise_aligns],
            "pairwise_aligns": pairwise_aligns,
        })
    except Exception as e:
        yield json.dumps({"type": "error", "message": str(e)}) + "\n"


def _cloupe_align_transform(entries: list[dict]) -> list[tuple]:
    """[(mat, off, fit), ...], one per entry (same order/length as
    `entries`). Index 0 (the anchor) is always (identity, zero, 1.0) — it's
    never itself warped. mat/off for entry k map its own (rotated+flipped)
    pixel space into the anchor's; fit is k's pairwise alignment score
    against entry k-1 (not a chain-wide score — see the module comment
    above on why these stay per-pair rather than collapsed into one number).

    Uses a cached chain result from serve_cloupe_align_stream if one was
    already computed for this exact ordered entry list, else computes it
    fresh (e.g. /api/cloupe_merge_spots called without a prior
    /api/cloupe_align_stream run)."""
    cache_key = _cloupe_align_cache_key(entries)
    cached = _cloupe_align_cache.get(cache_key)
    if cached is not None:
        mats, offs, pairwise_fits = cached["mats"], cached["offs"], cached["pairwise_fits"]
    else:
        masks = []
        for e in entries:
            img = _load_flipped(e["img_path"], e["rotation"], e["flip_x"], e["flip_y"]).convert("RGB")
            masks.append(compute_mask(img, image_type="spatial") > 0.5)

        mats, offs, pairwise_aligns = [np.eye(2)], [np.zeros(2)], []
        for k in range(1, len(entries)):
            align_k = _find_alignment_gpa(masks[k], masks[k - 1])
            pairwise_aligns.append(align_k)
            mat_k, off_k = mat_off_from_alignment(align_k, masks[k], masks[k - 1])
            mat_chain, off_chain = compose_similarity(mat_k, off_k, mats[k - 1], offs[k - 1])
            mats.append(mat_chain)
            offs.append(off_chain)
        pairwise_fits = [a[4] for a in pairwise_aligns]
        # Cached under the same key/shape serve_cloupe_align_stream writes,
        # so a repeat call for the same ordered entries doesn't redo this
        # ~2s-per-pair computation.
        _cache_put(_cloupe_align_cache, cache_key, {
            "masks": masks, "mats": mats, "offs": offs, "pairwise_fits": pairwise_fits,
            "pairwise_aligns": pairwise_aligns,
        })

    fits = [1.0] + list(pairwise_fits)
    return list(zip(mats, offs, fits))


def cloupe_chain_report(entries: list[dict]) -> list[dict]:
    """Per-pair numeric alignment report for a chain of captures — one row
    per adjacent pair (k-1, k) in `entries`, each with:
      - vs_previous: that pair's own GPA result (rotation/scale/translation/
        fit) against the immediately preceding slice, decoded from the raw
        alignment tuple via alignment_numbers().
      - vs_anchor: the composed transform mapping slice k directly into the
        anchor's (entries[0]) frame — the number actually applied to its
        spots by merged_cloupe_spots — decoded via decompose_similarity_numbers().
        Has no fit score of its own; fit doesn't compose across a chain (see
        the module note above _find_alignment).
    Ensures the chain cache is populated (computing it fresh if this exact
    ordered entry list hasn't been aligned yet) via _cloupe_align_transform,
    then reads the raw pairwise tuples back out of that same cache entry."""
    _cloupe_align_transform(entries)  # populates/refreshes the cache
    cached = _cloupe_align_cache[_cloupe_align_cache_key(entries)]
    mats, offs, pairwise_aligns = cached["mats"], cached["offs"], cached["pairwise_aligns"]

    rows = []
    for k in range(1, len(entries)):
        rows.append({
            "pair": [k - 1, k],
            "from": str(entries[k]["cloupe"]),
            "to": str(entries[k - 1]["cloupe"]),
            "anchor": str(entries[0]["cloupe"]),
            "vs_previous": alignment_numbers(pairwise_aligns[k - 1]),
            "vs_anchor": decompose_similarity_numbers(mats[k], offs[k]),
        })
    return rows


def _ws_slice_transform(ws: dict, k: int) -> tuple[int, bool, bool]:
    """Mirrors browser.js's _sliceRotation()/_sliceFlipX()/_sliceFlipY()
    accessors on a saved session's wizardState: index 0 (the anchor) is
    backed by spatialRotation/spatialFlipX/spatialFlipY; 1..N-1 by the
    sliceRotation/sliceFlipX/sliceFlipY arrays. Used to reconstruct chain-
    alignment entries from a session for experiment_alignment_report()."""
    if k == 0:
        return (int(ws.get("spatialRotation") or 0), bool(ws.get("spatialFlipX")), bool(ws.get("spatialFlipY")))
    rot, fx, fy = ws.get("sliceRotation") or [], ws.get("sliceFlipX") or [], ws.get("sliceFlipY") or []
    rotation = int(rot[k]) if k < len(rot) and rot[k] else 0
    flip_x = bool(fx[k]) if k < len(fx) else False
    flip_y = bool(fy[k]) if k < len(fy) else False
    return (rotation, flip_x, flip_y)


_REPORT_CACHE_NAME = ".kairns_alignment_report_cache.json"


def _report_cache_path(root: Path, exp_name: str) -> Path:
    return (root / exp_name).resolve() / _REPORT_CACHE_NAME


def _report_fingerprint(ws: dict, session: dict) -> dict:
    """Every session field that actually affects experiment_alignment_report's
    output — used as an on-disk cache key (see below) so a report can be
    served instantly without recomputing anything, as long as nothing that
    would change the numbers has changed. Deliberately excludes fields like
    explore/lasso/background state that serializeSessionState() also saves
    but which have no bearing on alignment."""
    return {
        "meaPath": ws.get("meaPath"), "spatialPath": ws.get("spatialPath"),
        "meaRotation": ws.get("meaRotation"), "meaFlipX": ws.get("meaFlipX"), "meaFlipY": ws.get("meaFlipY"),
        "spatialRotation": ws.get("spatialRotation"), "spatialFlipX": ws.get("spatialFlipX"),
        "spatialFlipY": ws.get("spatialFlipY"), "alignMethod": ws.get("alignMethod"),
        "manualAlign": session.get("manualAlign"),
        "cloupePaths": ws.get("cloupePaths"), "sliceRotation": ws.get("sliceRotation"),
        "sliceFlipX": ws.get("sliceFlipX"), "sliceFlipY": ws.get("sliceFlipY"),
    }


def experiment_alignment_report(exp_name: str, root: Path | None = None, session: dict | None = None) -> dict:
    """Numeric alignment report for one experiment, reconstructed from its
    saved session (see load_session): rotation/scale/translation/fit for the
    MEA<->Spatial alignment (if the session has both a meaPath and
    spatialPath) and for every adjacent pair in the ST-to-ST capture chain
    (if it has 2+ cloupes recorded in wizardState.cloupePaths). Either half
    is left None/[] — never raised — when that alignment kind isn't
    applicable or its inputs are missing, so this can be run unattended over
    every experiment (see all_experiments_alignment_report) without one bad
    session aborting the whole report.

    Report generation involves the full mask-segmentation + alignment-search
    pipeline (multiple seconds), and the in-memory _align_cache that speeds
    up repeat calls doesn't survive a process restart. So this also keeps
    its own small on-disk cache (just the resulting numbers, a few hundred
    bytes — not the multi-MB masks _align_cache holds) keyed by a
    fingerprint of every session field that affects the result (see
    _report_fingerprint) — a cold app start can still serve an instant
    report for a session whose alignment hasn't changed since the last time
    it was computed, in any previous run of the app, not just this process.

    `session` (read-only hosting): report on this session instead of the saved
    one — a visitor's own, kept in their browser. The disk cache may still be
    read (same fingerprint, same numbers) but is never written for it."""
    root = root or ROOT
    supplied = session is not None
    if not supplied:
        session = load_session(root, exp_name)
    report = {"experiment": exp_name, "mea_to_spatial": None, "st_chain": []}
    if not session:
        return report
    ws = session.get("wizardState") or {}
    fingerprint = _report_fingerprint(ws, session)

    cache_path = _report_cache_path(root, exp_name)
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text())
        except (json.JSONDecodeError, OSError):
            cached = None
        if cached and cached.get("fingerprint") == fingerprint:
            return cached["report"]

    mea_rel, spatial_rel = ws.get("meaPath"), ws.get("spatialPath")
    if mea_rel and spatial_rel:
        try:
            mea_path = (root / mea_rel).resolve()
            spatial_path = (root / spatial_rel).resolve()
            mea_rotation = int(ws.get("meaRotation") or 0)
            mea_flip_x, mea_flip_y = bool(ws.get("meaFlipX")), bool(ws.get("meaFlipY"))
            spatial_rotation = int(ws.get("spatialRotation") or 0)
            spatial_flip_x, spatial_flip_y = bool(ws.get("spatialFlipX")), bool(ws.get("spatialFlipY"))
            method = ws.get("alignMethod", "snug")

            # Reuse whatever the wizard's Step 2/3 already computed for this
            # exact (path, rotation, flip, method) combination in this
            # process — same cache /api/electrode_spatial_coords reads —
            # instead of unconditionally re-running the mask pipeline and
            # the alignment search (multiple seconds each, and _find_alignment's
            # coarse/fine grid + Nelder-Mead polish is the expensive one) on
            # every single report/export request.
            cached = get_cached_alignment(mea_path, spatial_path, mea_rotation, mea_flip_x, mea_flip_y,
                                           spatial_rotation, spatial_flip_x, spatial_flip_y, method=method)
            if cached and cached["alignment"] is not None:
                mea_mask, spatial_mask, alignment = cached["mea_mask"], cached["spatial_mask"], cached["alignment"]
            else:
                if cached:
                    mea_mask, spatial_mask = cached["mea_mask"], cached["spatial_mask"]
                else:
                    mea_mask = compute_mask(_load_flipped(mea_path, mea_rotation, mea_flip_x, mea_flip_y),
                                             image_type="mea") > 0.5
                    spatial_mask = compute_mask(_load_flipped(spatial_path, spatial_rotation, spatial_flip_x, spatial_flip_y),
                                                 image_type="spatial") > 0.5
                if method == "manual" and not session.get("manualAlign"):
                    # serializeSessionState() never writes alignMethod="manual"
                    # without a manualAlign payload — reaching this means the
                    # session file was hand-edited/corrupted into a state the
                    # app itself can't produce. Fail loudly rather than
                    # silently reporting an automatic-search result under a
                    # "manual" label.
                    raise ValueError("session has alignMethod='manual' but no manualAlign payload")
                if method == "manual":
                    ma = session["manualAlign"]
                    alignment = manual_alignment_from_canvas(
                        mea_mask, spatial_mask, ma["angle"], ma["scaleT1"], ma["canvasTx"], ma["canvasTy"])
                elif method == "gpa":
                    alignment = _find_alignment_gpa(mea_mask, spatial_mask)
                else:
                    alignment = _find_alignment(mea_mask, spatial_mask)
                key = _align_cache_key(mea_path, spatial_path, mea_rotation, mea_flip_x, mea_flip_y,
                                        spatial_rotation, spatial_flip_x, spatial_flip_y)
                entry = _align_cache.get(key)
                if entry is not None:
                    entry["alignments"][method] = alignment
                else:
                    _cache_put(_align_cache, key, {
                        "mea_mask": mea_mask, "spatial_mask": spatial_mask, "alignments": {method: alignment},
                    })

            report["mea_to_spatial"] = {
                "mea_image": mea_rel, "spatial_image": spatial_rel, "method": method,
                **alignment_numbers(alignment),
            }
        except Exception as e:
            report["mea_to_spatial"] = {"error": str(e)}

    cloupe_paths = ws.get("cloupePaths") or []
    if len(cloupe_paths) >= 2:
        try:
            entries = []
            for k, cp_rel in enumerate(cloupe_paths):
                cloupe_path = (root / cp_rel).resolve()
                img_path = find_cloupe_image(cloupe_path, root)
                if img_path is None:
                    raise ValueError(f"no reference photo found for {cp_rel}")
                rotation, flip_x, flip_y = _ws_slice_transform(ws, k)
                entries.append({"cloupe": cloupe_path, "img_path": img_path,
                                 "rotation": rotation, "flip_x": flip_x, "flip_y": flip_y})
            report["st_chain"] = cloupe_chain_report(entries)
        except Exception as e:
            report["st_chain"] = [{"error": str(e)}]

    if not supplied:
        try:
            cache_path.write_text(json.dumps({"fingerprint": fingerprint, "report": report}))
        except OSError:
            pass  # best-effort — a stale/missing on-disk cache just costs the next call a recompute
    return report


def all_experiments_alignment_report(root: Path | None = None, sessions: dict | None = None) -> list[dict]:
    """experiment_alignment_report() for every experiment under root that
    has a saved session — the unified numeric report across every
    experiment the user has actually worked through in the wizard. Skips
    experiments with no session entirely (nothing to report) rather than
    running the full mask/alignment pipeline against one that was never
    onboarded/aligned. `sessions` ({experiment: session}, read-only hosting)
    replaces the saved session for those experiments."""
    root = root or ROOT
    sessions = sessions or {}
    return [
        experiment_alignment_report(exp["name"], root=root, session=sessions.get(exp["name"]))
        for exp in find_experiments(root)
        if exp["name"] in sessions or load_session(root, exp["name"]) is not None
    ]


def alignment_report_rows(reports: list[dict]) -> list[dict]:
    """Flatten one or more experiment_alignment_report() results into flat
    rows suitable for a CSV table — one row per alignment number set (the
    MEA<->Spatial fit, each ST pair's vs-previous fit, and each ST pair's
    vs-anchor composed transform), tagged with which experiment and kind
    they came from."""
    rows = []
    for r in reports:
        exp = r["experiment"]
        m = r.get("mea_to_spatial")
        if m and "error" not in m:
            rows.append({
                "experiment": exp, "kind": "mea_to_spatial",
                "from": m["mea_image"], "to": m["spatial_image"], "method": m["method"],
                "rotation_deg": m["rotation_deg"], "scale": m["scale"],
                "translation_x": m["translation_x"], "translation_y": m["translation_y"],
                "fit_pct": m["fit_pct"],
            })
        for pair in r.get("st_chain") or []:
            if "error" in pair:
                continue
            vp = pair["vs_previous"]
            rows.append({
                "experiment": exp, "kind": "st_to_st (vs previous slice)",
                "from": pair["from"], "to": pair["to"], "method": "gpa",
                "rotation_deg": vp["rotation_deg"], "scale": vp["scale"],
                "translation_x": vp["translation_x"], "translation_y": vp["translation_y"],
                "fit_pct": vp["fit_pct"],
            })
            va = pair["vs_anchor"]
            rows.append({
                "experiment": exp, "kind": "st_to_st (vs anchor slice, composed)",
                "from": pair["from"], "to": pair["anchor"], "method": "gpa (composed)",
                "rotation_deg": va["rotation_deg"], "scale": va["scale"],
                "translation_x": va["translation_x"], "translation_y": va["translation_y"],
                "fit_pct": "",
            })
    return rows


def alignment_report_csv(reports: list[dict]) -> str:
    """CSV text for alignment_report_rows() — one downloadable file covering
    either a single experiment_alignment_report() or the full
    all_experiments_alignment_report() list."""
    import csv as _csv
    buf = io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["experiment", "kind", "from", "to", "method",
                "rotation_deg", "scale", "translation_x", "translation_y", "fit_pct"])
    for row in alignment_report_rows(reports):
        w.writerow([row["experiment"], row["kind"], row["from"], row["to"], row["method"],
                    row["rotation_deg"], row["scale"], row["translation_x"], row["translation_y"],
                    row["fit_pct"]])
    return buf.getvalue()


def merged_cloupe_spots(entries: list[dict], root: Path | None = None) -> dict:
    """Combine every capture's spot set into the anchor's (entries[0])
    pixel space.

    entries: ordered list of {"cloupe": Path, "img_path": Path,
    "rotation": int, "flip_x": bool, "flip_y": bool} — rotation/flip
    applied to each capture's own reference photo before alignment (see
    serve_cloupe_align_stream) — a spot's own cloupe-native coordinates are
    transformed to match, or the photo and its spots would drift apart
    under any rotation/flip.

    Clustering is dropped entirely in multi-capture mode — each cloupe's
    "Graph-based" clustering is an independent run with its own cluster-id
    space, not meaningfully comparable across captures, so it isn't even
    sent to the client. Gene expression is unaffected: each spot keeps its
    origin (source cloupe index + local spot index within that cloupe's own
    spot list) so per-spot and lasso gene lookups still route to the right
    .cloupe file.
    """
    root = root or ROOT
    transforms = _cloupe_align_transform(entries)  # [(mat, off, fit), ...], len == len(entries)

    from PIL import Image as _PIL
    merged: list[dict] = []
    img_paths, img_dims, n_genes_list = [], [], []
    for k, e in enumerate(entries):
        spots = _load_cloupe_spots(e["cloupe"])
        with _PIL.open(e["img_path"]) as im:
            raw_w, raw_h = im.size
        # Reported/displayed dims are the post-rotation (possibly
        # axis-swapped) ones — the frontend's canvas-extent source of
        # truth — while the raw (pre-rotation) dims feed _transform_point
        # below, which does its own rotation internally via _rotate_point.
        w, h = (raw_h, raw_w) if e["rotation"] in (90, 270) else (raw_w, raw_h)
        img_paths.append(str(e["img_path"].relative_to(root)))
        img_dims.append([w, h])
        n_genes_list.append(spots["n_genes"])

        mat, off, _fit = transforms[k]
        # Each spot carries both x/y (the shared, "warped-into-anchor" frame
        # — used for the projected/hero overlay, lasso, and MEA alignment)
        # and x_native/y_native (that spot's own capture's un-warped
        # coordinates, rotated+flipped to match its own photo — used by the
        # Spatial side panel when it's showing that capture's own reference
        # tiff, via the Z slider). For the anchor these are identical since
        # it's never warped, only (optionally) rotated/flipped.
        for i, s in enumerate(spots["spots"]):
            nx, ny = _transform_point(s["x"], s["y"], raw_w, raw_h, e["rotation"], e["flip_x"], e["flip_y"])
            if k == 0:
                x_anchor, y_anchor = nx, ny
            else:
                pt = mat @ np.array([ny, nx]) + off
                x_anchor, y_anchor = float(pt[1]), float(pt[0])
            merged.append({
                "barcode": s["barcode"], "source": k, "src_idx": i,
                "x": round(x_anchor, 1), "y": round(y_anchor, 1),
                "x_native": round(nx, 1), "y_native": round(ny, 1),
            })

    result = {
        "spots": merged,
        # One fit score per adjacent pair (length N-1) — see the module
        # comment on why these stay per-pair rather than one chain-wide number.
        "fits": [round(float(t[2]), 3) for t in transforms[1:]],
        # Shared/warped frame extent (= the anchor's) — used by the
        # projected overlay and MEA alignment, which both operate in the
        # anchor's space.
        "img_w": img_dims[0][0], "img_h": img_dims[0][1],
        # The anchor's tissue photo is now "the" Spatial reference image for
        # the rest of the wizard (spots live in its pixel space) — the
        # frontend wires wizardState.spatialPath to this so MEA alignment
        # targets it.
        "img_paths": img_paths,
        # Each capture's own native image size, for the Spatial side panel
        # when displaying that capture's own reference tiff at native scale.
        "img_dims": img_dims,
        "n_genes": n_genes_list,
    }
    # Back-compat aliases for the still-migrating (Stage 3) 2-capture
    # frontend contract — remove once the frontend reads the arrays above
    # directly instead of img_a_path/img_b_path etc.
    if len(entries) >= 2:
        result["img_a_path"] = img_paths[0]
        result["img_b_path"] = img_paths[1]
        result["img_a_w"], result["img_a_h"] = img_dims[0]
        result["img_b_w"], result["img_b_h"] = img_dims[1]
        result["n_genes_a"] = n_genes_list[0]
        result["n_genes_b"] = n_genes_list[1]
        result["fit"] = result["fits"][0]
    return result


# ── HTML/CSS/JS ───────────────────────────────────────────────────────────────
# The wizard SPA (markup, CSS, JS) lives in kairns/static/{browser.html,browser.css,browser.js}
# — see routes/kairns.py for how they're read, patched (%%VERSION%%, /kairns path
# prefix), and served. Previously an inline HTML = r"""...""" string in this file;
# split out so the flagship feature gets the same editor tooling (syntax
# highlighting, linting) as everything else, rather than being opaque Python-string
# text — see kairns/Manual-Audit.md for the rationale that was written up before this
# refactor happened.
