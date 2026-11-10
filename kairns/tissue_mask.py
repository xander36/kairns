"""
Automatic tissue segmentation and MEA→Spatial image alignment.

Segmentation pipeline (per image type)
---------------------------------------
1. Di Zenzo colour gradient (structure-tensor max eigenvalue)
2. Canny-like edge detection via thresholded gradient magnitude
3. Cellular automaton edge closing (iterative dilation of edge pixels)
4. Largest connected component selection
5. Hole filling (binary_fill_holes)
6. Morphological opening / trim (MEA only — removes thin protrusions)
7. Convex hull — final tissue mask

Alignment algorithm
-------------------
Both masks are reduced to their convex-hull contours.  A Nelder-Mead optimizer
finds (angle, scale, tx, ty) that maximises _fit_score(spatial_hull, mea_hull),
which is containment × coverage = |intersection|² / (|MEA_hull| × |Spatial_hull|).
The resulting transform maps MEA pixel coords → Spatial pixel coords.

Public API
----------
compute_mask(img, image_type)                          -> np.ndarray  float32 (H,W)
apply_mask_overlay(img, image_type)                    -> PIL.Image
compute_pipeline_photos(img, image_type)               -> (list[(label, PIL.Image)], mask)
align_mea_to_spatial(mea_img, spatial_img)             -> PIL.Image   warped MEA
get_animation_data(mea_img, spatial_img)               -> tuple

compute_mask and compute_pipeline_photos both run _run_pipeline(), the single
implementation of the segmentation algorithm — so the pipeline-demo steps and
the mask actually used for alignment can never drift apart.
align_electrodes_to_spatial(mea_img, spatial_img, chs) -> (list[dict], float)
    Maps electrode grid (Row, Col, normalised to their recorded extents) into
    Spatial image pixel coordinates. Returns (electrode_list, fit_score).
    Each electrode dict has keys: ch_idx, row, col, rms_uv, x_sp, y_sp.
"""

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi
from scipy.spatial import ConvexHull
from scipy.optimize import minimize as _scipy_minimize


def _color_gradient(blurred_rgb: np.ndarray) -> np.ndarray:
    """
    Di Zenzo colour gradient magnitude.
    Structure tensor across R,G,B channels; returns largest eigenvalue —
    the maximum colour-change rate in any direction.
    """
    gxx = np.zeros(blurred_rgb.shape[:2], dtype=np.float32)
    gyy = np.zeros_like(gxx)
    gxy = np.zeros_like(gxx)
    for c in range(3):
        ch = blurred_rgb[:, :, c].astype(np.float32)
        gx = ndi.sobel(ch, axis=1)
        gy = ndi.sobel(ch, axis=0)
        gxx += gx * gx
        gyy += gy * gy
        gxy += gx * gy
    disc = np.sqrt(np.maximum((gxx - gyy) ** 2 + 4 * gxy ** 2, 0))
    return np.sqrt(np.maximum((gxx + gyy + disc) / 2, 0))


def _disk(radius: int) -> np.ndarray:
    r = max(1, radius)
    y, x = np.ogrid[-r:r+1, -r:r+1]
    return x * x + y * y <= r * r


def _morph_trim(mask: np.ndarray, radius: int) -> np.ndarray:
    """EDT-based opening (erosion then dilation) — O(n) regardless of radius.
    Fragments severed by the opening are discarded; only the centre component kept."""
    # erosion: keep pixels whose distance to background > radius
    eroded  = ndi.distance_transform_edt(mask) > radius
    # dilation of eroded: pixels within radius of any eroded pixel
    opened  = ndi.distance_transform_edt(~eroded) <= radius
    h, w    = opened.shape
    labeled, _ = ndi.label(opened)
    cy, cx  = h // 2, w // 2
    lbl = int(labeled[cy, cx])
    if lbl == 0:
        sizes = np.bincount(labeled.ravel()).astype(float); sizes[0] = 0
        lbl = int(np.argmax(sizes))
    return labeled == lbl


def _ca_close(edges: np.ndarray, iterations: int = 3, threshold: int = 3) -> np.ndarray:
    """Cellular automata edge closing: bridges gaps where enough neighbours are edges."""
    kernel = np.ones((3, 3), dtype=np.int8)
    result = edges.astype(bool)
    for _ in range(iterations):
        count = ndi.convolve(result.astype(np.int8), kernel, mode='constant', cval=0)
        result = result | (count >= threshold)
    return result


_WHITE_DIST_THRESHOLD = 60.0
_BLACK_DIST_THRESHOLD = 150.0


def _mea_tissue_mask(blurred_rgb: np.ndarray, closed: np.ndarray) -> np.ndarray:
    """
    MEA tissue mask: label the inverted edge map, return the component
    containing the image centre (always tissue in MEA images).
    """
    h, w = blurred_rgb.shape[:2]
    cy, cx = h // 2, w // 2
    labeled, _ = ndi.label(~closed)
    center_label = int(labeled[cy, cx])
    if center_label == 0:
        sizes = np.bincount(labeled.ravel()).astype(float); sizes[0] = 0
        center_label = int(np.argmax(sizes))
    return labeled == center_label


def _spatial_tissue_mask(blurred_rgb: np.ndarray) -> np.ndarray:
    """
    Tissue mask for H&E spatial images: compute each pixel's Euclidean distance
    from pure white (255,255,255), find the best white/non-white split for this
    image via Otsu's method, then keep the largest connected blob that does not
    touch the image border.
    blurred_rgb: float32 (H, W, 3) values 0-255.
    """
    dist = np.sqrt(((255.0 - blurred_rgb) ** 2).sum(axis=2))
    threshold = _WHITE_DIST_THRESHOLD
    candidate = dist > threshold
    labeled, _ = ndi.label(candidate)
    sizes = np.bincount(labeled.ravel()).astype(float); sizes[0] = 0

    border_labels = set(labeled[0, :].tolist()) | set(labeled[-1, :].tolist()) | \
                    set(labeled[:, 0].tolist()) | set(labeled[:, -1].tolist())
    border_labels.discard(0)
    for lbl in border_labels:
        sizes[lbl] = 0

    if sizes.max() == 0:
        return candidate
    return labeled == int(np.argmax(sizes))



def _convex_hull_mask(mask: np.ndarray) -> np.ndarray:
    yx = np.column_stack(np.where(mask))
    if len(yx) < 3:
        return mask.copy()
    hull = ConvexHull(yx)
    vertices = [(int(yx[v, 1]), int(yx[v, 0])) for v in hull.vertices]
    h, w = mask.shape
    img = Image.new("L", (w, h), 0)
    ImageDraw.Draw(img).polygon(vertices, fill=255)
    return np.array(img, dtype=bool)


def _closing_hull(mask: np.ndarray, radius: int) -> np.ndarray:
    """EDT-based closing — fills concavities a disk of radius can fit inside.
    O(n) regardless of radius. Larger radius → closer to convex hull."""
    # dilation: pixels within radius of the mask
    dilated = ndi.distance_transform_edt(~mask) <= radius
    # erosion of dilated: pixels whose distance to background of dilated > radius
    return ndi.distance_transform_edt(dilated) > radius


def _run_pipeline(img: Image.Image, image_type: str = "mea", work_size: int = 1024):
    """
    Run the segmentation pipeline exactly once, recording every intermediate result.

    Returns (rgb, steps, final):
      rgb   : float32 (h, w, 3) image at work_size resolution
      steps : list of (label, kind, data) — one entry per pipeline stage,
              kind in {"rgb", "mask", "edges", "gradient"}
      final : bool (h, w) tissue mask, the pipeline's output (== steps[-1][2])

    This is the single source of truth for the segmentation algorithm: both the
    mask used for alignment (compute_mask) and the pipeline-demo visuals
    (compute_pipeline_photos) are derived from this one run, so they can never
    disagree.
    """
    orig_w, orig_h = img.size
    scale = min(1.0, work_size / max(orig_w, orig_h))
    w, h  = max(1, int(orig_w * scale)), max(1, int(orig_h * scale))
    small = img.convert("RGB").resize((w, h), Image.LANCZOS)
    rgb   = np.array(small, dtype=np.float32)

    blur_sigma  = max(1.0, min(w, h) / 400)

    if image_type == "spatial":
        # Solid black marks (fiducial frame, slide labels, etc.) read as strongly
        # "not white" and contaminate the tissue blob — flatten them to white first,
        # using a separate distance threshold measured from black (0,0,0) instead
        # of white (255,255,255).
        dist_black = np.sqrt((rgb ** 2).sum(axis=2))
        is_black   = dist_black < _BLACK_DIST_THRESHOLD
        rgb_clean  = rgb.copy()
        rgb_clean[is_black] = 255.0

        blurred_rgb = np.stack([ndi.gaussian_filter(rgb_clean[:, :, c], sigma=blur_sigma) for c in range(3)], axis=2)

        dist      = np.sqrt(((255.0 - blurred_rgb) ** 2).sum(axis=2))
        not_white = dist > _WHITE_DIST_THRESHOLD
        biggest   = _spatial_tissue_mask(blurred_rgb)
        filled    = ndi.binary_fill_holes(biggest)
        smooth_r  = max(4, int(min(w, h) * 0.008))
        smoothed  = ndi.binary_closing(filled, structure=_disk(smooth_r))
        chull     = _closing_hull(smoothed, radius=80)
        trimmed   = _morph_trim(chull, radius=30)
        final = trimmed
        steps = [
            ("Raw Image",        "rgb",  small),
            ("Black Marks White", "rgb", Image.fromarray(rgb_clean.clip(0, 255).astype(np.uint8))),
            ("Not White",    "mask", not_white),
            ("Largest Blob", "mask", biggest),
            ("Smoothed",     "mask", smoothed),
            ("Closing Hull", "mask", chull),
            ("Fill Holes",   "mask", filled),
            ("Morph Trim",   "mask", trimmed),
        ]
    else:
        blurred_rgb = np.stack([ndi.gaussian_filter(rgb[:, :, c], sigma=blur_sigma) for c in range(3)], axis=2)

        grad    = _color_gradient(blurred_rgb)
        edges   = grad > np.percentile(grad, 85)
        closed  = _ca_close(edges, iterations=3, threshold=3)
        biggest = _mea_tissue_mask(blurred_rgb, closed)
        trimmed = _morph_trim(ndi.binary_dilation(biggest, structure=_disk(2)), radius=30)
        filled  = ndi.binary_fill_holes(trimmed)
        hull    = _convex_hull_mask(filled)
        final = hull
        steps = [
            ("Raw Image",        "rgb",      small),
            ("Edge Detection",   "edges",    edges),
            ("CA Edge Closing",  "edges",    closed),
            ("Centre Component", "mask",     biggest),
            ("Morph Trim",       "mask",     trimmed),
            ("Fill Holes",       "mask",     filled),
            ("Convex Hull",      "mask",     hull),
        ]

    return rgb, steps, final


def compute_mask(img: Image.Image, image_type: str = "mea", work_size: int = 1024) -> np.ndarray:
    """Return float32 tissue mask (1=tissue, 0=background) at original resolution."""
    orig_w, orig_h = img.size
    _, _, final = _run_pipeline(img, image_type, work_size)
    mask = Image.fromarray(final.astype(np.uint8) * 255, "L")
    mask = mask.resize((orig_w, orig_h), Image.NEAREST)
    return np.array(mask, dtype=np.float32) / 255.0


def compute_pipeline_photos(img: Image.Image, image_type: str = "mea", work_size: int = 1024
                             ) -> tuple[list[tuple[str, Image.Image]], np.ndarray]:
    """
    Run the segmentation pipeline (via _run_pipeline, the same code path as
    compute_mask) and render each recorded step as the *original colour photo*
    composited with that step's result, so the viewer always sees real tissue.

    Returns (steps, final_mask) where final_mask is the float32 tissue mask at
    original resolution — identical to what compute_mask would return, since
    both come from the same pipeline run.

    Gradient/edge steps  → photo dimmed overall + bright cyan highlight on active pixels.
    Binary mask steps    → photo at full brightness inside mask, dimmed to 15% outside.
    Final overlay        → apply_mask_overlay style with green tint.
    """
    orig_w, orig_h = img.size
    rgb, steps_raw, final = _run_pipeline(img, image_type, work_size)

    def _mask_photo(mask_bool, dim=0.15):
        """Photo at full brightness inside mask, background dimmed."""
        out = rgb.copy()
        bg = ~mask_bool
        out[bg] = out[bg] * dim
        return Image.fromarray(out.clip(0, 255).astype(np.uint8))

    def _edge_photo(edge_bool):
        """Photo darkened overall, detected edges lit in bright cyan."""
        out = rgb * 0.45
        out[edge_bool, 0] = 10
        out[edge_bool, 1] = 210
        out[edge_bool, 2] = 255
        return Image.fromarray(out.clip(0, 255).astype(np.uint8))

    def _gradient_photo(grad):
        """Photo with a cyan-white glow layered over high-gradient regions."""
        norm = (grad / max(float(grad.max()), 1e-6)).astype(np.float32)
        out  = rgb * (1.0 - 0.55 * norm[:, :, None])
        out[:, :, 0] = np.clip(out[:, :, 0] + 10  * norm, 0, 255)
        out[:, :, 1] = np.clip(out[:, :, 1] + 200 * norm, 0, 255)
        out[:, :, 2] = np.clip(out[:, :, 2] + 255 * norm, 0, 255)
        return Image.fromarray(out.clip(0, 255).astype(np.uint8))

    _photo_fns = {
        "rgb":      lambda data: data.copy(),
        "mask":     _mask_photo,
        "edges":    _edge_photo,
        "gradient": _gradient_photo,
    }
    steps = [(label, _photo_fns[kind](data)) for label, kind, data in steps_raw]

    # Final overlay — same as apply_mask_overlay (green tint on tissue)
    m   = final.astype(np.float32)
    out = rgb * (0.20 + 0.80 * m[:, :, None])
    out[:, :, 1] = np.clip(out[:, :, 1] + 20 * m, 0, 255)
    steps.append(("Tissue Mask", Image.fromarray(out.clip(0, 255).astype(np.uint8))))

    mask = Image.fromarray(final.astype(np.uint8) * 255, "L").resize((orig_w, orig_h), Image.NEAREST)
    final_mask = np.array(mask, dtype=np.float32) / 255.0

    return steps, final_mask


def _warp_mask(spatial_mask, out_shape, c_s, c_d, angle, scale, tx, ty, order=0):
    """Apply similarity transform mapping out_shape (MEA) coords → spatial_mask coords."""
    cos_a = float(np.cos(angle)); sin_a = float(np.sin(angle))
    mat   = scale * np.array([[cos_a, sin_a], [-sin_a, cos_a]])
    off   = c_s - mat @ c_d + np.array([ty, tx])
    return ndi.affine_transform(
        spatial_mask.astype(np.float32), mat, off,
        output_shape=out_shape, order=order, mode='constant', cval=0.0
    ) > 0.5


def _fit_score_strict_containment(container, contained):
    """
    Alternative scorer (currently unused — kept for reference/experimentation):
    "fits entirely inside, as snugly as possible" with total containment as a
    hard-ish mandate via a steep exponential barrier, snugness as tiebreaker.

    MEA tissue is assumed larger than the Spatial capture area, so total
    containment of the (transformed) Spatial mask within the MEA mask is
    mandated first — any spill-over outside the container is punished by a
    steep exponential barrier — and only then, among candidates that already
    satisfy that mandate, does the score reward the tightest/snuggest fit
    (the largest possible coverage of the container).

      containment = |∩| / |contained|   (1.0 = no spill-over outside container; the mandate)
      coverage    = |∩| / |container|    (snugness: how much of the container it fills)
      score       = coverage · exp(-K · (1 − containment))

    With K large, solutions with even slight spill-over (containment < 1) are
    crushed toward zero regardless of how snug they'd otherwise be, so the
    optimiser is steered into the fully-contained region first; once there,
    the exponential term is ≈1 and `coverage` alone ranks the candidates —
    i.e. "mandate total containment, then find the tightest possible fit".

    In practice this converges to a much stricter (near-zero spill-over)
    alignment than _fit_score, at the cost of a lower raw coverage/snugness
    figure — _fit_score's softer containment×coverage trade-off matched this
    dataset's registrations better, so that remains the active scorer.
    """
    inter = float((container & contained).sum())
    c_area = float(container.sum())
    d_area = float(contained.sum())
    if c_area == 0 or d_area == 0:
        return 0.0
    containment = inter / d_area
    coverage    = inter / c_area
    K = 150.0  # steepness of the containment barrier
    return coverage * float(np.exp(-K * (1.0 - containment)))


def _fit_score(container, contained):
    """
    Asymmetric "fits cleanly and snugly inside" score for `contained` within `container`.

    MEA tissue is assumed larger than the Spatial capture area, so a good
    registration is one where the (transformed) Spatial mask sits entirely
    inside the MEA mask (containment) while filling as much of it as possible
    (snugness), rather than merely maximising symmetric overlap (IoU).

      containment = |contained ∩ container| / |contained|   (1.0 = no spill-over)
      coverage    = |contained ∩ container| / |container|   (1.0 = fills container)
      score       = containment × coverage = |∩|² / (|contained| × |container|)

    This is 0 if `contained` is tiny and rattling around inside `container`
    (low coverage), 0 if it spills outside `container` (low containment), and
    maximal only when it both stays inside and snugly fills the container.

    See _fit_score_strict_containment for a stricter alternative that mandates
    near-zero spill-over via an exponential barrier before ranking by snugness.
    """
    inter = float((container & contained).sum())
    c_area = float(container.sum())
    d_area = float(contained.sum())
    if c_area == 0 or d_area == 0:
        return 0.0
    return (inter * inter) / (c_area * d_area)


def _outline_xy(mask, max_points=400):
    """Mask boundary pixels (mask minus its erosion), ordered by angle around
    the mask centroid and thinned to at most max_points. Returns [[x,y],...]."""
    boundary = mask & ~ndi.binary_erosion(mask)
    ys, xs = np.where(boundary)
    cy, cx = ys.mean(), xs.mean()
    order = np.argsort(np.arctan2(ys - cy, xs - cx))
    xs, ys = xs[order], ys[order]
    step = max(1, len(xs) // max_points)
    return np.column_stack([xs[::step], ys[::step]]).astype(float)


# Both automatic search algorithms below (_find_alignment, _find_alignment_gpa)
# are restricted to finding a rotation within this bound — coarse 90°-multiple
# misorientation between the MEA and Spatial photos is the user's own
# responsibility now (Step 1's rotate-90°-clockwise control on each reference
# image), so an automatic search no longer needs to (and shouldn't) cover the
# full circle looking for it. manual_alignment_from_canvas is unaffected — it
# just recovers whatever angle the user directly dragged, not an algorithmic
# search result.
_ANGLE_BOUND_RAD = np.pi / 2  # ±90°


def _find_alignment(mea_mask, spatial_mask, trace: list | None = None):
    """
    Find similarity transform (angle, scale, tx, ty) maximising the "fits cleanly
    and snugly inside" score (see _fit_score) of the transformed Spatial mask
    within the MEA mask — MEA tissue is assumed to be the larger of the two,
    with the Spatial capture area nested inside it.

    angle : rotation in scipy (row, col) frame mapping MEA → Spatial coords (radians)
    scale : Spatial / MEA size ratio
    tx/ty : col/row extra offset beyond centroid alignment, in full-res MEA pixels

    Method:
      1. Downsample masks to ≤512px for fast grid evaluation.
      2. Coarse grid: rotations in [-90°, 90°] (5° steps) × 7 scales → fit-score
         calls. Nelder-Mead (step 5) only polishes locally from the coarse
         winner, so the rotation range only needs to cover whatever a coarse
         90°-multiple misorientation wouldn't already fix — the wizard's Step 1
         "rotate 90° clockwise" control is how the user corrects a MEA/Spatial
         photo pair that's off by a quarter-turn or more, so this search is
         restricted to ±90° of fine correction on top of that rather than the
         full circle it used to cover (a full-circle search could otherwise
         "helpfully" find a spuriously good fit at the wrong 90°/180°/270°
         orientation for a roughly-square mask, silently undoing the user's
         own rotation choice).
      3. Fine grid: ±6° in 1° steps × 5 scales around coarse winner → 65 calls,
         clipped to stay within [-90°, 90°].
      4. 9×9 translation grid around best centroid-aligned position.
      5. Nelder-Mead polish on full-resolution masks (all 4 params), angle
         bounded to [-90°, 90°] so the local polish can't wander past the
         same limit.

    trace : if a list is passed, every candidate (angle, scale, tx, ty, fit)
      actually evaluated — across all five stages, in the exact order tried —
      is appended to it. Used to animate the search for the UI; ignored
      (no extra cost beyond a list append) when left as None.
    """
    H, W   = mea_mask.shape
    factor = min(1.0, 512.0 / max(H, W))

    def _down(mask):
        if factor >= 1.0:
            return mask.copy()
        nh, nw = int(mask.shape[0] * factor), int(mask.shape[1] * factor)
        return np.array(
            Image.fromarray(mask.astype(np.uint8) * 255).resize((nw, nh), Image.NEAREST)
        ) > 127

    dm = _down(mea_mask)
    ds = _down(spatial_mask)

    ys, xs = np.where(dm); c_dm = np.array([ys.mean(), xs.mean()])
    ys, xs = np.where(ds); c_ds = np.array([ys.mean(), xs.mean()])

    # Initial scale estimate from mask area ratio
    init_sc = float(np.sqrt(max(ds.sum(), 1) / max(dm.sum(), 1)))

    def ev(angle, sc, tx=0.0, ty=0.0):
        # MEA mask (dm) is the container; warped Spatial mask is what should
        # fit cleanly and snugly inside it.
        v = _fit_score(dm, _warp_mask(ds, dm.shape, c_ds, c_dm, angle, sc, tx, ty))
        if trace is not None:
            # tx/ty here are in downsampled-mask pixels; rescale to full-res
            # MEA pixels so every trace entry shares the same units regardless
            # of which stage produced it.
            trace.append((float(angle), float(sc), float(tx / factor), float(ty / factor), float(v)))
        return v

    # 1. Coarse grid — [-90°, 90°]: coarse 90°-multiple misorientation is now
    # the user's own responsibility (Step 1's rotate control), so the search
    # only needs to find the fine correction on top of that — see the ±90°
    # bound applied throughout this function and ANGLE_BOUND_RAD below.
    rots = np.arange(-90, 91, 5) * (np.pi / 180)
    scs  = init_sc * np.array([0.75, 0.85, 0.93, 1.00, 1.07, 1.18, 1.30])
    best_v, best_rot, best_sc = -1.0, 0.0, init_sc
    for rot in rots:
        for sc in scs:
            v = ev(rot, sc)
            if v > best_v:
                best_v, best_rot, best_sc = v, rot, sc

    # 2. Fine rotation+scale grid, clipped to the same ±90° bound
    fine_rots = np.clip(np.linspace(best_rot - 6 * np.pi / 180, best_rot + 6 * np.pi / 180, 13),
                         -_ANGLE_BOUND_RAD, _ANGLE_BOUND_RAD)
    for rot in fine_rots:
        for sc in np.linspace(best_sc * 0.94, best_sc * 1.06, 5):
            v = ev(rot, sc)
            if v > best_v:
                best_v, best_rot, best_sc = v, rot, sc

    # 3. Translation grid (in downsampled pixels)
    step = max(dm.shape) * 0.04
    best_tx, best_ty = 0.0, 0.0
    for dty in np.arange(-4, 5) * step:
        for dtx in np.arange(-4, 5) * step:
            v = ev(best_rot, best_sc, dtx, dty)
            if v > best_v:
                best_v, best_tx, best_ty = v, dtx, dty

    # Scale tx/ty to full-resolution
    full_tx = best_tx / factor
    full_ty = best_ty / factor

    # 4. Full-res centroids for Nelder-Mead
    ys, xs = np.where(mea_mask);     c_d = np.array([ys.mean(), xs.mean()])
    ys, xs = np.where(spatial_mask); c_s = np.array([ys.mean(), xs.mean()])

    pix = max(H, W) * 0.005  # ~0.5% image size as initial step
    # Clamp the simplex's angle-perturbed vertex too, or a coarse/fine winner
    # sitting right at the ±90° edge would seed Nelder-Mead with an
    # out-of-bounds starting point. Step inward (toward 0) instead of always
    # adding, or a winner sitting exactly at +90° would clip rot_plus right
    # back onto best_rot — a degenerate (zero-volume) simplex vertex that
    # Nelder-Mead can't use to determine a search direction on that axis.
    best_rot = float(np.clip(best_rot, -_ANGLE_BOUND_RAD, _ANGLE_BOUND_RAD))
    rot_step = 2 * np.pi / 180
    rot_plus = best_rot + rot_step if best_rot + rot_step <= _ANGLE_BOUND_RAD else best_rot - rot_step
    x0  = [best_rot, best_sc, full_tx, full_ty]
    simplex = [
        x0,
        [rot_plus,                    best_sc,        full_tx,        full_ty],
        [best_rot,                    best_sc * 1.02,  full_tx,        full_ty],
        [best_rot,                    best_sc,          full_tx + pix,  full_ty],
        [best_rot,                    best_sc,          full_tx,         full_ty + pix],
    ]

    def neg_fit(p):
        v = _fit_score(mea_mask, _warp_mask(
            spatial_mask, mea_mask.shape, c_s, c_d, p[0], p[1], p[2], p[3], order=1))
        if trace is not None:
            trace.append((float(p[0]), float(p[1]), float(p[2]), float(p[3]), float(v)))
        return -v

    res = _scipy_minimize(neg_fit, x0, method='Nelder-Mead',
                          bounds=[(-_ANGLE_BOUND_RAD, _ANGLE_BOUND_RAD), (None, None), (None, None), (None, None)],
                          options={'initial_simplex': simplex,
                                   'xatol': 0.5, 'fatol': 1e-5, 'maxiter': 500})
    a, sc, tx, ty = res.x
    return float(a), float(sc), float(tx), float(ty), float(-res.fun)


def _radial_signature(mask, n=360):
    """Boundary points resampled to n uniform angles around the mask centroid.
    Returns (theta_grid, r_grid, centroid[y,x])."""
    pts = _outline_xy(mask)              # [[x,y], ...]
    ys, xs = pts[:, 1], pts[:, 0]
    cy, cx = ys.mean(), xs.mean()
    theta = np.arctan2(ys - cy, xs - cx)
    r = np.hypot(ys - cy, xs - cx)
    order = np.argsort(theta)
    theta_o, r_o = theta[order], r[order]
    theta_ext = np.concatenate([theta_o[-1:] - 2 * np.pi, theta_o, theta_o[:1] + 2 * np.pi])
    r_ext     = np.concatenate([r_o[-1:], r_o, r_o[:1]])
    grid = np.linspace(-np.pi, np.pi, n, endpoint=False)
    return grid, np.interp(grid, theta_ext, r_ext), np.array([cy, cx])


def _find_alignment_gpa(mea_mask, spatial_mask, n=360):
    """
    Generalized Procrustes Alignment: resample both mask boundaries to n points
    at uniform angles around their own centroids, then for each candidate
    rotation phi, pair MEA point i (rotated by phi) with the Spatial boundary
    point at angle theta_i + phi and solve the closed-form Procrustes scale
    minimising squared point-to-point distance. Best phi (by normalised
    residual) is refined the same coarse->fine way as _find_alignment.
    Centroids are matched exactly (tx=ty=0) -- no extra "snug" offset.

    Returns (angle, scale, tx, ty, fit) in the same convention as
    _find_alignment, so it drops directly into align_electrodes_to_spatial,
    get_animation_data, and outline warping.
    """
    theta, r_d, c_d = _radial_signature(mea_mask, n)
    _,     r_s, c_s = _radial_signature(spatial_mask, n)
    dy_d, dx_d = r_d * np.sin(theta), r_d * np.cos(theta)   # MEA pts, centroid-relative

    def _eval(phi):
        cos_p, sin_p = np.cos(phi), np.sin(phi)
        # R(phi) applied to MEA points (same mat convention as _find_alignment)
        qy = cos_p * dy_d + sin_p * dx_d
        qx = -sin_p * dy_d + cos_p * dx_d
        # Spatial boundary resampled at theta+phi
        r_s_shift = np.interp(((theta + phi + np.pi) % (2 * np.pi)) - np.pi,
                               theta, r_s, period=2 * np.pi)
        ty_ = r_s_shift * np.sin(theta + phi)
        tx_ = r_s_shift * np.cos(theta + phi)
        denom = (qy * qy + qx * qx).sum()
        scale = (qy * ty_ + qx * tx_).sum() / denom if denom > 0 else 1.0
        resid = ((scale * qy - ty_) ** 2 + (scale * qx - tx_) ** 2).sum()
        norm  = (ty_ * ty_ + tx_ * tx_).sum() or 1.0
        return resid / norm, scale

    # Coarse + fine search over rotation, mirroring _find_alignment's structure
    # — restricted to ±90° for the same reason (see _find_alignment's
    # coarse-grid comment and _ANGLE_BOUND_RAD).
    best_v, best_phi, best_scale = np.inf, 0.0, 1.0
    for phi in np.arange(-90, 91, 5) * (np.pi / 180):
        v, sc = _eval(phi)
        if v < best_v:
            best_v, best_phi, best_scale = v, phi, sc
    fine_phis = np.clip(np.linspace(best_phi - 6 * np.pi / 180, best_phi + 6 * np.pi / 180, 13),
                         -_ANGLE_BOUND_RAD, _ANGLE_BOUND_RAD)
    for phi in fine_phis:
        v, sc = _eval(phi)
        if v < best_v:
            best_v, best_phi, best_scale = v, phi, sc

    fit = _fit_score(mea_mask, _warp_mask(
        spatial_mask, mea_mask.shape, c_s, c_d, best_phi, best_scale, 0.0, 0.0, order=1))
    return float(best_phi), float(best_scale), 0.0, 0.0, float(fit)


def mat_off_from_alignment(alignment: tuple, mask_from: np.ndarray, mask_to: np.ndarray):
    """(mat, off) mapping a point in mask_from's pixel space to mask_to's
    pixel space, from an (angle, scale, tx, ty, fit) tuple (as returned by
    _find_alignment/_find_alignment_gpa) computed for that same
    (mask_from, mask_to) pair. Factored out of what used to be inline
    duplicate construction in align_electrodes_to_spatial and
    browser.py's _cloupe_align_transform, so chain composition (see
    compose_similarity) can reuse the exact same math per adjacent pair."""
    angle, scale, tx, ty, _fit = alignment
    cos_a, sin_a = float(np.cos(angle)), float(np.sin(angle))
    mat = scale * np.array([[cos_a, sin_a], [-sin_a, cos_a]])
    ys, xs = np.where(mask_from); c_d = np.array([ys.mean(), xs.mean()])
    ys, xs = np.where(mask_to);   c_s = np.array([ys.mean(), xs.mean()])
    off = c_s - mat @ c_d + np.array([ty, tx])
    return mat, off


def alignment_numbers(alignment: tuple) -> dict:
    """Convert a raw (angle, scale, tx, ty, fit) tuple — the shared return
    convention of _find_alignment/_find_alignment_gpa/manual_alignment_from_canvas
    — into the human-facing numbers a results report shows: rotation in
    degrees rather than radians, scale/tx/ty as-is, and fit restated as a
    percentage alongside the raw 0-1 score. Centralised here since routes.py,
    the cloupe chain report, and align_electrodes_to_spatial's debug output
    all want the same conversion applied to the same tuple shape."""
    angle, scale, tx, ty, fit = alignment
    return {
        "rotation_deg": round(float(np.degrees(angle)), 2),
        "scale": round(float(scale), 4),
        "translation_x": round(float(tx), 1),
        "translation_y": round(float(ty), 1),
        "fit": round(float(fit), 4),
        "fit_pct": round(float(fit) * 100, 1),
    }


def decompose_similarity_numbers(mat: np.ndarray, off: np.ndarray) -> dict:
    """rotation/scale/translation numbers for a plain (mat, off) similarity
    transform, as produced by compose_similarity's chained result — a
    different translation convention than alignment_numbers' tx/ty (which
    are *extra* offset on top of automatic centroid-alignment): here off is
    the literal (y, x) translation term of point -> mat @ point + off, and
    there's no associated fit score since fit doesn't compose across a chain
    (see the module-level note above _find_alignment on why per-pair fit
    scores stay separate rather than being collapsed into one number)."""
    scale = float(np.hypot(mat[0, 0], mat[1, 0]))
    angle = float(np.arctan2(mat[0, 1], mat[0, 0]))
    return {
        "rotation_deg": round(float(np.degrees(angle)), 2),
        "scale": round(scale, 4),
        "translation_x": round(float(off[1]), 1),
        "translation_y": round(float(off[0]), 1),
    }


def compose_similarity(mat1: np.ndarray, off1: np.ndarray, mat2: np.ndarray, off2: np.ndarray):
    """Compose two similarity transforms applied in sequence: point -> f1 ->
    f2. f1(p) = mat1 @ p + off1; f2(q) = mat2 @ q + off2. Returns (mat, off)
    for the single combined transform f2(f1(p)) = mat @ p + off.

    Used to chain-align N captures: if T_k maps capture k's native pixel
    space into the anchor's (T_1 = identity), and pairwise(k+1, k) maps
    capture k+1's native space into capture k's native space, then
    T_{k+1} = compose(pairwise(k+1, k), T_k) maps capture k+1 directly into
    the anchor's frame — apply the pairwise step first, then whatever it
    took to get capture k itself into the anchor frame."""
    return mat2 @ mat1, mat2 @ off1 + off2


def manual_alignment_from_canvas(mea_mask, spatial_mask, angle: float, scale_t1: float,
                                   canvas_tx: float, canvas_ty: float,
                                   canvas_size: int = 512) -> tuple:
    """Recover the (angle, scale, tx, ty, fit) tuple align_electrodes_to_spatial
    expects from the on-canvas rotation/scale/offset a user manually dragged the
    MEA layer to. This is the exact inverse of the anim-param construction in
    get_animation_data (same canvas_size=512, display_r=canvas_size*0.28
    framing) — a manual "click, drag, rotate, scale" alignment plugs into the
    same downstream pipeline (electrode projection, caching) as "snug"/"gpa"
    without either side needing to know about the other's math.
    """
    ys, xs = np.where(mea_mask)
    c_d = np.array([ys.mean(), xs.mean()])
    span_d = max(float(ys.max() - ys.min()), float(xs.max() - xs.min())) / 2

    ys, xs = np.where(spatial_mask)
    c_s = np.array([ys.mean(), xs.mean()])
    span_s = max(float(ys.max() - ys.min()), float(xs.max() - xs.min())) / 2

    cs_s  = (canvas_size * 0.28) / span_s   # canvas px per Spatial-mask px
    scale = scale_t1 * span_s / span_d
    tx    = canvas_tx / cs_s
    ty    = canvas_ty / cs_s

    warped = _warp_mask(spatial_mask, mea_mask.shape, c_s, c_d, angle, scale, tx, ty, order=1)
    fit = _fit_score(mea_mask, warped)
    return float(angle), float(scale), float(tx), float(ty), float(fit)


def align_mea_to_spatial(mea_img: Image.Image, spatial_img: Image.Image) -> Image.Image:
    """Warp mea_img into Spatial pixel space via grid search + Nelder-Mead fit-score optimisation."""
    mea_mask     = compute_mask(mea_img,     image_type="mea")     > 0.5
    spatial_mask = compute_mask(spatial_img, image_type="spatial") > 0.5

    angle, scale, tx, ty, _ = _find_alignment(mea_mask, spatial_mask)

    ys, xs = np.where(mea_mask);     c_d = np.array([ys.mean(), xs.mean()])
    ys, xs = np.where(spatial_mask); c_s = np.array([ys.mean(), xs.mean()])

    # Forward registration maps MEA point → Spatial point: sp = mat @ mea + off.
    # affine_transform pulls samples via input_coord = matrix @ output_coord + offset,
    # so to fill a Spatial-shaped canvas from the MEA image we need the inverse map
    # (Spatial point → MEA point).
    cos_a, sin_a = np.cos(angle), np.sin(angle)
    mat = scale * np.array([[cos_a, sin_a], [-sin_a, cos_a]])
    off = c_s - mat @ c_d + np.array([ty, tx])
    inv_mat = np.linalg.inv(mat)
    inv_off = -inv_mat @ off

    mea_arr = np.array(mea_img.convert("RGB"), dtype=np.float32)
    result = np.stack([
        ndi.affine_transform(mea_arr[:, :, c], inv_mat, inv_off,
                             output_shape=spatial_mask.shape, order=1,
                             mode='constant', cval=255.0)
        for c in range(3)
    ], axis=2).clip(0, 255).astype(np.uint8)
    return Image.fromarray(result)


def get_animation_data(
    mea_img: Image.Image,
    spatial_img: Image.Image,
    canvas_size: int = 512,
    mea_mask: np.ndarray | None = None,
    spatial_mask: np.ndarray | None = None,
    alignments: dict[str, tuple] | None = None,
) -> tuple:
    """
    Returns (mea_canvas, spatial_canvas, mea_photo, spatial_photo, anims) for the
    alignment animation.

    mea_canvas / spatial_canvas : RGBA PIL images (canvas_size × canvas_size).
      Tissue mask filled with colour, background transparent, centred, natural orientation.

    mea_mask / spatial_mask: optional precomputed boolean masks (from compute_mask
      or compute_pipeline_photos) at mea_img/spatial_img resolution. Pass these in
      when the pipeline has already been run for these images, so it isn't run again.

    alignments: optional {method_name: (angle, scale, tx, ty, fit)}. Defaults to
      {"snug": _find_alignment(mea_mask, spatial_mask)} if not supplied.

    anims: {method_name: anim_dict}, one anim dict per entry in `alignments`:
      anim_angle  : rotation (radians) to apply to MEA canvas at t=1 (HTML canvas CW)
      scale_diff  : MEA canvas's natural-render scale factor at t=0 (≈ 1 / alignment_scale)
      canvas_tx   : extra horizontal canvas-px offset beyond centroid alignment
      canvas_ty   : extra vertical   canvas-px offset
      fit         : "fits cleanly and snugly inside" score of best alignment (0..1)
      rot_deg     : anim_angle in degrees
      scale_raw   : raw alignment scale (Spatial/MEA in pixel units)
    """
    if mea_mask is None:
        mea_mask = compute_mask(mea_img, image_type="mea") > 0.5
    else:
        mea_mask = np.asarray(mea_mask) > 0.5
    if spatial_mask is None:
        spatial_mask = compute_mask(spatial_img, image_type="spatial") > 0.5
    else:
        spatial_mask = np.asarray(spatial_mask) > 0.5

    if alignments is None:
        alignments = {"snug": _find_alignment(mea_mask, spatial_mask)}

    ys, xs  = np.where(mea_mask)
    c_d     = np.array([ys.mean(), xs.mean()])
    span_d  = max(float(ys.max() - ys.min()), float(xs.max() - xs.min())) / 2

    ys, xs  = np.where(spatial_mask)
    c_s     = np.array([ys.mean(), xs.mean()])
    span_s  = max(float(ys.max() - ys.min()), float(xs.max() - xs.min())) / 2

    display_r = canvas_size * 0.28
    center    = canvas_size / 2.0
    cs_d      = display_r / span_d   # canvas px per MEA mask px
    cs_s      = display_r / span_s   # canvas px per Spatial mask px

    def _affine_mat_off(centroid, span):
        cy, cx = float(centroid[0]), float(centroid[1])
        inv_s  = span / display_r
        mat    = inv_s * np.eye(2)
        off    = np.array([cy, cx]) - mat @ np.array([center, center])
        return mat, off

    def _make_canvas(mask, centroid, span, color_rgb):
        mat, off = _affine_mat_off(centroid, span)
        warped = ndi.affine_transform(
            mask.astype(np.float32), mat, off,
            output_shape=(canvas_size, canvas_size),
            order=1, mode='constant', cval=0.0
        ) > 0.5
        rgba = np.zeros((canvas_size, canvas_size, 4), dtype=np.uint8)
        for i, v in enumerate(color_rgb):
            rgba[warped, i] = v
        rgba[warped, 3] = 210
        return Image.fromarray(rgba, "RGBA")

    def _make_photo_canvas(mask, img_pil, centroid, span):
        """Warp the actual image pixels into canvas space, alpha-masked to tissue only."""
        mat, off = _affine_mat_off(centroid, span)
        warped_mask = ndi.affine_transform(
            mask.astype(np.float32), mat, off,
            output_shape=(canvas_size, canvas_size),
            order=1, mode='constant', cval=0.0
        ) > 0.5
        rgb = np.array(img_pil.convert("RGB"), dtype=np.float32)
        rgba = np.zeros((canvas_size, canvas_size, 4), dtype=np.uint8)
        for c in range(3):
            ch = ndi.affine_transform(
                rgb[:, :, c], mat, off,
                output_shape=(canvas_size, canvas_size),
                order=1, mode='constant', cval=255.0
            )
            rgba[:, :, c] = ch.clip(0, 255).astype(np.uint8)
        rgba[warped_mask, 3] = 235
        return Image.fromarray(rgba, "RGBA")

    mea_canvas      = _make_canvas(mea_mask,     c_d, span_d, (70,  130, 255))
    spatial_canvas  = _make_canvas(spatial_mask, c_s, span_s, (255, 160,  40))
    mea_photo       = _make_photo_canvas(mea_mask,     mea_img,     c_d, span_d)
    spatial_photo   = _make_photo_canvas(spatial_mask, spatial_img, c_s, span_s)

    # The alignment transform maps MEA→Spatial directly with rotation=angle and
    # scale=scale, so to animate MEA onto Spatial on the canvas we apply it as-is:
    #   rotate MEA by angle (HTML canvas ctx.rotate is clockwise-positive, same convention)
    #   scale  MEA from its natural canvas size (scale_diff = 1/scale) at t=0 to
    #          scale_t1 = scale * span_d / span_s at t=1 — the exact factor that
    #          makes mea_canvas, after this scale+rotate+translate, land on
    #          spatial_canvas in agreement with mat/off (used for the outlines
    #          and electrode projection). scale_t1 ≈ 1 only when `scale` happens
    #          to equal span_s/span_d; using 1 unconditionally was the bug that
    #          made the animation disagree with the outlines whenever the fitted
    #          `scale` differs from that naive size ratio.
    # Extra translation tx,ty are in Spatial pixel space → convert to canvas pixels via cs_s.
    anims = {}
    for name, (angle, scale, tx, ty, fit) in alignments.items():
        anims[name] = {
            "anim_angle": float(angle),
            "scale_diff": float(1.0 / scale),
            "scale_t1":   float(scale * span_d / span_s),
            "canvas_tx":  float(tx * cs_s),
            "canvas_ty":  float(ty * cs_s),
            "fit":        float(fit),
            "rot_deg":    float(angle * 180.0 / np.pi),
            "scale_raw":  float(scale),
            # Raw (angle, scale, tx, ty, fit) — forwarded as-is to
            # align_electrodes_to_spatial so it never re-runs _find_alignment.
            "align_tx":   float(tx),
            "align_ty":   float(ty),
        }
    return mea_canvas, spatial_canvas, mea_photo, spatial_photo, anims


def align_electrodes_to_spatial(
    mea_img: Image.Image | None,
    spatial_img: Image.Image | None,
    electrodes: list[dict],
    mea_rotation: int = 0,
    mea_flip_x: bool = False,
    mea_flip_y: bool = False,
    mea_mask: np.ndarray | None = None,
    spatial_mask: np.ndarray | None = None,
    alignment: tuple | None = None,
    method: str = "snug",
) -> tuple[list[dict], float]:
    """
    Project MEA electrode grid positions into Spatial (CytAssist) pixel coordinates.

    Uses the same mask-alignment transform as align_mea_to_spatial, applied
    directly as a forward point map: MEA image pixel → Spatial image pixel.

    mea_mask / spatial_mask: optional precomputed boolean masks (from
      compute_pipeline_photos, run earlier for the Step 2 pipeline view) at
      mea_img/spatial_img resolution. alignment: optional precomputed
      (angle, scale, tx, ty, fit) from that same run. When all three are
      supplied, mea_img/spatial_img are not touched and nothing is recomputed —
      pass None for them in that case. mea_mask is assumed already computed
      from the rotated+flipped image (rotation/flip are baked into pixels
      upstream, same as everywhere else in this app) — mea_rotation here is
      only used to know which of the mask's two axes the electrode hardware's
      "row" index currently lines up with (see below), not to re-rotate
      anything.

    Electrode (row, col) is mapped to a MEA image pixel by assuming the *recorded*
    electrode grid (the min..max row/col actually present in `electrodes`, which
    may be a sub-region of the full 64x64 chip) fills the tissue mask bounding
    box linearly. For an unrotated, unflipped MEA photo, electrode row runs
    top-to-bottom (the mask's Y extent) and col runs left-to-right (the mask's
    X extent) — a flip mirrors which end of that extent (row_min, col_min)
    corresponds to. A 90°/270° rotation is qualitatively different from a
    flip: it doesn't just mirror an end, it swaps *which* mask axis (X vs Y)
    row and col line up with at all, since the whole photo (and therefore the
    mask computed from it) has had its axes swapped. Flip is then applied on
    top of that swapped assignment, exactly as it would be on an unrotated
    photo, since a flip mirrors whichever extent the photo's own X/Y axis
    currently represents, regardless of rotation.

    Returns (projected_electrodes, fit, debug, outlines) where each entry adds
    'x_sp' and 'y_sp' (Spatial CytAssist pixel coordinates), `fit` is the "fits
    cleanly and snugly inside" alignment score (see _fit_score), `debug` reports
    the bounding-box extents and scale factor used (for diagnosing alignment
    issues), and `outlines` is {"mea": [[x,y],...], "spatial": [[x,y],...],
    "mea_native": [[x,y],...]} — each mask's actual boundary (not a convex
    hull — the Spatial mask is generally concave). "mea" and "spatial" are in
    Spatial pixel coordinates (mea warped via mat/off, spatial as-is);
    "mea_native" is the same MEA boundary unwarped, in the MEA image's own
    pixel coordinates.
    """
    if mea_mask is None:
        mea_mask = compute_mask(mea_img, image_type="mea") > 0.5
    else:
        mea_mask = np.asarray(mea_mask) > 0.5
    if spatial_mask is None:
        spatial_mask = compute_mask(spatial_img, image_type="spatial") > 0.5
    else:
        spatial_mask = np.asarray(spatial_mask) > 0.5

    if alignment is not None:
        angle, scale, tx, ty, fit = alignment
    elif method == "gpa":
        angle, scale, tx, ty, fit = _find_alignment_gpa(mea_mask, spatial_mask)
    else:
        angle, scale, tx, ty, fit = _find_alignment(mea_mask, spatial_mask)

    cos_a, sin_a = np.cos(angle), np.sin(angle)
    mat = scale * np.array([[cos_a, sin_a], [-sin_a, cos_a]])

    ys, xs = np.where(mea_mask);     c_d = np.array([ys.mean(), xs.mean()])
    ys, xs = np.where(spatial_mask); c_s = np.array([ys.mean(), xs.mean()])
    off = c_s - mat @ c_d + np.array([ty, tx])

    # Map electrode grid → MEA image pixel using mask bounding box as grid extent.
    # The recorded electrodes don't necessarily span the full [0,63] chip grid
    # (e.g. a sub-region selection) — normalise by the *recorded* row/col
    # extents so that span fills the mask bounding box, not just a portion of it.
    ys, xs = np.where(mea_mask)
    y0, y1 = float(ys.min()), float(ys.max())
    x0, x1 = float(xs.min()), float(xs.max())

    # Which mask axis electrode "row" currently lines up with, before flip:
    # 0°/180° -> row tracks Y (col tracks X); 90°/270° -> row tracks X
    # (col tracks Y) — see docstring above. flip_x/flip_y then mirror
    # whichever end of the X/Y extent is "first", independent of rotation.
    row_tracks_x = mea_rotation in (90, 270)
    if mea_rotation == 0:
        y_lo, y_hi = y0, y1
        x_lo, x_hi = x0, x1
    elif mea_rotation == 90:
        x_lo, x_hi = x1, x0
        y_lo, y_hi = y0, y1
    elif mea_rotation == 180:
        y_lo, y_hi = y1, y0
        x_lo, x_hi = x1, x0
    else:  # 270
        x_lo, x_hi = x0, x1
        y_lo, y_hi = y1, y0
    if mea_flip_x:
        x_lo, x_hi = x_hi, x_lo
    if mea_flip_y:
        y_lo, y_hi = y_hi, y_lo

    e_rows = [e["row"] for e in electrodes]
    e_cols = [e["col"] for e in electrodes]
    r_min, r_max = min(e_rows), max(e_rows)
    c_min, c_max = min(e_cols), max(e_cols)
    r_span = (r_max - r_min) or 1
    c_span = (c_max - c_min) or 1

    result = []
    for e in electrodes:
        row_frac = (e["row"] - r_min) / r_span
        col_frac = (e["col"] - c_min) / c_span
        if row_tracks_x:
            x_val = x_lo + row_frac * (x_hi - x_lo)
            y_val = y_lo + col_frac * (y_hi - y_lo)
        else:
            y_val = y_lo + row_frac * (y_hi - y_lo)
            x_val = x_lo + col_frac * (x_hi - x_lo)
        mea_coord = np.array([y_val, x_val])
        sp = mat @ mea_coord + off  # (row, col) in Spatial image pixels
        result.append({**e, "x_sp": round(float(sp[1]), 1), "y_sp": round(float(sp[0]), 1)})

    # Outline polygons for the projected (Combined) view: each mask's actual
    # boundary, ordered by angle around the mask centroid and thinned to a
    # manageable point count (see _outline_xy). spatial_mask's boundary is
    # used as-is; mea_mask's boundary is warped via mat/off.
    spatial_outline = _outline_xy(spatial_mask).tolist()
    mea_outline_pts = _outline_xy(mea_mask)
    mea_outline = [
        [round(float((mat @ np.array([y, x]) + off)[1]), 1),
         round(float((mat @ np.array([y, x]) + off)[0]), 1)]
        for x, y in mea_outline_pts
    ]
    mea_outline_native = mea_outline_pts.tolist()

    sp_xs = [e["x_sp"] for e in result]
    sp_ys = [e["y_sp"] for e in result]
    ys_s, xs_s = np.where(spatial_mask)
    debug = {
        "scale": round(float(scale), 4),
        "rotation_deg": round(float(np.degrees(angle)), 2),
        "tx": round(float(tx), 1), "ty": round(float(ty), 1),
        "fit_pct": round(float(fit) * 100, 1),
        "mea_mask_w": round(x1 - x0, 1), "mea_mask_h": round(y1 - y0, 1),
        "spatial_mask_w": round(float(xs_s.max() - xs_s.min()), 1),
        "spatial_mask_h": round(float(ys_s.max() - ys_s.min()), 1),
        "electrode_grid_w": round(max(sp_xs) - min(sp_xs), 1),
        "electrode_grid_h": round(max(sp_ys) - min(sp_ys), 1),
    }
    outlines = {"mea": mea_outline, "spatial": spatial_outline, "mea_native": mea_outline_native}
    return result, fit, debug, outlines


def apply_mask_overlay(img: Image.Image, image_type: str = "mea") -> Image.Image:
    """Original image with background dimmed to 20%, tissue at full brightness with green tint."""
    m = compute_mask(img, image_type=image_type)
    rgb = np.array(img.convert("RGB"), dtype=np.float32)
    result = rgb * (0.20 + 0.80 * m[:, :, np.newaxis])
    result[:, :, 1] = np.clip(result[:, :, 1] + 20 * m, 0, 255)
    return Image.fromarray(result.clip(0, 255).astype(np.uint8), "RGB")
