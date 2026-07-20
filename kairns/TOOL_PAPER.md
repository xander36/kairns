# Kairns: an interactive browser for co-registering high-density MEA electrophysiology with spatial transcriptomics

*[Author list — TODO]*
*[Affiliations — TODO]*

Contact: alejandro.r3693@gmail.com

---

## Abstract

**Summary:** [TODO: refine] Relating electrophysiological activity recorded on a
high-density multi-electrode array (MEA) to spatially resolved gene expression
from the same tissue requires aligning two image modalities — a photograph of
the MEA chip with tissue in place, and a histology image underlying a 10x
Genomics Visium capture area — and then mapping per-electrode coordinates into
the Visium pixel frame. We present **Kairns**, a self-contained Flask
application that (1) automatically segments the tissue region in both images
using a shared, deterministic pipeline; (2) computes a similarity-transform
registration between the two tissue masks using either of two alignment
algorithms — a containment/coverage grid-search ("Snug-Fit Search") or a
**Generalized Procrustes Alignment (GPA)** of the mask boundaries — selectable
and previewed interactively before committing; (3) projects each electrode's
recorded position and root-mean-square (RMS) activity into Visium pixel
coordinates; and (4) provides an interactive browser for exploring the
combined dataset, including time-resolved electrode activity heatmaps and
lasso-based differential gene-expression comparisons between user-defined
regions. Kairns requires no manual landmark placement and caches all expensive
computation so that re-exploration of an aligned dataset is instantaneous.

**Availability and implementation:** [TODO: repository URL / license].
Kairns is implemented in Python 3 (NumPy, SciPy, Pillow, h5py) with a
dependency-free single-page JavaScript front end, served via Flask. Source
data: 3Brain BRW (HDF5) recordings and 10x Genomics `.cloupe` files.

**Contact:** alejandro.r3693@gmail.com

**Supplementary information:** [TODO]

---

## 1 Introduction

[TODO: refine — replace with project-specific motivation/related work]

High-density MEAs (e.g. 3Brain BIOCAM/BRW systems) record extracellular
activity from thousands of electrodes simultaneously across a tissue slice,
while spatial transcriptomics platforms such as 10x Genomics Visium capture
genome-wide gene expression at hundreds of spatial spots across an adjacent or
the same tissue section. Jointly analysing these modalities — for example,
asking whether regions of elevated electrode activity correspond to distinct
transcriptional states — requires a common spatial coordinate frame. In
practice this registration step is often performed manually (e.g. by
overlaying images in general-purpose image editors and eyeballing landmark
correspondences), which is slow, subjective, and difficult to reproduce or
audit.

Kairns automates this registration. Both the MEA chip photograph and the
Visium H&E image are reduced to a single binary tissue mask via a shared,
deterministic image-processing pipeline (Section 2.2). A similarity transform
(rotation, isotropic scale, translation) mapping MEA pixel coordinates to
Visium pixel coordinates is then estimated directly from these two masks
(Section 2.3), without requiring the user to click corresponding landmarks.
Because the "correct" transform is not always unambiguous from mask shape
alone, Kairns computes two geometrically distinct candidate registrations and
lets the user pick between them after previewing both as an animation with
quantitative fit statistics (Section 2.3, 2.5). The chosen transform is then
used to project each electrode's recorded grid position — and, for any
timepoint, its RMS activity — onto the Visium image (Section 2.4), and the
resulting combined dataset is explored through a browser-based interface
(Section 2.5).

---

## 2 Implementation

### 2.1 Architecture and data model

Kairns is a Flask blueprint (`/kairns`) backed by four Python modules:
`tissue_mask.py` (segmentation and alignment, Section 2.2–2.4),
`mea_reader.py` (3Brain BRW reader), `cloupe_reader.py` (10x `.cloupe`
reader), and `browser.py` (the embedded single-page application and its
`serve_*` API handlers). Each "experiment" is a directory containing
`MEA/Images/` (chip photographs), `MEA/Spots/Processed/*.brw` (one or more
HDF5 recordings), `Spatial/Images/` (Visium H&E images) and
`Spatial/Spots/cloupe.cloupe` (10x Loupe Browser file). Expensive per-file
computations — BRW electrode summaries and `.cloupe` spot/expression matrices
— are cached to JSON/`.npy` sidecar files on first access.

### 2.2 Automated tissue segmentation

Both the MEA chip photograph and the Visium H&E image are reduced to a binary
tissue mask by a single function, `_run_pipeline()`, parameterised by image
type. This function is the *only* implementation of the segmentation
algorithm: both the mask used for alignment and the step-by-step visualisation
shown to the user (Section 2.5) are derived from the same run, so they cannot
disagree.

For **MEA images**, the pipeline (i) computes a Di Zenzo colour gradient (the
largest eigenvalue of the RGB structure tensor) on a Gaussian-blurred copy of
the image; (ii) thresholds this gradient at its 85th percentile to obtain an
edge map; (iii) closes small gaps in the edge map with a cellular-automaton
dilation rule (a pixel becomes an edge if ≥3 of its 8 neighbours are edges,
iterated 3×); (iv) selects the connected component of the *inverted* edge map
containing the image centre (the tissue is assumed to be centred and the
edge-closed boundary separates it from the background); (v) removes thin
protrusions via an Euclidean-distance-transform morphological opening; (vi)
fills interior holes; and (vii) takes the convex hull as the final mask.

For **Visium H&E images**, near-black fiducial marks and slide labels are
first flattened to white (they would otherwise register as "tissue" under a
distance-from-white criterion); the pipeline then (i) computes each pixel's
Euclidean distance from pure white in RGB space and applies a fixed threshold
to obtain a "not white" mask; (ii) keeps the largest connected component that
does not touch the image border; (iii) fills holes and applies a small binary
closing to smooth the boundary; (iv) applies a large-radius
distance-transform-based closing ("closing hull") to bridge concavities; and
(v) trims thin protrusions with the same morphological-opening step as above.

All morphological operations are implemented via Euclidean distance
transforms (`scipy.ndimage.distance_transform_edt`) rather than iterative
structuring-element erosion/dilation, giving O(n) cost independent of the
operation's effective radius — important since these pipelines run on
megapixel images.

### 2.3 MEA → Spatial alignment

Both tissue masks are passed to one of two interchangeable alignment
estimators, each returning a similarity transform `(θ, s, t_x, t_y)` under a
shared convention: `M = s·R(θ)`, `b = c_spatial − M·c_mea + (t_y, t_x)`, mapping
an MEA pixel `(row, col)` to a Visium pixel via `M·(row, col) + b`. Both
estimators run once per image pair (Section 2.5); the user then chooses which
transform is carried forward.

**Snug-Fit Search.** MEA tissue is, by construction, larger than the Visium
capture area nested within it. This estimator searches for the transform that
makes the *warped Visium mask* fit "cleanly and snugly inside" the MEA mask,
scored as

  fit = (containment) × (coverage) = |A ∩ B|² / (|A| · |B|)

where `A` is the MEA mask and `B` is the warped Visium mask — i.e. the
intersection-over-A times intersection-over-B, which is maximal only when `B`
both lies entirely within `A` (no spill-over) and fills as much of `A` as
possible (no rattling around inside an oversized container). The search
proceeds hierarchically on downsampled masks: a coarse grid over 37 rotations
(5° steps, ±90°) × 7 scales around an area-ratio initial estimate; a fine grid
of ±6° (1° steps) × ±6% scale around the coarse optimum; a 9×9 translation
grid; and finally a Nelder–Mead polish of all four parameters on the
full-resolution masks.

**Generalized Procrustes Alignment (GPA).** As an alternative that does not
assume a containment relationship between the two masks, both mask boundaries
are traced and resampled to 360 points at uniform angular increments around
their respective centroids (a "radial signature"). For each candidate rotation
`φ`, the MEA boundary points (rotated by `φ`) are paired with the Visium
boundary point at the corresponding angle `θ + φ`, and the scale minimising
total squared point-to-point distance is obtained in closed form (the standard
orthogonal-Procrustes scale solution restricted to a fixed rotation).
Centroids are matched exactly (`t_x = t_y = 0`). The rotation minimising the
scale-normalised residual is found by the same coarse-then-fine angular search
used by Snug-Fit Search. GPA is well-suited to cases where the Visium capture
area is *not* fully contained within the MEA tissue, where it tends to produce
a more shape-faithful registration than the containment-based score.

Both `(θ, s, t_x, t_y, \text{fit})` tuples, the two tissue masks, and the
rendered alignment-preview animations are cached server-side keyed by
(image path, flip flags); subsequent requests for electrode projection
(Section 2.4) reuse the cached masks and the user-selected transform without
recomputation.

### 2.4 Electrode projection and mask-outline overlay

Each electrode's `(Row, Col)` — read from the BRW file's channel table, which
may cover only a sub-region of the chip's 64×64 grid — is linearly mapped onto
the MEA tissue mask's bounding box, normalised by the *recorded* row/col
extent (not the full chip extent), respecting any user-specified horizontal/
vertical flips of the MEA photograph. The resulting MEA-pixel coordinate is
then mapped through the chosen alignment transform `(M, b)` into Visium pixel
coordinates. The same transform is used to warp the MEA mask's traced boundary
polygon into Visium pixel space for overlay, alongside the Visium mask's own
(untransformed) boundary polygon and the MEA mask's boundary in its own native
pixel space (for the MEA-image sidebar view).

### 2.5 Interactive browser

The front end is a three-step wizard:

1. **Select** — choose an experiment and the MEA/Visium image pair, with
   optional horizontal/vertical flips applied as live previews.
2. **Mask pipeline** — every intermediate step of `_run_pipeline()`
   (Section 2.2) is streamed to the browser as it is computed for both
   images, so the user can audit the segmentation. Once both masks are ready,
   both alignment candidates (Section 2.3) are presented side by side as
   looping animations of the MEA tissue rotating, scaling and sliding onto the
   Visium tissue, each annotated with its fit score, rotation and scale. The
   user clicks to select Snug-Fit Search or GPA before continuing; the choice
   is carried into Step 3 without recomputation.
3. **Explore** — a combined view overlays projected electrodes (coloured by
   RMS amplitude on a perceptually-uniform colour map) and both tissue-mask
   outlines on the Visium image, alongside the raw MEA and Visium images in
   side panels (also outline-annotated). A time slider drives windowed RMS
   recomputation for activity-over-time playback, and individual-channel
   voltage traces can be inspected. For the transcriptomic side, the user can
   lasso-select "Universe" and "Local" regions directly on the Visium spot
   map; Kairns then ranks genes by fold-change of mean UMI counts (Local vs.
   Universe), exposing candidate markers of locally elevated electrophysiological
   activity.

*[Figure 1 — TODO: composite figure showing (A) the MEA segmentation pipeline
steps, (B) the two alignment-method preview cards from Step 2, and (C) the
Step 3 explore view with electrode-activity overlay, mask outlines, and a
Local-vs-Universe gene-expression comparison.]*

---

## 3 Results

[TODO: case study — e.g. report typical fit scores and rotation/scale values
across the N experiments analysed (4-AP and control hippocampal slices), and
any biological findings from the Local-vs-Universe comparisons.]

---

## 4 Conclusion

Kairns provides an end-to-end, reproducible pipeline from raw MEA chip
photographs and Visium histology images to a co-registered, interactively
explorable joint dataset, removing the need for manual landmark-based image
registration. Offering two alignment algorithms with an interactive,
quantitative preview lets users choose the registration most appropriate to
their tissue geometry on a per-sample basis while keeping the workflow fully
automated and auditable.

---

## Funding

[TODO]

## Acknowledgements

[TODO]

## References

[TODO — suggested citations to add:]
- 3Brain BIOCAM/BRW platform documentation.
- 10x Genomics Visium / Loupe Browser `.cloupe` format.
- Gower, J.C. (1975). Generalized procrustes analysis. *Psychometrika*.
- Di Zenzo, S. (1986). A note on the gradient of a multi-image. *CVGIP*.
- Otsu, N. (1979). A threshold selection method from gray-level histograms. *IEEE TSMC*.
