# Kairns Manual Audit

## Done: SPA extracted out of browser.py into real files (2026-07-13)

`kairns/browser.py` used to end in a single `HTML = r"""..."""` Python raw string (lines 676–4838, ~86% of the file at the time) containing the entire wizard SPA — markup, CSS, and JS — with zero editor tooling support. That's now split into:

- `kairns/static/browser.html` — markup only
- `kairns/static/browser.css` — the `<style>` block's contents
- `kairns/static/browser.js` — the big `<script>` block's contents

`routes/kairns.py` reads and patches all three once at import time (same two substitutions as before, just scoped to the right file now): `browser.html` gets `%%VERSION%%` replaced with `browser.SERVER_VERSION`; `browser.js` gets its absolute `/api/`, `/img?`, `/pipeline_stream?` literals rewritten to live under `/kairns/` (that's where those literals actually are now, since the JS moved out of the page). Served via `/kairns/browser/`, `/kairns/static/browser.js`, `/kairns/static/browser.css`.

Verified the extraction was byte-for-byte lossless (reconstructed the original inline string from the three split files and diffed against the pre-refactor content before deleting it), then re-ran the app's route-level tests (gene comparison, electrode alignment, experiment listing, full page load) against the new structure — all passed unchanged.

`browser.py` is now a normal ~690-line Python module (the `serve_*`/helper functions only) — no more giant opaque string.

## Follow-up architecture/scope sweep (2026-07-13)

Prompted by the question "how did the SPA-string thing last so long" — went looking for other instances of the same pattern (locally-reasonable edits that never get revisited). Found one real bug and several structural risks. All five findings below are now fixed.

### 1. FIXED — gene-expression cache had no invalidation; re-uploading a `.cloupe` silently served stale data

`routes/kairns.py`'s `upload_st_post()` always writes to the same fixed path, `spots_dir / "cloupe.cloupe"` — a second upload to the same experiment name overwrites the first. `_ensure_csc_cache()` in `kairns/cloupe_reader.py` only checked whether its four sidecar cache files existed, never their mtime against the source file.

**Fix:** `_ensure_csc_cache()` now stats the source `.cloupe`'s mtime and rebuilds if any cache file is older — same pattern `browser.py`'s `_source_path()` already used for its TIFF→JPEG cache. Verified by copying one real experiment's `.cloupe` over another's cached path and confirming the gene data actually changes (1178→1568 spots, 822k→6.17M total UMI) instead of staying stale; also confirmed the cache is still *reused* (not rebuilt) when the source is unchanged.

### 2. FIXED — lasso mode data model was copy-paste-per-mode, not a generic structure

Adding "Zone vs Zone" meant duplicating the Subset-mode pattern with new names across ~9 functions in `browser.js`. `fetchLassoComparison`/`fetchLassoZoneComparison` and `downloadLassoCsv`/`downloadLassoZoneCsv` were four near-identical functions.

**Fix:** introduced `lassoRegions = { uni, loc, zoneA, zoneB }`, each `{poly, spots, elecs}` — every mode shaped like "two independently-drawn regions compared against each other" now shares one storage structure and one set of functions (`fetchLassoRegionComparison`, `downloadLassoRegionCsv`, `_renderRegionCounts`). "Slice vs Slice" (`ab`) deliberately stayed its own bespoke `expLassoABPoly`/`ABSpotsA`/`ABSpotsB` — it's one loop split by *source*, not two independent polygons, so forcing it into the same shape would have been fake symmetry. A future mode of the "two independent regions" shape now means adding one `lassoRegions` entry, not touching ~9 functions.

**Bonus fix found along the way:** the three spot-data-reload guards (`if (expLassoUniPoly || expLassoLocPoly) computeLassoSelections()` in `loadExploreBrw`, spot-load, and Z-slice-change handlers) only ever checked Subset mode — meaning Zone/Slice-mode lassos never recomputed when spot data reloaded, a latent gap introduced when Zone mode was added without extending these three guards. Replaced with a generalized `_hasAnyLassoDrawn()` covering every mode.

**Verified via real headless-browser (CDP) round-trip testing**, not just code review: drew real lassos over real spot data for all three modes (Subset, Zone, Slice) against a scratch server running the refactored code, confirmed correct spot/electrode counts, confirmed the gene-comparison chart and CSV export both work for Subset and Zone, confirmed `clearLasso()` resets every region family including the bespoke `ab` ones, and ran a full save → full page reload → restore round trip confirming all 4 `lassoRegions` polygons and `lassoMode` survive intact.

### 3. PARTIALLY FIXED — session save/restore's completeness risk

`serializeSessionState()`/`_finishSessionRestore()` were a hand-maintained list of every piece of explore-view state, with no forcing function to keep a future addition in both places.

**Fix:** as a direct consequence of #2's `lassoRegions` map, the lasso portion of session save/restore is now generic — `Object.entries(lassoRegions).map(...)` on save and a `Object.keys(lassoRegions)` loop on restore — so a future "two independent regions" mode's polygon is automatically included, no new field to remember. The remaining simple scalar fields (Z-slice, outlines toggle, projection zoom/pan, background image, lassoMode) are still a manually-maintained list — genericizing those further would mean generalizing restore's UI-sync side effects too (checkbox states, canvas resizing), which have enough bespoke per-field behavior that forcing them into one generic loop looked like it would trade real risk for cosmetic symmetry. Left as-is.

### 4. FIXED — small duplications

- `routes/kairns.py`: extracted `_request_args()` (GET query args or POST JSON body) and `_int_list()` (comma-separated int parsing), used by both `/api/cloupe_gene_compare` and `/api/cloupe_gene_compare_csv` instead of each repeating the same lines.
- `kairns/cloupe_reader.py`: extracted `_spot_gene_sums()`, used by both `_region_means` and `_region_means_merged` instead of each defining an identical `_sums()` closure. Verified identical output against real data before/after (same top genes, same fold-changes as earlier in the session).

### 5. FIXED — dead code and orphaned artifacts

- Removed `get_cached_cloupe_alignment()` from `kairns/browser.py` — confirmed unused anywhere before deleting.
- Removed `kairns/.cache/tiff_png/` — turned out not to be empty (two ~13MB stale PNG renders from a superseded caching scheme, content-hash filenames), confirmed no code path references that directory, then deleted.
- Added `TIFF_CACHE_SUFFIX = ".jpg"` as a shared constant in `cloupe_reader.py`, imported by `browser.py`'s `_source_path()` instead of hardcoding `".jpg"` independently — `_is_tiff_png_cache()`'s naming-convention knowledge and `_source_path()`'s actual cache-file writes now come from one source instead of two hardcoded literals that happened to agree.
