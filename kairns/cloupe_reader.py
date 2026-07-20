#!/usr/bin/env python3
"""
10x Visium .cloupe file reading utilities.

A .cloupe file is a proprietary binary container used by 10x Genomics Loupe Browser.
Internally it is structured as a JSON index block followed by gzip-compressed data
chunks.  This module extracts:

  - Spot barcodes and pixel coordinates (from the Spatial projection, type=3)
  - Graph-based cluster assignments and their RGB colour palette
  - Gene expression as a spot × gene CSC (Compressed Sparse Column) matrix

CSC matrix is cached to four sidecar files on first access for fast re-reads:
  <cloupe>.ptrs.npy    int64  (n_spots+1,) column pointers
  <cloupe>.csc_idx.npy int64  gene indices for non-zero entries
  <cloupe>.csc_val.npy float64 UMI counts for non-zero entries
  <cloupe>.genes.json  list[str]  gene names (real expression features only)

Gene expression units
---------------------
All counts are raw UMI (unique molecular identifiers) as stored by Cell Ranger.
  load_gene_expr          returns raw UMI for one spot, ordered by descending count.
  load_gene_expr_compare  returns mean UMI per spot for two regions (Universe and
                          Local), ranked by fold-change (local_mean / universe_mean).

Public API
----------
find_cloupes(experiment_dir)                          -> list[Path]
find_cloupe_image(cloupe_path)                        -> Path | None
load_spots(cloupe_path)                               -> dict  cached to .spots.json
load_gene_expr(cloupe_path, spot_idx, top_n)          -> dict
load_gene_expr_compare(cloupe_path, uni, loc, top_n)  -> dict
load_gene_expr_compare_merged(sources, top_n)         -> dict  (two-capture "A vs B" lasso mode)

Two-capture experiments
------------------------
An experiment directory may hold more than one .cloupe file in
Spatial/Spots/ (e.g. two Visium captures of the same tissue block, run
through Space Ranger separately). Each cloupe's own pixel coordinate space
is independent — even against the same photo — since fiducial-frame
registration happens per Space Ranger run. Cross-capture alignment (see
browser.py's serve_cloupe_align_stream / merged_cloupe_spots) registers one
capture's tissue-mask footprint onto the other's via generalized Procrustes
shape matching, then re-expresses both spot sets in a single pixel space.
Graph-based clustering is dropped entirely for merged spots (each capture's
clustering is an independent run — not comparable across captures) while
gene expression stays fully available per spot via source + local index.
The explore view shows one capture's spots at a time via a Z slider.
"""

import csv, gzip, io, json
import numpy as np
from pathlib import Path

# Shared with browser.py (which imports this) — the single definition of
# "what counts as an image file" for reference-photo discovery, so the two
# modules can't silently drift apart on which extensions they'll find.
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif"}

# The extension browser.py's _source_path() writes its same-stem TIFF→JPEG
# cache re-encode to — imported by browser.py instead of hardcoded there too,
# so this module's _is_tiff_png_cache() (which has to recognize those same
# cache files to exclude them from candidate-image discovery) can't silently
# drift out of sync with what _source_path() actually produces.
TIFF_CACHE_SUFFIX = ".jpg"


def _decode_block(blk: dict, data: bytes) -> bytes:
    ct = blk["CompressionType"]
    if ct == 0:
        return data[blk["Start"]:blk["End"]]
    if ct == 1:
        return gzip.decompress(data[blk["Start"]:blk["End"]])
    # ct == 2: chunked gzip; offsets[0] = uncompressed chunk size, offsets[1:] = chunk boundaries
    idx_blk = blk["Index"]
    offsets = np.frombuffer(data[idx_blk["Start"]:idx_blk["End"]], dtype=np.int64)
    chunk_offs = offsets[1:]
    raw = data[blk["Start"]:blk["End"]]
    parts = []
    for i, off in enumerate(chunk_offs):
        end_off = int(chunk_offs[i + 1]) if i + 1 < len(chunk_offs) else len(raw)
        part = raw[int(off):end_off]
        if part:
            parts.append(gzip.decompress(part))
    return b"".join(parts)


def _load_index(data: bytes):
    header = json.loads(
        data[:4096].rstrip(b"\x00").decode("utf-8", "replace").split("\x00")[0]
    )
    ib = header["indexBlock"]
    idx = json.loads(gzip.decompress(data[ib["Start"]:ib["End"]]))
    return idx["Matrices"][0], idx


def find_cloupes(experiment_dir: Path) -> list[Path]:
    """All .cloupe files for an experiment, sorted, across the two layouts
    experiments have actually shown up in:

      Spatial/Spots/*.cloupe                     curated, hand-placed (older
                                                   experiments)
      Spatial/SpaceRangerOuts/outs/*.cloupe       a raw Space Ranger `outs/`
                                                   directory dropped in whole
                                                   (newer uploads)

    Both are searched and pooled. Historically experiments had exactly one
    cloupe — that still resolves here as a single-element list. A second (or
    later) file triggers the two-capture cross-alignment prompt in the wizard.
    """
    found = []
    spots_dir = experiment_dir / "Spatial" / "Spots"
    if spots_dir.exists():
        found += [p for p in spots_dir.iterdir() if p.suffix.lower() == ".cloupe"]
    outs_dir = experiment_dir / "Spatial" / "SpaceRangerOuts" / "outs"
    if outs_dir.exists():
        found += [p for p in outs_dir.iterdir() if p.suffix.lower() == ".cloupe"]
    return sorted(found)


def _is_tiff_png_cache(path: Path) -> bool:
    """True if `path` is the cached fast-load re-encode of a sibling .tif/.tiff
    (same stem) — created on first access by browser.py's _source_path(), not
    a real independent candidate image."""
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
        return False
    return path.with_suffix(".tif").exists() or path.with_suffix(".tiff").exists()


def find_cloupe_image(cloupe_path: Path) -> Path | None:
    """The tissue reference photo for one cloupe file, from that experiment's
    Spatial/Images/ folder.

    Found via the nearest ancestor directory named "Spatial" rather than a
    fixed parent.parent hop, since the cloupe itself lives at different
    depths depending on layout — Spatial/Spots/cloupe.cloupe (curated,
    2 levels down) vs. Spatial/SpaceRangerOuts/outs/cloupe.cloupe (a raw
    Space Ranger dump, 3 levels down) — both need to resolve to the same
    Spatial/Images/.

    Excludes _is_tiff_png_cache() re-encodes so a .tif that's already been
    viewed once in the browser (and so has a same-stem .jpg cache sitting
    next to it) doesn't count as a second candidate image.

    With a single cloupe there's normally one candidate image and it's used
    unconditionally (preserves existing single-capture experiments exactly).
    With multiple cloupes and multiple images (two captures photographed
    separately), pair by filename-stem similarity first, falling back to
    positional pairing against the sorted sibling .cloupe list, then to the
    first image found.
    """
    spatial_dir = next((p for p in cloupe_path.parents if p.name == "Spatial"), None)
    if spatial_dir is None:
        spatial_dir = cloupe_path.parent.parent  # unrecognized layout — best-effort fallback
    img_dir = spatial_dir / "Images"
    if not img_dir.exists():
        return None
    imgs = sorted(
        p for p in img_dir.iterdir()
        if p.suffix.lower() in IMAGE_EXTS and not _is_tiff_png_cache(p)
    )
    if not imgs:
        return None
    if len(imgs) == 1:
        return imgs[0]

    stem = cloupe_path.stem.lower()
    for img in imgs:
        s = img.stem.lower()
        if s in stem or stem in s:
            return img

    siblings = sorted(cloupe_path.parent.glob("*.cloupe"))
    if cloupe_path in siblings:
        i = siblings.index(cloupe_path)
        if i < len(imgs):
            return imgs[i]
    return imgs[0]


def load_spots(cloupe_path: Path) -> dict:
    """Spot pixel positions + gene list. Cached to .spots.json on first call."""
    cache = Path(str(cloupe_path) + ".spots.json")
    if cache.exists():
        return json.loads(cache.read_text())

    data = cloupe_path.read_bytes()
    mat, idx = _load_index(data)

    # Barcodes (fixed-width strings)
    raw_bc = _decode_block(mat["Barcodes"], data)
    n_spots = mat["Barcodes"]["ArraySize"]
    bc_len = len(raw_bc) // n_spots
    barcodes = [
        raw_bc[i * bc_len:(i + 1) * bc_len].rstrip(b"\x00").decode()
        for i in range(n_spots)
    ]

    # Gene names (fixed-width strings) — only real "Gene Expression" features
    raw_fn = _decode_block(mat["FeatureNames"], data)
    n_all  = mat["FeatureNames"]["ArraySize"]
    fn_len = len(raw_fn) // n_all
    # FeatureTypeOffsets tells us how many are actual gene-expression rows
    raw_fto = _decode_block(mat["FeatureTypeOffsets"], data)
    fto = json.loads(raw_fto)
    # Real genes occupy [0, offsets[1]) — everything after is aggregate rows
    n_real = fto["offsets"][1] if len(fto["offsets"]) > 1 else n_all
    genes = [
        raw_fn[i * fn_len:(i + 1) * fn_len].rstrip(b"\x00").decode()
        for i in range(n_real)
    ]
    n_genes = n_real

    # Spatial projection: type=3, dims=[3, n_spots], stored as float64
    spatial_proj = next(p for p in idx["Projections"] if p["Type"] == 3)
    raw_xy = _decode_block(spatial_proj["Matrix"], data)
    coords = np.frombuffer(raw_xy, dtype=np.float64).reshape(3, -1)

    # Graph-based clustering — same one Loupe Browser shows by default,
    # with the same per-cluster RGB palette (from cluster Metadata JSON)
    clustering = next(c for c in idx["Clusterings"] if c["Name"] == "Graph-based")
    cmeta = json.loads(_decode_block(clustering["Metadata"], data))
    cluster_colors = cmeta["colors"]   # [[r,g,b], ...] indexed by cluster id
    cluster_names  = cmeta["groups"]
    assignments = np.frombuffer(_decode_block(clustering["Assignments"], data), dtype=np.int16)

    spots = [
        {
            "barcode": barcodes[i],
            "x": round(float(coords[0, i]), 1),
            "y": round(float(coords[1, i]), 1),
            "cluster": int(assignments[i]),
        }
        for i in range(n_spots)
    ]

    result = {
        "spots": spots, "n_genes": n_genes, "genes": genes,
        "cluster_colors": cluster_colors, "cluster_names": cluster_names,
    }
    cache.write_text(json.dumps(result))
    return result


def _ensure_csc_cache(cloupe_path: Path) -> tuple:
    """Load or build cached CSC matrix. Returns (ptrs, indices, values, genes).

    Invalidated if cloupe_path's mtime has moved past the cached files' —
    otherwise re-uploading a .cloupe to the same path (routes/kairns.py's
    upload_st_post() always writes the fixed name "cloupe.cloupe", so a
    second upload to the same experiment overwrites the first) would keep
    silently serving the previous file's gene-expression data forever, with
    no error. Mirrors browser.py's _source_path() TIFF-cache check.
    """
    ptrs_f  = Path(str(cloupe_path) + ".ptrs.npy")
    idx_f   = Path(str(cloupe_path) + ".csc_idx.npy")
    val_f   = Path(str(cloupe_path) + ".csc_val.npy")
    genes_f = Path(str(cloupe_path) + ".genes.json")
    cache_files = [ptrs_f, idx_f, val_f, genes_f]

    if all(p.exists() for p in cache_files):
        source_mtime = cloupe_path.stat().st_mtime
        if all(p.stat().st_mtime >= source_mtime for p in cache_files):
            return (
                np.load(ptrs_f),
                np.load(idx_f),
                np.load(val_f),
                json.loads(genes_f.read_text()),
            )

    data = cloupe_path.read_bytes()
    mat, _ = _load_index(data)

    # CSCPointers: int64, shape (n_barcodes+1,)
    ptrs = np.frombuffer(_decode_block(mat["CSCPointers"], data), dtype=np.int64).copy()
    # CSCIndices: int64 gene indices
    indices = np.frombuffer(_decode_block(mat["CSCIndices"], data), dtype=np.int64).copy()
    # CSCValues: float64 UMI counts
    values = np.frombuffer(_decode_block(mat["CSCValues"], data), dtype=np.float64).copy()

    raw_fn = _decode_block(mat["FeatureNames"], data)
    n_all  = mat["FeatureNames"]["ArraySize"]
    fn_len = len(raw_fn) // n_all
    raw_fto = _decode_block(mat["FeatureTypeOffsets"], data)
    fto = json.loads(raw_fto)
    n_real = fto["offsets"][1] if len(fto["offsets"]) > 1 else n_all
    genes = [
        raw_fn[i * fn_len:(i + 1) * fn_len].rstrip(b"\x00").decode()
        for i in range(n_real)
    ]

    np.save(ptrs_f, ptrs)
    np.save(idx_f, indices)
    np.save(val_f, values)
    genes_f.write_text(json.dumps(genes))
    return ptrs, indices, values, genes


def _spot_gene_sums(ptrs, indices, values, n_real: int, spot_list: list[int]):
    """Per-gene UMI sum across `spot_list`, from one .cloupe's CSC arrays —
    shared by _region_means and _region_means_merged (each used to define
    this identically as a local closure; factored out so the two can't
    silently drift apart)."""
    s = np.zeros(n_real, dtype=np.float64)
    for si in spot_list:
        start, end = int(ptrs[si]), int(ptrs[si + 1])
        if start == end:
            continue
        g_idx = indices[start:end]; vals = values[start:end]
        mask = g_idx < n_real
        s[g_idx[mask]] += vals[mask]
    return s


def _region_means(cloupe_path: Path, uni_indices: list[int], loc_indices: list[int]):
    """Per-gene mean UMI count across two lasso regions of one .cloupe file —
    shared by load_gene_expr_compare (ranked top_n) and export_gene_expr_csv
    (full uncapped table), so both read the same underlying numbers."""
    ptrs, indices, values, genes = _ensure_csc_cache(cloupe_path)
    n_real = len(genes)

    n_uni = max(1, len(uni_indices))
    n_loc = max(1, len(loc_indices))
    uni_means = _spot_gene_sums(ptrs, indices, values, n_real, uni_indices) / n_uni
    loc_means = _spot_gene_sums(ptrs, indices, values, n_real, loc_indices) / n_loc
    return genes, loc_means, uni_means, n_uni, n_loc


def _region_means_merged(sources: list[tuple]):
    """Same as _region_means but Universe/Local contributions can come from
    different .cloupe files, summed by gene *name* (see
    load_gene_expr_compare_merged for why index-based summing won't work)."""
    uni_sum: dict[str, float] = {}
    loc_sum: dict[str, float] = {}
    n_uni = n_loc = 0
    for cloupe_path, uni_indices, loc_indices in sources:
        ptrs, indices, values, genes = _ensure_csc_cache(cloupe_path)
        n_real = len(genes)

        us = _spot_gene_sums(ptrs, indices, values, n_real, uni_indices)
        ls = _spot_gene_sums(ptrs, indices, values, n_real, loc_indices)
        for i, g in enumerate(genes):
            if us[i]:
                uni_sum[g] = uni_sum.get(g, 0.0) + float(us[i])
            if ls[i]:
                loc_sum[g] = loc_sum.get(g, 0.0) + float(ls[i])
        n_uni += len(uni_indices)
        n_loc += len(loc_indices)

    n_uni_d, n_loc_d = max(1, n_uni), max(1, n_loc)
    all_genes = sorted(set(uni_sum) | set(loc_sum))
    loc_means = [loc_sum.get(g, 0.0) / n_loc_d for g in all_genes]
    uni_means = [uni_sum.get(g, 0.0) / n_uni_d for g in all_genes]
    return all_genes, loc_means, uni_means, n_uni, n_loc


def _rank_both_tails(idx, ratio_pos, ratio_neg, top_n: int) -> tuple[list[int], int]:
    """Rank the two tails independently, each by its own proportional
    difference constant, rather than one ratio's top and bottom.

    ratio_pos = local_mean / (universe_mean + ε) — "how many × more in
    Local" — ranks the Local/Zone-B/Capture-B tail. ratio_neg = the same
    ratio with numerator and denominator swapped — "how many × more in
    Universe" — ranks the other tail. Using one ratio's bottom for the
    Universe tail doesn't work: a gene entirely absent from Local pins that
    ratio at exactly 0 no matter how much Universe expression there was, so
    every absent gene ties and the tail can't tell them apart. Swapping to
    the gene's own Universe/Local ratio for that tail instead gives a value
    that varies continuously with the Universe-side expression, so it's
    graded just like the Local tail is.

    Returns (order, n_pos): up to top_n gene indices by descending
    ratio_pos, followed by up to top_n (of whatever's left) by descending
    ratio_neg. n_pos is len(positive tail) — the caller returns this so the
    frontend knows where to draw the tail divider.
    """
    idx = np.asarray(idx)
    pos = idx[np.argsort(-ratio_pos[idx])][:top_n]
    rest = np.setdiff1d(idx, pos, assume_unique=True)
    neg = rest[np.argsort(-ratio_neg[rest])][:top_n]
    return [int(i) for i in pos] + [int(i) for i in neg], len(pos)


def load_gene_expr_compare(cloupe_path: Path, uni_indices: list[int], loc_indices: list[int], top_n: int = 12) -> dict:
    """Genes differentially expressed between Local and Universe, both tails:
    up to top_n most enriched in Local (ranked by local_mean / (universe_mean
    + ε)) and up to top_n most enriched in Universe (ranked by the swapped
    ratio, universe_mean / (local_mean + ε)) — see _rank_both_tails."""
    genes, loc_means, uni_means, n_uni, n_loc = _region_means(cloupe_path, uni_indices, loc_indices)

    epsilon = 0.01
    ratio_pos = loc_means / (uni_means + epsilon)  # "N× more in Local"
    ratio_neg = uni_means / (loc_means + epsilon)  # "N× more in Universe"

    expressed = np.where((uni_means > 0) | (loc_means > 0))[0]
    order, n_pos = _rank_both_tails(expressed, ratio_pos, ratio_neg, top_n)
    shown = [ratio_pos[i] if k < n_pos else ratio_neg[i] for k, i in enumerate(order)]

    return {
        "genes":      [genes[i] for i in order],
        "loc_means":  [round(float(loc_means[i]), 3) for i in order],
        "uni_means":  [round(float(uni_means[i]), 3) for i in order],
        "enrichment": [round(float(v), 2) for v in shown],
        "n_uni":      n_uni,
        "n_loc":      n_loc,
        "n_pos":      n_pos,
    }


def load_gene_expr_compare_merged(sources: list[tuple], top_n: int = 12) -> dict:
    """Same as load_gene_expr_compare but Universe/Local contributions can come
    from different .cloupe files — used by the two-capture explore view's
    "A vs B" lasso mode, which compares one physical region's gene expression
    between the two aligned captures (Universe = that region in capture A,
    Local = the same region in capture B).

    sources: [(cloupe_path, uni_indices, loc_indices), ...] — indices are
    local to that cloupe file's own spot list; either list may be empty for
    a given source (e.g. capture A only contributes to Universe, capture B
    only to Local).
    """
    all_genes, loc_means, uni_means, n_uni, n_loc = _region_means_merged(sources)

    epsilon = 0.01
    # Both tails ranked independently by their own ratio (see
    # _rank_both_tails / load_gene_expr_compare) rather than one ratio's top
    # and bottom — a gene absent from Local would otherwise pin loc/uni at
    # exactly 0 no matter its Universe level, tying with every other absent
    # gene instead of conveying a graded degree of depletion.
    stats: dict[str, tuple[float, float, float, float]] = {}
    for g, loc_mean, uni_mean in zip(all_genes, loc_means, uni_means):
        ratio_pos = loc_mean / (uni_mean + epsilon)  # "N× more in Local/B"
        ratio_neg = uni_mean / (loc_mean + epsilon)  # "N× more in Universe/A"
        stats[g] = (loc_mean, uni_mean, ratio_pos, ratio_neg)

    pos_genes = sorted(stats, key=lambda g: -stats[g][2])[:top_n]
    remaining = [g for g in stats if g not in set(pos_genes)]
    neg_genes = sorted(remaining, key=lambda g: -stats[g][3])[:top_n]
    n_pos = len(pos_genes)

    order_genes = pos_genes + neg_genes
    rows = []
    for k, g in enumerate(order_genes):
        loc_mean, uni_mean, ratio_pos, ratio_neg = stats[g]
        rows.append((g, loc_mean, uni_mean, ratio_pos if k < n_pos else ratio_neg))

    return {
        "genes":      [r[0] for r in rows],
        "loc_means":  [round(r[1], 3) for r in rows],
        "uni_means":  [round(r[2], 3) for r in rows],
        "enrichment": [round(r[3], 2) for r in rows],
        "n_uni": n_uni,
        "n_loc": n_loc,
        "n_pos": n_pos,
    }


def _full_diff_table(genes, loc_means, uni_means, epsilon: float = 0.01):
    """Every gene expressed in either region, each tagged with its own
    favored direction and that direction's proportional-difference ratio —
    the uncapped counterpart of _rank_both_tails' top_n split, for CSV
    export where there's no display limit to respect.

    Returns [(gene, loc_mean, uni_mean, ratio, is_local_favored), ...],
    sorted Local-favored first (highest ratio first), then Universe-favored
    (highest ratio first).
    """
    rows = []
    for g, lm, um in zip(genes, loc_means, uni_means):
        if lm <= 0 and um <= 0:
            continue
        if lm >= um:
            rows.append((g, float(lm), float(um), float(lm / (um + epsilon)), True))
        else:
            rows.append((g, float(lm), float(um), float(um / (lm + epsilon)), False))
    rows.sort(key=lambda r: (not r[4], -r[3]))
    return rows


def _diff_table_csv(rows, a_label: str, b_label: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["gene", f"{b_label}_mean_umi", f"{a_label}_mean_umi", "fold_change", "enriched_in"])
    for g, loc_mean, uni_mean, ratio, is_local in rows:
        w.writerow([g, round(loc_mean, 4), round(uni_mean, 4), round(ratio, 3), b_label if is_local else a_label])
    return buf.getvalue()


def export_gene_expr_csv(cloupe_path: Path, uni_indices: list[int], loc_indices: list[int],
                          a_label: str = "Universe", b_label: str = "Local") -> str:
    """Full (uncapped) differential-expression table for a lasso comparison,
    as CSV text — every expressed gene, not just the sidebar chart's top_n."""
    genes, loc_means, uni_means, _, _ = _region_means(cloupe_path, uni_indices, loc_indices)
    rows = _full_diff_table(genes, loc_means, uni_means)
    return _diff_table_csv(rows, a_label, b_label)


def export_gene_expr_csv_merged(sources: list[tuple], a_label: str = "Capture A", b_label: str = "Capture B") -> str:
    """Same as export_gene_expr_csv but for the cross-capture (merged) case —
    see load_gene_expr_compare_merged for the summation-by-gene-name rationale."""
    genes, loc_means, uni_means, _, _ = _region_means_merged(sources)
    rows = _full_diff_table(genes, loc_means, uni_means)
    return _diff_table_csv(rows, a_label, b_label)


def load_gene_expr(cloupe_path: Path, spot_idx: int, top_n: int = 25) -> dict:
    """Top-N genes by UMI count for one Visium spot. Uses disk-cached CSC arrays."""
    ptrs, indices, values, genes = _ensure_csc_cache(cloupe_path)
    n_real = len(genes)
    start, end = int(ptrs[spot_idx]), int(ptrs[spot_idx + 1])
    if start == end:
        return {"genes": [], "values": [], "total_umi": 0}
    g_idx = indices[start:end]
    vals  = values[start:end]
    # Only real gene-expression features (exclude aggregate sum rows)
    mask  = g_idx < n_real
    g_idx, vals = g_idx[mask], vals[mask]
    total_umi = int(vals.sum())
    order = np.argsort(-vals)[:top_n]
    return {
        "genes":     [genes[int(g_idx[j])] for j in order],
        "values":    [int(vals[j]) for j in order],
        "total_umi": total_umi,
    }
