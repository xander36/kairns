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
        MEA/Images/*.{jpg,tif,...}
        MEA/Spots/Processed/*.brw       # 3Brain HDF5 electrophysiology
        Spatial/Images/*.{jpg,tif,...}
        Spatial/Spots/cloupe.cloupe     # 10x Visium binary (optional)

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
)
from .mea_reader import find_brw_files
from .cloupe_reader import (
    find_cloupes, find_cloupe_image, load_spots as _load_cloupe_spots,
    _is_tiff_png_cache, IMAGE_EXTS, TIFF_CACHE_SUFFIX,
)

import os
DATA_ROOT = Path(os.environ.get("KAIRNS_DATA_ROOT", Path(__file__).parent))
ROOT = DATA_ROOT   # alias used throughout this file
SERVER_VERSION = str(int(__import__("time").time()))


# ── experiment discovery ──────────────────────────────────────────────────────

def find_experiments(root: Path | None = None):
    """root defaults to the module-level ROOT (same directory as this file)
    for standalone/CLI use; routes/kairns.py always passes _DATA_ROOT
    explicitly — this used to be done by mutating the module-level ROOT
    around the call (easy to forget; caused a real bug once), so every
    ROOT-dependent function here now just takes it as a parameter instead."""
    root = root or ROOT
    experiments = []
    # Search root and one level of subdirectories (e.g. data/) for experiment folders
    search_roots = [root] + [p for p in root.iterdir() if p.is_dir() and not p.name.startswith('.') and p.name not in ('__pycache__',)]
    seen = set()
    for search_root in search_roots:
        for item in sorted(search_root.iterdir()):
            if not item.is_dir() or item in seen:
                continue
            seen.add(item)
            mea_dir     = item / "MEA"     / "Images"
            spatial_dir = item / "Spatial" / "Images"
            if not (mea_dir.exists() or spatial_dir.exists()):
                continue
            # Only "cropped" MEA photos correlate correctly with the electrode grid —
            # uncropped photos include extra background that throws off the
            # tissue-mask bounding box used by align_electrodes_to_spatial.
            mea_imgs     = sorted(p for p in mea_dir.iterdir()     if p.suffix.lower() in IMAGE_EXTS and not _is_tiff_png_cache(p) and "cropped" in p.stem.lower()) if mea_dir.exists()     else []
            spatial_imgs = sorted(p for p in spatial_dir.iterdir() if p.suffix.lower() in IMAGE_EXTS and not _is_tiff_png_cache(p)) if spatial_dir.exists() else []
            brw_files    = find_brw_files(item)
            cloupe_files = find_cloupes(item)
            experiments.append({
                "name":    item.name,
                "mea":     [str(p.relative_to(root)) for p in mea_imgs],
                "spatial": [str(p.relative_to(root)) for p in spatial_imgs],
                "brw":     [str(p.relative_to(root)) for p in brw_files],
                # "cloupe": first/primary cloupe, kept for back-compat with single-capture
                # experiments. "cloupes": the full list — >1 triggers the wizard's
                # two-capture cross-alignment prompt (see serve_cloupe_align_stream).
                "cloupe":  str(cloupe_files[0].relative_to(root)) if cloupe_files else None,
                "cloupes": [str(p.relative_to(root)) for p in cloupe_files],
            })
    return experiments


def list_experiment_images(exp_name: str, root: Path | None = None) -> list[str]:
    """Every image file anywhere under an experiment's directory.

    Used to populate the explore view's optional background-image layer
    (drawn behind the ST dot map for aesthetic framing or as a manual
    alignment reference for a foreign data format). Unlike find_experiments()'s
    mea/spatial lists — filtered to "cropped" MEA photos, top-level Images/
    folders only — this walks the whole experiment tree so any reference
    image dropped in it is selectable.
    """
    root = root or ROOT
    exp_dir = root / exp_name
    try:
        exp_dir.resolve().relative_to(root.resolve())
    except ValueError:
        return []
    if not exp_dir.is_dir():
        return []
    out = []
    for p in sorted(exp_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            continue
        if _is_tiff_png_cache(p):
            continue
        if ".cache" in p.parts or "__pycache__" in p.parts:
            continue
        out.append(str(p.relative_to(root)))
    return out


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


def serve_image(path: Path, flip_x: bool = False, flip_y: bool = False) -> tuple[bytes, str]:
    if not flip_x and not flip_y:
        suffix = path.suffix.lower()
        if suffix in (".tif", ".tiff"):
            return _source_path(path).read_bytes(), "image/jpeg"
        mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                ".bmp": "image/bmp", ".gif": "image/gif"}.get(suffix, "application/octet-stream")
        return path.read_bytes(), mime
    img = _load_flipped(path, flip_x, flip_y).convert("RGB")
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


def save_edited_image(orig_path: Path, strokes: list[dict]) -> Path:
    """Draw pen-tool strokes (see _draw_strokes) onto a copy of orig_path and
    write the result to disk (see edited_image_path for the naming rule)."""
    from PIL import Image
    img = Image.open(_source_path(orig_path))
    img.load()
    img = img.convert("RGB")
    _draw_strokes(img, strokes)
    target = edited_image_path(orig_path)
    tmp = target.with_name(target.name + ".tmp")
    img.save(tmp, format="PNG")
    tmp.replace(target)
    return target


# ── flip helpers ──────────────────────────────────────────────────────────────

def _load_flipped(path: Path, flip_x: bool, flip_y: bool):
    """Open an image and apply session-only X/Y reflections.

    flip_x mirrors left-right, flip_y mirrors top-bottom. Order doesn't matter.
    """
    from PIL import Image
    img = Image.open(_source_path(path))
    img.load()
    if flip_x:
        img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip_y:
        img = img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return img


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
                      mea_flip_x: bool, mea_flip_y: bool,
                      spatial_flip_x: bool, spatial_flip_y: bool) -> tuple:
    return (
        str(mea_path.resolve()), bool(mea_flip_x), bool(mea_flip_y),
        str(spatial_path.resolve()), bool(spatial_flip_x), bool(spatial_flip_y),
    )


def get_cached_alignment(mea_path: Path, spatial_path: Path,
                          mea_flip_x: bool, mea_flip_y: bool,
                          spatial_flip_x: bool, spatial_flip_y: bool,
                          method: str = "snug") -> dict | None:
    cached = _align_cache.get(_align_cache_key(
        mea_path, spatial_path, mea_flip_x, mea_flip_y, spatial_flip_x, spatial_flip_y
    ))
    if cached is None:
        return None
    return {
        "mea_mask":     cached["mea_mask"],
        "spatial_mask": cached["spatial_mask"],
        "alignment":    cached["alignments"].get(method),
    }


def save_manual_alignment(mea_path: Path, spatial_path: Path,
                           mea_flip_x: bool, mea_flip_y: bool,
                           spatial_flip_x: bool, spatial_flip_y: bool,
                           angle: float, scale_t1: float,
                           canvas_tx: float, canvas_ty: float) -> tuple:
    """Compute and cache a user-driven manual alignment (see
    manual_alignment_from_canvas) under _align_cache's "manual" slot,
    alongside "snug"/"gpa". Normally reuses the masks Step 2's pipeline
    already cached for this exact (path, flip) combination, but recomputes
    them fresh if that entry isn't resident — this app runs multiple
    gunicorn workers with independent memory, so "Step 2 ran" and "this
    worker's _align_cache has the masks" aren't the same thing; without this,
    a manual-alignment POST landing on a worker that didn't serve Step 2's
    pipeline would fail with a misleading "run Step 2 first" even though it
    just was. Returns the (angle, scale, tx, ty, fit) tuple written.
    """
    key = _align_cache_key(mea_path, spatial_path, mea_flip_x, mea_flip_y, spatial_flip_x, spatial_flip_y)
    entry = _align_cache.get(key)
    if entry is None:
        mea_mask = compute_mask(_load_flipped(mea_path, mea_flip_x, mea_flip_y), image_type="mea") > 0.5
        spatial_mask = compute_mask(_load_flipped(spatial_path, spatial_flip_x, spatial_flip_y), image_type="spatial") > 0.5
        entry = {"mea_mask": mea_mask, "spatial_mask": spatial_mask, "alignments": {}}
        _cache_put(_align_cache, key, entry)
    alignment = manual_alignment_from_canvas(
        entry["mea_mask"], entry["spatial_mask"], angle, scale_t1, canvas_tx, canvas_ty
    )
    entry["alignments"]["manual"] = alignment
    return alignment


def serve_pipeline_data_stream(mea_path: Path | None, spatial_path: Path,
                                 mea_flip_x: bool = False, mea_flip_y: bool = False,
                                 spatial_flip_x: bool = False, spatial_flip_y: bool = False):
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
            mea_img = _load_flipped(mea_path, mea_flip_x, mea_flip_y).convert("RGB")
            mea_steps, mea_mask = compute_pipeline_photos(mea_img, image_type="mea")
            for i, (label, im) in enumerate(mea_steps):
                yield json.dumps({
                    "type": "step", "side": "mea", "label": label,
                    "image": _step_b64(im), "index": i, "total": len(mea_steps),
                }) + "\n"
            yield json.dumps({"type": "side_done", "side": "mea"}) + "\n"

        spatial_img = _load_flipped(spatial_path, spatial_flip_x, spatial_flip_y).convert("RGB")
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
            mea_path, spatial_path, mea_flip_x, mea_flip_y, spatial_flip_x, spatial_flip_y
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


# ── Two-capture (cloupe × cloupe) footprint alignment ─────────────────────────
#
# An experiment with two .cloupe files (two independent Space Ranger runs over
# the same or related tissue) has two unrelated spot pixel-coordinate spaces.
# This registers capture B's tissue-mask footprint onto capture A's — both
# masks extracted with the same color-detection method as the existing
# Spatial↔MEA pipeline's "spatial" side — via generalized Procrustes shape
# matching (no containment assumption, unlike the MEA→Spatial "snug" search:
# two Visium captures are comparable in size, not one nested in the other).
# Confirming the result re-expresses capture B's spots in capture A's pixel
# space, so the rest of the wizard (including MEA alignment) treats the
# merged result exactly like a single Spatial image/spot set.

_cloupe_align_cache: dict[tuple, dict] = {}


def _cloupe_align_cache_key(img_a_path: Path, img_b_path: Path,
                             a_flip_x: bool = False, a_flip_y: bool = False,
                             b_flip_x: bool = False, b_flip_y: bool = False) -> tuple:
    return (
        str(img_a_path.resolve()), bool(a_flip_x), bool(a_flip_y),
        str(img_b_path.resolve()), bool(b_flip_x), bool(b_flip_y),
    )


def serve_cloupe_align_stream(img_a_path: Path, img_b_path: Path,
                               a_flip_x: bool = False, a_flip_y: bool = False,
                               b_flip_x: bool = False, b_flip_y: bool = False):
    """Yield NDJSON lines for the two-capture footprint-alignment pipeline.

    Mirrors serve_pipeline_data_stream's step-by-step shape, but both sides
    use image_type="spatial" (color detection) since both are Spatial
    reference photos, and the only alignment method offered is GPA.

    a_flip_x/a_flip_y/b_flip_x/b_flip_y: session-only reflections applied
    before mask extraction, same as the MEA↔Spatial pipeline's flip checkboxes
    — independent captures can be scanned in different orientations.
    """
    try:
        img_a = _load_flipped(img_a_path, a_flip_x, a_flip_y).convert("RGB")
        steps_a, mask_a = compute_pipeline_photos(img_a, image_type="spatial")
        for i, (label, im) in enumerate(steps_a):
            yield json.dumps({
                "type": "step", "side": "a", "label": label,
                "image": _step_b64(im), "index": i, "total": len(steps_a),
            }) + "\n"
        yield json.dumps({"type": "side_done", "side": "a"}) + "\n"

        img_b = _load_flipped(img_b_path, b_flip_x, b_flip_y).convert("RGB")
        steps_b, mask_b = compute_pipeline_photos(img_b, image_type="spatial")
        for i, (label, im) in enumerate(steps_b):
            yield json.dumps({
                "type": "step", "side": "b", "label": label,
                "image": _step_b64(im), "index": i, "total": len(steps_b),
            }) + "\n"
        yield json.dumps({"type": "side_done", "side": "b"}) + "\n"

        mask_a_bool = mask_a > 0.5
        mask_b_bool = mask_b > 0.5

        # B is the domain that warps onto A (the fixed target) — matches
        # get_animation_data's (mea=domain, spatial=target) animation roles,
        # so passing B in the "mea" slot below animates it turning/scaling
        # onto A exactly as the alignment transform below describes.
        align = _find_alignment_gpa(mask_b_bool, mask_a_bool)

        _, _, b_photo, a_photo, anims = get_animation_data(
            img_b, img_a, mea_mask=mask_b_bool, spatial_mask=mask_a_bool,
            alignments={"gpa": align},
        )

        _cache_put(_cloupe_align_cache, _cloupe_align_cache_key(
            img_a_path, img_b_path, a_flip_x, a_flip_y, b_flip_x, b_flip_y
        ), {
            "mask_a": mask_a_bool, "mask_b": mask_b_bool, "alignment": align,
        })

        yield json.dumps({
            "type": "final",
            "a_mask_img": _step_b64(steps_a[-1][1]),
            "b_mask_img": _step_b64(steps_b[-1][1]),
            "a_photo":    _rgba_b64(a_photo),
            "b_photo":    _rgba_b64(b_photo),
            "alignment":  anims["gpa"],
        }) + "\n"
    except Exception as e:
        yield json.dumps({"type": "error", "message": str(e)}) + "\n"


def _cloupe_align_transform(img_a_path: Path, img_b_path: Path,
                             a_flip_x: bool = False, a_flip_y: bool = False,
                             b_flip_x: bool = False, b_flip_y: bool = False):
    """(mat, off, fit) mapping a point in capture B's (flipped) pixel space to
    capture A's (flipped) pixel space, using a cached alignment from
    serve_cloupe_align_stream if one was already computed for this image pair
    + flip combination, else computing it fresh."""
    cache_key = _cloupe_align_cache_key(img_a_path, img_b_path, a_flip_x, a_flip_y, b_flip_x, b_flip_y)
    cached = _cloupe_align_cache.get(cache_key)
    if cached is not None:
        mask_a, mask_b, alignment = cached["mask_a"], cached["mask_b"], cached["alignment"]
    else:
        img_a = _load_flipped(img_a_path, a_flip_x, a_flip_y).convert("RGB")
        img_b = _load_flipped(img_b_path, b_flip_x, b_flip_y).convert("RGB")
        mask_a = compute_mask(img_a, image_type="spatial") > 0.5
        mask_b = compute_mask(img_b, image_type="spatial") > 0.5
        alignment = _find_alignment_gpa(mask_b, mask_a)
        # Computed fresh (e.g. /api/cloupe_merge_spots called without a prior
        # /api/cloupe_align_stream run) — cache it so a repeat call for the
        # same image pair + flip combo doesn't redo this ~2s computation.
        _cache_put(_cloupe_align_cache, cache_key, {
            "mask_a": mask_a, "mask_b": mask_b, "alignment": alignment,
        })

    angle, scale, tx, ty, fit = alignment
    cos_a, sin_a = float(np.cos(angle)), float(np.sin(angle))
    mat = scale * np.array([[cos_a, sin_a], [-sin_a, cos_a]])
    ys, xs = np.where(mask_b); c_d = np.array([ys.mean(), xs.mean()])
    ys, xs = np.where(mask_a); c_s = np.array([ys.mean(), xs.mean()])
    off = c_s - mat @ c_d + np.array([ty, tx])
    return mat, off, float(fit)


def _flip_point(x: float, y: float, w: int, h: int, flip_x: bool, flip_y: bool) -> tuple[float, float]:
    """Mirror a point in an image's own pixel space to match _load_flipped()'s
    reflection of that same image — same convention as the single-capture
    explore view's `expSpots.forEach(s => s.x = expSpatialW - s.x)`, just
    computed server-side here since two spot sets are being merged."""
    if flip_x:
        x = w - x
    if flip_y:
        y = h - y
    return x, y


def merged_cloupe_spots(cloupe_a: Path, cloupe_b: Path, img_a_path: Path, img_b_path: Path,
                         a_flip_x: bool = False, a_flip_y: bool = False,
                         b_flip_x: bool = False, b_flip_y: bool = False,
                         root: Path | None = None) -> dict:
    """Combine two cloupes' spot sets into capture A's pixel space.

    a_flip_x/a_flip_y/b_flip_x/b_flip_y: reflections applied to each capture's
    own reference photo before alignment (see serve_cloupe_align_stream) — a
    spot's own cloupe-native coordinates are mirrored to match, or the photo
    and its spots would drift apart under any flip.

    Clustering is dropped entirely in two-capture mode — each cloupe's
    "Graph-based" clustering is an independent run with its own cluster-id
    space, not meaningfully comparable across captures, so it isn't even
    sent to the client. Gene expression is unaffected: each spot keeps its
    origin (source cloupe + local spot index within that cloupe's own spot
    list) so per-spot and lasso gene lookups still route to the right
    .cloupe file.
    """
    root = root or ROOT
    spots_a = _load_cloupe_spots(cloupe_a)
    spots_b = _load_cloupe_spots(cloupe_b)
    mat, off, fit = _cloupe_align_transform(img_a_path, img_b_path, a_flip_x, a_flip_y, b_flip_x, b_flip_y)

    from PIL import Image as _PIL
    with _PIL.open(img_a_path) as im:
        img_a_w, img_a_h = im.size
    with _PIL.open(img_b_path) as im:
        img_b_w, img_b_h = im.size

    # Each spot carries both x/y (the shared, "warped-into-A" frame — used for
    # the projected/hero overlay, lasso, and MEA alignment) and x_native/y_native
    # (that spot's own capture's un-warped coordinates, flip-mirrored to match
    # its own photo — used by the Spatial side panel when it's showing that
    # capture's own reference tiff, via the Z slider). For capture A these are
    # identical since A is never warped, only (optionally) flipped.
    merged = []
    for i, s in enumerate(spots_a["spots"]):
        nx, ny = _flip_point(s["x"], s["y"], img_a_w, img_a_h, a_flip_x, a_flip_y)
        merged.append({
            "barcode": s["barcode"], "source": "a", "src_idx": i,
            "x": round(nx, 1), "y": round(ny, 1),
            "x_native": round(nx, 1), "y_native": round(ny, 1),
        })
    for i, s in enumerate(spots_b["spots"]):
        nx, ny = _flip_point(s["x"], s["y"], img_b_w, img_b_h, b_flip_x, b_flip_y)
        pt = mat @ np.array([ny, nx]) + off
        merged.append({
            "barcode": s["barcode"], "source": "b", "src_idx": i,
            "x": round(float(pt[1]), 1), "y": round(float(pt[0]), 1),
            "x_native": round(nx, 1), "y_native": round(ny, 1),
        })

    return {
        "spots": merged,
        "fit":   round(fit, 3),
        # Shared/warped frame extent (= capture A's) — used by the projected
        # overlay and MEA alignment, which both operate in capture A's space.
        "img_w": img_a_w, "img_h": img_a_h,
        # Capture A's tissue photo is now "the" Spatial reference image for the
        # rest of the wizard (spots live in its pixel space) — the frontend
        # wires wizardState.spatialPath to this so MEA alignment targets it.
        "img_a_path": str(img_a_path.relative_to(root)),
        "img_b_path": str(img_b_path.relative_to(root)),
        # Each capture's own native image size, for the Spatial side panel
        # when displaying that capture's own reference tiff at native scale.
        "img_a_w": img_a_w, "img_a_h": img_a_h,
        "img_b_w": img_b_w, "img_b_h": img_b_h,
        "n_genes_a": spots_a["n_genes"],
        "n_genes_b": spots_b["n_genes"],
    }


# ── HTML/CSS/JS ───────────────────────────────────────────────────────────────
# The wizard SPA (markup, CSS, JS) lives in kairns/static/{browser.html,browser.css,browser.js}
# — see routes/kairns.py for how they're read, patched (%%VERSION%%, /kairns path
# prefix), and served. Previously an inline HTML = r"""...""" string in this file;
# split out so the flagship feature gets the same editor tooling (syntax
# highlighting, linting) as everything else, rather than being opaque Python-string
# text — see kairns/Manual-Audit.md for the rationale that was written up before this
# refactor happened.
