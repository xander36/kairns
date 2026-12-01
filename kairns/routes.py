import json
import math
import os
import re
import sys
from pathlib import Path
from flask import Blueprint, Response, abort, jsonify, render_template, request, stream_with_context, url_for
from werkzeug.utils import secure_filename


def _pkg_dir() -> Path:
    """Directory holding this package's bundled resources (static/, data/).
    Normally the source tree's kairns/ dir; when frozen into a PyInstaller
    onefile executable, bundled data files live under the onefile runtime's
    extraction dir, sys._MEIPASS — see kairns.spec's `datas` entries for how
    kairns/static and kairns/templates end up there. (Python modules aren't
    affected by this — they're compiled into the binary and imported
    normally via the package's regular dotted-import machinery.)"""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "kairns"
    return Path(__file__).resolve().parent


_KAIRNS_SRC = _pkg_dir()

from . import browser as _b
from .mea_reader import (
    load_summary as _brw_summary,
    load_trace as _brw_trace,
    load_window_rms as _brw_window_rms,
)
from .cloupe_reader import (
    load_spots as _cloupe_spots,
    load_gene_expr as _cloupe_gene_expr,
    load_gene_expr_compare as _cloupe_gene_compare,
    load_gene_expr_compare_merged as _cloupe_gene_compare_merged,
    export_gene_expr_csv as _cloupe_gene_compare_csv,
    export_gene_expr_csv_merged as _cloupe_gene_compare_csv_merged,
    load_gene_expr_compare_multi as _cloupe_gene_compare_multi,
    export_gene_expr_csv_multi as _cloupe_gene_compare_csv_multi,
)
from .tissue_mask import align_electrodes_to_spatial

# Experiment data lives outside the repo/bundle entirely (it's tens of GB of
# imaging + electrophysiology data, not something to ship in a git repo or an
# executable) — point it at wherever it actually lives on disk. Resolution
# order: KAIRNS_DATA_ROOT env var (scripted/dev use, always wins) > the last
# directory chosen via the landing page's "Data Directory" picker (persisted
# to _CONFIG_PATH, see set_data_root/api_data_root) > a "data" folder next to
# the project (source tree) or next to the executable (frozen build) — never
# inside _KAIRNS_SRC, which for a frozen build is the onefile's temporary
# extraction dir.
_APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else _KAIRNS_SRC.parent
_CONFIG_PATH = _APP_DIR / ".kairns_config.json"
_DEFAULT_DATA_ROOT = _APP_DIR / "data"


def _load_config() -> dict:
    if _CONFIG_PATH.exists():
        try:
            return json.loads(_CONFIG_PATH.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_config(config: dict) -> None:
    _CONFIG_PATH.write_text(json.dumps(config))


def _resolve_data_root() -> Path:
    env_val = os.environ.get("KAIRNS_DATA_ROOT")
    if env_val:
        return Path(env_val).resolve()
    saved = _load_config().get("data_root")
    if saved:
        return Path(saved).resolve()
    return _DEFAULT_DATA_ROOT.resolve()


_DATA_ROOT = _resolve_data_root()
_DATA_ROOT.mkdir(parents=True, exist_ok=True)  # first run: nothing to browse yet, not an error
_KAIRNS_STATIC = _KAIRNS_SRC / "static"

# Set by app.py right after creating the pywebview window, so routes can
# trigger a native folder-picker dialog (see api_data_root_browse). Stays
# None in headless mode (KAIRNS_NO_BROWSER=1), where browsing simply isn't
# offered.
_webview_window = None


def set_webview_window(window) -> None:
    global _webview_window
    _webview_window = window


def set_data_root(new_root: Path) -> None:
    """Change the active data directory at runtime (see the landing page's
    "Data Directory" section / api_data_root*) — every route reads the bare
    module global _DATA_ROOT on each request, so reassigning it here takes
    effect immediately, no restart needed. Persisted to _CONFIG_PATH so it's
    remembered on the next launch too."""
    global _DATA_ROOT
    new_root = new_root.resolve()
    new_root.mkdir(parents=True, exist_ok=True)
    _DATA_ROOT = new_root
    config = _load_config()
    config["data_root"] = str(new_root)
    _save_config(config)


# One program, two front doors: the desktop app (app.py) mounts this blueprint
# at the site root; a website can mount the very same package under a prefix
# (Remote ARC: /kairns) — register it with url_prefix=... and every page/API
# URL follows, because the pages build their URLs from _base() (KAIRNS_BASE in
# the JS) instead of assuming "/". Templates live under templates/kairns/ so
# they can't collide with a host site's own index.html.
kairns = Blueprint("kairns", __name__, template_folder="templates")

# Hosted mode (KAIRNS_HOSTED=1, set by a website that mounts this package):
# the data directory is fixed by the host, so the landing page hides the
# Data Directory picker and the data_root routes neither reveal nor change
# the server path. KAIRNS_HOME_URL/KAIRNS_HOME_LABEL add a "back to the host
# site" link to the landing page.
_HOSTED = bool(os.environ.get("KAIRNS_HOSTED"))
# Read-only data (KAIRNS_READONLY=1 — e.g. a public website): nobody can
# permanently change configuration or experiment files through the app.
# Onboarding, slice order, session saves and uploads are refused; the wizard
# keeps a visitor's progress in their own browser instead (localStorage, see
# browser.js's session store), starting from the server's saved session; a
# pen-tool touch-up goes to a scratch copy only their session refers to (see
# browser.scratch_edited_image_path). Derived caches (summaries, expression
# matrices, previews) are still written — they never change any result.
_READONLY = bool(os.environ.get("KAIRNS_READONLY"))
_READONLY_MSG = ("This copy of Kairns is read-only: your changes are kept in your own "
                 "browser session, not saved on the server.")


def _readonly_refusal():
    return jsonify({"error": _READONLY_MSG, "readonly": True}), 403


_HOME_URL = os.environ.get("KAIRNS_HOME_URL") or None
_HOME_LABEL = os.environ.get("KAIRNS_HOME_LABEL") or "Home"


def _base() -> str:
    """Where this blueprint is mounted: '' at a site root, e.g. '/kairns'
    when hosted under a prefix."""
    return url_for("kairns.index").rstrip("/")


def _page(template: str):
    return render_template(template, base=_base(), hosted=_HOSTED, readonly=_READONLY,
                           home_url=_HOME_URL, home_label=_HOME_LABEL)


# The wizard SPA's markup/CSS/JS live as real files under kairns/static/ (not
# inline Python strings — see kairns/Manual-Audit.md for why that changed).
# browser.html gets %%VERSION%% substituted once and %%BASE%% (the mount
# point) per request; browser.js/css are served as-is — the JS builds every
# URL from KAIRNS_BASE, so no path rewriting is needed wherever it's mounted.
_HTML = ((_KAIRNS_STATIC / "browser.html").read_text(encoding="utf-8")
         .replace("%%VERSION%%", _b.SERVER_VERSION)
         .replace("%%READONLY%%", "true" if _READONLY else "false"))
_BROWSER_JS_BYTES = (_KAIRNS_STATIC / "browser.js").read_bytes()
_BROWSER_CSS_BYTES = (_KAIRNS_STATIC / "browser.css").read_bytes()
# Shared design tokens (colors/radius/font/button+badge/legend-swatch) — linked
# from index.html, onboard.html, and browser.html alike, so the three surfaces
# draw from one palette instead of three independently-invented ones.
_THEME_CSS_BYTES = (_KAIRNS_STATIC / "theme.css").read_bytes()


def _validate_path(p: Path) -> Path:
    """The security boundary for every path-taking route in this file:
    confirm p resolves to a descendant of _DATA_ROOT (403 otherwise — blocks
    path traversal via '..' or symlinks) and actually exists (404). Kept as
    one function so there's a single place to audit/harden this check,
    rather than the same three lines duplicated per call style."""
    try:
        rel = p.resolve().relative_to(_DATA_ROOT.resolve())
    except ValueError:
        abort(403)
    if not p.exists():
        abort(404)
    if rel.parts and rel.parts[0] == _b.SCRATCH_DIR_NAME:
        try:
            os.utime(p)   # in use: keep this scratch copy out of the next prune
        except OSError:
            pass
    return p


def _vp(*rels):
    """Validate one or more ROOT-relative path strings from the request."""
    return [_validate_path(_DATA_ROOT / rel) for rel in rels]


def _validate_abs(p: Path | None) -> Path:
    """Like _vp but for an already-absolute path derived server-side
    (e.g. find_cloupe_image's result) rather than a request-supplied
    ROOT-relative string."""
    if p is None:
        abort(404)
    return _validate_path(p)


@kairns.route("/")
def index():
    return _page("kairns/index.html")


@kairns.route("/api/data_root", methods=["GET"])
def api_data_root_get():
    if _HOSTED:   # the host fixes the data directory; don't reveal server paths
        return jsonify({"path": "", "env_locked": True, "browse_available": False, "hosted": True})
    return jsonify({
        "path": str(_DATA_ROOT),
        "env_locked": bool(os.environ.get("KAIRNS_DATA_ROOT")),
        "browse_available": _webview_window is not None,
    })


@kairns.route("/api/data_root", methods=["POST"])
def api_data_root_post():
    if _HOSTED:
        return jsonify({"error": "The data directory is fixed on this site."}), 403
    if os.environ.get("KAIRNS_DATA_ROOT"):
        return jsonify({"error": "KAIRNS_DATA_ROOT is set in the environment and takes "
                                  "precedence — unset it to change the data directory here."}), 400
    body = request.get_json(silent=True) or {}
    path_str = (body.get("path") or "").strip()
    if not path_str:
        return jsonify({"error": "Path is required."}), 400
    new_root = Path(path_str).expanduser()
    try:
        new_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return jsonify({"error": f"Couldn't create/access that directory: {exc}"}), 400
    if not new_root.is_dir():
        return jsonify({"error": "Not a directory."}), 400
    set_data_root(new_root)
    return jsonify({"path": str(_DATA_ROOT)})


@kairns.route("/api/data_root/browse", methods=["POST"])
def api_data_root_browse():
    if _HOSTED:
        return jsonify({"error": "The data directory is fixed on this site."}), 403
    if os.environ.get("KAIRNS_DATA_ROOT"):
        return jsonify({"error": "KAIRNS_DATA_ROOT is set in the environment and takes "
                                  "precedence — unset it to change the data directory here."}), 400
    if _webview_window is None:
        return jsonify({"error": "Native folder picker isn't available (running headless)."}), 400
    import webview
    result = _webview_window.create_file_dialog(webview.FOLDER_DIALOG, directory=str(_DATA_ROOT))
    if not result:
        return jsonify({"path": str(_DATA_ROOT), "cancelled": True})
    set_data_root(Path(result[0]))
    return jsonify({"path": str(_DATA_ROOT)})


@kairns.route("/browser/")
def browser():
    return Response(_HTML.replace("%%BASE%%", _base()), content_type="text/html; charset=utf-8")


@kairns.route("/static/browser.js")
def browser_js():
    return Response(_BROWSER_JS_BYTES, content_type="application/javascript; charset=utf-8")


@kairns.route("/static/browser.css")
def browser_css():
    return Response(_BROWSER_CSS_BYTES, content_type="text/css; charset=utf-8")


@kairns.route("/static/theme.css")
def theme_css():
    return Response(_THEME_CSS_BYTES, content_type="text/css; charset=utf-8")


@kairns.route("/api/experiments")
def api_experiments():
    """Step 1's only data source — onboarded experiments only (see
    _b.find_onboarded_experiments). An experiment discovered under
    _DATA_ROOT but not yet onboarded (see /onboard/) simply doesn't appear
    here."""
    return jsonify(_b.find_onboarded_experiments(_DATA_ROOT))


def _flip_arg(name):
    return request.args.get(name, "0") == "1"


_VALID_ROTATIONS = {0, 90, 180, 270}


def _rotation_arg(name):
    try:
        v = int(request.args.get(name, "0"))
    except ValueError:
        return 0
    return v if v in _VALID_ROTATIONS else 0


def _rotation_val(v):
    try:
        v = int(v or 0)
    except (TypeError, ValueError):
        return 0
    return v if v in _VALID_ROTATIONS else 0


@kairns.route("/api/experiment_images")
def api_experiment_images():
    exp_name = request.args.get("exp", "")
    if not exp_name or not _EXP_NAME_RE.match(exp_name):
        return jsonify([])
    return jsonify(_b.list_experiment_images(exp_name, _DATA_ROOT))


@kairns.route("/img")
def api_img():
    paths = _vp(request.args.get("path", ""))
    data, mime = _b.serve_image(paths[0], _rotation_arg("rotation"), _flip_arg("flip_x"), _flip_arg("flip_y"))
    return Response(data, mimetype=mime)


_MAX_STROKE_POINTS = 20000  # sanity cap on total points across all strokes in one save


@kairns.route("/api/save_edited_image", methods=["POST"])
def api_save_edited_image():
    body = request.get_json(silent=True) or {}
    rel_path = body.get("path", "")
    strokes = body.get("strokes")
    if not rel_path or not isinstance(strokes, list) or not strokes:
        abort(400)
    total_pts = sum(len(s.get("pts") or []) for s in strokes if isinstance(s, dict))
    if total_pts == 0 or total_pts > _MAX_STROKE_POINTS:
        abort(400)
    orig = _validate_path(_DATA_ROOT / rel_path)
    if _READONLY:
        # A scratch copy that only this visitor's session refers to — never a
        # write into the experiment folder, never a new onboarding default.
        target = _b.scratch_edited_image_path(_DATA_ROOT, rel_path, strokes)
        try:
            _b.save_edited_image(orig, strokes, target=target)
        except Exception:
            abort(400)
        _b.prune_scratch(_DATA_ROOT)
        return jsonify({"path": str(target.relative_to(_DATA_ROOT)), "scratch": True})
    try:
        target = _b.save_edited_image(orig, strokes)
    except Exception:
        abort(400)
    new_rel = str(target.relative_to(_DATA_ROOT))
    # Policy: an edit promotes the touched-up image to be the new onboarded
    # default for whatever data file the original was the reference for —
    # see _b.update_onboarding_reference.
    _b.update_onboarding_reference(_DATA_ROOT, rel_path.split("/")[0], rel_path, new_rel)
    return jsonify({"path": new_rel})


@kairns.route("/pipeline_stream")
def api_pipeline_stream():
    mea_arg = request.args.get("mea", "")
    (spatial_path,) = _vp(request.args.get("spatial", ""))
    mea_path = _vp(mea_arg)[0] if mea_arg else None
    gen = _b.serve_pipeline_data_stream(
        mea_path, spatial_path,
        _rotation_arg("mea_rotation"), _flip_arg("mea_flip_x"), _flip_arg("mea_flip_y"),
        _rotation_arg("spatial_rotation"), _flip_arg("spatial_flip_x"), _flip_arg("spatial_flip_y"),
    )
    return Response(stream_with_context(gen), mimetype="application/x-ndjson")


@kairns.route("/api/brw_summary")
def api_brw_summary():
    paths = _vp(request.args.get("path", ""))
    return jsonify(_brw_summary(paths[0]))


@kairns.route("/api/brw_trace")
def api_brw_trace():
    paths = _vp(request.args.get("path", ""))
    ch  = int(request.args.get("ch", 0))
    t   = float(request.args.get("t", 0))
    dur = float(request.args.get("dur", 10))
    return jsonify(_brw_trace(paths[0], ch, t, dur))


@kairns.route("/api/brw_window_rms")
def api_brw_window_rms():
    paths = _vp(request.args.get("path", ""))
    t   = float(request.args.get("t", 0))
    win = float(request.args.get("window", 2))
    return jsonify(_brw_window_rms(paths[0], t, win))


@kairns.route("/api/electrode_spatial_coords")
def api_electrode_spatial_coords():
    paths = _vp(
        request.args.get("mea", ""),
        request.args.get("spatial", ""),
        request.args.get("brw", ""),
    )
    summary = _brw_summary(paths[2])
    mea_rotation = _rotation_arg("mea_rotation")
    mea_flip_x = _flip_arg("mea_flip_x")
    mea_flip_y = _flip_arg("mea_flip_y")
    spatial_rotation = _rotation_arg("spatial_rotation")
    spatial_flip_x = _flip_arg("spatial_flip_x")
    spatial_flip_y = _flip_arg("spatial_flip_y")
    align_method = request.args.get("align_method", "snug")

    # Manual alignment is 4 client-held numbers (angle/scale_t1/canvas_tx/
    # canvas_ty), not a server-computed search result — the "manual" slot in
    # _align_cache that /api/manual_alignment writes only exists in the
    # memory of whichever gunicorn worker handled that POST (this app runs
    # with multiple workers; _align_cache is a plain in-process dict, not
    # shared). If this request lands on a different worker, cached["alignment"]
    # comes back None and used to silently fall through to the algorithmic
    # (snug) branch below — reproducing the manual override correctly only
    # when you got lucky with worker routing. Accepting the 4 numbers here
    # and recomputing via manual_alignment_from_canvas (cheap — just the
    # closed-form transform + one fit-score call, not a search) makes this
    # request self-sufficient regardless of which worker serves it.
    manual_params = None
    if align_method == "manual":
        try:
            manual_params = tuple(float(request.args[k]) for k in
                                   ("manual_angle", "manual_scale_t1", "manual_canvas_tx", "manual_canvas_ty"))
        except (KeyError, ValueError):
            manual_params = None

    cached = _b.get_cached_alignment(paths[0], paths[1], mea_rotation, mea_flip_x, mea_flip_y,
                                      spatial_rotation, spatial_flip_x, spatial_flip_y, method=align_method)
    if cached and cached["alignment"] is not None and manual_params is None:
        mea_mask, spatial_mask, alignment = cached["mea_mask"], cached["spatial_mask"], cached["alignment"]
    else:
        # Either no Step 2 run has been cached yet for this (path, flip) combo,
        # or one has but not for this align_method (get_cached_alignment still
        # returns the cached masks with alignment=None in that case), or the
        # client supplied manual params that should override whatever (if
        # anything) is cached — reuse whatever masks are already cached and
        # only (re)compute the alignment.
        if cached:
            mea_mask, spatial_mask = cached["mea_mask"], cached["spatial_mask"]
        else:
            mea_mask = _b.compute_mask(_b._load_flipped(paths[0], mea_rotation, mea_flip_x, mea_flip_y), image_type="mea") > 0.5
            spatial_mask = _b.compute_mask(_b._load_flipped(paths[1], spatial_rotation, spatial_flip_x, spatial_flip_y), image_type="spatial") > 0.5

        if manual_params is not None:
            alignment = _b.manual_alignment_from_canvas(mea_mask, spatial_mask, *manual_params)
        else:
            alignment = (_b._find_alignment_gpa if align_method == "gpa" else _b._find_alignment)(mea_mask, spatial_mask)

        # Write back so a later Step 2 rerun or another Step 3 call for this
        # exact (path, flip, method) reuses this instead of recomputing —
        # mirrors _cloupe_align_transform's cache-then-write-back in browser.py.
        key = _b._align_cache_key(paths[0], paths[1], mea_rotation, mea_flip_x, mea_flip_y,
                                   spatial_rotation, spatial_flip_x, spatial_flip_y)
        entry = _b._align_cache.get(key)
        if entry is not None:
            entry["alignments"][align_method] = alignment
        else:
            _b._cache_put(_b._align_cache, key, {
                "mea_mask": mea_mask, "spatial_mask": spatial_mask,
                "alignments": {align_method: alignment},
            })

    projected, fit, debug, outlines = align_electrodes_to_spatial(
        None, None, summary["channels"], mea_rotation, mea_flip_x, mea_flip_y,
        mea_mask=mea_mask, spatial_mask=spatial_mask, alignment=alignment,
        method=align_method,
    )
    return jsonify({"electrodes": projected, "fit": round(fit, 3), "debug": debug, "outlines": outlines})


@kairns.route("/api/manual_alignment", methods=["POST"])
def api_manual_alignment():
    body = request.get_json(silent=True) or {}
    try:
        mea_rel, spatial_rel = body["mea"], body["spatial"]
        angle = float(body["angle"]); scale_t1 = float(body["scale_t1"])
        canvas_tx = float(body["canvas_tx"]); canvas_ty = float(body["canvas_ty"])
    except (KeyError, TypeError, ValueError):
        abort(400)
    mea_path, spatial_path = _vp(mea_rel, spatial_rel)

    angle_out, scale_out, tx_out, ty_out, fit = _b.save_manual_alignment(
        mea_path, spatial_path,
        _rotation_val(body.get("mea_rotation")), bool(body.get("mea_flip_x")), bool(body.get("mea_flip_y")),
        _rotation_val(body.get("spatial_rotation")), bool(body.get("spatial_flip_x")), bool(body.get("spatial_flip_y")),
        angle, scale_t1, canvas_tx, canvas_ty,
    )
    return jsonify({
        "fit": round(fit, 3),
        "rot_deg": round(math.degrees(angle_out), 1),
        "scale_raw": round(scale_out, 4),
        "tx": round(tx_out, 1),
        "ty": round(ty_out, 1),
    })


@kairns.route("/api/alignment_animation")
def api_alignment_animation():
    """mea_photo/spatial_photo/alignment for Explore's small "MEA -> Spatial
    Alignment" preview panel, for one already-decided method — used when a
    saved session resumes straight into Explore (see restoreSessionState()
    in browser.js), since the pipeline view that normally produces this data
    is never revisited on that path. Deliberately GET + query params
    (mirrors /api/electrode_spatial_coords), not the pipeline_stream POST —
    this reuses cached masks when resident and skips the per-step
    segmentation images entirely, so it's cheap enough to call on demand."""
    paths = _vp(request.args.get("mea", ""), request.args.get("spatial", ""))
    align_method = request.args.get("align_method", "snug")

    manual_params = None
    if align_method == "manual":
        try:
            manual_params = tuple(float(request.args[k]) for k in
                                   ("manual_angle", "manual_scale_t1", "manual_canvas_tx", "manual_canvas_ty"))
        except (KeyError, ValueError):
            return jsonify({"error": "manual alignment requires manual_angle/manual_scale_t1/manual_canvas_tx/manual_canvas_ty"}), 400

    try:
        data = _b.get_alignment_animation(
            paths[0], paths[1],
            _rotation_arg("mea_rotation"), _flip_arg("mea_flip_x"), _flip_arg("mea_flip_y"),
            _rotation_arg("spatial_rotation"), _flip_arg("spatial_flip_x"), _flip_arg("spatial_flip_y"),
            method=align_method, manual_params=manual_params,
        )
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(data)


@kairns.route("/api/cloupe_spots")
def api_cloupe_spots():
    paths = _vp(request.args.get("path", ""))
    from PIL import Image as _PIL
    spots_data = _cloupe_spots(paths[0])
    # _b.find_cloupe_image classifies the whole experiment directory rather
    # than assuming a fixed layout, so this resolves correctly regardless of
    # whether the cloupe lives under a curated Spatial/Spots/ folder, a raw
    # Spatial/SpaceRangerOuts/outs/ dump, or an unstructured experiment dir.
    img = _b.find_cloupe_image(paths[0], _DATA_ROOT)
    img_w, img_h = 3000, 3000
    if img is not None:
        with _PIL.open(img) as im:
            img_w, img_h = im.size
    if _rotation_arg("rotation") in (90, 270):
        img_w, img_h = img_h, img_w
    return jsonify({**spots_data, "img_w": img_w, "img_h": img_h})


@kairns.route("/api/cloupe_gene_expr")
def api_cloupe_gene_expr():
    paths    = _vp(request.args.get("path", ""))
    spot_idx = int(request.args.get("spot", 0))
    top_n    = int(request.args.get("n", 25))
    return jsonify(_cloupe_gene_expr(paths[0], spot_idx, top_n))


def _request_args():
    """GET query args or POST JSON body, whichever this request used. POST is
    needed once a lasso selection's uni/loc index list gets long enough that
    a GET query string overflows gunicorn's request-line size limit (~4KB)
    and comes back as an HTML 400 page, which the frontend's r.json() then
    fails to parse. GET is kept for convenience (small selections, manual
    testing) — used by both /api/cloupe_gene_compare and its _csv sibling."""
    if request.method == "POST":
        return request.get_json(silent=True) or request.args
    return request.args


def _int_list(args, key: str) -> list[int]:
    return [int(s) for s in str(args.get(key, "")).split(",") if s.strip()]


@kairns.route("/api/cloupe_gene_compare", methods=["GET", "POST"])
def api_cloupe_gene_compare():
    # A Universe/Local lasso selection is always single-capture — the explore
    # view's Z slider shows one capture's spots at a time. The optional
    # path_b/uni_b/loc_b args are for the two-capture "A vs B" lasso mode
    # instead: one shared region compared across both aligned .cloupe files.
    args = _request_args()
    paths    = _vp(args.get("path", ""))
    uni_idxs = _int_list(args, "uni")
    loc_idxs = _int_list(args, "loc")
    top_n    = int(args.get("n", 12))
    path_b_arg = args.get("path_b", "")
    if path_b_arg:
        (path_b,) = _vp(path_b_arg)
        uni_b = _int_list(args, "uni_b")
        loc_b = _int_list(args, "loc_b")
        return jsonify(_cloupe_gene_compare_merged(
            [(paths[0], uni_idxs, loc_idxs), (path_b, uni_b, loc_b)], top_n))
    return jsonify(_cloupe_gene_compare(paths[0], uni_idxs, loc_idxs, top_n))


_LABEL_RE = re.compile(r"[^A-Za-z0-9 _-]")


def _safe_label(s: str) -> str:
    """Query-supplied region labels end up in a Content-Disposition header
    and filename — strip to a safe charset rather than trusting the request."""
    return _LABEL_RE.sub("", s)[:40] or "Region"


@kairns.route("/api/cloupe_gene_compare_csv", methods=["GET", "POST"])
def api_cloupe_gene_compare_csv():
    """CSV counterpart of /api/cloupe_gene_compare — same params (plus
    a_label/b_label for the header/filename), but returns every expressed
    gene as a downloadable file rather than the sidebar chart's top_n JSON,
    for offline/reproducible analysis outside the browser."""
    args = _request_args()
    paths    = _vp(args.get("path", ""))
    uni_idxs = _int_list(args, "uni")
    loc_idxs = _int_list(args, "loc")
    a_label  = _safe_label(args.get("a_label", "Universe"))
    b_label  = _safe_label(args.get("b_label", "Local"))
    path_b_arg = args.get("path_b", "")
    if path_b_arg:
        (path_b,) = _vp(path_b_arg)
        uni_b = _int_list(args, "uni_b")
        loc_b = _int_list(args, "loc_b")
        csv_text = _cloupe_gene_compare_csv_merged(
            [(paths[0], uni_idxs, loc_idxs), (path_b, uni_b, loc_b)], a_label, b_label)
    else:
        csv_text = _cloupe_gene_compare_csv(paths[0], uni_idxs, loc_idxs, a_label, b_label)
    fname = f"kairns_{b_label}_vs_{a_label}.csv".replace(" ", "_")
    return Response(csv_text, mimetype="text/csv",
                     headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def _parse_gene_compare_sources(body: dict) -> list[tuple]:
    """Shared by the two /api/cloupe_gene_compare_multi* routes below —
    validates+resolves a POST body's {"sources": [{"path":..., "indices":
    [...]}, ...]} into cloupe_reader's sources shape. Raises ValueError on
    a malformed body (caught by each route the same way _parse_cloupe_entries
    is caught by the chain-alignment routes)."""
    raw = body.get("sources")
    if not isinstance(raw, list) or not raw:
        raise ValueError("sources must be a non-empty array.")
    sources = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("path"):
            raise ValueError("each source needs a 'path'.")
        (path,) = _vp(item["path"])
        indices = [int(i) for i in (item.get("indices") or [])]
        sources.append((path, indices))
    return sources


@kairns.route("/api/cloupe_gene_compare_multi", methods=["POST"])
def api_cloupe_gene_compare_multi():
    """Multi-capture "Slice vs Slice" lasso comparison — one lassoed
    region's gene expression shown across every aligned slice at once (see
    cloupe_reader.load_gene_expr_compare_multi), rather than the single
    pairwise A-vs-B ratio /api/cloupe_gene_compare's path_b variant gives.
    POST-only — the source list is inherently variable-length, same
    reasoning as the chain-alignment routes above.

    Body: {"sources": [{"path": <cloupe root-relative>, "indices": [int, ...]}, ...], "n": 12}
    """
    body = request.get_json(silent=True) or {}
    try:
        sources = _parse_gene_compare_sources(body)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    top_n = int(body.get("n", 12))
    return jsonify(_cloupe_gene_compare_multi(sources, top_n))


@kairns.route("/api/cloupe_gene_compare_multi_csv", methods=["POST"])
def api_cloupe_gene_compare_multi_csv():
    """CSV counterpart of /api/cloupe_gene_compare_multi — every expressed
    gene (not just the chart's top_n), one column per slice.

    Body: {"sources": [...], "labels": [str, ...]} — same sources shape as
    above; labels must be the same length as sources (falls back to
    "Slice 1", "Slice 2", ... if omitted/mismatched)."""
    body = request.get_json(silent=True) or {}
    try:
        sources = _parse_gene_compare_sources(body)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    raw_labels = body.get("labels")
    if isinstance(raw_labels, list) and len(raw_labels) == len(sources):
        labels = [_safe_label(str(lbl)) for lbl in raw_labels]
    else:
        labels = [f"Slice {i + 1}" for i in range(len(sources))]
    csv_text = _cloupe_gene_compare_csv_multi(sources, labels)
    return Response(csv_text, mimetype="text/csv",
                     headers={"Content-Disposition": 'attachment; filename="kairns_slice_comparison.csv"'})


@kairns.route("/api/cloupe_image")
def api_cloupe_image():
    """The tissue reference photo associated with one cloupe file — used by
    the wizard's "use one capture only" path (declineCloupeAlign()) to set
    wizardState.spatialPath to the correct image when an experiment has
    multiple candidate Spatial photos."""
    (cloupe_path,) = _vp(request.args.get("path", ""))
    img = _b.find_cloupe_image(cloupe_path, _DATA_ROOT)
    if img is None:
        return jsonify({"image": None})
    img = _validate_abs(img)
    return jsonify({"image": str(img.relative_to(_DATA_ROOT))})


def _parse_cloupe_entries(body: dict) -> list[dict]:
    """Validate+resolve a POST body's {"entries": [...]} into browser.py's
    chain-alignment entries shape ({"cloupe": Path, "img_path": Path,
    "rotation": int, "flip_x": bool, "flip_y": bool}), anchor (index 0)
    first. Raises ValueError on a malformed body — each route below catches
    it the same way api_onboard handles browser.save_onboarding's
    ValueError; _validate_abs's bare 404 still applies if a cloupe's paired
    reference image can't be resolved."""
    raw = body.get("entries")
    if not isinstance(raw, list) or len(raw) < 2:
        raise ValueError("entries must be an array of at least 2 capture entries.")
    entries = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("path"):
            raise ValueError("each entry needs a 'path'.")
        (cloupe_path,) = _vp(item["path"])
        img_path = _validate_abs(_b.find_cloupe_image(cloupe_path, _DATA_ROOT))
        entries.append({
            "cloupe": cloupe_path, "img_path": img_path,
            "rotation": _rotation_val(item.get("rotation")),
            "flip_x": bool(item.get("flip_x")),
            "flip_y": bool(item.get("flip_y")),
        })
    return entries


@kairns.route("/api/cloupe_align_stream", methods=["POST"])
def api_cloupe_align_stream():
    """NDJSON step stream for the multi-capture footprint-alignment pipeline
    (see browser.serve_cloupe_align_stream) — extracts a tissue-mask footprint
    from each capture's own Spatial reference photo and chain-registers each
    one onto the previous, anchor (index 0) first.

    POST body (not GET query params — a variable-length ordered list of
    captures doesn't fit cleanly into query-string params): {"entries":
    [{"path": <cloupe root-relative>, "rotation": int, "flip_x": bool,
    "flip_y": bool}, ...]} — at least 2 entries, in anatomical sequence."""
    try:
        entries = _parse_cloupe_entries(request.get_json(silent=True) or {})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    gen = _b.serve_cloupe_align_stream(entries)
    return Response(stream_with_context(gen), mimetype="application/x-ndjson")


@kairns.route("/api/cloupe_merge_spots", methods=["POST"])
def api_cloupe_merge_spots():
    """Every capture's spots combined into the anchor's (entries[0]) pixel
    space, using a cached alignment from api_cloupe_align_stream if
    available (recomputed otherwise).

    Body: same shape as /api/cloupe_align_stream. merged_cloupe_spots()
    returns paths relative to whatever root is passed in — pass _DATA_ROOT
    explicitly (not kairns/, the module-level default) or those paths come
    back with a spurious "data/" prefix, and every later request that
    reuses them (e.g. /pipeline_stream?spatial=...) 404s. Passing it
    explicitly, rather than mutating browser.ROOT and restoring it, is
    deliberate: that mutate/restore pattern is what caused this exact bug
    the first time."""
    try:
        entries = _parse_cloupe_entries(request.get_json(silent=True) or {})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    result = _b.merged_cloupe_spots(entries, root=_DATA_ROOT)
    return jsonify(result)


_EXP_NAME_RE   = re.compile(r'^[\w\-. ]+$')  # alphanum, hyphen, dot, space, underscore


@kairns.route("/onboard/", methods=["GET"])
def onboard():
    return _page("kairns/onboard.html")


# ── data intake: upload a Visium capture as a new experiment folder ──────
# Writes <data root>/<experiment>/Spatial/Images/<image> and, optionally,
# Spatial/Spots/cloupe.cloupe — the layout experiment discovery expects. The
# new folder then shows on the landing page as "Needs setup" (onboarding),
# like any experiment copied into the data directory by hand. Mostly useful
# on a hosted copy, where visitors can't put files in the data folder.
_ST_IMG_EXTS = {".jpg", ".jpeg", ".tif", ".tiff"}


@kairns.route("/upload/st/", methods=["GET"])
def upload_st():
    return _page("kairns/upload_st.html")


@kairns.route("/upload/st/", methods=["POST"])
def upload_st_post():
    if _READONLY:   # new experiment files on the server — and a reused name would overwrite them
        return _readonly_refusal()
    exp_name = request.form.get("experiment_name", "").strip()
    if not exp_name or not _EXP_NAME_RE.match(exp_name) or exp_name in (".", ".."):
        return jsonify({"error": "Invalid experiment name. Use letters, numbers, hyphens, dots, spaces, or underscores only."}), 400

    img_file    = request.files.get("image")
    cloupe_file = request.files.get("cloupe")
    if not img_file or not img_file.filename:
        return jsonify({"error": "A tissue image is required."}), 400
    # The browser-supplied filename is never trusted as a path (no "../").
    img_name = secure_filename(img_file.filename)
    img_suffix = Path(img_name).suffix.lower()
    if not img_name or img_suffix not in _ST_IMG_EXTS:
        return jsonify({"error": f"Unsupported image type '{img_suffix}'. Use .jpg, .tif, or .tiff."}), 400
    if cloupe_file and cloupe_file.filename and Path(cloupe_file.filename).suffix.lower() != ".cloupe":
        return jsonify({"error": "The cloupe field must be a .cloupe file."}), 400

    exp_dir    = _DATA_ROOT / exp_name
    images_dir = exp_dir / "Spatial" / "Images"
    spots_dir  = exp_dir / "Spatial" / "Spots"
    try:
        exp_dir.resolve().relative_to(_DATA_ROOT.resolve())
    except ValueError:
        abort(403)
    try:
        images_dir.mkdir(parents=True, exist_ok=True)
        img_file.save(str(images_dir / img_name))
        cloupe_dest = None
        if cloupe_file and cloupe_file.filename:
            spots_dir.mkdir(parents=True, exist_ok=True)
            cloupe_dest = spots_dir / "cloupe.cloupe"
            cloupe_file.save(str(cloupe_dest))
    except OSError as exc:
        return jsonify({"error": f"Failed to save files: {exc}"}), 500

    return jsonify({"experiment": exp_name, "image": img_name,
                    "cloupe": "cloupe.cloupe" if cloupe_dest else None})


@kairns.route("/api/onboarding_experiments")
def api_onboarding_experiments():
    return jsonify(_b.onboarding_status(_DATA_ROOT))


@kairns.route("/api/onboard", methods=["POST"])
def api_onboard():
    if _READONLY:
        return _readonly_refusal()
    body = request.get_json(silent=True) or {}
    exp_name = (body.get("experiment") or "").strip()
    if not exp_name or not _EXP_NAME_RE.match(exp_name):
        return jsonify({"error": "Invalid experiment name."}), 400
    exp_dir = _DATA_ROOT / exp_name
    if not exp_dir.is_dir():
        return jsonify({"error": "No such experiment."}), 404

    mea_image     = body.get("mea_image") or None
    spatial_image = body.get("spatial_image") or None
    cloupe_images = body.get("cloupe_images") or {}
    cloupe_order  = body.get("cloupe_order") or []
    if not isinstance(cloupe_images, dict):
        return jsonify({"error": "cloupe_images must be an object."}), 400
    if not isinstance(cloupe_order, list):
        return jsonify({"error": "cloupe_order must be an array."}), 400
    try:
        _b.save_onboarding(_DATA_ROOT, exp_name, mea_image, spatial_image, cloupe_images, cloupe_order)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    updated = next((e for e in _b.onboarding_status(_DATA_ROOT) if e["name"] == exp_name), None)
    return jsonify(updated)


@kairns.route("/api/cloupe_order", methods=["POST"])
def api_cloupe_order():
    """Update just an already-onboarded experiment's confirmed slice order —
    used by the wizard's Step 1 slice-card reorder controls, which (unlike
    onboard.html) don't have the full mea_image/spatial_image/cloupe_images
    payload on hand to safely call /api/onboard directly."""
    if _READONLY:
        return _readonly_refusal()
    body = request.get_json(silent=True) or {}
    exp_name = (body.get("experiment") or "").strip()
    if not exp_name or not _EXP_NAME_RE.match(exp_name):
        return jsonify({"error": "Invalid experiment name."}), 400
    exp_dir = _DATA_ROOT / exp_name
    if not exp_dir.is_dir():
        return jsonify({"error": "No such experiment."}), 404

    cloupe_order = body.get("cloupe_order") or []
    if not isinstance(cloupe_order, list):
        return jsonify({"error": "cloupe_order must be an array."}), 400
    _b.set_cloupe_order(_DATA_ROOT, exp_name, cloupe_order)
    return jsonify({"ok": True})


# ── per-experiment session persistence ───────────────────────────────────
# Continuously autosaved analysis progress (see browser.js's
# scheduleAutosave()) — separate from onboarding's own manifest routes
# above. exp_name is a URL segment here rather than a JSON body field (GET
# has no body); Werkzeug's default converter already rejects "/", so this
# composes safely with browser.py's own root-relative boundary check in
# _session_path (same pattern as _manifest_path).

@kairns.route("/api/session/<exp_name>", methods=["GET"])
def api_session_get(exp_name):
    if not _EXP_NAME_RE.match(exp_name):
        return jsonify({"error": "Invalid experiment name."}), 400
    return jsonify(_b.load_session(_DATA_ROOT, exp_name))


@kairns.route("/api/session/<exp_name>", methods=["POST"])
def api_session_save(exp_name):
    if _READONLY:
        return _readonly_refusal()
    if not _EXP_NAME_RE.match(exp_name):
        return jsonify({"error": "Invalid experiment name."}), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Body must be a JSON object."}), 400
    try:
        _b.save_session(_DATA_ROOT, exp_name, body)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"ok": True})


@kairns.route("/api/session/<exp_name>", methods=["DELETE"])
def api_session_delete(exp_name):
    if _READONLY:
        return _readonly_refusal()
    if not _EXP_NAME_RE.match(exp_name):
        return jsonify({"error": "Invalid experiment name."}), 400
    _b.delete_session(_DATA_ROOT, exp_name)
    return jsonify({"ok": True})


# ── numeric alignment reports ────────────────────────────────────────────
# Exact rotation/scale/translation/fit numbers behind every alignment an
# experiment's saved session has run — MEA<->Spatial and, for multi-capture
# experiments, every adjacent pair in the ST-to-ST chain. Reconstructed from
# the session (see browser.experiment_alignment_report) rather than kept
# live in wizardState, so this reflects whatever was actually last
# confirmed/autosaved, not just whatever's in memory in the open tab.

# GET reports on the saved session. POST {"session": ...} reports on a session
# the browser supplies instead — a read-only host's visitors keep theirs
# locally (see _READONLY) — computed without writing anything. A supplied
# session is untrusted: every data path in it goes through the same
# _validate_path check as any request path.

def _checked_session(session) -> dict:
    if not isinstance(session, dict) or not isinstance(session.get("wizardState") or {}, dict):
        abort(400)
    ws = session.get("wizardState") or {}
    paths = [ws.get("meaPath"), ws.get("spatialPath"), *(ws.get("cloupePaths") or [])]
    for rel in paths:
        if rel is None:
            continue
        if not isinstance(rel, str):
            abort(400)
        _validate_path(_DATA_ROOT / rel)
    return session


def _supplied_session():
    if request.method != "POST":
        return None
    return _checked_session((request.get_json(silent=True) or {}).get("session"))


@kairns.route("/api/alignment_report/<exp_name>", methods=["GET", "POST"])
def api_alignment_report(exp_name):
    if not _EXP_NAME_RE.match(exp_name):
        return jsonify({"error": "Invalid experiment name."}), 400
    return jsonify(_b.experiment_alignment_report(exp_name, root=_DATA_ROOT, session=_supplied_session()))


@kairns.route("/api/alignment_report/<exp_name>/csv", methods=["GET", "POST"])
def api_alignment_report_csv(exp_name):
    if not _EXP_NAME_RE.match(exp_name):
        return jsonify({"error": "Invalid experiment name."}), 400
    report = _b.experiment_alignment_report(exp_name, root=_DATA_ROOT, session=_supplied_session())
    csv_text = _b.alignment_report_csv([report])
    fname = f"kairns_alignment_report_{exp_name}.csv".replace(" ", "_")
    return Response(csv_text, mimetype="text/csv",
                     headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def _supplied_sessions() -> dict:
    if request.method != "POST":
        return {}
    raw = (request.get_json(silent=True) or {}).get("sessions") or {}
    if not isinstance(raw, dict):
        abort(400)
    return {name: _checked_session(sess) for name, sess in raw.items() if _EXP_NAME_RE.match(str(name))}


@kairns.route("/api/alignment_report_all", methods=["GET", "POST"])
def api_alignment_report_all():
    return jsonify(_b.all_experiments_alignment_report(root=_DATA_ROOT, sessions=_supplied_sessions()))


@kairns.route("/api/alignment_report_all/csv", methods=["GET", "POST"])
def api_alignment_report_all_csv():
    reports = _b.all_experiments_alignment_report(root=_DATA_ROOT, sessions=_supplied_sessions())
    csv_text = _b.alignment_report_csv(reports)
    return Response(csv_text, mimetype="text/csv",
                     headers={"Content-Disposition": 'attachment; filename="kairns_alignment_report_all.csv"'})
