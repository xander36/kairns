// ═══════════════════════════════════════════════════════════════
//  Shared utilities
// ═══════════════════════════════════════════════════════════════

// KAIRNS_BASE (set by browser.html, like SERVER_VERSION) is where the app is
// mounted: '' when it runs as the desktop app at the site root, e.g. '/kairns'
// when a website hosts it under a prefix. Every URL below starts with it, so
// the same file serves both without any rewriting.

// Explore-view markup appears later in the document (after this <script> block),
// so DOM lookups for its elements must wait until parsing completes.
function _onExploreDomReady(fn) {
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn);
  else fn();
}

// ═══════════════════════════════════════════════════════════════
//  Wizard state
// ═══════════════════════════════════════════════════════════════

const wizardState = {
  expName: null, meaPath: null, spatialPath: null, brwPath: null, brwList: [], meaList: [], cloupePath: null,
  meaFlipX: false, meaFlipY: false, spatialFlipX: false, spatialFlipY: false,
  meaRotation: 0, spatialRotation: 0,  // degrees clockwise, one of 0/90/180/270 — see cycleRotation()
  alignMethod: 'snug',  // only method exposed in the UI; backend still supports 'gpa'

  // Multi-capture (cloupe × cloupe chain) support — populated when an
  // experiment has more than one .cloupe file, in the onboarded anatomical
  // sequence (server-side ordered_cloupes()) — cloupeList[0] is always the
  // anchor/"Capture A" slot, whose own flip/rotation lives in
  // spatialFlipX/Y/spatialRotation above (unchanged) rather than duplicated
  // here. See toggleSliceCard() / confirmCloupeAlign() / _sliceFlipX() etc.
  cloupeList: [],            // every .cloupe path for the current experiment, anchor first
  includeCaptureB: false,    // Step 1 "+ Add extra spatial slices" toggle — symmetric with meaPath
  // Per-slice flip/rotation for indices 1..cloupeList.length-1 (index 0's
  // slot is never read — the anchor uses spatialFlipX/Y/spatialRotation
  // instead — access either via _sliceFlipX(k)/_sliceFlipY(k)/_sliceRotation(k)).
  sliceFlipX: [], sliceFlipY: [], sliceRotation: [],
  cloupePaths: [],           // ordered resolved capture paths — set once cross-align is confirmed (or "use only the anchor")
  crossCloupeMode: null,     // null (n/a or undecided) | 'merged' | 'single'
  cloupeAlignFits: [],       // last chain footprint-alignment fit scores, one per adjacent pair, for display
};

// Uniform per-slice flip/rotation accessors covering index 0 (the anchor,
// backed by spatialFlipX/Y/spatialRotation) and 1..N-1 (backed by the
// sliceFlipX/Y/sliceRotation arrays) — lets chain-building code loop
// `for (let k = 0; k < wizardState.cloupeList.length; k++)` uniformly
// instead of special-casing k === 0 at every call site.
function _sliceFlipX(k)   { return k === 0 ? wizardState.spatialFlipX : !!wizardState.sliceFlipX[k]; }
function _sliceFlipY(k)   { return k === 0 ? wizardState.spatialFlipY : !!wizardState.sliceFlipY[k]; }
function _sliceRotation(k) { return k === 0 ? wizardState.spatialRotation : (wizardState.sliceRotation[k] || 0); }

function _imgUrl(path, rotation, flipX, flipY) {
  return KAIRNS_BASE + '/img?path=' + encodeURIComponent(path) +
    '&rotation=' + (rotation || 0) + '&flip_x=' + (flipX ? '1' : '0') + '&flip_y=' + (flipY ? '1' : '0');
}

// CSS transform functions apply right-to-left, so rotate() (rightmost) is
// applied FIRST, then scaleX/scaleY — matching the server's rotate-then-flip
// pixel transform order (see browser.py's _load_flipped). Getting this
// backwards would make the preview silently diverge from what /img actually
// renders.
function _applyFlipPreview(imgEl, rotation, fx, fy) {
  imgEl.style.transform = `scaleX(${fx ? -1 : 1}) scaleY(${fy ? -1 : 1}) rotate(${rotation || 0}deg)`;
}

const _ROTATE_TARGETS = {
  mea:      { key: 'meaRotation',      btn: 'mea-rotate-btn' },
  spatial:  { key: 'spatialRotation',  btn: 'spatial-rotate-btn' },
};

// target is either 'mea'/'spatial' (the two static cards, unchanged) or a
// numeric slice index >= 1 (a dynamically-generated multi-capture slice
// card — see _buildSliceCard()), backed by wizardState.sliceRotation[k].
function _updateRotateBtn(target) {
  if (typeof target === 'number') {
    const btn = document.querySelector(`.slice-rotate-btn[data-slice-index="${target}"]`);
    if (btn) btn.textContent = `⟳ ${_sliceRotation(target)}°`;
    return;
  }
  const t = _ROTATE_TARGETS[target];
  const btn = document.getElementById(t.btn);
  if (btn) btn.textContent = `⟳ ${wizardState[t.key]}°`;
}

function cycleRotation(target) {
  if (typeof target === 'number') {
    wizardState.sliceRotation[target] = (_sliceRotation(target) + 90) % 360;
    _updateRotateBtn(target);
    refreshSelectPhotos();
    scheduleAutosave('select');
    return;
  }
  const t = _ROTATE_TARGETS[target];
  wizardState[t.key] = (wizardState[t.key] + 90) % 360;
  _updateRotateBtn(target);
  refreshSelectPhotos();
  scheduleAutosave('select');
}

// Fixed-order categorical slice-identity color (see --slice-* tokens in
// theme.css, dataviz-skill-validated) — 5 slots is the validated cap
// (order is the CVD-safety mechanism, not cosmetic), so a 6th+ slice wraps
// rather than extending the set.
const SLICE_COLOR_COUNT = 5;
function sliceColor(k) { return `var(--slice-${k % SLICE_COLOR_COUNT})`; }
// Same 5 hexes as --slice-0..--slice-4 in theme.css, as 'r,g,b' strings —
// canvas 2D contexts can't resolve CSS custom properties, so anything drawn
// with ctx.fillStyle (spot dots, etc.) needs the literal triplet instead of
// sliceColor()'s var() reference. Keep these two lists in sync by hand if
// the palette ever changes (re-run the dataviz skill's validator first).
const SLICE_COLORS_RGB = ['201,86,58', '47,151,201', '163,132,26', '106,92,214', '58,158,74'];
function sliceColorRgb(k) { return SLICE_COLORS_RGB[k % SLICE_COLOR_COUNT]; }


// ═══════════════════════════════════════════════════════════════
//  Alignment animation — repeating turn / shrink / slide of MEA onto Spatial
// ═══════════════════════════════════════════════════════════════

const PIPE_ANIM_CYCLE_MS = 3200;

// The idle oscillation (final result) renders into the Step 2 snug card's
// own canvas, which always reflects the snug search result regardless of
// which method is selected — see _expAnim below for the explorer's own,
// independent instance, which reflects whatever method is currently active.
function _animCanvasIds() {
  return ['pipe-anim-canvas-snug'];
}
function _animStatsIds() {
  return ['pipe-anim-stats-snug'];
}

// Generic "domain turns/shrinks/slides onto a fixed target" idle oscillation —
// shared by the MEA↔Spatial pipeline (Step 2) and the two-capture footprint
// alignment (Step 1.5b): same easing and geometry, only the canvas id(s) and
// which two photos get animated differ. `canvasIds` may be an array or a
// function returning one (the pipe case renders into two canvases at once,
// per _animCanvasIds() above; the cloupe-align case always has just one).
// domainFromRight: which side "domain" (the image actually transformed by
// anim_angle/scale/canvas_tx/ty — always MEA for the MEA↔Spatial pipeline,
// since electrode positions are what get fit into Spatial's frame, never
// the reverse) starts on and slides in from. Defaults to false (domain on
// the left, target on the right) for the slice-chain alignment animation,
// which has no MEA/Spatial identity to prioritize. The MEA↔Spatial
// instances below (_pipeAnim/_expAnim) pass true so MEA enters from the
// right and Spatial — shown first/left everywhere else in this app — sits
// on the left here too.
function _makeAlignAnim(canvasIds, { domainFromRight = false } = {}) {
  let frame = null, start = null, imgs = null, params = null;
  const targetSide = domainFromRight ? -1 : 1;
  const domainSide = -targetSide;

  function stop() {
    if (frame) cancelAnimationFrame(frame);
    frame = null; imgs = null; params = null;
  }

  function draw() {
    if (!imgs || !params) return;
    const { domain, target } = imgs;

    // Smooth 0→1→0 oscillation: pauses near each end, eases through the
    // middle. t=0/1 → domain and target sit side by side (the "before"
    // state); t=0.5 → domain is rotated/scaled/slid fully onto target (the
    // "aligned" state).
    const phase = ((performance.now() - start) % PIPE_ANIM_CYCLE_MS) / PIPE_ANIM_CYCLE_MS;
    const t = (1 - Math.cos(phase * 2 * Math.PI)) / 2;
    const { anim_angle, scale_diff, scale_t1, canvas_tx, canvas_ty } = params;

    const ids = typeof canvasIds === 'function' ? canvasIds() : canvasIds;
    for (const id of ids) {
      const c = document.getElementById(id);
      if (!c) continue;
      const ctx  = c.getContext('2d');
      const size = c.width;
      const cx = size / 2, cy = size / 2;
      const sideShiftMax = size * 0.28;
      const sideShift  = sideShiftMax * (1 - t);
      const miniScale  = 0.5 + 0.5 * t;

      ctx.clearRect(0, 0, size, size);

      // Target: slides in, shrunk, until it fills the canvas.
      ctx.save();
      ctx.translate(cx + sideShift * targetSide, cy);
      ctx.scale(miniScale, miniScale);
      ctx.drawImage(target, -cx, -cy, size, size);
      ctx.restore();

      // Domain: starts shrunk on the opposite side, then turns/shrinks/slides onto target.
      ctx.save();
      ctx.translate(cx + sideShift * domainSide + canvas_tx * t, cy + canvas_ty * t);
      ctx.rotate(anim_angle * t);
      const s = (scale_diff + (scale_t1 - scale_diff) * t) * miniScale;
      ctx.scale(s, s);
      ctx.drawImage(domain, -cx, -cy, size, size);
      ctx.restore();
    }

    frame = requestAnimationFrame(draw);
  }

  function play(domainSrc, targetSrc, anim) {
    stop();
    params = anim;
    const domainImg = new Image(), targetImg = new Image();
    let toLoad = 2;
    const onLoad = () => {
      if (--toLoad > 0) return;
      imgs  = { domain: domainImg, target: targetImg };
      start = performance.now();
      frame = requestAnimationFrame(draw);
    };
    domainImg.onload = onLoad;
    targetImg.onload = onLoad;
    domainImg.src = domainSrc;
    targetImg.src = targetSrc;
  }

  return { play, stop };
}

const _pipeAnim = _makeAlignAnim(_animCanvasIds, { domainFromRight: true });

function stopPipeAnimation() { _pipeAnim.stop(); }
function startPipeAnimation(meaPhotoSrc, spatialPhotoSrc, anim) { _pipeAnim.play(meaPhotoSrc, spatialPhotoSrc, anim); }

// Separate instance for the explorer's own "MEA → Spatial Alignment" panel —
// decoupled from _pipeAnim so it can show whichever method is currently
// selected (snug or manual) independently of the snug card's own canvas,
// which always shows snug's result. See _syncExploreAnimToMethod().
const _expAnim = _makeAlignAnim(['exp-anim-canvas'], { domainFromRight: true });

function stopExpAnimation() { _expAnim.stop(); }
function startExpAnimation(meaPhotoSrc, spatialPhotoSrc, anim) { _expAnim.play(meaPhotoSrc, spatialPhotoSrc, anim); }

function _fitColor(fit) {
  return fit >= 0.80 ? '#4fca7a' : fit >= 0.60 ? '#f0c040' : '#e05050';
}

// One shared {label, value, color?} list backing both stat renderers below —
// align_tx/ty (target-image pixel space) are present on every anim dict
// get_animation_data() builds server-side (snug, gpa, and the manual-align
// response all go through it or mirror its shape); only absent if an older
// cached/partial dict slips through, hence the guard.
function _animStatsRows(anim) {
  const fitPct = (anim.fit * 100).toFixed(0);
  const quality = anim.fit >= 0.80 ? 'good' : anim.fit >= 0.60 ? 'fair' : 'poor';
  const rows = [
    { label: 'Fit',      value: `${fitPct}% (${quality})`, color: _fitColor(anim.fit) },
    { label: 'Rotation', value: `${anim.rot_deg.toFixed(1)}°` },
    { label: 'Scale',    value: `${anim.scale_raw.toFixed(2)}×` },
  ];
  if (anim.align_tx !== undefined && anim.align_ty !== undefined) {
    rows.push({ label: 'Translation', value: `(${anim.align_tx.toFixed(0)}, ${anim.align_ty.toFixed(0)}) px` });
  }
  return rows;
}

// Thin single-line caption — used by the Step 2 pipeline cards
// (#pipe-anim-stats-snug) and the cloupe-align pair blocks, both laid out
// in normal scrolling flow with no vertical space pressure.
function _animStatsHtml(anim) {
  return _animStatsRows(anim)
    .map(r => r.color ? `<span style="color:${r.color}">${r.label} ${r.value}</span>` : `${r.label} ${r.value}`)
    .join('  ·  ');
}

// Chunky parameter sidebar — one row per stat, used by Explore's
// MEA→Spatial Alignment corner panel (.align-stats-card in browser.css),
// which has room for (and benefits from) a denser at-a-glance readout
// instead of a caption line competing with the animation for space.
function _animStatsCardHtml(anim) {
  return _animStatsRows(anim).map(r =>
    `<div class="align-stat-row"><span class="align-stat-label">${r.label}</span>` +
    `<span class="align-stat-val"${r.color ? ` style="color:${r.color}"` : ''}>${r.value}</span></div>`
  ).join('');
}

// ═══════════════════════════════════════════════════════════════
//  Manual alignment (Step 2, next to the Snug-Fit card) — click-drag to
//  translate, sliders to rotate/scale the MEA layer directly onto the
//  Spatial layer. Renders with the exact same canvas transform as the
//  snug/gpa methods' settled frame (see _drawTraceFrame) — mea_photo/
//  spatial_photo are the same RGBA canvases the pipeline stream already
//  sent for the snug animation, framed identically (see get_animation_data
//  in tissue_mask.py), so angle/scale_t1/canvas_tx/canvas_ty here are
//  directly comparable to a "snug" anim dict, and /api/manual_alignment
//  inverts them back into the (angle, scale, tx, ty) form
//  align_electrodes_to_spatial expects — no separate math on the frontend.
// ═══════════════════════════════════════════════════════════════

const manualAlign = {
  ready: false, meaPhotoSrc: null, spatialPhotoSrc: null, snugAnim: null,
  meaImg: null, spatialImg: null,
  angle: 0, scaleT1: 1, canvasTx: 0, canvasTy: 0,
  lastManualAnim: null,  // anim dict for the last confirmed "Use this alignment" — see useManualAlign()
};
let manualDrag = null;  // { startX, startY, baseTx, baseTy } while dragging the canvas

function initManualAlign(meaPhotoSrc, spatialPhotoSrc, snugAnim) {
  manualAlign.meaPhotoSrc = meaPhotoSrc;
  manualAlign.spatialPhotoSrc = spatialPhotoSrc;
  manualAlign.snugAnim = snugAnim;
  manualAlign.meaImg = null; manualAlign.spatialImg = null; manualAlign.ready = false;
  manualAlign.lastManualAnim = null;  // fresh pipeline run — any earlier manual confirmation no longer applies
  resetManualAlign();
}

function resetManualAlign() {
  if (!manualAlign.snugAnim) return;
  manualAlign.angle    = manualAlign.snugAnim.anim_angle;
  manualAlign.scaleT1  = manualAlign.snugAnim.scale_t1;
  manualAlign.canvasTx = manualAlign.snugAnim.canvas_tx;
  manualAlign.canvasTy = manualAlign.snugAnim.canvas_ty;
  const rot = document.getElementById('manual-align-rotate');
  const scl = document.getElementById('manual-align-scale');
  if (rot) rot.value = (manualAlign.angle * 180 / Math.PI).toFixed(1);
  if (scl) scl.value = manualAlign.scaleT1.toFixed(2);
  const status = document.getElementById('manual-align-status');
  if (status) status.textContent = '';
  _updateManualReadout();
  _loadManualImagesAndDraw();
}

// The real Spatial/MEA scale ratio, matching what the server reports as
// scale_raw (and what actually gets saved/used for electrode projection) —
// scale_t1 is only a canvas-rendering multiplier, not that number. Derived
// client-side from the fixed scale_t1<->scale_raw ratio already known from
// the snug result, so the readout stays exact without a server round trip
// on every slider tick.
function _manualScaleRaw() {
  if (!manualAlign.snugAnim || !manualAlign.snugAnim.scale_t1) return manualAlign.scaleT1;
  const k = manualAlign.snugAnim.scale_raw / manualAlign.snugAnim.scale_t1;
  return manualAlign.scaleT1 * k;
}

function _updateManualReadout() {
  const rotEl = document.getElementById('manual-align-rotate-val');
  const sclEl = document.getElementById('manual-align-scale-val');
  if (rotEl) rotEl.textContent = (manualAlign.angle * 180 / Math.PI).toFixed(1) + '°';
  if (sclEl) sclEl.textContent = _manualScaleRaw().toFixed(2) + '×';
}

function _loadManualImagesAndDraw() {
  if (manualAlign.meaImg && manualAlign.spatialImg) { manualAlign.ready = true; _drawManualFrame(); return; }
  const meaImg = new Image(), spImg = new Image();
  let toLoad = 2;
  const onLoad = () => {
    if (--toLoad > 0) return;
    manualAlign.meaImg = meaImg; manualAlign.spatialImg = spImg; manualAlign.ready = true;
    _drawManualFrame();
  };
  meaImg.onload = onLoad; spImg.onload = onLoad;
  meaImg.src = manualAlign.meaPhotoSrc;
  spImg.src  = manualAlign.spatialPhotoSrc;
}

function _drawManualFrame() {
  if (!manualAlign.ready) return;
  const c = document.getElementById('pipe-manual-canvas');
  if (!c) return;
  const ctx = c.getContext('2d');
  const size = c.width;
  const cx = size / 2, cy = size / 2;
  ctx.clearRect(0, 0, size, size);
  ctx.drawImage(manualAlign.spatialImg, 0, 0, size, size);
  ctx.save();
  ctx.translate(cx + manualAlign.canvasTx, cy + manualAlign.canvasTy);
  ctx.rotate(manualAlign.angle);
  ctx.scale(manualAlign.scaleT1, manualAlign.scaleT1);
  ctx.drawImage(manualAlign.meaImg, -cx, -cy, size, size);
  ctx.restore();
}

function _manualCanvasPoint(evt) {
  const cv = document.getElementById('pipe-manual-canvas');
  const rect = cv.getBoundingClientRect();
  return {
    x: (evt.clientX - rect.left) / rect.width * cv.width,
    y: (evt.clientY - rect.top) / rect.height * cv.height,
  };
}

function _manualPointerDown(evt) {
  if (!manualAlign.ready) return;
  evt.preventDefault();
  const p = _manualCanvasPoint(evt);
  manualDrag = { startX: p.x, startY: p.y, baseTx: manualAlign.canvasTx, baseTy: manualAlign.canvasTy };
  document.getElementById('pipe-manual-canvas').setPointerCapture(evt.pointerId);
}

function _manualPointerMove(evt) {
  if (!manualDrag) return;
  const p = _manualCanvasPoint(evt);
  manualAlign.canvasTx = manualDrag.baseTx + (p.x - manualDrag.startX);
  manualAlign.canvasTy = manualDrag.baseTy + (p.y - manualDrag.startY);
  _drawManualFrame();
}

function _manualPointerUp() { manualDrag = null; }

// Keeps the explorer's own "MEA → Spatial Alignment" panel (canvas +
// stats text) in sync with wizardState.alignMethod — called whenever the
// active method changes (useSnugAlign/useManualAlign) and once more on
// Explore entry (startExploreStep) so it's correct regardless of when/in
// what order those happened. No-op in ST-only mode (no MEA photos loaded).
function _syncExploreAnimToMethod() {
  if (!manualAlign.meaPhotoSrc || !manualAlign.spatialPhotoSrc) return;
  const anim = (wizardState.alignMethod === 'manual' && manualAlign.lastManualAnim)
    ? manualAlign.lastManualAnim
    : manualAlign.snugAnim;
  if (!anim) return;
  startExpAnimation(manualAlign.meaPhotoSrc, manualAlign.spatialPhotoSrc, anim);
  const statsEl = document.getElementById('exp-anim-stats');
  if (statsEl) statsEl.innerHTML = _animStatsCardHtml(anim);
}

// Switching between cards is free/instant for "snug" (already cached from
// the initial pipeline run) — only "manual" needs a round trip, since its
// alignment doesn't exist until the user has actually dragged/confirmed one.
function useSnugAlign() {
  wizardState.alignMethod = 'snug';
  document.getElementById('pipe-method-snug').classList.add('selected');
  document.getElementById('pipe-method-manual').classList.remove('selected');
  const status = document.getElementById('manual-align-status');
  if (status) status.textContent = '';
  _syncExploreAnimToMethod();
}

function useManualAlign() {
  if (!manualAlign.ready || !wizardState.meaPath) return;
  const status = document.getElementById('manual-align-status');
  const btn = document.getElementById('manual-align-use-btn');
  const continueBtn = document.getElementById('pipe-continue-btn');
  status.textContent = 'Saving…';
  btn.disabled = true;
  if (continueBtn) continueBtn.disabled = true;  // don't let Continue fire on a stale alignMethod mid-save

  fetch(KAIRNS_BASE + '/api/manual_alignment', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      mea: wizardState.meaPath, spatial: wizardState.spatialPath,
      mea_rotation: wizardState.meaRotation, mea_flip_x: wizardState.meaFlipX, mea_flip_y: wizardState.meaFlipY,
      spatial_rotation: wizardState.spatialRotation, spatial_flip_x: wizardState.spatialFlipX, spatial_flip_y: wizardState.spatialFlipY,
      angle: manualAlign.angle, scale_t1: manualAlign.scaleT1,
      canvas_tx: manualAlign.canvasTx, canvas_ty: manualAlign.canvasTy,
    }),
  })
    .then(r => r.json().then(data => ({ ok: r.ok, data })))
    .then(({ ok, data }) => {
      if (!ok) throw new Error(data.error || 'save failed');
      wizardState.alignMethod = 'manual';
      document.getElementById('pipe-method-snug').classList.remove('selected');
      document.getElementById('pipe-method-manual').classList.add('selected');
      status.textContent = `Using manual alignment — fit ${(data.fit * 100).toFixed(0)}%`;
      manualAlign.lastManualAnim = {
        anim_angle: manualAlign.angle, scale_diff: 1 / (data.scale_raw || 1), scale_t1: manualAlign.scaleT1,
        canvas_tx: manualAlign.canvasTx, canvas_ty: manualAlign.canvasTy,
        fit: data.fit, rot_deg: data.rot_deg, scale_raw: data.scale_raw,
        align_tx: data.tx, align_ty: data.ty,
      };
      _syncExploreAnimToMethod();
    })
    .catch(err => { status.textContent = 'Save failed: ' + err.message; })
    .finally(() => { btn.disabled = false; if (continueBtn) continueBtn.disabled = false; });
}

(function _wireManualAlignEvents() {
  document.addEventListener('DOMContentLoaded', () => {
    const cv = document.getElementById('pipe-manual-canvas');
    cv.addEventListener('pointerdown', _manualPointerDown);
    cv.addEventListener('pointermove', _manualPointerMove);
    cv.addEventListener('pointerup', _manualPointerUp);
    cv.addEventListener('pointerleave', _manualPointerUp);
    cv.addEventListener('pointercancel', _manualPointerUp);
    document.getElementById('manual-align-rotate').addEventListener('input', e => {
      manualAlign.angle = parseFloat(e.target.value) * Math.PI / 180;
      _updateManualReadout();
      _drawManualFrame();
    });
    document.getElementById('manual-align-scale').addEventListener('input', e => {
      manualAlign.scaleT1 = parseFloat(e.target.value) || 1;
      _updateManualReadout();
      _drawManualFrame();
    });
  });
})();

// ═══════════════════════════════════════════════════════════════
//  Search-trace flash animation — every candidate the snug search
//  evaluated (coarse grid → fine grid → translation grid → Nelder-Mead),
//  flashed through in arrival order before settling on the final fit.
// ═══════════════════════════════════════════════════════════════

const PIPE_TRACE_TOTAL_MS = 9000;  // slow, deliberate sweep through every candidate
let pipeTraceFrame = null;
let pendingTraceData = null;  // { meaPhoto, spatialPhoto, trace, finalAnim } — waiting on the play button

function stopPipeTraceAnimation() {
  if (pipeTraceFrame) cancelAnimationFrame(pipeTraceFrame);
  pipeTraceFrame = null;
}

function _lerp(a, b, t) { return a + (b - a) * t; }
function _lerpAnim(a, b, t) {
  return {
    anim_angle: _lerp(a.anim_angle, b.anim_angle, t),
    scale_t1:   _lerp(a.scale_t1,   b.scale_t1,   t),
    canvas_tx:  _lerp(a.canvas_tx,  b.canvas_tx,  t),
    canvas_ty:  _lerp(a.canvas_ty,  b.canvas_ty,  t),
    fit:        _lerp(a.fit,        b.fit,        t),
  };
}

function _updateScoreBar(fit) {
  const fill  = document.getElementById('pipe-score-bar-fill');
  const label = document.getElementById('pipe-score-bar-label');
  if (!fill) return;
  const pct = Math.max(0, Math.min(100, fit * 100));
  fill.style.height     = pct + '%';
  fill.style.background = _fitColor(fit);
  if (label) label.textContent = pct.toFixed(0) + '%';
}

function _drawTraceFrame(meaImg, spImg, anim) {
  const c = document.getElementById('pipe-anim-canvas-snug');
  if (!c) return;
  const ctx  = c.getContext('2d');
  const size = c.width;
  const cx = size / 2, cy = size / 2;

  ctx.clearRect(0, 0, size, size);
  ctx.drawImage(spImg, 0, 0, size, size);

  ctx.save();
  ctx.translate(cx + anim.canvas_tx, cy + anim.canvas_ty);
  ctx.rotate(anim.anim_angle);
  ctx.scale(anim.scale_t1, anim.scale_t1);
  ctx.drawImage(meaImg, -cx, -cy, size, size);
  ctx.restore();

  _updateScoreBar(anim.fit);
}

// Stashes the search trace and shows the play button — the sweep only starts
// once the user presses it, rather than auto-playing. The data stays in
// pendingTraceData (not cleared) so the same sweep can be replayed afterwards.
function armPipeTraceAnimation(meaPhotoSrc, spatialPhotoSrc, trace, finalAnim) {
  stopPipeAnimation();
  stopPipeTraceAnimation();
  pendingTraceData = { meaPhoto: meaPhotoSrc, spatialPhoto: spatialPhotoSrc, trace, finalAnim };
  _updateScoreBar(0);
  const playBtn = document.getElementById('pipe-trace-play-btn');
  if (playBtn) { playBtn.textContent = '▶ Play Fit Search'; playBtn.style.display = ''; }
}

function playPipeTraceAnimation() {
  if (!pendingTraceData) return;
  const { meaPhoto, spatialPhoto, trace, finalAnim } = pendingTraceData;
  const playBtn = document.getElementById('pipe-trace-play-btn');
  if (playBtn) playBtn.style.display = 'none';
  startPipeTraceAnimation(meaPhoto, spatialPhoto, trace, finalAnim, () => {
    const status = document.getElementById('pipe-status');
    if (status) status.textContent = 'Done — review the masks below, then continue';
    if (playBtn) { playBtn.textContent = '↻ Replay Fit Search'; playBtn.style.display = ''; }
  });
}

// Sweeps through every candidate `trace` evaluated by the snug search in the
// order they were tried, tweening smoothly between consecutive candidates
// (rather than snapping) over PIPE_TRACE_TOTAL_MS, then settles on `finalAnim`
// and hands off to the idle oscillation (startPipeAnimation) for Step 3.
function startPipeTraceAnimation(meaPhotoSrc, spatialPhotoSrc, trace, finalAnim, onSettle) {
  stopPipeAnimation();
  stopPipeTraceAnimation();
  const meaImg = new Image();
  const spImg  = new Image();
  let toLoad = 2;
  const onLoad = () => {
    if (--toLoad > 0) return;
    _runTraceAnimation(meaImg, spImg, trace, finalAnim, meaPhotoSrc, spatialPhotoSrc, onSettle);
  };
  meaImg.onload = onLoad;
  spImg.onload  = onLoad;
  meaImg.src = meaPhotoSrc;
  spImg.src  = spatialPhotoSrc;
}

function _runTraceAnimation(meaImg, spImg, trace, finalAnim, meaPhotoSrc, spatialPhotoSrc, onSettle) {
  const n = trace.length;
  if (n === 0) {
    _settleTraceAnimation(meaPhotoSrc, spatialPhotoSrc, finalAnim, onSettle);
    return;
  }
  const start = performance.now();
  const step = () => {
    const elapsed = performance.now() - start;
    if (elapsed >= PIPE_TRACE_TOTAL_MS) {
      _settleTraceAnimation(meaPhotoSrc, spatialPhotoSrc, finalAnim, onSettle);
      return;
    }
    // Continuous position across [0, n-1]; tween between the two bracketing
    // candidates so transitions are smooth instead of a hard cut each step.
    const pos  = (elapsed / PIPE_TRACE_TOTAL_MS) * (n - 1);
    const i0   = Math.floor(pos);
    const i1   = Math.min(n - 1, i0 + 1);
    const frac = pos - i0;
    _drawTraceFrame(meaImg, spImg, _lerpAnim(trace[i0], trace[i1], frac));
    pipeTraceFrame = requestAnimationFrame(step);
  };
  pipeTraceFrame = requestAnimationFrame(step);
}

function _settleTraceAnimation(meaPhotoSrc, spatialPhotoSrc, finalAnim, onSettle) {
  stopPipeTraceAnimation();
  for (const id of _animStatsIds()) {
    const el = document.getElementById(id);
    if (el) el.innerHTML = _animStatsHtml(finalAnim);
  }
  _updateScoreBar(finalAnim.fit);
  startPipeAnimation(meaPhotoSrc, spatialPhotoSrc, finalAnim);
  if (onSettle) onSettle();
}


// ═══════════════════════════════════════════════════════════════
//  Step 2 — Mask pipeline (streaming)
// ═══════════════════════════════════════════════════════════════

function _buildStepCard(label, src) {
  const div = document.createElement('div');
  div.className = 'pipe-step';
  const lbl = document.createElement('div');
  lbl.className = 'pipe-step-label';
  lbl.textContent = label;
  const img = document.createElement('img');
  img.src = src;
  img.loading = 'lazy';
  div.appendChild(lbl);
  div.appendChild(img);
  return div;
}

async function startPipelineStep() {
  const view         = document.getElementById('pipeline-view');
  const status       = document.getElementById('pipe-status');
  const meaCol       = document.getElementById('pipe-mea-col');
  const spCol        = document.getElementById('pipe-sp-col');
  const cols         = document.getElementById('pipe-cols');
  const finalSection = document.getElementById('pipe-final-section');
  const hasMea       = !!wizardState.meaPath;

  view.classList.add('active');
  status.textContent = 'Computing… (~30 s)';
  meaCol.innerHTML = '<div class="pipe-col-header">MEA</div>';
  spCol.innerHTML  = '<div class="pipe-col-header">Spatial</div>';
  meaCol.style.display = hasMea ? '' : 'none';
  cols.classList.toggle('single', !hasMea);
  finalSection.style.display = 'none';
  stopPipeAnimation();
  stopPipeTraceAnimation();
  pendingTraceData = null;
  const playBtn = document.getElementById('pipe-trace-play-btn');
  if (playBtn) playBtn.style.display = 'none';
  _updateScoreBar(0);

  // A fresh run means a (possibly different) image pair — any manual
  // alignment from a previous pair no longer applies, so fall back to snug
  // (recomputed below) until/unless the user manually aligns this pair too.
  wizardState.alignMethod = 'snug';
  document.getElementById('pipe-method-snug').classList.add('selected');
  document.getElementById('pipe-method-manual').classList.remove('selected');
  manualAlign.ready = false; manualAlign.meaImg = null; manualAlign.spatialImg = null;
  const manualStatus = document.getElementById('manual-align-status');
  if (manualStatus) manualStatus.textContent = '';

  const paramsObj = {
    spatial: wizardState.spatialPath,
    spatial_rotation: wizardState.spatialRotation,
    spatial_flip_x: wizardState.spatialFlipX ? '1' : '0', spatial_flip_y: wizardState.spatialFlipY ? '1' : '0',
  };
  if (hasMea) {
    paramsObj.mea = wizardState.meaPath;
    paramsObj.mea_rotation = wizardState.meaRotation;
    paramsObj.mea_flip_x = wizardState.meaFlipX ? '1' : '0';
    paramsObj.mea_flip_y = wizardState.meaFlipY ? '1' : '0';
  }
  const params = new URLSearchParams(paramsObj);

  try {
    const resp    = await fetch(KAIRNS_BASE + '/pipeline_stream?' + params.toString());
    const reader  = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf  = '';
    let done = false;

    while (!done) {
      const { value, done: rDone } = await reader.read();
      done = rDone;
      buf += decoder.decode(value || new Uint8Array(), { stream: !done });
      let nl;
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl);
        buf = buf.slice(nl + 1);
        if (!line.trim()) continue;
        const msg = JSON.parse(line);

        if (msg.type === 'step') {
          const col = msg.side === 'mea' ? meaCol : spCol;
          col.appendChild(_buildStepCard(msg.label, msg.image));
          status.textContent = `${msg.side === 'mea' ? 'MEA' : 'Spatial'}: step ${msg.index + 1} of ${msg.total}`;
        } else if (msg.type === 'final') {
          const gotMea = !!msg.mea_mask_img;
          document.getElementById('pipe-final-mea').style.display = gotMea ? '' : 'none';
          document.getElementById('pipe-final-mea').src     = msg.mea_mask_img || '';
          document.getElementById('pipe-final-spatial').src = msg.spatial_mask_img;
          document.getElementById('pipe-final-cols').classList.toggle('single', !gotMea);
          document.getElementById('pipe-final-masks-header').textContent =
            gotMea ? 'Final Tissue Masks' : 'Final Tissue Mask';
          document.getElementById('pipe-align-section').style.display = gotMea ? '' : 'none';
          finalSection.style.display = '';
          if (gotMea) {
            status.textContent = `Ready — press play to watch ${msg.trace.length} candidates tried`;
            armPipeTraceAnimation(msg.mea_photo, msg.spatial_photo, msg.trace, msg.alignment);
            initManualAlign(msg.mea_photo, msg.spatial_photo, msg.alignment);
          } else {
            status.textContent = 'Done — ST-only mode, no MEA to align — review the mask below, then continue';
          }
        } else if (msg.type === 'error') {
          status.textContent = 'Error: ' + msg.message;
          return;
        }
      }
    }

  } catch (e) {
    status.textContent = 'Error: ' + e.message;
  }
}

function continueToExplore() {
  document.getElementById('pipeline-view').classList.remove('active');
  startExploreStep();
}

// Hides every wizard view — the shared ".wizard-view" query plus
// #explore-view (Step 3 predates that shared class and toggles itself
// explicitly everywhere else too) — and shows exactly one. Used by every
// "← Back" button below so stepping back always lands on the view that
// immediately preceded the current one on THIS run's actual path — not a
// fixed step list, and never further than one hop — without resetting or
// recomputing anything: that view's last rendered content is still sitting
// in the DOM from when it was current, so revealing it again is enough.
function _showStep(viewId) {
  document.querySelectorAll('.wizard-view').forEach(el => el.classList.remove('active'));
  document.getElementById('explore-view').classList.remove('active');
  document.getElementById(viewId).classList.add('active');
}

// Pipeline-view is only ever reached via review-view (directly, or via
// review → cloupe-align-view — see submitSelectStep()/startAlignmentWorkflows()),
// so its immediate predecessor is always one of those two, never select-view.
function goBackFromPipeline() {
  stopPipeAnimation();
  _showStep(wizardState.includeCaptureB ? 'cloupe-align-view' : 'review-view');
}


// ═══════════════════════════════════════════════════════════════
//  Step 1 — Select experiment
// ═══════════════════════════════════════════════════════════════

function refreshSelectPhotos() {
  const meaImg = document.getElementById('select-mea-img');
  const spImg  = document.getElementById('select-spatial-img');
  if (wizardState.meaPath) meaImg.src = KAIRNS_BASE + '/img?path=' + encodeURIComponent(wizardState.meaPath);
  else meaImg.removeAttribute('src');
  if (wizardState.spatialPath) spImg.src = KAIRNS_BASE + '/img?path=' + encodeURIComponent(wizardState.spatialPath);
  else spImg.removeAttribute('src');
  _applyFlipPreview(meaImg, wizardState.meaRotation, wizardState.meaFlipX, wizardState.meaFlipY);
  _applyFlipPreview(spImg,  wizardState.spatialRotation, wizardState.spatialFlipX, wizardState.spatialFlipY);
  // Each extra slice card's own <img> src is set once by _buildSliceCard()
  // (its resolved reference tiff isn't known until that fetch resolves) —
  // this just keeps every card's flip/rotation preview in sync with its
  // own controls.
  document.querySelectorAll('#select-photos .captureb-card').forEach(card => {
    const k = parseInt(card.dataset.sliceIndex, 10);
    const img = card.querySelector('.select-img');
    if (img) _applyFlipPreview(img, _sliceRotation(k), _sliceFlipX(k), _sliceFlipY(k));
  });
  document.getElementById('select-submit-btn').disabled = !wizardState.spatialPath;
}

// Populates a reference-photo <select> — in practice at most one real
// option (mea_image/spatial_image), since onboarding (see /onboard/)
// already picked it; the element is disabled in the HTML, so this is
// purely an informational display of which photo it is, not a live picker.
// (Older versions of this wizard let the user pick among several candidate
// images and among an "Unclassified" group here, before onboarding existed
// to make that choice once, up front, for every experiment — see git
// history if that candidate-list behavior is ever needed again.)
function _populateImgSelect(selectEl, paths, current) {
  selectEl.innerHTML = '';
  paths.forEach(p => {
    const opt = document.createElement('option');
    opt.value = p; opt.textContent = p.split('/').pop();
    if (p === current) opt.selected = true;
    selectEl.appendChild(opt);
  });
}

// Auto-match BRW to the chosen MEA image by slice name
function _autoMatchBrw() {
  if (wizardState.meaPath && wizardState.brwList.length) {
    const sliceHint = wizardState.meaPath.split('/').pop().replace(/[_-]pic.*$/i,'').replace(/-?cropped/i,'');
    wizardState.brwPath = wizardState.brwList.find(p => p.includes(sliceHint.split('-').slice(0,4).join('-')))
      ?? wizardState.brwList[0];
  } else {
    wizardState.brwPath = null;
  }
}

// ═══════════════════════════════════════════════════════════════
//  MEA edge-sharpening pen tool (Step 1)
//
//  Lets the user draw short lines directly onto the MEA photo to clarify
//  a messy foreground/background edge before the tissue-mask algorithm
//  runs on it. Strokes are drawn onto a canvas sized to the image's
//  natural (full) resolution and overlaid pixel-for-pixel on the <img> via
//  mea-edit-stage (see CSS) — no transform math needed for pointer
//  mapping. "Save" flattens image + strokes into one PNG, POSTs it, and
//  the wizard adopts the saved file as the new wizardState.meaPath so
//  every downstream step (mask computation, alignment, explore) picks up
//  the edit automatically.
// ═══════════════════════════════════════════════════════════════

const meaEdit = { active: false, ready: false, strokes: [], curStroke: null, drawing: false, penColor: '#fff' };

function _meaEditCanvas() { return document.getElementById('mea-edit-canvas'); }

// Pen color: the color least like the image, computed as the inverse of
// its (downsampled, for speed) average RGB — "the opposite of the average"
// keeps the drawn lines legible against any background/foreground tone.
// Returned as {r,g,b} ints (not a CSS string) since this also gets sent to
// the server as vector stroke data — see saveMeaEditedImage().
function _computeContrastColor(imgEl) {
  const c = document.createElement('canvas');
  const w = 48, h = 48;
  c.width = w; c.height = h;
  const ctx = c.getContext('2d');
  ctx.drawImage(imgEl, 0, 0, w, h);
  let data;
  try { data = ctx.getImageData(0, 0, w, h).data; }
  catch (e) { return { r: 255, g: 45, b: 85 }; }
  let r = 0, g = 0, b = 0, n = 0;
  for (let i = 0; i < data.length; i += 4) { r += data[i]; g += data[i+1]; b += data[i+2]; n++; }
  r = Math.round(r / n); g = Math.round(g / n); b = Math.round(b / n);
  return { r: 255 - r, g: 255 - g, b: 255 - b };
}

function _rgbCss(color) { return `rgb(${color.r},${color.g},${color.b})`; }

function toggleMeaEditPen() {
  const img = document.getElementById('select-mea-img');
  const status = document.getElementById('mea-edit-status');
  if (!img.src) return;
  if (!img.complete || !img.naturalWidth) { status.textContent = 'Image still loading…'; return; }

  meaEdit.active = !meaEdit.active;
  const cv = _meaEditCanvas();
  const showTools = meaEdit.active;
  document.getElementById('mea-edit-size-wrap').style.display = showTools ? '' : 'none';
  document.getElementById('mea-edit-undo-btn').style.display  = showTools ? '' : 'none';
  document.getElementById('mea-edit-clear-btn').style.display = showTools ? '' : 'none';
  document.getElementById('mea-edit-save-btn').style.display  = showTools ? '' : 'none';
  document.getElementById('mea-edit-toggle-btn').classList.toggle('mea-edit-on', meaEdit.active);
  cv.classList.toggle('pen-on', meaEdit.active);
  cv.classList.toggle('pen-off', !meaEdit.active);
  // Flip/rotate preview is a CSS transform on the <img> only (see
  // _applyFlipPreview) — the canvas isn't part of it, so pointer↔pixel
  // mapping would go crooked under a transformed preview. Suspend the
  // preview while editing (edits always apply to the image's natural
  // orientation; the flip/rotation still apply on top at load time same as
  // before) and lock the controls so they can't drift apart mid-stroke.
  const flipX = document.getElementById('mea-flip-x');
  const flipY = document.getElementById('mea-flip-y');
  const rotBtn = document.getElementById('mea-rotate-btn');
  if (meaEdit.active) {
    img.style.transform = 'none';
    flipX.disabled = true; flipY.disabled = true;
    if (rotBtn) rotBtn.disabled = true;
    if (!meaEdit.ready) {
      cv.width = img.naturalWidth;
      cv.height = img.naturalHeight;
      meaEdit.penColor = _computeContrastColor(img);
      meaEdit.strokes = [];
      meaEdit.ready = true;
    }
    status.textContent = '';
  } else {
    _applyFlipPreview(img, wizardState.meaRotation, wizardState.meaFlipX, wizardState.meaFlipY);
    flipX.disabled = false; flipY.disabled = false;
    if (rotBtn) rotBtn.disabled = false;
  }
}

// Called whenever wizardState.meaPath itself changes (new experiment, new
// dropdown selection, MEA panel toggled off) — any in-progress edit refers
// to a photo that's no longer selected, so drop it rather than let it leak
// onto whatever image loads next.
function resetMeaEditPen() {
  meaEdit.active = false; meaEdit.ready = false;
  meaEdit.strokes = []; meaEdit.curStroke = null; meaEdit.drawing = false;
  const cv = _meaEditCanvas();
  if (cv) {
    cv.classList.remove('pen-on'); cv.classList.add('pen-off');
    if (cv.width && cv.height) cv.getContext('2d').clearRect(0, 0, cv.width, cv.height);
  }
  document.getElementById('mea-edit-toggle-btn')?.classList.remove('mea-edit-on');
  ['mea-edit-size-wrap', 'mea-edit-undo-btn', 'mea-edit-clear-btn', 'mea-edit-save-btn'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = 'none';
  });
  const status = document.getElementById('mea-edit-status');
  if (status) status.textContent = '';
  const flipX = document.getElementById('mea-flip-x');
  const flipY = document.getElementById('mea-flip-y');
  if (flipX) flipX.disabled = false;
  if (flipY) flipY.disabled = false;
  const rotBtn = document.getElementById('mea-rotate-btn');
  if (rotBtn) rotBtn.disabled = false;
}

function _meaEditPoint(evt) {
  const cv = _meaEditCanvas();
  const rect = cv.getBoundingClientRect();
  return {
    x: (evt.clientX - rect.left) / rect.width * cv.width,
    y: (evt.clientY - rect.top) / rect.height * cv.height,
  };
}

function _meaEditStrokeStyle(ctx, stroke) {
  ctx.strokeStyle = _rgbCss(stroke.color); ctx.lineWidth = stroke.size;
  ctx.lineCap = 'round'; ctx.lineJoin = 'round';
}

function _meaEditPointerDown(evt) {
  if (!meaEdit.active) return;
  evt.preventDefault();
  meaEdit.drawing = true;
  const size = parseInt(document.getElementById('mea-edit-brush-size').value, 10) || 4;
  meaEdit.curStroke = { color: meaEdit.penColor, size, pts: [_meaEditPoint(evt)] };
  _meaEditCanvas().setPointerCapture(evt.pointerId);
}

function _meaEditPointerMove(evt) {
  if (!meaEdit.active || !meaEdit.drawing || !meaEdit.curStroke) return;
  const pt = _meaEditPoint(evt);
  const pts = meaEdit.curStroke.pts;
  const prev = pts[pts.length - 1];
  pts.push(pt);
  const ctx = _meaEditCanvas().getContext('2d');
  _meaEditStrokeStyle(ctx, meaEdit.curStroke);
  ctx.beginPath(); ctx.moveTo(prev.x, prev.y); ctx.lineTo(pt.x, pt.y); ctx.stroke();
}

function _meaEditPointerUp() {
  if (!meaEdit.active || !meaEdit.drawing) return;
  meaEdit.drawing = false;
  if (meaEdit.curStroke && meaEdit.curStroke.pts.length > 1) meaEdit.strokes.push(meaEdit.curStroke);
  meaEdit.curStroke = null;
}

function _meaEditRedrawAll() {
  const cv = _meaEditCanvas();
  const ctx = cv.getContext('2d');
  ctx.clearRect(0, 0, cv.width, cv.height);
  for (const s of meaEdit.strokes) {
    _meaEditStrokeStyle(ctx, s);
    ctx.beginPath();
    s.pts.forEach((p, i) => { if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y); });
    ctx.stroke();
  }
}

function undoMeaEditStroke() {
  if (!meaEdit.strokes.length) return;
  meaEdit.strokes.pop();
  _meaEditRedrawAll();
}

function clearMeaEditStrokes() {
  if (!meaEdit.strokes.length) return;
  meaEdit.strokes = [];
  _meaEditRedrawAll();
}

// Sends the stroke points themselves (not a flattened raster) — the server
// draws them onto its own copy of the source image. A full-resolution
// flattened PNG can run several MB, well past a typical reverse proxy's
// default request body cap; a few hundred points is a few KB.
function saveMeaEditedImage() {
  if (!wizardState.meaPath) return;
  const status = document.getElementById('mea-edit-status');
  if (!meaEdit.strokes.length) { status.textContent = 'Nothing to save'; return; }

  const saveBtn = document.getElementById('mea-edit-save-btn');
  status.textContent = 'Saving…';
  saveBtn.disabled = true;

  const payload = {
    path: wizardState.meaPath,
    strokes: meaEdit.strokes.map(s => ({
      color: s.color,
      size: s.size,
      pts: s.pts.map(p => [Math.round(p.x * 100) / 100, Math.round(p.y * 100) / 100]),
    })),
  };

  fetch(KAIRNS_BASE + '/api/save_edited_image', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
    .then(r => { if (!r.ok) throw new Error('save failed (' + r.status + ')'); return r.json(); })
    .then(data => {
      wizardState.meaPath = data.path;
      const sel = document.getElementById('mea-img-select');
      if (![...sel.options].some(o => o.value === data.path)) {
        const opt = document.createElement('option');
        opt.value = data.path; opt.textContent = data.path.split('/').pop();
        sel.appendChild(opt);
      }
      sel.value = data.path;
      if (!wizardState.meaList.includes(data.path)) wizardState.meaList.push(data.path);
      resetMeaEditPen();
      document.getElementById('select-mea-img').src =
        _imgUrl(wizardState.meaPath, wizardState.meaRotation, wizardState.meaFlipX, wizardState.meaFlipY);
      // On a read-only host the edit is a scratch copy only this session uses.
      const savedMsg = data.scratch ? 'Saved for your session' : 'Saved';
      status.textContent = savedMsg;
      setTimeout(() => { if (status.textContent === savedMsg) status.textContent = ''; }, 2500);
    })
    .catch(err => { status.textContent = 'Save failed'; console.error(err); })
    .finally(() => { saveBtn.disabled = false; });
}

(function _wireMeaEditPointerEvents() {
  document.addEventListener('DOMContentLoaded', () => {
    const cv = document.getElementById('mea-edit-canvas');
    cv.addEventListener('pointerdown', _meaEditPointerDown);
    cv.addEventListener('pointermove', _meaEditPointerMove);
    cv.addEventListener('pointerup', _meaEditPointerUp);
    cv.addEventListener('pointerleave', _meaEditPointerUp);
    cv.addEventListener('pointercancel', _meaEditPointerUp);
  });
})();

// Every onboarded experiment, as returned by /api/experiments — populated
// once by loadExperiments(), read by _setExperiment()/_resumeToSelectStep()
// to look up the single experiment a given /browser/ page load names.
let _experiments = [];
let _step1ListenersAttached = false;

async function loadExperiments() {
  _experiments = await fetch(KAIRNS_BASE + '/api/experiments').then(r => r.json());

  const meaSel = document.getElementById('mea-img-select');
  const spSel  = document.getElementById('spatial-img-select');

  // Re-attach listeners only on first load (avoid duplicates on reload)
  if (!_step1ListenersAttached) {
    _step1ListenersAttached = true;

    meaSel.addEventListener('change', () => {
      wizardState.meaPath = meaSel.value || null;
      resetMeaEditPen();
      _autoMatchBrw();
      refreshSelectPhotos();
      scheduleAutosave('select');
    });
    spSel.addEventListener('change', () => {
      wizardState.spatialPath = spSel.value || null;
      refreshSelectPhotos();
      scheduleAutosave('select');
    });

    // Extra slice cards' own Flip X/Y listeners are wired individually in
    // _buildSliceCard() (dynamically created, no static id to hook here).
    ['mea-flip-x','mea-flip-y','spatial-flip-x','spatial-flip-y'].forEach(id => {
      document.getElementById(id).addEventListener('change', e => {
        const map = {
          'mea-flip-x': 'meaFlipX', 'mea-flip-y': 'meaFlipY',
          'spatial-flip-x': 'spatialFlipX', 'spatial-flip-y': 'spatialFlipY',
        };
        wizardState[map[id]] = e.target.checked;
        refreshSelectPhotos();
        scheduleAutosave('select');
      });
    });
  }
}

// Applies one experiment's defaults to Step 1 — the same reset that used to
// live in exp-select's 'change' handler back when experiment choice was a
// dropdown on this page. Experiment choice now happens once, on the home
// page, before /browser/ is ever loaded (see _setExperiment() below), but
// this reset is still reused whenever Step 1 needs to re-derive an
// experiment's defaults from scratch — a fresh page load and "back to
// Step 1 from Review" (goBackToSelectFromReview()) both go through it.
function _applyExperiment(exp) {
  const meaSel = document.getElementById('mea-img-select');
  const spSel  = document.getElementById('spatial-img-select');

  // The MEA panel's visibility (toggled via toggleMeaPanel()) is the source of
  // truth for whether MEA is actually part of the wizard — wizardState gets a
  // default meaPath either way (so it's ready if the user turns MEA on later),
  // but it must stay null while the panel is hidden, or submitSelectStep()
  // will launch the MEA pipeline the user never opted into.
  // /api/experiments only returns onboarded experiments (see /onboard/), so
  // exp.mea_image/exp.spatial_image are the single reference photo the user
  // already confirmed there — there's no candidate list left to pick from here.
  const meaVisible = document.getElementById('select-photos').classList.contains('mea-visible');
  const defaultMea = exp ? (exp.mea_image ?? null) : null;
  wizardState.expName     = exp ? exp.name : null;
  wizardState.meaPath     = meaVisible ? defaultMea : null;
  wizardState.spatialPath = exp ? (exp.spatial_image ?? null) : null;
  wizardState.brwList     = exp ? (exp.brw || []) : [];
  wizardState.meaList     = exp && exp.mea_image ? [exp.mea_image] : [];
  wizardState.cloupePath  = exp ? (exp.cloupe || null) : null;
  wizardState.meaFlipX = wizardState.meaFlipY = wizardState.spatialFlipX = wizardState.spatialFlipY = false;
  ['mea-flip-x','mea-flip-y','spatial-flip-x','spatial-flip-y'].forEach(id =>
    document.getElementById(id).checked = false);
  wizardState.meaRotation = wizardState.spatialRotation = 0;
  _updateRotateBtn('mea'); _updateRotateBtn('spatial');

  // Multi-capture support — reset on every experiment change, same
  // treatment as MEA: an opt-in toggle on Step 1, decided fresh each
  // time rather than carrying a stale decision from a previously
  // selected experiment.
  wizardState.cloupeList      = exp ? (exp.cloupes || []) : [];
  wizardState.includeCaptureB = false;
  wizardState.cloupePaths     = [];
  wizardState.crossCloupeMode = null;
  wizardState.cloupeAlignFits = [];
  resetSliceCards();
  resetMeaEditPen();

  document.getElementById('exp-name-display').textContent = exp ? exp.name : '';
  _populateImgSelect(meaSel, exp && exp.mea_image ? [exp.mea_image] : [], defaultMea);
  _populateImgSelect(spSel,  exp && exp.spatial_image ? [exp.spatial_image] : [], wizardState.spatialPath);
  _autoMatchBrw();
  refreshSelectPhotos();
  _setupSliceCardsUI();
  scheduleAutosave('select');
}

// Looks up expName in the already-loaded experiment list and applies it —
// the sole entry point for "which experiment is this wizard page for" now
// that it's decided once via ?experiment=<name> (see _initFromQueryParams())
// rather than picked from an in-page dropdown. Returns false (no-op) if
// expName isn't a known onboarded experiment.
function _setExperiment(expName) {
  const exp = _experiments.find(e => e.name === expName);
  if (!exp) return false;
  // Flush any pending autosave for whichever experiment wizardState still
  // describes *before* resetting it below — otherwise the debounced write
  // would fire later with the new experiment's fresh state but the old
  // experiment's name already gone from wizardState, silently dropping the
  // old experiment's actual last edit. In practice this only matters for
  // goBackToSelectFromReview() re-applying the *same* experiment (a full
  // page navigation is now the only way to switch experiments), but the
  // flush is harmless either way.
  _flushAutosave();
  _applyExperiment(exp);
  return true;
}

// ── Multi-capture slice cards (Step 1) ────────────────────────────────────────
// "+ Add extra spatial slices" — same opt-in pattern as "+ Add MEA alignment":
// only shown when the experiment actually has more than one .cloupe file,
// decides nothing on its own (no lock, no auto-detour) — just marks the
// intent, which submitSelectStep()/startAlignmentWorkflows() act on
// afterward. cloupeList[0] is always the anchor (uses the static Spatial
// card above); one dynamically-generated card per cloupeList[1..N-1] below.

// Builds one slice card for cloupeList[k] (k >= 1) — same structure as the
// static Spatial card (header, disabled select since the image is
// algorithmically paired via find_cloupe_image() rather than user-chosen,
// and real Flip X/Y/Rotate controls that actually feed the chain alignment;
// see startCloupeAlign()/confirmCloupeAlign()), plus a position picker for
// reordering this slice — including into the anchor position (index 0),
// which the static Spatial card above has a matching position picker for;
// see _moveSlice()/_onSlicePositionChange().
function _buildSliceCard(k, cloupePath) {
  const card = document.createElement('div');
  card.className = 'select-photo-card captureb-card';
  card.dataset.sliceIndex = String(k);

  const header = document.createElement('div');
  header.className = 'select-photo-header slice-accent';
  header.style.setProperty('--slice-accent', sliceColor(k));
  header.innerHTML = `Spatial - Slice ${k + 1} <span class="subtle">— optional</span>`;
  card.appendChild(header);

  if (wizardState.cloupeList.length > 1) {
    const posRow = document.createElement('div');
    posRow.className = 'flip-controls';
    const posLabel = document.createElement('label');
    posLabel.appendChild(document.createTextNode('Position '));
    const posSel = document.createElement('select');
    posSel.className = 'slice-pos-select';
    _populatePositionSelect(posSel, k);
    posSel.addEventListener('change', () => _onSlicePositionChange(k, parseInt(posSel.value, 10)));
    posLabel.appendChild(posSel);
    posRow.appendChild(posLabel);
    card.appendChild(posRow);
  }

  const sel = document.createElement('select');
  sel.className = 'img-select';
  sel.disabled = true;
  const placeholderOpt = document.createElement('option');
  placeholderOpt.textContent = '…';
  sel.appendChild(placeholderOpt);
  card.appendChild(sel);

  const imgWrap = document.createElement('div');
  imgWrap.className = 'select-img-wrap';
  const img = document.createElement('img');
  img.className = 'select-img';
  img.alt = '';
  imgWrap.appendChild(img);
  card.appendChild(imgWrap);

  const flipRow = document.createElement('div');
  flipRow.className = 'flip-controls';

  const fxLabel = document.createElement('label');
  const fxCb = document.createElement('input');
  fxCb.type = 'checkbox';
  fxCb.checked = _sliceFlipX(k);
  fxCb.addEventListener('change', () => { wizardState.sliceFlipX[k] = fxCb.checked; refreshSelectPhotos(); scheduleAutosave('select'); });
  fxLabel.appendChild(fxCb);
  fxLabel.appendChild(document.createTextNode(' Flip X'));

  const fyLabel = document.createElement('label');
  const fyCb = document.createElement('input');
  fyCb.type = 'checkbox';
  fyCb.checked = _sliceFlipY(k);
  fyCb.addEventListener('change', () => { wizardState.sliceFlipY[k] = fyCb.checked; refreshSelectPhotos(); scheduleAutosave('select'); });
  fyLabel.appendChild(fyCb);
  fyLabel.appendChild(document.createTextNode(' Flip Y'));

  const rotBtn = document.createElement('button');
  rotBtn.className = 'btn btn-small slice-rotate-btn';
  rotBtn.type = 'button';
  rotBtn.dataset.sliceIndex = String(k);
  rotBtn.title = 'Rotate 90° clockwise';
  rotBtn.textContent = `⟳ ${_sliceRotation(k)}°`;
  rotBtn.addEventListener('click', () => cycleRotation(k));

  flipRow.appendChild(fxLabel);
  flipRow.appendChild(fyLabel);
  flipRow.appendChild(rotBtn);
  card.appendChild(flipRow);

  fetch(KAIRNS_BASE + '/api/cloupe_image?path=' + encodeURIComponent(cloupePath))
    .then(r => r.json())
    .then(data => {
      sel.innerHTML = '';
      const opt = document.createElement('option');
      if (data.image) {
        opt.textContent = data.image.split('/').pop();
        img.src = KAIRNS_BASE + '/img?path=' + encodeURIComponent(data.image);
        _applyFlipPreview(img, _sliceRotation(k), _sliceFlipX(k), _sliceFlipY(k));
      } else {
        opt.textContent = '(no reference image found)';
      }
      sel.appendChild(opt);
    })
    .catch(() => {
      sel.innerHTML = '';
      const opt = document.createElement('option');
      opt.textContent = '(error)';
      sel.appendChild(opt);
    });

  return card;
}

function _sliceCardEls() {
  return Array.from(document.querySelectorAll('#select-photos .captureb-card'));
}

function _populatePositionSelect(selectEl, currentPos) {
  selectEl.innerHTML = '';
  for (let i = 0; i < wizardState.cloupeList.length; i++) {
    const opt = document.createElement('option');
    opt.value = String(i); opt.textContent = String(i + 1);
    if (i === currentPos) opt.selected = true;
    selectEl.appendChild(opt);
  }
}

// Moves the slice currently at index oldPos to index newPos — both indices
// into cloupeList, either of which may be 0 (the anchor). Snapshots every
// position's (path, flipX, flipY, rotation) through the uniform _sliceFlipX/
// _sliceFlipY/_sliceRotation accessors first — which already know position 0
// lives in spatialFlipX/Y/spatialRotation rather than the sliceFlipX/Y/
// sliceRotation arrays — splices the snapshot, then writes every position
// back through the matching setter. This is what makes swapping the anchor
// itself safe: whichever cloupe lands at position 0 after the move gets its
// flip/rotation values copied into the spatial* scalar fields (which MEA
// alignment, Explore, and session save all read directly), and whatever
// used to be there moves out into the sliceFlipX/Y/sliceRotation arrays
// along with its own cloupe path — nothing is left stranded at its old
// position describing a different capture.
function _moveSlice(oldPos, newPos) {
  if (oldPos === newPos) return;
  const snapshot = wizardState.cloupeList.map((path, i) => ({
    path, flipX: _sliceFlipX(i), flipY: _sliceFlipY(i), rotation: _sliceRotation(i),
  }));
  const moved = snapshot.splice(oldPos, 1)[0];
  snapshot.splice(newPos, 0, moved);
  wizardState.cloupeList = snapshot.map(s => s.path);
  snapshot.forEach((s, i) => {
    if (i === 0) {
      wizardState.spatialFlipX = s.flipX; wizardState.spatialFlipY = s.flipY; wizardState.spatialRotation = s.rotation;
    } else {
      wizardState.sliceFlipX[i] = s.flipX; wizardState.sliceFlipY[i] = s.flipY; wizardState.sliceRotation[i] = s.rotation;
    }
  });
}

// Persists the current cloupeList order back to the experiment's onboarding
// manifest (see browser.py's set_cloupe_order) so it's remembered next time
// this experiment is opened, not just for the rest of this session. Best-
// effort/fire-and-forget — same tolerance for a failed write as the rest of
// this page's non-blocking background fetches (e.g. _setupSliceCardsUI).
function _persistSliceOrder() {
  if (KAIRNS_READONLY) return;  // read-only host: the order lives in this visitor's session (wizardState.cloupeList) only
  fetch(KAIRNS_BASE + '/api/cloupe_order', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ experiment: wizardState.expName, cloupe_order: wizardState.cloupeList }),
  }).catch(() => {});
}

// Shared by every position <select>'s change handler (the anchor's and
// every slice card's) — moves, then refreshes both halves of the UI that
// could be affected (the static Spatial card if position 0 changed hands,
// and every dynamic slice card's numbering/position options) and persists.
function _onSlicePositionChange(oldPos, newPos) {
  _moveSlice(oldPos, newPos);
  _refreshAnchorCard();
  _rebuildSliceCards();
  _persistSliceOrder();
  scheduleAutosave('select');
}

// Re-fetches the anchor's (cloupeList[0]) own resolved reference photo and
// syncs the static Spatial card to it — needed after any reorder that moves
// a different cloupe into position 0, not just at experiment-select time.
function _refreshAnchorCard() {
  const posRow = document.getElementById('spatial-pos-row');
  const posSel = document.getElementById('spatial-pos-select');
  if (wizardState.cloupeList.length > 1) {
    posRow.style.display = '';
    _populatePositionSelect(posSel, 0);
  } else {
    posRow.style.display = 'none';
  }
  fetch(KAIRNS_BASE + '/api/cloupe_image?path=' + encodeURIComponent(wizardState.cloupeList[0]))
    .then(r => r.json())
    .then(data => {
      if (!data.image) return;
      wizardState.spatialPath = data.image;
      const spSel = document.getElementById('spatial-img-select');
      spSel.innerHTML = '';
      const opt = document.createElement('option');
      opt.textContent = data.image.split('/').pop();
      spSel.appendChild(opt);
      document.getElementById('spatial-flip-x').checked = wizardState.spatialFlipX;
      document.getElementById('spatial-flip-y').checked = wizardState.spatialFlipY;
      _updateRotateBtn('spatial');
      refreshSelectPhotos();
    })
    .catch(() => {});
}

// Called after every experiment selection — shows/hides the "+ Add extra
// spatial slices" toggle and the anchor's position picker based on whether
// this experiment actually has more than one .cloupe, and defaults the
// Spatial dropdown to the anchor (cloupeList[0]) capture's own paired
// reference photo.
function _setupSliceCardsUI() {
  const btn      = document.getElementById('captureb-toggle-btn');
  const hasExtra = wizardState.cloupeList.length >= 2;
  btn.style.display = hasExtra ? '' : 'none';
  document.getElementById('spatial-pos-row').style.display = hasExtra ? '' : 'none';
  if (!hasExtra) return;
  _populatePositionSelect(document.getElementById('spatial-pos-select'), 0);
  document.getElementById('spatial-pos-select').onchange = (e) =>
    _onSlicePositionChange(0, parseInt(e.target.value, 10));
  fetch(KAIRNS_BASE + '/api/cloupe_image?path=' + encodeURIComponent(wizardState.cloupeList[0]))
    .then(r => r.json())
    .then(data => {
      if (!data.image) return;
      wizardState.spatialPath = data.image;
      const spSel = document.getElementById('spatial-img-select');
      if (Array.from(spSel.options).some(o => o.value === data.image)) spSel.value = data.image;
      refreshSelectPhotos();
    })
    .catch(() => {});
}

function resetSliceCards() {
  const photos = document.getElementById('select-photos');
  const btn    = document.getElementById('captureb-toggle-btn');
  photos.classList.remove('captureb-visible');
  btn.textContent = '+ Add extra spatial slices';
  btn.classList.remove('captureb-on');
  document.getElementById('spatial-pos-row').style.display = 'none';
  _sliceCardEls().forEach(el => el.remove());
  document.getElementById('spatial-header-label').textContent = 'Spatial';
  wizardState.sliceFlipX = []; wizardState.sliceFlipY = []; wizardState.sliceRotation = [];
  wizardState.includeCaptureB = false;
}

// Removes and rebuilds every slice card from the current wizardState.cloupeList
// order — used both by toggleSliceCards() (initial build) and by
// _onSlicePositionChange() (full rebuild rather than an in-place DOM move,
// so every card's numbering/position options stay consistent with the new
// order without hand-patching each one).
function _rebuildSliceCards() {
  const photos = document.getElementById('select-photos');
  const meaCard = document.querySelector('#select-photos .mea-card');
  _sliceCardEls().forEach(el => el.remove());
  if (!wizardState.includeCaptureB) return;
  for (let k = 1; k < wizardState.cloupeList.length; k++) {
    photos.insertBefore(_buildSliceCard(k, wizardState.cloupeList[k]), meaCard);
  }
}

function toggleSliceCards() {
  if (wizardState.cloupeList.length < 2) return;
  const photos = document.getElementById('select-photos');
  const btn    = document.getElementById('captureb-toggle-btn');
  const on     = photos.classList.toggle('captureb-visible');
  wizardState.includeCaptureB = on;
  btn.textContent = on ? '− Remove extra spatial slices' : '+ Add extra spatial slices';
  btn.classList.toggle('captureb-on', on);
  // "Spatial" only needs the "- Slice 1" suffix once extra slice panels are
  // actually on screen to distinguish it from.
  document.getElementById('spatial-header-label').textContent = on ? 'Spatial - Slice 1' : 'Spatial';

  if (on) {
    _rebuildSliceCards();
  } else {
    _sliceCardEls().forEach(el => el.remove());
    wizardState.sliceFlipX = []; wizardState.sliceFlipY = []; wizardState.sliceRotation = [];
  }
  scheduleAutosave('select');
}

function toggleMeaPanel() {
  const photos = document.getElementById('select-photos');
  const btn    = document.getElementById('mea-toggle-btn');
  const on     = photos.classList.toggle('mea-visible');
  btn.textContent = on ? '− Remove MEA alignment' : '+ Add MEA alignment';
  btn.classList.toggle('mea-on', on);
  if (on) {
    // Panel just became visible — the dropdown already carries a default
    // selection (populated on experiment select), so pull it into the
    // wizard state now that MEA is actually opted into.
    wizardState.meaPath = document.getElementById('mea-img-select').value || null;
    _autoMatchBrw();
  } else {
    // When hiding MEA, clear the selection so hasMea is false
    wizardState.meaPath = null;
    wizardState.brwPath = null;
    document.getElementById('mea-img-select').selectedIndex = 0;
    document.getElementById('mea-flip-x').checked = false;
    document.getElementById('mea-flip-y').checked = false;
  }
  resetMeaEditPen();
  refreshSelectPhotos();
  scheduleAutosave('select');
}

// Leaving Step 1: if either optional panel was turned on, show Review first
// (every reference image the wizard now knows about, side by side) before
// running any alignment workflow. Otherwise — the plain single-Spatial case —
// continue exactly as before, no extra step.
function submitSelectStep() {
  document.getElementById('select-view').classList.remove('active');
  if (wizardState.includeCaptureB || wizardState.meaPath) {
    startReviewStep();
  } else {
    _continueAfterSelect();
  }
}

// ── Step 1.5a — Review ─────────────────────────────────────────────────────────

function startReviewStep() {
  document.getElementById('review-view').classList.add('active');

  document.getElementById('review-spatial-img').src =
    _imgUrl(wizardState.spatialPath, wizardState.spatialRotation, wizardState.spatialFlipX, wizardState.spatialFlipY);
  document.getElementById('review-spatial-header-label').textContent =
    wizardState.includeCaptureB ? 'Spatial - Slice 1' : 'Spatial';

  // One review card per cloupeList[1..N-1], mirroring the Step 1 slice
  // cards — rebuilt fresh each time (cheap, avoids tracking stale state).
  // Deliberately NOT reusing the "captureb-card" class here: that class has
  // a global `display:none` base rule in browser.css, only overridden to
  // `flex` inside `.select-photos.captureb-visible` (Step 1's own
  // container) — a review card living in #review-body would silently
  // inherit that `display:none` with no matching override and never show.
  document.querySelectorAll('#review-body .review-slice-card').forEach(el => el.remove());
  if (wizardState.includeCaptureB) {
    const meaCard  = document.getElementById('review-mea-card');
    const photosEl = meaCard.parentElement;
    for (let k = 1; k < wizardState.cloupeList.length; k++) {
      const card = document.createElement('div');
      card.className = 'select-photo-card review-slice-card';
      const header = document.createElement('div');
      header.className = 'select-photo-header slice-accent';
      header.style.setProperty('--slice-accent', sliceColor(k));
      header.textContent = `Spatial - Slice ${k + 1}`;
      const imgWrap = document.createElement('div');
      imgWrap.className = 'select-img-wrap';
      const img = document.createElement('img');
      img.className = 'select-img'; img.alt = '';
      imgWrap.appendChild(img);
      card.appendChild(header); card.appendChild(imgWrap);
      photosEl.insertBefore(card, meaCard);

      const kk = k;  // capture per-iteration value for the closure below
      fetch(KAIRNS_BASE + '/api/cloupe_image?path=' + encodeURIComponent(wizardState.cloupeList[kk]))
        .then(r => r.json())
        .then(data => {
          if (data.image) img.src = _imgUrl(data.image, _sliceRotation(kk), _sliceFlipX(kk), _sliceFlipY(kk));
        })
        .catch(() => {});
    }
  }

  const meaCard = document.getElementById('review-mea-card');
  if (wizardState.meaPath) {
    meaCard.style.display = '';
    document.getElementById('review-mea-img').src =
      _imgUrl(wizardState.meaPath, wizardState.meaRotation, wizardState.meaFlipX, wizardState.meaFlipY);
  } else {
    meaCard.style.display = 'none';
  }
}

function goBackToSelectFromReview() {
  document.getElementById('review-view').classList.remove('active');
  document.getElementById('select-view').classList.add('active');
}

// Runs whichever alignment workflows are actually needed, in order:
// multi-capture footprint alignment first (if extra slices were included —
// everything downstream, including MEA, needs that resolved coordinate
// frame first), then MEA+Spatial.
function startAlignmentWorkflows() {
  document.getElementById('review-view').classList.remove('active');
  if (wizardState.includeCaptureB) {
    startCloupeAlignStep();
  } else {
    _continueAfterSelect();
  }
}

// ── Step 1.5b — Multi-Capture Alignment ───────────────────────────────────────
// Reached from startAlignmentWorkflows() when extra slices were toggled on in
// Step 1. Each adjacent pair (k-1, k) down the chain gets its own block —
// see _buildPairBlock() — chain-registered onto the anchor (slice 0) frame.

function startCloupeAlignStep() {
  document.querySelectorAll('.wizard-view.active').forEach(el => el.classList.remove('active'));
  document.getElementById('cloupe-align-view').classList.add('active');

  const status = document.getElementById('cloupe-align-status');
  status.textContent = ''; status.className = 'cloupe-align-status';
  document.getElementById('cloupe-align-pairs').innerHTML = '';
  document.getElementById('cloupe-align-actions').style.display = 'none';
  stopAllCloupeAlignAnims();

  // Including extra slices was already decided (Step 1) and reviewed
  // (Review) — arriving here means "go ahead", so run the alignment
  // immediately.
  startCloupeAlign();
}

function goBackToReviewFromCloupeAlign() {
  stopAllCloupeAlignAnims();
  document.getElementById('cloupe-align-view').classList.remove('active');
  document.getElementById('review-view').classList.add('active');
}

// Shared by submitSelectStep() (plain single-Spatial path), startAlignmentWorkflows()
// (no extra slices to align), and confirmCloupeAlign()/declineCloupeAlign() (after
// resolving them) — routes to the MEA pipeline if MEA was selected, else Explore.
function _continueAfterSelect() {
  if (wizardState.meaPath) {
    startPipelineStep();
  } else {
    startExploreStep();
  }
}

// ── Multi-capture (cloupe × cloupe chain) alignment pipeline ─────────────────

let _mergedCloupeSpotsCache = null; // last /api/cloupe_merge_spots response, consumed by loadExploreSpots()

// One _makeAlignAnim instance per adjacent pair (keyed by pair index — pair i
// is between slice i and slice i+1), each aimed at that pair's own canvas —
// separate instances so every pair's idle oscillation runs independently
// without stepping on another pair's (or the MEA↔Spatial pipeline's) animation
// state. Built on demand in startCloupeAlign() as each pair_result streams in.
const _cloupeChainAnims = new Map();
function stopAllCloupeAlignAnims() {
  _cloupeChainAnims.forEach(a => a.stop());
  _cloupeChainAnims.clear();
}

// Builds the (initially step-only) DOM for pairing slice prevK onto slice
// curK — two columns for each side's own mask-extraction steps, plus a
// final section (masks/animation/fit) shown once that pair's alignment
// finishes streaming. Column headers are colored by each slice's own
// sliceColor(), consistent with the Step 1 cards and the Z slider/Explore
// dots (Stage 5/6) — not the old fixed Spatial/Capture-B hues, since a
// slice's role (fixed target vs. moving domain) changes from one pair to
// the next.
function _buildPairBlock(pairIdx, prevK, curK) {
  const block = document.createElement('div');
  block.className = 'cloupe-pair-block';
  block.dataset.pair = String(pairIdx);
  block.innerHTML = `
    <div class="cloupe-pair-label">Slice ${prevK + 1} &rarr; Slice ${curK + 1}</div>
    <div class="pipe-cols">
      <div class="pipe-col" data-pair-side="0"><div class="pipe-col-header slice-accent" style="--slice-accent:${sliceColor(prevK)}">Slice ${prevK + 1}</div></div>
      <div class="pipe-col" data-pair-side="1"><div class="pipe-col-header slice-accent" style="--slice-accent:${sliceColor(curK)}">Slice ${curK + 1}</div></div>
    </div>
    <div class="pipe-final-section" style="display:none">
      <div class="pipe-final-cols">
        <img class="pipe-final-img" alt="Slice ${prevK + 1} tissue mask">
        <img class="pipe-final-img" alt="Slice ${curK + 1} tissue mask">
      </div>
      <div class="pipe-method-cols">
        <div class="pipe-method-card selected">
          <div class="pipe-anim-row"><canvas id="cloupe-align-canvas-${pairIdx}" class="pipe-anim-canvas" width="400" height="400"></canvas></div>
          <div class="pipe-anim-stats"></div>
        </div>
      </div>
    </div>`;
  return block;
}

async function startCloupeAlign() {
  const cloupes = wizardState.cloupeList;
  const status  = document.getElementById('cloupe-align-status');
  const pairsEl = document.getElementById('cloupe-align-pairs');
  const actions = document.getElementById('cloupe-align-actions');
  const nPairs  = cloupes.length - 1;

  actions.style.display = 'none';
  pairsEl.innerHTML = '';
  status.className = 'cloupe-align-status';
  status.textContent = `Extracting tissue footprints for ${cloupes.length} slices… (~${cloupes.length * 10} s)`;
  stopAllCloupeAlignAnims();

  // Pre-build every pair block up front (headers only) so incoming
  // per-slice `step` messages have somewhere to land as they stream in — a
  // slice's own extraction steps are shown in every pair block that
  // references it (as the fixed side of one pair and/or the moving side of
  // the next).
  const sliceToCols = new Map();  // slice index -> [colEl, ...]
  for (let pairIdx = 0; pairIdx < nPairs; pairIdx++) {
    const prevK = pairIdx, curK = pairIdx + 1;
    const block = _buildPairBlock(pairIdx, prevK, curK);
    pairsEl.appendChild(block);
    const cols = block.querySelectorAll('.pipe-col');
    [prevK, curK].forEach((k, i) => {
      if (!sliceToCols.has(k)) sliceToCols.set(k, []);
      sliceToCols.get(k).push(cols[i]);
    });
  }

  try {
    // Each slice's own rotation/flips actually feed the alignment now —
    // rotating/flipping a photo without also transforming its spots would
    // drift them apart. Slice 0 (the anchor) reuses the Spatial card's own
    // controls; the rest have their own (see _sliceRotation()/_sliceFlipX/Y()).
    const entries = cloupes.map((path, k) => ({
      path, rotation: _sliceRotation(k), flip_x: _sliceFlipX(k), flip_y: _sliceFlipY(k),
    }));
    const resp = await fetch(KAIRNS_BASE + '/api/cloupe_align_stream', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entries }),
    });
    const reader  = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '', done = false;

    while (!done) {
      const { value, done: rDone } = await reader.read();
      done = rDone;
      buf += decoder.decode(value || new Uint8Array(), { stream: !done });
      let nl;
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl);
        buf = buf.slice(nl + 1);
        if (!line.trim()) continue;
        const msg = JSON.parse(line);

        if (msg.type === 'step') {
          // Reuses the same step-card builder as the MEA↔Spatial pipeline
          // (Step 2), for a two-column step-by-step view in the same style.
          const cols = sliceToCols.get(msg.side) || [];
          cols.forEach(col => col.appendChild(_buildStepCard(msg.label, msg.image)));
          status.textContent = `Slice ${msg.side + 1}: step ${msg.index + 1} of ${msg.total}`;
        } else if (msg.type === 'pair_result') {
          const [prevK, curK] = msg.pair;
          const pairIdx = prevK;
          const block = pairsEl.querySelector(`.cloupe-pair-block[data-pair="${pairIdx}"]`);
          if (!block) continue;
          const imgs = block.querySelectorAll('.pipe-final-img');
          imgs[0].src = msg.mask_imgs[0];
          imgs[1].src = msg.mask_imgs[1];
          block.querySelector('.pipe-anim-stats').innerHTML = _animStatsHtml(msg.alignment);
          block.querySelector('.pipe-final-section').style.display = '';
          const anim = _makeAlignAnim([`cloupe-align-canvas-${pairIdx}`]);
          _cloupeChainAnims.set(pairIdx, anim);
          anim.play(msg.photos[1], msg.photos[0], msg.alignment);
          status.textContent = `Pair ${pairIdx + 1}/${nPairs} done — fit ${(msg.fit * 100).toFixed(0)}%`;
        } else if (msg.type === 'error') {
          status.textContent = 'Error: ' + msg.message;
          status.classList.add('err');
        }
      }
    }
    status.textContent = "Done — review each pair's fit below, then confirm or retry";
    actions.style.display = '';
  } catch (e) {
    status.textContent = 'Error: ' + e.message;
    status.classList.add('err');
  }
}

async function confirmCloupeAlign() {
  const cloupes = wizardState.cloupeList;
  const status  = document.getElementById('cloupe-align-status');
  status.textContent = 'Merging spot sets…';
  status.className = 'cloupe-align-status';
  try {
    const entries = cloupes.map((path, k) => ({
      path, rotation: _sliceRotation(k), flip_x: _sliceFlipX(k), flip_y: _sliceFlipY(k),
    }));
    const data = await fetch(KAIRNS_BASE + '/api/cloupe_merge_spots', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entries }),
    }).then(r => r.json());

    wizardState.cloupePaths     = cloupes.slice();
    wizardState.cloupePath      = cloupes[0];  // primary/back-compat single-path slot
    wizardState.crossCloupeMode = 'merged';
    wizardState.cloupeAlignFits = data.fits;
    // The anchor's tissue photo becomes "the" Spatial reference image from
    // here on — all spots (including every other slice's, now warped) live
    // in its pixel space, so MEA alignment (if turned on) needs to target
    // it, not whatever the Step 1 Spatial dropdown happened to have
    // selected before this ran.
    wizardState.spatialPath = data.img_paths[0];
    // NOT resetting spatialFlipX/Y here (unlike the pre-flip-support version
    // of this code) — the merge just baked those exact flip values into the
    // merged spot coordinates server-side, so Explore/Step 2 must keep
    // requesting the anchor's photo with the same flips or the tissue photo
    // and the spots painted on it will drift apart.
    const spSel = document.getElementById('spatial-img-select');
    if (Array.from(spSel.options).some(o => o.value === data.img_paths[0])) spSel.value = data.img_paths[0];
    _mergedCloupeSpotsCache = data;
    refreshSelectPhotos();
    // MEA (if toggled on) was already decided back on Step 1 and reviewed in
    // Review — wizardState.meaPath is already whatever it should be, so just
    // continue the same way any experiment would from here.
    document.getElementById('cloupe-align-view').classList.remove('active');
    _continueAfterSelect();
  } catch (e) {
    status.textContent = 'Error merging spots: ' + e.message;
    status.className = 'cloupe-align-status err';
  }
}

async function declineCloupeAlign() {
  const chosen = wizardState.cloupeList[0];
  wizardState.cloupePaths     = [chosen];
  wizardState.cloupePath      = chosen;
  wizardState.crossCloupeMode = 'single';
  wizardState.cloupeAlignFits = [];
  _mergedCloupeSpotsCache = null;
  stopAllCloupeAlignAnims();

  const status = document.getElementById('cloupe-align-status');
  status.textContent = 'Continuing with the anchor slice only…';
  status.className = 'cloupe-align-status';

  // Point the Spatial reference image at whichever photo actually belongs to
  // the chosen capture (same fuzzy stem-match the merged path uses server-side)
  // rather than leaving whatever the Step 1 dropdown happened to have picked.
  try {
    const data = await fetch(KAIRNS_BASE + '/api/cloupe_image?path=' + encodeURIComponent(chosen)).then(r => r.json());
    if (data.image) {
      wizardState.spatialPath = data.image;
      wizardState.spatialFlipX = wizardState.spatialFlipY = false;
      document.getElementById('spatial-flip-x').checked = false;
      document.getElementById('spatial-flip-y').checked = false;
      const spSel = document.getElementById('spatial-img-select');
      if (Array.from(spSel.options).some(o => o.value === data.image)) spSel.value = data.image;
      refreshSelectPhotos();
    }
  } catch (e) { /* keep whatever Spatial image was already selected */ }

  document.getElementById('cloupe-align-view').classList.remove('active');
  _continueAfterSelect();
}


// ═══════════════════════════════════════════════════════════════
//  Explore view
// ═══════════════════════════════════════════════════════════════

let expElecs     = null;   // [{ch_idx, row, col, rms_uv}]
let expSpots          = null;   // [{barcode, x, y, cluster?, source?, src_idx?}] in Spatial image pixel coords
                                 // cluster is absent for merged (two-capture) spots — see clusterRgb()
let expClusterColors  = null;   // ['rgb(r,g,b)', ...] indexed by cluster id (Loupe Graph-based palette); null in merged mode
let expClusterNames   = null;   // ['Cluster 1', ...] indexed by cluster id; null in merged mode
let expZSlice         = 0;      // active slice index in multi-capture 'merged' mode: 0..cloupeList.length-1
// Per-capture reference tiff path + native (un-warped) pixel dimensions, from
// merged_cloupe_spots() — lets the Spatial side panel show each capture's own
// photo (at its own native scale) when the Z slider selects it, rather than
// always showing the anchor's photo under every other slice's warped-into-
// anchor spots. Parallel arrays indexed by slice index (see data.img_paths/
// img_dims in loadExploreSpots()).
let expImgPaths = [];
let expImgDims  = [];  // [[w,h], ...]
let expElecSp         = null;   // [{ch_idx, row, col, rms_uv, x_sp, y_sp}] electrodes in Spatial coords
let expOutlines       = null;   // {mea: [[x,y],...], spatial: [[x,y],...]} tissue mask hulls, Spatial coords
let expShowOutlines   = false;
let expCloupePath     = null;
let expSpatialW       = 3000;
let expSpatialH       = 3000;
let expSpatialImgBitmap = null;
let expDetailMode = null;  // 'trace' | 'gene'
let expProjZoom  = 1.0;
let expProjPanX  = 0.0;
let expProjPanY  = 0.0;
let _projDragPrev = null;
let expHovSpot        = null;
let expPinnedSpot     = null;
let expDuration  = 3600;
let expBrwPath   = null;
let expTraceT    = 0;      // trace window start (s)
let expPinnedCh  = null;   // clicked electrode ch_idx
let expHovCh     = null;   // hovered electrode ch_idx
let expMaxRms    = 1;
let expWindowRms = null;   // [rms_uv, ...] indexed by ch_idx — activity around the current
                           // slider time; drives electrode colour (the "universal time" view)
let _winRmsTimer = null;   // debounce handle for the windowed-RMS fetch
let expPlaying   = false;  // universal-time auto-advance ("play") on/off
let _playTimer   = null;   // setInterval handle for auto-advance
let expMode         = 'inspect';  // 'inspect' | 'lasso'
let lassoMode       = 'subset';  // 'subset' | 'slice' | 'zone' — see setLassoMode()
let expLassoTarget  = null;   // 'uni' | 'loc' | 'ab' | 'zoneA' | 'zoneB' | null — which polygon is being drawn
let _lassoDragging  = false;

// Background image — optional reference layer drawn behind the ST dot map,
// imported from the current experiment's directory. Serves either an
// aesthetic purpose (tissue photo backdrop) or a scientific one (manually
// aligning a foreign data format image via scale/rotate/position).
let expBgSrc         = null;   // selected relative path, or null
let expBgImg         = null;   // loaded Image once fetched
let expBgNaturalW    = 0;
let expBgNaturalH    = 0;
let expBgScale       = 1;      // user multiplier on top of the auto "fit to Spatial extent" scale
let expBgRotDeg      = 0;
let expBgOpacity     = 0.6;
let expBgOffsetX     = 0;      // world-space (Spatial pixel) offset from the Spatial image center
let expBgOffsetY     = 0;
let expBgFlipX       = false;  // mirror left-right
let expBgFlipY       = false;  // mirror top-bottom
let expBgMoveMode    = false;
let _bgDragPrev      = null;
let _lassoDrawPath  = null;   // [{wx,wy},...] path currently being drawn
let _lassoClipWarning = null;
let _lassoSizeWarning = null;

// Every lasso mode that means "two independently-drawn regions, compared
// against each other" — Subset comparison's Universe/Local (Local clipped to
// Universe — see the containment handling in computeLassoSelections) and
// Zone vs Zone's Zone A/Zone B (no containment) — stores its polygon + the
// spots/electrodes inside it here, keyed by the same name used everywhere
// else a region needs naming: button ids (`lasso-btn-${key}`), expLassoTarget
// values, and session-save field names. A future mode of this same shape
// means adding one entry here, not touching every function that used to
// have one branch per named global (see kairns/Manual-Audit.md, finding #2).
//
// "Slice vs Slice" (ab) deliberately isn't in here: it's one loop split by
// *source* (across every aligned slice at once), always multi-capture, not
// two independently-drawn polygons — forcing it into this shape would be
// fake symmetry, not real deduplication — so it keeps its own bespoke
// expLassoABPoly/expLassoChainSpotsBySlice below.
const lassoRegions = {
  uni:   { poly: null, spots: null, elecs: null },
  loc:   { poly: null, spots: null, elecs: null },
  zoneA: { poly: null, spots: null, elecs: null },
  zoneB: { poly: null, spots: null, elecs: null },
};

// "Slice vs Slice" lasso mode (multi-capture only) — a single loop compared
// across every aligned slice at once, rather than two loops compared within
// one capture.
let expLassoABPoly = null;              // completed loop (world coords), same frame as Uni/Loc
let expLassoChainSpotsBySlice = [];     // [spot indices (into expSpots) inside the loop, one array per slice]
let expTraceVMax = 50;  // fixed y-axis for all traces (µV), set when BRW loads
let expImgBitmap = null;

// Viridis colormap (piece-wise linear)
const VIRIDIS = [[0,[68,1,84]],[0.25,[59,82,139]],[0.5,[33,145,140]],[0.75,[94,201,98]],[1,[253,231,37]]];
function viridis(t) {
  t = Math.max(0, Math.min(1, t));
  for (let i = 1; i < VIRIDIS.length; i++) {
    if (t <= VIRIDIS[i][0]) {
      const [t0,c0] = VIRIDIS[i-1], [t1,c1] = VIRIDIS[i];
      const f = (t-t0)/(t1-t0);
      return `rgb(${Math.round(c0[0]+(c1[0]-c0[0])*f)},${Math.round(c0[1]+(c1[1]-c0[1])*f)},${Math.round(c0[2]+(c1[2]-c0[2])*f)})`;
    }
  }
  return 'rgb(253,231,37)';
}

// p-th percentile of an array of numbers (linear nearest-rank, 0<=p<=1)
function percentile(arr, p) {
  const s = [...arr].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor(p * s.length))];
}

function startExploreStep() {
  document.getElementById('explore-view').classList.add('active');

  const hasMea = !!wizardState.meaPath;

  // Mode chip in the explore topbar
  const chip = document.getElementById('exp-mode-chip');
  if (chip) {
    chip.textContent    = hasMea ? 'ST + MEA' : 'ST';
    chip.className      = 'exp-mode-chip ' + (hasMea ? 'st-plus-mea' : 'st-only');
  }

  // ST-only mode (no MEA selected in Step 1): hide the electrode/alignment
  // UI entirely rather than showing dead panels with no data. The lasso
  // gene-comparison flow below doesn't touch any of this — it only needs
  // expSpots/expCloupePath, loaded further down regardless of MEA.
  for (const id of ['exp-brw-controls', 'exp-time-bar', 'exp-mea-panel', 'exp-anim-panel']) {
    const el = document.getElementById(id);
    if (el) el.style.display = hasMea ? '' : 'none';
  }
  if (!hasMea) {
    expElecs = null; expElecSp = null; expOutlines = null;
  } else {
    // Explore's own alignment-preview canvas is a separate animator from the
    // snug card's (see _expAnim) so it can independently reflect whichever
    // method is currently selected, rather than whatever the shared
    // animator last happened to render.
    _syncExploreAnimToMethod();
  }

  // Populate BRW dropdown from the wizard's selected experiment
  const brwSel = document.getElementById('brw-sel');
  brwSel.innerHTML = '<option value="">— select slice —</option>';
  wizardState.brwList.forEach(p => {
    const o = document.createElement('option');
    o.value = p;
    o.textContent = p.split('/').pop().replace(/\.brw$/i, '');
    brwSel.appendChild(o);
  });
  if (wizardState.brwPath) brwSel.value = wizardState.brwPath;
  else if (wizardState.brwList.length) brwSel.selectedIndex = 1;

  // Load Spatial image for reference panels
  const spImg = document.getElementById('exp-spatial-img');
  expSpatialImgBitmap = null;
  if (wizardState.spatialPath) {
    spImg.src = _imgUrl(wizardState.spatialPath, wizardState.spatialRotation, wizardState.spatialFlipX, wizardState.spatialFlipY);
    spImg.style.display = '';
    const _si = new Image();
    _si.src = spImg.src;
    _si.onload = async () => {
      expSpatialImgBitmap = await createImageBitmap(_si);
      sizeProjectedCanvas();
      renderProjectedCanvas();
    };
  } else {
    spImg.style.display = 'none';
  }

  // Load Visium spots from cloupe file
  expSpots      = null;
  expHovSpot    = null;
  expPinnedSpot = null;
  updateDetailVisibility();
  expCloupePath = wizardState.cloupePath;
  if (expCloupePath) loadExploreSpots(expCloupePath);
  else { clearSpatialCanvas(); updateZSliceUI(); }

  brwSel.onchange = () => loadExploreBrw(brwSel.value);
  if (brwSel.value) loadExploreBrw(brwSel.value);

  // Background image is per-experiment — drop any previously loaded image
  // and repopulate the picker for the newly selected experiment.
  expBgSrc = null; expBgImg = null;
  expBgMoveMode = false;
  const bgSel = document.getElementById('bg-img-select');
  if (bgSel) bgSel.value = '';
  const bgMoveChk = document.getElementById('bg-move-mode');
  if (bgMoveChk) bgMoveChk.checked = false;
  document.getElementById('exp-projected-canvas').classList.remove('bg-move-mode');
  document.getElementById('bg-panel').classList.remove('open');
  resetBgTransform(false);
  loadBgImageList();

  // Baseline 'explore'-stage snapshot the moment Explore is actually
  // reached, even before any interaction — captures alignMethod/
  // crossCloupeMode/etc. from wizardState, which by this point already
  // reflects whatever Step 2/chain-align decided. If this call fires as
  // part of restoreSessionState()'s own resume flow, the debounce timer
  // simply gets superseded by _finishSessionRestore()'s later autosave
  // calls (e.g. via computeLassoSelections()) once the real saved explore.*
  // fields are applied — no stale/premature write actually lands.
  scheduleAutosave('explore');
}

// Steps back from Explore to whichever stage last ran before it on this
// run's actual path — pipeline-view if MEA alignment was included,
// cloupe-align-view if extra slices were (and MEA wasn't), otherwise
// select-view directly (the one case Explore is reached with no
// intermediate stage at all — see submitSelectStep()). Deliberately does
// NOT reset wizardState, re-sync Step 1's panel toggles, or re-run
// _setExperiment() — this is "let me reconsider what I just did," not
// "start over": whichever view this lands on still has its own last
// rendered content, and repeated Back clicks are how the user walks all the
// way back to select-view to change something further back.
function goBackFromExplore() {
  stopTimePlay();
  stopExpAnimation();
  if (wizardState.meaPath) {
    _showStep('pipeline-view');
  } else if (wizardState.includeCaptureB) {
    _showStep('cloupe-align-view');
  } else {
    _showStep('select-view');
  }
}

// Manual alignment is 4 numbers this browser already holds (manualAlign),
// not something the server can be trusted to still have cached — the
// "manual" cache slot /api/manual_alignment writes lives in whichever
// gunicorn worker handled that POST, and this app runs multiple workers with
// independent memory. Appending these to every align_method=manual request
// makes /api/electrode_spatial_coords self-sufficient regardless of which
// worker answers, instead of silently falling back to the algorithmic
// (snug) alignment when a different worker gets asked.
function _manualAlignQs() {
  if (wizardState.alignMethod !== 'manual' || manualAlign.angle == null) return '';
  return `&manual_angle=${manualAlign.angle}&manual_scale_t1=${manualAlign.scaleT1}` +
         `&manual_canvas_tx=${manualAlign.canvasTx}&manual_canvas_ty=${manualAlign.canvasTy}`;
}

async function loadExploreBrw(brwPath) {
  if (!brwPath) return;
  stopTimePlay();
  expBrwPath   = brwPath;
  expElecs     = null;
  expElecSp    = null;
  expOutlines  = null;
  expImgBitmap = null;
  expPinnedCh  = null;
  expHovCh     = null;
  updateDetailVisibility();
  document.getElementById('exp-status').textContent = 'Computing RMS… (~30 s first time)';
  document.getElementById('exp-elec-detail').textContent = '—';
  clearTraceChart();

  // Load MEA image
  const meaPath = wizardState.meaPath;
  if (meaPath) {
    const img = new Image();
    img.src = _imgUrl(meaPath, wizardState.meaRotation, wizardState.meaFlipX, wizardState.meaFlipY);
    await new Promise(r => { img.onload = r; img.onerror = r; });
    expImgBitmap = await createImageBitmap(img);
  }
  sizeExpCanvas();

  try {
    const data = await fetch(KAIRNS_BASE + '/api/brw_summary?path=' + encodeURIComponent(brwPath)).then(r => r.json());
    expElecs    = data.channels;
    expDuration = data.duration_sec;
    // 97th-percentile (not raw max) of full-recording RMS — a single shorted/
    // saturated electrode can otherwise be 10-100x every real one and pin the
    // colour/trace scale so all genuine activity collapses to one dark shade.
    expMaxRms   = Math.max(percentile(expElecs.map(e => e.rms_uv), 0.97), 0.001);
    // Fixed trace y-axis: round 5×maxRMS up to nearest 10 µV
    expTraceVMax = Math.ceil(expMaxRms * 5 / 10) * 10;

    const sl = document.getElementById('exp-time-slider');
    sl.max   = Math.max(0, Math.floor(expDuration - 10));
    sl.value = 0;
    expTraceT    = 0;
    expWindowRms = null;
    updateTimeReadout();
    fetchWindowRms(0);

    document.getElementById('exp-status').textContent =
      `${expElecs.length} electrodes · ${(expDuration/60).toFixed(1)} min`;
    document.getElementById('exp-cbar-max').textContent = expMaxRms.toFixed(1) + ' µV';
    drawColorbar();
    renderExpCanvas();

    // Project electrodes into Spatial coords (runs mask alignment in background)
    const spatPath = wizardState.spatialPath;
    if (meaPath && spatPath) {
      document.getElementById('exp-spot-detail').textContent = 'Aligning to Spatial…';
      const flipQs = `&mea_rotation=${wizardState.meaRotation}&mea_flip_x=${wizardState.meaFlipX?'1':'0'}&mea_flip_y=${wizardState.meaFlipY?'1':'0'}` +
                     `&spatial_rotation=${wizardState.spatialRotation}&spatial_flip_x=${wizardState.spatialFlipX?'1':'0'}&spatial_flip_y=${wizardState.spatialFlipY?'1':'0'}` +
                     `&align_method=${wizardState.alignMethod}${_manualAlignQs()}`;
      fetch(`${KAIRNS_BASE}/api/electrode_spatial_coords?mea=${encodeURIComponent(meaPath)}&spatial=${encodeURIComponent(spatPath)}&brw=${encodeURIComponent(brwPath)}${flipQs}`)
        .then(r => r.json())
        .then(d => {
          expElecSp   = d.electrodes;
          expOutlines = d.outlines || null;
          renderSpatialCanvas();
          renderProjectedCanvas();
          const dbg = d.debug || {};
          const _fitPct = Math.round(d.fit * 100);
          document.getElementById('exp-spot-detail').textContent =
            (expSpots ? `${_visibleSpotCount()} spots · ` : '') +
            `${expElecSp.length} electrodes · alignment fit ${_fitPct}%`;
          if (_hasAnyLassoDrawn()) computeLassoSelections();
        })
        .catch(() => {});
    }
  } catch (e) {
    document.getElementById('exp-status').textContent = 'Error: ' + e.message;
  }
}

function sizeExpCanvas() {
  const c    = document.getElementById('exp-canvas');
  const wrap = document.getElementById('exp-canvas-wrap');
  const sz   = Math.min(wrap.clientWidth, wrap.clientHeight) * 0.97 || 500;
  c.width    = sz;
  c.height   = sz;
  c.style.width  = sz + 'px';
  c.style.height = sz + 'px';
}

_onExploreDomReady(() =>
  new ResizeObserver(() => { sizeExpCanvas(); renderExpCanvas(); })
    .observe(document.getElementById('exp-canvas-wrap')));

function getDrawParams() {
  const c  = document.getElementById('exp-canvas');
  const sz = c.width;
  if (!expImgBitmap) return { drawX:0, drawY:0, drawW:sz, drawH:sz };
  const iw = expImgBitmap.width, ih = expImgBitmap.height;
  const sc = Math.min(sz/iw, sz/ih);
  const dw = iw*sc, dh = ih*sc;
  return { drawX:(sz-dw)/2, drawY:(sz-dh)/2, drawW:dw, drawH:dh };
}

// Mirrors tissue_mask.py's align_electrodes_to_spatial axis-mapping table:
// row tracks the mask's Y extent (and col tracks X) at 0°/180°, but a
// 90°/270° rotation swaps the photo's own axes, so row tracks X (and col
// tracks Y) instead — flip then reverses whichever of row/col currently
// tracks the flipped axis, independent of rotation. Keep this in lockstep
// with the Python version — a mismatch here shows up as electrode dots
// landing outside the tissue mask.
function elecToCanvas(row, col, dp) {
  const rot = wizardState.meaRotation;
  const rowTracksX = (rot === 90 || rot === 270);
  let rowInc, colInc;
  if (rot === 0)        { rowInc = true;  colInc = true;  }
  else if (rot === 90)  { rowInc = false; colInc = true;  }
  else if (rot === 180) { rowInc = false; colInc = false; }
  else                  { rowInc = true;  colInc = false; }  // 270
  if (rowTracksX) {
    if (wizardState.meaFlipX) rowInc = !rowInc;
    if (wizardState.meaFlipY) colInc = !colInc;
  } else {
    if (wizardState.meaFlipY) rowInc = !rowInc;
    if (wizardState.meaFlipX) colInc = !colInc;
  }
  const rowT = rowInc ? row/63 : 1 - row/63;
  const colT = colInc ? col/63 : 1 - col/63;
  const xT = rowTracksX ? rowT : colT;
  const yT = rowTracksX ? colT : rowT;
  return { x: dp.drawX + xT * dp.drawW, y: dp.drawY + yT * dp.drawH };
}

function renderExpCanvas() {
  const c   = document.getElementById('exp-canvas');
  const ctx = c.getContext('2d');
  const sz  = c.width;
  ctx.clearRect(0, 0, sz, sz);

  const dp = getDrawParams();

  // Image background
  if (expImgBitmap) {
    ctx.drawImage(expImgBitmap, dp.drawX, dp.drawY, dp.drawW, dp.drawH);
  } else {
    ctx.fillStyle = '#0b0b1c';
    ctx.fillRect(0, 0, sz, sz);
  }

  // Mask outline (MEA, in this image's own pixel coordinates)
  if (expShowOutlines && expOutlines && expOutlines.mea_native && expImgBitmap) {
    const iw = expImgBitmap.width, ih = expImgBitmap.height;
    ctx.beginPath();
    expOutlines.mea_native.forEach(([x, y], i) => {
      const px = dp.drawX + (x / iw) * dp.drawW;
      const py = dp.drawY + (y / ih) * dp.drawH;
      if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.closePath();
    ctx.strokeStyle = '#7eb8f7';
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  if (!expElecs) return;

  // Electrode dots
  for (const e of expElecs) {
    const p      = elecToCanvas(e.row, e.col, dp);
    const act    = expWindowRms ? expWindowRms[e.ch_idx] : e.rms_uv;
    const t      = act / expMaxRms;
    const pinned = expPinnedCh === e.ch_idx;
    const hov    = expHovCh   === e.ch_idx;
    const r      = pinned ? 6 : hov ? 5 : 3;

    ctx.beginPath();
    ctx.arc(p.x, p.y, r, 0, Math.PI*2);
    ctx.fillStyle = viridis(t);
    ctx.globalAlpha = pinned || hov ? 1.0 : 0.82;
    ctx.fill();
    ctx.globalAlpha = 1;

    if (pinned || hov) {
      ctx.strokeStyle = '#fff';
      ctx.lineWidth   = pinned ? 2 : 1.5;
      ctx.stroke();
    }
  }
}

function drawColorbar() {
  const c   = document.getElementById('exp-cbar');
  const ctx = c.getContext('2d');
  const g   = ctx.createLinearGradient(0, 0, c.width, 0);
  for (let i = 0; i <= 20; i++) g.addColorStop(i/20, viridis(i/20));
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, c.width, c.height);
}

function findNearestElec(cx, cy, dp, threshold=14) {
  if (!expElecs) return null;
  let best = null, bestD = threshold;
  for (const e of expElecs) {
    const p = elecToCanvas(e.row, e.col, dp);
    const d = Math.hypot(cx - p.x, cy - p.y);
    if (d < bestD) { best = e; bestD = d; }
  }
  return best;
}

function expCanvasCoords(e) {
  const c    = document.getElementById('exp-canvas');
  const rect = c.getBoundingClientRect();
  return {
    cx: (e.clientX - rect.left)  * (c.width  / rect.width),
    cy: (e.clientY - rect.top)   * (c.height / rect.height),
  };
}

function onExpMove(e) {
  if (expMode !== 'inspect') return;
  const {cx, cy} = expCanvasCoords(e);
  const hit = findNearestElec(cx, cy, getDrawParams());
  const newCh = hit ? hit.ch_idx : null;
  if (newCh !== expHovCh) {
    expHovCh = newCh;
    renderExpCanvas();
    renderProjectedCanvas();
    if (hit && expPinnedCh === null) showElecInfo(hit);
  }
}

function onExpLeave() {
  if (expMode !== 'inspect') return;
  if (expHovCh !== null) { expHovCh = null; renderExpCanvas(); renderProjectedCanvas(); }
  if (expPinnedCh === null) document.getElementById('exp-elec-detail').textContent = '—';
}

function onExpClick(e) {
  const {cx, cy} = expCanvasCoords(e);
  const hit = findNearestElec(cx, cy, getDrawParams());
  if (hit) {
    pinElectrode(hit);
  } else {
    expPinnedCh = null;
    renderExpCanvas();
    renderProjectedCanvas();
    document.getElementById('exp-elec-detail').textContent = '—';
    updateDetailVisibility();
  }
}

// Pinning an electrode and pinning a spot are mutually exclusive — the detail
// panel/card has room for only one chart (trace vs. gene expression), so
// selecting one clears the other rather than leaving a stale, hidden pin.
function pinElectrode(elec) {
  expPinnedCh = elec.ch_idx;
  if (expPinnedSpot !== null) {
    expPinnedSpot = null;
    document.getElementById('exp-spot-detail').textContent =
      expSpots ? `${_visibleSpotCount()} spots — hover to explore` : '—';
    clearGeneChart();
  }
  renderExpCanvas(); renderProjectedCanvas(); renderSpatialCanvas();
  showElecInfo(elec);
  loadAndDrawTrace(elec.ch_idx, expTraceT);
  updateDetailVisibility();
}

function pinSpot(idx) {
  expPinnedSpot = idx;
  if (expPinnedCh !== null) {
    expPinnedCh = null;
    document.getElementById('exp-elec-detail').textContent = '—';
    clearTraceChart();
  }
  renderSpatialCanvas(); renderProjectedCanvas(); renderExpCanvas();
  showSpotInfo(idx);
  loadAndDrawGeneExpr(idx);
  updateDetailVisibility();
}

function setDetailMode(mode) {
  expDetailMode = mode;
  document.getElementById('exp-trace').style.display        = mode === 'trace' ? 'block' : 'none';
  document.getElementById('exp-gene-chart').style.display   = mode === 'gene'  ? 'block' : 'none';
}

// The detail panel is a drawer (hero layout) or floating card (split layout) that
// only appears once something is pinned — not a permanently-occupying info bar.
function updateDetailVisibility() {
  const active = expPinnedCh !== null || expPinnedSpot !== null;
  document.getElementById('exp-detail-panel').classList.toggle('exp-detail-active', active);
}

function showElecInfo(e) {
  document.getElementById('exp-elec-detail').textContent =
    `R${e.row} C${e.col} · ${e.rms_uv.toFixed(1)} µV`;
}

async function loadAndDrawTrace(chIdx, tStart) {
  if (!expBrwPath) return;
  try {
    const data = await fetch(
      `${KAIRNS_BASE}/api/brw_trace?path=${encodeURIComponent(expBrwPath)}&ch=${chIdx}&t=${tStart}&dur=10`
    ).then(r => r.json());
    drawTraceChart(data);
  } catch (err) { console.error(err); }
}

function drawTraceChart(data) {
  const c   = document.getElementById('exp-trace');
  const body = document.getElementById('exp-detail-body');
  const { t, v } = data;
  if (!t || !t.length) return;
  setDetailMode('trace');
  const W   = body.clientWidth  || 400;
  const H   = body.clientHeight || 150;
  c.width   = W; c.height = H;
  const ctx = c.getContext('2d');

  ctx.fillStyle = '#0b0b1c';
  ctx.fillRect(0, 0, W, H);

  const PAD  = { l:46, r:10, t:6, b:22 };
  const pW   = W - PAD.l - PAD.r;
  const pH   = H - PAD.t - PAD.b;
  const tMin = t[0], tMax = t[t.length-1];
  // Fixed symmetric y-axis so all electrodes are comparable
  const vLo = -expTraceVMax, vHi = expTraceVMax;

  const toX = ti => PAD.l + (ti - tMin) / (tMax - tMin) * pW;
  const toY = vi => PAD.t + (1 - (vi - vLo) / (vHi - vLo)) * pH;

  // Horizontal grid lines at ±½scale and ±scale
  ctx.strokeStyle = '#151530'; ctx.lineWidth = 1;
  [-expTraceVMax, -expTraceVMax/2, 0, expTraceVMax/2, expTraceVMax].forEach(v_ => {
    const y = toY(v_);
    ctx.beginPath(); ctx.moveTo(PAD.l, y); ctx.lineTo(W - PAD.r, y); ctx.stroke();
  });

  // Zero line (more prominent)
  ctx.strokeStyle = '#252550'; ctx.lineWidth = 1.5;
  ctx.setLineDash([4, 4]);
  ctx.beginPath(); ctx.moveTo(PAD.l, toY(0)); ctx.lineTo(W - PAD.r, toY(0)); ctx.stroke();
  ctx.setLineDash([]);

  // Voltage trace
  ctx.strokeStyle = '#7eb8f7'; ctx.lineWidth = 1.3;
  ctx.beginPath();
  t.forEach((ti, i) => {
    if (i === 0) ctx.moveTo(toX(ti), toY(v[i]));
    else         ctx.lineTo(toX(ti), toY(v[i]));
  });
  ctx.stroke();

  // Axis labels
  ctx.fillStyle = '#555'; ctx.font = '10px system-ui';
  ctx.textAlign = 'right';
  ctx.fillText('+' + expTraceVMax,           PAD.l - 3, PAD.t + 8);
  ctx.fillText('0',                          PAD.l - 3, toY(0) + 4);
  ctx.fillText('-' + expTraceVMax,           PAD.l - 3, H - PAD.b + 1);
  ctx.fillStyle = '#444';
  ctx.fillText('µV', PAD.l - 3, PAD.t + pH/2 + 4);
  ctx.textAlign = 'left';
  ctx.fillText(tMin.toFixed(0) + 's', PAD.l, H - 3);
  ctx.textAlign = 'right';
  ctx.fillText(tMax.toFixed(0) + 's', W - PAD.r, H - 3);
}

// Universal time readout shown in the prominent top time-bar — always visible,
// regardless of whether anything is pinned (unlike the old per-trace label).
function updateTimeReadout() {
  const el = document.getElementById('exp-time-readout');
  if (!el) return;
  el.textContent = `${expTraceT.toFixed(0)}–${(expTraceT + 10).toFixed(0)} s` +
    (expDuration ? `   /   ${(expDuration / 60).toFixed(1)} min total` : '');
}

// Re-fetches per-electrode RMS in a short window around the current universal
// time and recolours the MEA + projected views — debounced so dragging the
// slider doesn't flood the server with requests.
function fetchWindowRms(t) {
  if (!expBrwPath) return;
  clearTimeout(_winRmsTimer);
  _winRmsTimer = setTimeout(() => {
    fetch(`${KAIRNS_BASE}/api/brw_window_rms?path=${encodeURIComponent(expBrwPath)}&t=${t}&window=2`)
      .then(r => r.json())
      .then(d => {
        expWindowRms = d.rms_uv;
        renderExpCanvas();
        renderProjectedCanvas();
      })
      .catch(() => {});
  }, 120);
}

function traceStep(delta) {
  stopTimePlay();
  expTraceT = Math.max(0, Math.min(expDuration - 10, expTraceT + delta));
  document.getElementById('exp-time-slider').value = Math.round(expTraceT);
  updateTimeReadout();
  fetchWindowRms(expTraceT);
  const ch = expPinnedCh ?? expHovCh;
  if (ch !== null) loadAndDrawTrace(ch, expTraceT);
}

function expSliderMoved() {
  stopTimePlay();   // manual scrub takes over from the auto-advance
  expTraceT = parseFloat(document.getElementById('exp-time-slider').value);
  updateTimeReadout();
  fetchWindowRms(expTraceT);
  const ch = expPinnedCh ?? expHovCh;
  if (ch !== null) loadAndDrawTrace(ch, expTraceT);
}

// Advances the universal time by 60 simulated seconds every real second —
// sweeps the whole ~hour-long recording in about a minute, giving a smooth
// "play" animation of how electrode activity evolves over the experiment.
function advanceTime() {
  let next = expTraceT + 60;
  if (next > expDuration - 10) next = 0;   // loop back to the start
  expTraceT = next;
  document.getElementById('exp-time-slider').value = Math.round(expTraceT);
  updateTimeReadout();
  fetchWindowRms(expTraceT);
  const ch = expPinnedCh ?? expHovCh;
  if (ch !== null) loadAndDrawTrace(ch, expTraceT);
}

function toggleTimePlay() {
  if (expPlaying) { stopTimePlay(); return; }
  if (!expBrwPath) return;
  expPlaying = true;
  document.getElementById('exp-play-btn').textContent = '⏸ Pause';
  document.getElementById('exp-play-btn').classList.add('exp-play-active');
  _playTimer = setInterval(advanceTime, 1000);
}

function stopTimePlay() {
  if (_playTimer) { clearInterval(_playTimer); _playTimer = null; }
  expPlaying = false;
  const btn = document.getElementById('exp-play-btn');
  if (btn) { btn.textContent = '▶ Play'; btn.classList.remove('exp-play-active'); }
}

// ── Spatial / Visium spot browsing ───────────────────────────────────────────

async function loadExploreSpots(cloupePath) {
  document.getElementById('exp-spot-detail').textContent = 'Loading spots…';
  try {
    let data;
    if (wizardState.crossCloupeMode === 'merged') {
      // Prefer the already-fetched merge result from confirmCloupeAlign() —
      // refetch only if it's missing (e.g. the wizard state survived a reload).
      data = _mergedCloupeSpotsCache || await fetch(KAIRNS_BASE + '/api/cloupe_merge_spots', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ entries: wizardState.cloupePaths.map((path, k) => ({
          path, rotation: _sliceRotation(k), flip_x: _sliceFlipX(k), flip_y: _sliceFlipY(k),
        })) }),
      }).then(r => r.json());
      _mergedCloupeSpotsCache = data;
      expSpots         = data.spots;
      expClusterColors = null;   // clustering is dropped entirely in multi-capture mode
      expClusterNames  = null;
      expSpatialW = data.img_w;
      expSpatialH = data.img_h;
      expImgPaths = data.img_paths;
      expImgDims  = data.img_dims;
      updateZSliceUI();
      const totalGenes = data.n_genes.reduce((a, b) => a + b, 0);
      document.getElementById('exp-spot-detail').textContent =
        `${_visibleSpotCount()} spots — ${data.fits.length + 1} slices aligned (min fit ${(Math.min(...data.fits) * 100).toFixed(0)}%) · ${totalGenes} genes total, no clustering`;
    } else {
      data = await fetch(KAIRNS_BASE + '/api/cloupe_spots?path=' + encodeURIComponent(cloupePath) +
                          '&rotation=' + wizardState.spatialRotation).then(r => r.json());
      expSpots         = data.spots;
      expClusterColors = data.cluster_colors;
      expClusterNames  = data.cluster_names;
      expSpatialW = data.img_w;
      expSpatialH = data.img_h;
      updateZSliceUI();
      document.getElementById('exp-spot-detail').textContent =
        `${expSpots.length} spots · ${data.n_genes} genes`;
    }
    // NOTE: this rotation/flip mirror runs unconditionally in BOTH branches
    // above (merged and single-capture) — matching the pre-existing flip
    // lines' own scope exactly, not narrowing it, even though in merged mode
    // capture A's spots already had spatialFlipX/Y baked in server-side by
    // merged_cloupe_spots. Rotation replicates whatever flip already does
    // here rather than diverging from it.
    const _rot = wizardState.spatialRotation;
    if (_rot) {
      const [_rw, _rh] = (_rot === 90 || _rot === 270) ? [expSpatialH, expSpatialW] : [expSpatialW, expSpatialH];
      expSpots.forEach(s => {
        let nx, ny;
        if (_rot === 90)       { nx = _rh - s.y; ny = s.x; }
        else if (_rot === 180) { nx = _rw - s.x; ny = _rh - s.y; }
        else /* 270 */         { nx = s.y;       ny = _rw - s.x; }
        s.x = nx; s.y = ny;
      });
    }
    if (wizardState.spatialFlipX) expSpots.forEach(s => s.x = expSpatialW - s.x);
    if (wizardState.spatialFlipY) expSpots.forEach(s => s.y = expSpatialH - s.y);
    sizeSpatialCanvas();
    renderSpatialCanvas();
    renderClusterLegend();
    if (_hasAnyLassoDrawn()) computeLassoSelections();
  } catch (e) {
    document.getElementById('exp-spot-detail').textContent = 'Error loading spots';
  }
}

// Which .cloupe file a merged-mode spot's per-spot API calls (gene expr,
// gene compare) should route to — spot.source is a numeric slice index
// (0..N-1) in merged mode, absent/undefined for single-capture mode.
function _spotCloupePath(spot) {
  if (spot && typeof spot.source === 'number') return wizardState.cloupePaths[spot.source] || expCloupePath;
  return wizardState.cloupePaths[0] || expCloupePath;
}

// Multi-capture mode shows one slice's spots at a time (see the Z slider) —
// everywhere spots are drawn, hover-tested, or lasso-tested must skip spots
// belonging to an inactive slice, or a hidden slice's dots would still be
// clickable/selectable underneath the visible one.
function _spotVisible(spot) {
  if (wizardState.crossCloupeMode !== 'merged') return true;
  return spot.source === expZSlice;
}

function _visibleSpotCount() {
  if (!expSpots) return 0;
  if (wizardState.crossCloupeMode !== 'merged') return expSpots.length;
  return expSpots.reduce((n, s) => n + (_spotVisible(s) ? 1 : 0), 0);
}

// ── Z slider — switches which slice's spots are shown/interactive in
// multi-capture mode (see _spotVisible()) — a real N-stop slider, one stop
// per aligned slice.

function updateZSliceUI() {
  const ctrl   = document.getElementById('exp-zslice-controls');
  const merged = wizardState.crossCloupeMode === 'merged';
  ctrl.style.display = merged ? 'inline-flex' : 'none';
  if (!merged) {
    // Single-capture experiment (or a previous merged one left this stale
    // from an earlier session) — plain "Spatial" is correct with only one.
    document.getElementById('exp-spatial-panel-label').textContent = 'Spatial — Visium Spots';
    return;
  }
  expZSlice = 0;
  const slider = document.getElementById('exp-zslice-slider');
  slider.max = Math.max(1, wizardState.cloupePaths.length - 1);
  slider.value = 0;
  _updateZSliceLabel();
  updateSpatialPanelImage();
}

function _updateZSliceLabel() {
  const label = document.getElementById('exp-zslice-label');
  const path  = wizardState.cloupePaths[expZSlice];
  const name  = path ? path.split('/').pop().replace(/\.cloupe$/i, '') : '';
  label.textContent = `Slice ${expZSlice + 1}` + (name ? ` — ${name}` : '');
}

// The Spatial side panel's own reference photo follows the Z slider in
// merged (multi-capture) mode — each slice's own native tiff+coords at its
// own Z position — rather than always showing the anchor's photo under
// every other slice's warped-into-anchor spot positions. See
// _spatialPanelDims() and spotToCanvas()'s use of x_native/y_native for the
// matching coordinate side of this. No-op outside merged mode — that panel
// already shows the single selected Spatial image, unaffected.
function updateSpatialPanelImage() {
  if (wizardState.crossCloupeMode !== 'merged') return;
  const spImg = document.getElementById('exp-spatial-img');
  const path  = expImgPaths[expZSlice];
  if (path) {
    // Flip is intentionally still hardcoded off here (pre-existing gap, not
    // fixed by this change — see plan) even though this photo's overlaid
    // x_native/y_native spot coords ARE flip-adjusted server-side. Rotation,
    // unlike flip, changes the photo's own pixel dimensions though, and
    // img_dims[k] (used by _spatialPanelDims below) already comes back
    // rotation-swapped from merged_cloupe_spots — so rotation has to be
    // applied here or the displayed bitmap would stretch against that math.
    const rotation = _sliceRotation(expZSlice);
    spImg.src = _imgUrl(path, rotation, false, false);
    spImg.style.display = '';
  }
  document.getElementById('exp-spatial-panel-label').textContent =
    `Spatial - Slice ${expZSlice + 1} — Visium Spots`;
  sizeSpatialCanvas();
  renderSpatialCanvas();
}

function onZSliceChange() {
  expZSlice = parseInt(document.getElementById('exp-zslice-slider').value, 10);
  _updateZSliceLabel();
  updateSpatialPanelImage();

  // Deselect/unhover anything that belonged to the slice we just hid — its
  // dot is no longer drawn or hit-testable, so it shouldn't stay "pinned".
  if (expPinnedSpot !== null && !_spotVisible(expSpots[expPinnedSpot])) {
    expPinnedSpot = null;
    clearGeneChart();
    updateDetailVisibility();
  }
  if (expHovSpot !== null && !_spotVisible(expSpots[expHovSpot])) expHovSpot = null;

  if (expPinnedSpot === null) {
    document.getElementById('exp-spot-detail').textContent = `${_visibleSpotCount()} spots — hover to explore`;
  }

  renderProjectedCanvas();
  renderSpatialCanvas();
  if (_hasAnyLassoDrawn()) computeLassoSelections();
  else scheduleAutosave('explore');  // computeLassoSelections() already schedules its own when it runs
}

function sizeSpatialCanvas() {
  const wrap = document.getElementById('exp-spatial-wrap');
  const c    = document.getElementById('exp-spatial-canvas');
  c.width  = wrap.clientWidth  || 500;
  c.height = wrap.clientHeight || 500;
}

// Keep spatial canvas in sync with wrap size (gene panel opening changes layout)
_onExploreDomReady(() =>
  new ResizeObserver(() => { sizeSpatialCanvas(); renderSpatialCanvas(); })
    .observe(document.getElementById('exp-spatial-wrap')));

// Dimensions the Spatial side panel draws against — capture A/B's own native
// tiff size when merged (following the Z slider), else the single selected
// Spatial image's size (expSpatialW/H — also the shared/warped frame extent
// used by the projected overlay, unaffected by any of this).
function _spatialPanelDims() {
  if (wizardState.crossCloupeMode === 'merged' && expImgDims[expZSlice]) {
    return expImgDims[expZSlice];
  }
  return [expSpatialW, expSpatialH];
}

function getSpatialDrawParams() {
  const c  = document.getElementById('exp-spatial-canvas');
  const W  = c.width, H = c.height;
  const [pw, ph] = _spatialPanelDims();
  const sc = Math.min(W / pw, H / ph);
  const dw = pw * sc, dh = ph * sc;
  return { drawX: (W - dw) / 2, drawY: (H - dh) / 2, sc };
}

function spotToCanvas(spot, sdp) {
  // Every non-anchor slice's spots carry both the shared/warped-into-anchor
  // frame (x/y, used by the projected overlay) and their own native coords
  // (x_native/y_native) — the Spatial side panel shows that slice's own
  // photo when Z-sliced to it, so it needs the native coordinates to land
  // in the right place on it. Plain {x,y} objects (e.g. mask-outline
  // points) have no .source and fall through to the plain x/y branch
  // unchanged; the anchor (source 0) also uses x/y since it's never warped.
  const useNative = wizardState.crossCloupeMode === 'merged' &&
    typeof spot.source === 'number' && spot.source !== 0;
  const x = useNative ? spot.x_native : spot.x;
  const y = useNative ? spot.y_native : spot.y;
  return { x: sdp.drawX + x * sdp.sc, y: sdp.drawY + y * sdp.sc };
}

// Loupe Browser "Graph-based" cluster color, as 'r,g,b' — gray for unassigned (-1).
// Multi-capture ('merged') mode drops clustering entirely (each capture's
// Graph-based run has its own unrelated cluster-id space) — dots there get
// a flat per-slice color instead, matching the Z slider/Step 1 cards'
// slice-identity accents (see sliceColorRgb()).
function clusterRgb(spot) {
  if (wizardState.crossCloupeMode === 'merged') {
    return sliceColorRgb(spot.source || 0);
  }
  const c = expClusterColors?.[spot.cluster];
  return c ? `${c[0]},${c[1]},${c[2]}` : '130,130,130';
}

function renderClusterLegend() {
  const el = document.getElementById('exp-cluster-legend');
  if (wizardState.crossCloupeMode === 'merged' || !expClusterColors || !expClusterNames) { el.innerHTML = ''; return; }
  el.innerHTML = expClusterNames.map((name, i) => {
    const c = expClusterColors[i];
    return `<span class="exp-legend-item">
      <span class="exp-legend-swatch" style="background:rgb(${c[0]},${c[1]},${c[2]})"></span>${name}
    </span>`;
  }).join('');
}

function renderSpatialCanvas() {
  const c   = document.getElementById('exp-spatial-canvas');
  const ctx = c.getContext('2d');
  ctx.clearRect(0, 0, c.width, c.height);

  const sdp = getSpatialDrawParams();

  // Mask outline (Spatial, in expSpots'/expSpatialW,H pixel coordinates) — this
  // was computed against the anchor's tissue mask (for MEA alignment), so only
  // draw it while the panel is actually showing the anchor's frame; it doesn't
  // apply to any other slice's own native photo.
  const onOtherSliceNative = wizardState.crossCloupeMode === 'merged' && expZSlice !== 0;
  if (expShowOutlines && expOutlines && expOutlines.spatial && !onOtherSliceNative) {
    ctx.beginPath();
    expOutlines.spatial.forEach(([wx, wy], i) => {
      const p = spotToCanvas({ x: wx, y: wy }, sdp);
      if (i === 0) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y);
    });
    ctx.closePath();
    ctx.strokeStyle = '#ffa028';
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }

  if (!expSpots) return;

  const spotR = Math.max(0.8, sdp.sc * 2.5);

  for (let i = 0; i < expSpots.length; i++) {
    const s = expSpots[i];
    if (!_spotVisible(s)) continue;
    const p      = spotToCanvas(s, sdp);
    const pinned = expPinnedSpot === i;
    const hov    = expHovSpot === i;
    const rgb    = clusterRgb(s);
    ctx.beginPath();
    ctx.arc(p.x, p.y, pinned ? spotR * 2.5 : hov ? spotR * 2 : spotR, 0, Math.PI * 2);
    ctx.fillStyle   = `rgba(${rgb},${pinned || hov ? 0.95 : 0.55})`;
    ctx.strokeStyle = pinned || hov ? '#fff' : `rgba(${rgb},0.9)`;
    ctx.lineWidth   = pinned ? 2 : 0.8;
    ctx.fill();
    ctx.stroke();
  }
}

function clearSpatialCanvas() {
  const c = document.getElementById('exp-spatial-canvas');
  c.getContext('2d').clearRect(0, 0, c.width, c.height);
}

// ── Projected canvas (electrodes + spots in Spatial coordinate space) ────────

function sizeProjectedCanvas() {
  const wrap = document.getElementById('exp-projected-wrap');
  const c    = document.getElementById('exp-projected-canvas');
  c.width  = wrap.clientWidth  || 800;
  c.height = wrap.clientHeight || 200;
}

_onExploreDomReady(() =>
  new ResizeObserver(() => { sizeProjectedCanvas(); renderProjectedCanvas(); })
    .observe(document.getElementById('exp-projected-wrap')));

function _projBaseSc() {
  const c = document.getElementById('exp-projected-canvas');
  return Math.min(c.width / expSpatialW, c.height / expSpatialH);
}

function worldToProj(wx, wy) {
  const c  = document.getElementById('exp-projected-canvas');
  const sc = _projBaseSc() * expProjZoom;
  return {
    cx: c.width  / 2 + expProjPanX + (wx - expSpatialW / 2) * sc,
    cy: c.height / 2 + expProjPanY + (wy - expSpatialH / 2) * sc,
  };
}

function projToWorld(cx, cy) {
  const c  = document.getElementById('exp-projected-canvas');
  const sc = _projBaseSc() * expProjZoom;
  return {
    wx: (cx - c.width  / 2 - expProjPanX) / sc + expSpatialW / 2,
    wy: (cy - c.height / 2 - expProjPanY) / sc + expSpatialH / 2,
  };
}

function renderProjectedCanvas() {
  const c   = document.getElementById('exp-projected-canvas');
  const ctx = c.getContext('2d');
  const W   = c.width, H = c.height;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = '#07071a';
  ctx.fillRect(0, 0, W, H);

  const sc      = _projBaseSc() * expProjZoom;
  const spotR   = Math.max(1.5, 10 * sc);   // 10 world-px indicator dot
  const elecSz  = Math.max(1.5, 7 * sc);

  // User-imported background image — drawn first so the dot map sits on top.
  // Default placement fits the image within the Spatial world extent, then
  // the user's scale/rotate/position adjustments layer on top of that.
  if (expBgImg) {
    const baseFit = Math.min(expSpatialW / expBgNaturalW, expSpatialH / expBgNaturalH);
    const s = sc * baseFit * expBgScale;
    const p = worldToProj(expSpatialW / 2 + expBgOffsetX, expSpatialH / 2 + expBgOffsetY);
    ctx.save();
    ctx.translate(p.cx, p.cy);
    ctx.rotate(expBgRotDeg * Math.PI / 180);
    ctx.scale(s * (expBgFlipX ? -1 : 1), s * (expBgFlipY ? -1 : 1));
    ctx.globalAlpha = expBgOpacity;
    ctx.drawImage(expBgImg, -expBgNaturalW / 2, -expBgNaturalH / 2, expBgNaturalW, expBgNaturalH);
    ctx.restore();
    ctx.globalAlpha = 1;
  }

  // Faint world-extent border
  const tl = worldToProj(0, 0), br = worldToProj(expSpatialW, expSpatialH);
  ctx.strokeStyle = '#1a1a35'; ctx.lineWidth = 1;
  ctx.strokeRect(tl.cx, tl.cy, br.cx - tl.cx, br.cy - tl.cy);

  // Tissue mask outlines (toggleable)
  if (expShowOutlines && expOutlines) {
    const _drawOutline = (poly, color) => {
      if (!poly || poly.length < 2) return;
      ctx.beginPath();
      poly.forEach(([wx, wy], i) => {
        const p = worldToProj(wx, wy);
        if (i === 0) ctx.moveTo(p.cx, p.cy); else ctx.lineTo(p.cx, p.cy);
      });
      ctx.closePath();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.stroke();
    };
    _drawOutline(expOutlines.spatial, '#ffa028');
    _drawOutline(expOutlines.mea, '#7eb8f7');
  }

  // Visium spots
  if (expSpots) {
    for (let i = 0; i < expSpots.length; i++) {
      const s = expSpots[i];
      if (!_spotVisible(s)) continue;
      const p      = worldToProj(s.x, s.y);
      const pinned = expPinnedSpot === i;
      const hov    = expHovSpot   === i;
      const rgb    = clusterRgb(s);
      ctx.beginPath();
      ctx.arc(p.cx, p.cy, pinned ? spotR * 2 : hov ? spotR * 1.6 : spotR, 0, Math.PI * 2);
      ctx.fillStyle   = `rgba(${rgb},${pinned || hov ? 0.95 : 0.5})`;
      ctx.strokeStyle = pinned || hov ? '#fff' : `rgba(${rgb},0.8)`;
      ctx.lineWidth   = pinned ? 1.5 : 0.6;
      ctx.fill(); ctx.stroke();
    }
  }

  // MEA electrodes (squares, viridis by RMS)
  if (expElecSp) {
    for (const e of expElecSp) {
      const p      = worldToProj(e.x_sp, e.y_sp);
      const act    = expWindowRms ? expWindowRms[e.ch_idx] : e.rms_uv;
      const t      = act / expMaxRms;
      const pinned = expPinnedCh === e.ch_idx;
      const hov    = expHovCh   === e.ch_idx;
      const sz     = pinned ? elecSz * 1.8 : hov ? elecSz * 1.5 : elecSz;
      ctx.fillStyle   = viridis(t);
      ctx.strokeStyle = pinned || hov ? '#fff' : 'rgba(255,255,255,0.45)';
      ctx.lineWidth   = pinned ? 1.5 : 0.6;
      ctx.globalAlpha = pinned || hov ? 1.0 : 0.9;
      ctx.fillRect(p.cx - sz, p.cy - sz, sz * 2, sz * 2);
      ctx.strokeRect(p.cx - sz, p.cy - sz, sz * 2, sz * 2);
      ctx.globalAlpha = 1;
    }
  }


  // Lasso polygon overlays
  function _drawLassoPoly(poly, stroke, fill, closed) {
    if (!poly || poly.length < 2) return;
    ctx.beginPath();
    poly.forEach((pt, i) => {
      const p = worldToProj(pt.wx, pt.wy);
      if (i === 0) ctx.moveTo(p.cx, p.cy); else ctx.lineTo(p.cx, p.cy);
    });
    if (closed) { ctx.closePath(); ctx.fillStyle = fill; ctx.fill(); }
    // Dark halo under a thick, bright dashed stroke so the outline stays
    // legible over densely coloured spots.
    ctx.setLineDash([10, 6]);
    ctx.lineJoin = 'round';
    ctx.strokeStyle = 'rgba(0,0,0,0.6)'; ctx.lineWidth = 6;
    ctx.stroke();
    ctx.strokeStyle = stroke; ctx.lineWidth = 3.5;
    ctx.stroke();
    ctx.setLineDash([]);
  }
  // Universe (blue) — draw first so Local appears on top
  if (lassoRegions.uni.poly) _drawLassoPoly(lassoRegions.uni.poly, LASSO_REGION_COLORS.uni, 'rgba(68,136,221,0.12)', true);
  // Local (gold)
  if (lassoRegions.loc.poly) _drawLassoPoly(lassoRegions.loc.poly, LASSO_REGION_COLORS.loc, 'rgba(240,192,64,0.12)', true);
  // A vs B (teal) — single loop, two-capture mode only
  if (expLassoABPoly) _drawLassoPoly(expLassoABPoly, LASSO_REGION_COLORS.ab, 'rgba(94,234,212,0.12)', true);
  // Zone A (pink) / Zone B (green) — independent, may overlap
  if (lassoRegions.zoneA.poly) _drawLassoPoly(lassoRegions.zoneA.poly, LASSO_REGION_COLORS.zoneA, 'rgba(255,110,199,0.12)', true);
  if (lassoRegions.zoneB.poly) _drawLassoPoly(lassoRegions.zoneB.poly, LASSO_REGION_COLORS.zoneB, 'rgba(160,229,72,0.12)', true);
  // In-progress drawing stroke
  if (_lassoDrawPath && _lassoDrawPath.length > 1) {
    const col = LASSO_REGION_COLORS[expLassoTarget] || '#5eead4';
    _drawLassoPoly(_lassoDrawPath, col, 'rgba(0,0,0,0)', false);
  }

  // Zoom hint
  ctx.fillStyle = '#252545'; ctx.font = '10px system-ui'; ctx.textAlign = 'right';
  ctx.fillText(`${expProjZoom.toFixed(1)}×  scroll=zoom  drag=pan`, W - 6, H - 5);
}

function projCanvasCoords(e) {
  const c    = document.getElementById('exp-projected-canvas');
  const rect = c.getBoundingClientRect();
  return {
    cx: (e.clientX - rect.left) * (c.width  / rect.width),
    cy: (e.clientY - rect.top)  * (c.height / rect.height),
  };
}

function onProjWheel(e) {
  e.preventDefault();
  const { cx, cy } = projCanvasCoords(e);
  const { wx, wy } = projToWorld(cx, cy);
  const factor = e.deltaY < 0 ? 1.25 : 1 / 1.25;
  expProjZoom = Math.max(0.5, Math.min(30, expProjZoom * factor));
  const sc = _projBaseSc() * expProjZoom;
  const c  = document.getElementById('exp-projected-canvas');
  expProjPanX = cx - c.width  / 2 - (wx - expSpatialW / 2) * sc;
  expProjPanY = cy - c.height / 2 - (wy - expSpatialH / 2) * sc;
  renderProjectedCanvas();
  scheduleAutosave('explore');
}

function onProjMouseDown(e) {
  if (e.button !== 0) return;
  if (expBgMoveMode && expBgImg) {
    const { cx, cy } = projCanvasCoords(e);
    _bgDragPrev = { cx, cy, offX: expBgOffsetX, offY: expBgOffsetY };
    return;
  }
  if (expLassoTarget) {
    const { cx, cy } = projCanvasCoords(e);
    const { wx, wy } = projToWorld(cx, cy);
    _lassoDragging = true;
    _lassoDrawPath = [{ wx, wy }];
    return;
  }
  _projDragPrev = { x: e.clientX, y: e.clientY, panX: expProjPanX, panY: expProjPanY };
}

function _finishLasso() {
  _lassoDragging = false;
  const path = _lassoDrawPath;
  _lassoDrawPath = null;
  if (path && path.length >= 3) {
    if (expLassoTarget === 'ab') expLassoABPoly = path;
    else if (lassoRegions[expLassoTarget]) lassoRegions[expLassoTarget].poly = path;
    setLassoTarget(null);
    computeLassoSelections();
  } else {
    renderProjectedCanvas();
  }
}

function onProjMouseUp(e) {
  // Capture before clearing — _finishLasso() already schedules its own
  // autosave (via computeLassoSelections()), so only the plain-pan case
  // needs one here; a pointer-up with neither in progress (e.g. a stray
  // click) shouldn't reset the debounce timer for nothing.
  const wasPanning = !!_projDragPrev;
  _projDragPrev = null;
  _bgDragPrev = null;
  if (_lassoDragging) _finishLasso();
  else if (wasPanning) scheduleAutosave('explore');
}

function _findNearestInProj(cx, cy, worldThresh) {
  const { wx, wy } = projToWorld(cx, cy);
  let bestElec = null, bestElecD = worldThresh;
  if (expElecSp) {
    for (const e of expElecSp) {
      const d = Math.hypot(wx - e.x_sp, wy - e.y_sp);
      if (d < bestElecD) { bestElec = e; bestElecD = d; }
    }
  }
  let bestSpot = null, bestSpotD = worldThresh;
  if (expSpots) {
    for (let i = 0; i < expSpots.length; i++) {
      if (!_spotVisible(expSpots[i])) continue;
      const d = Math.hypot(wx - expSpots[i].x, wy - expSpots[i].y);
      if (d < bestSpotD) { bestSpot = i; bestSpotD = d; }
    }
  }
  // Prefer electrode if both close (electrodes are sparser and more valuable to pin)
  return bestElecD <= bestSpotD ? { elec: bestElec, spot: null }
                                : { elec: null, spot: bestSpot };
}

function onProjectedMove(e) {
  if (_bgDragPrev) {
    const { cx, cy } = projCanvasCoords(e);
    const sc = _projBaseSc() * expProjZoom;
    expBgOffsetX = _bgDragPrev.offX + (cx - _bgDragPrev.cx) / sc;
    expBgOffsetY = _bgDragPrev.offY + (cy - _bgDragPrev.cy) / sc;
    renderProjectedCanvas();
    return;
  }
  if (_lassoDragging) {
    const { cx, cy } = projCanvasCoords(e);
    const { wx, wy } = projToWorld(cx, cy);
    _lassoDrawPath.push({ wx, wy });
    renderProjectedCanvas();
    return;
  }
  if (_projDragPrev) {
    expProjPanX = _projDragPrev.panX + (e.clientX - _projDragPrev.x);
    expProjPanY = _projDragPrev.panY + (e.clientY - _projDragPrev.y);
    renderProjectedCanvas();
    return;
  }
  if (expMode !== 'inspect') return;
  const { cx, cy } = projCanvasCoords(e);
  const sc = _projBaseSc() * expProjZoom;
  const { elec, spot } = _findNearestInProj(cx, cy, 60 / sc);
  const newCh   = elec ? elec.ch_idx : null;
  const newSpot = spot;
  if (newCh !== expHovCh || newSpot !== expHovSpot) {
    expHovCh   = newCh;
    expHovSpot = newSpot;
    renderExpCanvas(); renderProjectedCanvas(); renderSpatialCanvas();
    if (elec && expPinnedCh === null) showElecInfo(elec);
    if (spot !== null && expPinnedSpot === null) showSpotInfo(spot);
  }
}

function onProjectedLeave() {
  _projDragPrev = null;
  _bgDragPrev = null;
  if (_lassoDragging) _finishLasso();
  if (expMode === 'inspect' && (expHovCh !== null || expHovSpot !== null)) {
    expHovCh = null; expHovSpot = null;
    renderExpCanvas(); renderProjectedCanvas(); renderSpatialCanvas();
  }
  if (expMode === 'inspect' && expPinnedCh === null)
    document.getElementById('exp-elec-detail').textContent = '—';
}

function onProjectedClick(e) {
  if (expMode !== 'inspect') return;
  if (_projDragPrev) return;
  const { cx, cy } = projCanvasCoords(e);
  const sc = _projBaseSc() * expProjZoom;
  const { elec, spot } = _findNearestInProj(cx, cy, 60 / sc);
  if (elec) {
    pinElectrode(elec);
  } else if (spot !== null) {
    pinSpot(spot);
  } else {
    expPinnedCh = null; expPinnedSpot = null;
    renderExpCanvas(); renderProjectedCanvas(); renderSpatialCanvas();
    document.getElementById('exp-elec-detail').textContent = '—';
    document.getElementById('exp-spot-detail').textContent =
      expSpots ? `${_visibleSpotCount()} spots — hover to explore` : '—';
    clearGeneChart(); clearTraceChart();
    updateDetailVisibility();
  }
}

// ── Background image (optional reference layer) ──────────────────────────────

function toggleBgPanel() {
  document.getElementById('bg-panel').classList.toggle('open');
}

// ── Numeric alignment report ──────────────────────────────────────────────
// Exact rotation/scale/translation/fit numbers behind this experiment's
// alignment(s) — MEA<->Spatial, and (for multi-capture experiments) every
// adjacent pair of the ST-to-ST chain, both against the previous slice and
// composed against the anchor slice. Reconstructed server-side from the
// saved session (see browser.experiment_alignment_report), not read live
// out of wizardState, so it reflects the last confirmed/autosaved state —
// open the panel after confirming alignment, not mid-drag.

function toggleReportPanel() {
  const panel = document.getElementById('report-panel');
  const opening = !panel.classList.contains('open');
  panel.classList.toggle('open');
  // Always refetch on open rather than caching — the numbers reflect
  // whatever alignment was last confirmed/autosaved, which can change
  // (re-run Step 2/3, or the cloupe-align chain) while the panel sat closed.
  if (opening) loadAlignmentReport();
}

function _fmtRow(kind, from, to, n, fitPct) {
  const short = p => (p || '').split('/').pop();
  return `<tr>
    <td class="report-kind">${kind}</td>
    <td>${short(from)} → ${short(to)}</td>
    <td>${n.rotation_deg}°</td>
    <td>${n.scale}×</td>
    <td>${n.translation_x}, ${n.translation_y}</td>
    <td>${fitPct === '' || fitPct === undefined ? '—' : fitPct + '%'}</td>
  </tr>`;
}

async function loadAlignmentReport() {
  const body = document.getElementById('report-panel-body');
  const csvLink = document.getElementById('report-csv-link');
  if (!wizardState.expName) { body.innerHTML = '<div class="report-empty">No experiment selected.</div>'; return; }
  const reportUrl = KAIRNS_BASE + '/api/alignment_report/' + encodeURIComponent(wizardState.expName);
  // Read-only host: report on this visitor's own session (kept in their
  // browser), not the server's — so flush any pending autosave first.
  if (KAIRNS_READONLY) await _flushAutosave();
  const local = _localSession(wizardState.expName);
  const reportReq = local
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ session: local }) }
    : {};
  if (local) {
    csvLink.href = '#';
    csvLink.onclick = async (e) => {
      e.preventDefault();
      const blob = await fetch(reportUrl + '/csv', reportReq).then(r => r.blob());
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = ('kairns_alignment_report_' + wizardState.expName + '.csv').replace(/ /g, '_');
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    };
  } else {
    csvLink.href = reportUrl + '/csv';
    csvLink.onclick = null;
  }
  body.textContent = 'Loading…';
  try {
    const report = await fetch(reportUrl, reportReq).then(r => r.json());
    const rows = [];
    if (report.mea_to_spatial && !report.mea_to_spatial.error) {
      const m = report.mea_to_spatial;
      rows.push(_fmtRow('MEA → Spatial (' + m.method + ')', m.mea_image, m.spatial_image, m, m.fit_pct));
    }
    (report.st_chain || []).forEach(pair => {
      if (pair.error) return;
      rows.push(_fmtRow('ST → ST (vs. previous)', pair.from, pair.to, pair.vs_previous, pair.vs_previous.fit_pct));
      rows.push(_fmtRow('ST → ST (vs. anchor, composed)', pair.from, pair.anchor, pair.vs_anchor, ''));
    });
    if (!rows.length) {
      body.innerHTML = '<div class="report-empty">No alignment has been run/saved for this experiment yet.</div>';
      return;
    }
    body.innerHTML = `<table>
      <thead><tr><th>Alignment</th><th>From → To</th><th>Rotation</th><th>Scale</th><th>Translation (x, y)</th><th>Fit</th></tr></thead>
      <tbody>${rows.join('')}</tbody>
    </table>`;
  } catch (e) {
    body.innerHTML = '<div class="report-empty">Couldn\'t load the report.</div>';
  }
}

async function loadBgImageList() {
  const sel = document.getElementById('bg-img-select');
  sel.innerHTML = '<option value="">None</option>';
  if (!wizardState.expName) return;
  try {
    const files = await fetch(KAIRNS_BASE + '/api/experiment_images?exp=' + encodeURIComponent(wizardState.expName))
      .then(r => r.json());
    files.forEach(p => {
      const o = document.createElement('option');
      o.value = p;
      // Drop the leading "<experiment>/" segment — it's redundant in a per-experiment list.
      o.textContent = p.split('/').slice(1).join('/') || p;
      sel.appendChild(o);
    });
  } catch (e) {
    // Background image list is a convenience, not critical — fail quietly.
  }
}

function onBgImgSelect() {
  const path = document.getElementById('bg-img-select').value;
  expBgSrc = path || null;
  expBgImg = null;
  resetBgTransform(false);
  if (!path) { renderProjectedCanvas(); scheduleAutosave('explore'); return; }
  const img = new Image();
  img.onload = () => {
    expBgImg      = img;
    expBgNaturalW = img.naturalWidth;
    expBgNaturalH = img.naturalHeight;
    renderProjectedCanvas();
    scheduleAutosave('explore');
  };
  img.src = KAIRNS_BASE + '/img?path=' + encodeURIComponent(path);
}

function onBgTransformChange() {
  expBgScale   = parseFloat(document.getElementById('bg-scale').value);
  expBgRotDeg  = parseFloat(document.getElementById('bg-rot').value);
  expBgOpacity = parseFloat(document.getElementById('bg-opacity').value);
  expBgFlipX   = document.getElementById('bg-flip-x').checked;
  expBgFlipY   = document.getElementById('bg-flip-y').checked;
  document.getElementById('bg-scale-val').textContent   = expBgScale.toFixed(2) + '×';
  document.getElementById('bg-rot-val').textContent     = expBgRotDeg.toFixed(0) + '°';
  document.getElementById('bg-opacity-val').textContent = Math.round(expBgOpacity * 100) + '%';
  renderProjectedCanvas();
  scheduleAutosave('explore');
}

function onBgMoveModeChange() {
  expBgMoveMode = document.getElementById('bg-move-mode').checked;
  document.getElementById('exp-projected-canvas').classList.toggle('bg-move-mode', expBgMoveMode);
}

function resetBgTransform(doRender = true) {
  expBgScale = 1; expBgRotDeg = 0; expBgOpacity = 0.6;
  expBgOffsetX = 0; expBgOffsetY = 0;
  expBgFlipX = false; expBgFlipY = false;
  const scaleEl = document.getElementById('bg-scale'), rotEl = document.getElementById('bg-rot'),
        opEl    = document.getElementById('bg-opacity'),
        flipXEl = document.getElementById('bg-flip-x'), flipYEl = document.getElementById('bg-flip-y');
  if (scaleEl) scaleEl.value = '1';
  if (rotEl)   rotEl.value   = '0';
  if (opEl)    opEl.value    = '0.6';
  if (flipXEl) flipXEl.checked = false;
  if (flipYEl) flipYEl.checked = false;
  const scaleVal = document.getElementById('bg-scale-val'), rotVal = document.getElementById('bg-rot-val'),
        opVal    = document.getElementById('bg-opacity-val');
  if (scaleVal) scaleVal.textContent = '1.00×';
  if (rotVal)   rotVal.textContent   = '0°';
  if (opVal)    opVal.textContent    = '60%';
  if (doRender) { renderProjectedCanvas(); scheduleAutosave('explore'); }
}

// ── Lasso tool ───────────────────────────────────────────────────────────────

// Which draw buttons a given lassoMode uses — drives both button visibility
// and the empty-state hint text below.
const LASSO_MODE_TARGETS = { subset: ['uni', 'loc'], slice: ['ab'], zone: ['zoneA', 'zoneB'] };
const ALL_LASSO_TARGETS  = ['uni', 'loc', 'ab', 'zoneA', 'zoneB'];
// Single source of truth for each region's stroke color — used both for
// drawing completed polygons and for the in-progress draw stroke, which
// used to duplicate these hex values in a second, separate map.
const LASSO_REGION_COLORS = { uni: '#1ab8ff', loc: '#ffe81a', ab: '#3dffe2', zoneA: '#ff5ad6', zoneB: '#b8ff3d' };

function _lassoSliceAvailable() { return wizardState.crossCloupeMode === 'merged'; }

// Single source of truth for which draw buttons + mode-select options are
// enabled, called whenever expMode or lassoMode changes (or the underlying
// two-capture availability does, e.g. after Step 1.5b completes).
function _syncLassoControls() {
  const inLasso = expMode === 'lasso';
  const sel = document.getElementById('lasso-mode-select');
  if (sel) {
    sel.style.display = inLasso ? '' : 'none';
    const sliceOpt = sel.querySelector('option[value="slice"]');
    if (sliceOpt) sliceOpt.disabled = !_lassoSliceAvailable();
    if (lassoMode === 'slice' && !_lassoSliceAvailable()) lassoMode = 'subset';
    sel.value = lassoMode;
  }
  const active = inLasso ? (LASSO_MODE_TARGETS[lassoMode] || []) : [];
  ALL_LASSO_TARGETS.forEach(k => {
    const b = document.getElementById(`lasso-btn-${k}`);
    if (b) b.style.display = active.includes(k) ? '' : 'none';
  });
  const clearBtn = document.getElementById('lasso-btn-clear');
  if (clearBtn) clearBtn.style.display = inLasso ? '' : 'none';
  document.getElementById('lasso-empty').innerHTML = _lassoEmptyHint();
}

function _lassoEmptyHint() {
  if (lassoMode === 'slice') {
    return _lassoSliceAvailable()
      ? `Draw a single <strong style="color:#5eead4">A vs B</strong> loop to compare that region between the two captures.`
      : `Slice vs Slice requires a two-capture (aligned) experiment.`;
  }
  if (lassoMode === 'zone') {
    return `Draw <strong style="color:#ff6ec7">Zone A</strong> and <strong style="color:#a0e548">Zone B</strong> anywhere on the overlay to compare them — regions may overlap or be entirely separate.`;
  }
  return `Draw <strong style="color:#4488dd">Universe</strong> then <strong style="color:#f0c040">Local</strong> on the overlay to compare regions. Local is auto-clipped to Universe.`;
}

function setLassoMode(m) {
  if (!LASSO_MODE_TARGETS[m] || m === lassoMode) return;
  clearLasso();
  lassoMode = m;
  _syncLassoControls();
}

function setExpMode(m) {
  expMode = m;
  const btn = document.getElementById('exp-mode-btn');
  if (btn) { btn.textContent = m === 'lasso' ? 'Inspect' : 'Lasso'; }
  document.getElementById('exp-projected-panel')
    .classList.toggle('lasso-mode-active', m === 'lasso');
  _syncLassoControls();
  if (m === 'inspect') {
    // Exit any active draw, clear draw path
    expLassoTarget = null; _lassoDrawPath = null; _lassoDragging = false;
    document.getElementById('exp-projected-canvas').classList.remove('lasso-mode');
    ALL_LASSO_TARGETS.forEach(k => {
      const b = document.getElementById(`lasso-btn-${k}`);
      if (b) b.classList.remove('active');
    });
  } else {
    // Entering lasso mode — clear hover immediately
    if (expHovCh !== null || expHovSpot !== null) {
      expHovCh = null; expHovSpot = null;
      renderExpCanvas(); renderProjectedCanvas(); renderSpatialCanvas();
    }
  }
}

function toggleExpMode() { setExpMode(expMode === 'inspect' ? 'lasso' : 'inspect'); }

function toggleMaskOutlines() {
  expShowOutlines = document.getElementById('exp-outlines-toggle').checked;
  document.getElementById('exp-outlines-legend').style.display = expShowOutlines ? 'inline-flex' : 'none';
  renderProjectedCanvas();
  renderExpCanvas();
  renderSpatialCanvas();
  scheduleAutosave('explore');
}

function setLassoTarget(t) {
  if (expMode !== 'lasso') return;
  expLassoTarget = t;
  ALL_LASSO_TARGETS.forEach(k => {
    const b = document.getElementById(`lasso-btn-${k}`);
    if (b) b.classList.toggle('active', t === k);
  });
  document.getElementById('exp-projected-canvas').classList.toggle('lasso-mode', t !== null);
  _projDragPrev = null;
}

function toggleLassoTarget(t) {
  if (expMode !== 'lasso') return;
  if (expLassoTarget === t) {
    if (t === 'ab') { expLassoABPoly = null; expLassoChainSpotsBySlice = []; }
    else if (lassoRegions[t]) { lassoRegions[t].poly = null; lassoRegions[t].spots = null; lassoRegions[t].elecs = null; }
    _lassoClipWarning = null; _lassoSizeWarning = null;
    _lassoDrawPath = null; _lassoDragging = false;
    renderProjectedCanvas(); renderLassoSidebar();
  } else {
    setLassoTarget(t);
  }
}

function pointInPolygonWorld(px, py, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const xi = poly[i].wx, yi = poly[i].wy;
    const xj = poly[j].wx, yj = poly[j].wy;
    if (((yi > py) !== (yj > py)) &&
        (px < (xj - xi) * (py - yi) / (yj - yi) + xi))
      inside = !inside;
  }
  return inside;
}

// Whether any lasso region (either shape — see lassoRegions above) currently
// has a drawn polygon — used to decide whether spot-data-reload events
// (Z-slice change, spots re-fetched) need to trigger a recompute.
function _hasAnyLassoDrawn() {
  return Object.values(lassoRegions).some(r => r.poly) || !!expLassoABPoly;
}

function computeLassoSelections() {
  function spotsInPoly(poly) {
    if (!poly || poly.length < 3 || !expSpots) return null;
    const r = [];
    for (let i = 0; i < expSpots.length; i++)
      if (_spotVisible(expSpots[i]) && pointInPolygonWorld(expSpots[i].x, expSpots[i].y, poly)) r.push(i);
    return r;
  }
  function elecsInPoly(poly) {
    if (!poly || poly.length < 3 || !expElecSp) return null;
    return expElecSp.filter(e => pointInPolygonWorld(e.x_sp, e.y_sp, poly));
  }
  // "Slice vs Slice" mode: one loop, split by source rather than by
  // Universe/Local — deliberately ignores the Z slider (_spotVisible) since
  // the whole point is to see every slice's spots in this region at once,
  // regardless of which one is currently the visible/interactive slice.
  function spotsInPolyBySource(poly, src) {
    if (!poly || poly.length < 3 || !expSpots) return null;
    const r = [];
    for (let i = 0; i < expSpots.length; i++)
      if (expSpots[i].source === src && pointInPolygonWorld(expSpots[i].x, expSpots[i].y, poly)) r.push(i);
    return r;
  }

  const uniSpots = spotsInPoly(lassoRegions.uni.poly);
  let locSpots   = spotsInPoly(lassoRegions.loc.poly);

  // Warn if Local is larger than Universe
  let sizeWarning = null;
  if (uniSpots && locSpots && locSpots.length > uniSpots.length)
    sizeWarning = `Local (${locSpots.length}) is larger than Universe (${uniSpots.length})`;

  // Clip Local to Universe, track how many were outside
  let clipWarning = null;
  if (uniSpots && locSpots) {
    const uniSet = new Set(uniSpots);
    const outside = locSpots.filter(i => !uniSet.has(i)).length;
    if (outside > 0) clipWarning = outside;
    locSpots = locSpots.filter(i => uniSet.has(i));
  }
  _lassoClipWarning = clipWarning;
  _lassoSizeWarning = sizeWarning;

  lassoRegions.uni.spots = uniSpots;
  lassoRegions.loc.spots = locSpots;
  lassoRegions.uni.elecs = elecsInPoly(lassoRegions.uni.poly);
  lassoRegions.loc.elecs = elecsInPoly(lassoRegions.loc.poly);

  if (wizardState.crossCloupeMode === 'merged') {
    expLassoChainSpotsBySlice = wizardState.cloupePaths.map((_, k) => spotsInPolyBySource(expLassoABPoly, k));
  }

  // Zone vs Zone: no containment assumption — both regions computed
  // independently, no clipping and no "too big" warning.
  lassoRegions.zoneA.spots = spotsInPoly(lassoRegions.zoneA.poly);
  lassoRegions.zoneB.spots = spotsInPoly(lassoRegions.zoneB.poly);
  lassoRegions.zoneA.elecs = elecsInPoly(lassoRegions.zoneA.poly);
  lassoRegions.zoneB.elecs = elecsInPoly(lassoRegions.zoneB.poly);

  renderProjectedCanvas();
  renderLassoSidebar();
  scheduleAutosave('explore');
}

function clearLasso() {
  for (const key of Object.keys(lassoRegions)) {
    lassoRegions[key].poly = null; lassoRegions[key].spots = null; lassoRegions[key].elecs = null;
  }
  expLassoABPoly = null; expLassoChainSpotsBySlice = [];
  _lassoClipWarning = null; _lassoSizeWarning = null;
  setLassoTarget(null);
  renderProjectedCanvas();
  renderLassoSidebar();
  scheduleAutosave('explore');
}

function _clusterBreakdown(spots, containerEl) {
  if (!expCloupePath) {
    containerEl.innerHTML = '<div class="lasso-no-data">no Visium data</div>';
    return;
  }
  if (wizardState.crossCloupeMode === 'merged') {
    containerEl.innerHTML = '<div class="lasso-no-data">no clustering in multi-capture mode</div>';
    return;
  }
  if (!spots?.length) {
    containerEl.innerHTML = '<div class="lasso-no-data">no spots</div>';
    return;
  }
  const counts = {};
  for (const si of spots) { const cid = expSpots[si].cluster; counts[cid] = (counts[cid]||0)+1; }
  const entries = Object.entries(counts).map(([cid,n])=>({cid:+cid,n})).sort((a,b)=>b.n-a.n);
  const maxN = entries[0].n;
  containerEl.innerHTML = entries.map(({cid, n}) => {
    const c = expClusterColors?.[cid];
    const rgb = c ? `${c[0]},${c[1]},${c[2]}` : '100,100,120';
    const name = expClusterNames?.[cid] ?? `Cluster ${cid}`;
    return `<div class="lasso-cluster-row">
      <span class="exp-legend-swatch" style="background:rgb(${rgb})"></span>
      <span class="lasso-cluster-name" title="${name}">${name}</span>
      <span class="lasso-cluster-bar-track">
        <span class="lasso-cluster-bar" style="width:${Math.round(n/maxN*100)}%;background:rgb(${rgb})"></span>
      </span>
      <span class="lasso-cluster-n">${n}</span>
    </div>`;
  }).join('');
}

// Shared by every lassoRegions entry's sidebar section (Universe/Local,
// Zone A/Zone B) — "A vs B" doesn't use this since it's not in lassoRegions
// (see the comment on lassoRegions' declaration).
function _renderRegionCounts(region, countsEl, clustersEl) {
  if (region.spots !== null)
    countsEl.textContent = `${(region.elecs || []).length} elec · ${region.spots.length} spots`;
  else
    countsEl.textContent = region.poly ? 'computing…' : '—';
  _clusterBreakdown(region.spots, clustersEl);
}

function renderLassoSidebar() {
  const emptyEl   = document.getElementById('lasso-empty');
  const summaryEl = document.getElementById('lasso-summary');
  const abEl      = document.getElementById('lasso-ab-section');
  const zoneEl    = document.getElementById('lasso-zone-section');
  const hasRegions = lassoRegions.uni.poly || lassoRegions.loc.poly;
  const hasAB      = !!expLassoABPoly;
  const hasZone    = lassoRegions.zoneA.poly || lassoRegions.zoneB.poly;
  emptyEl.style.display   = (hasRegions || hasAB || hasZone) ? 'none'  : '';
  emptyEl.innerHTML       = _lassoEmptyHint();
  summaryEl.style.display = hasRegions ? 'block' : 'none';
  abEl.style.display      = hasAB ? 'block' : 'none';
  zoneEl.style.display    = hasZone ? 'block' : 'none';

  if (hasRegions) {
    _renderRegionCounts(lassoRegions.uni, document.getElementById('lasso-uni-counts'), document.getElementById('lasso-uni-clusters'));
    _renderRegionCounts(lassoRegions.loc, document.getElementById('lasso-loc-counts'), document.getElementById('lasso-loc-clusters'));

    // Warnings
    const warnEl = document.getElementById('lasso-clip-warning');
    const clip = _lassoClipWarning, size = _lassoSizeWarning;
    const msgs = [];
    if (size) msgs.push(size);
    if (clip) msgs.push(`${clip} spot${clip !== 1 ? 's' : ''} outside Universe — clipped`);
    if (msgs.length && lassoRegions.loc.poly) {
      warnEl.innerHTML = msgs.join('<br>');
      warnEl.style.display = 'block';
      msgs.forEach(m => showLassoToast(m));
    } else {
      warnEl.style.display = 'none';
    }

    fetchLassoComparison();
  }

  if (hasAB) {
    const abCounts = document.getElementById('lasso-ab-counts');
    if (expLassoChainSpotsBySlice.length && expLassoChainSpotsBySlice.every(s => s !== null))
      abCounts.textContent = expLassoChainSpotsBySlice.map((s, k) => `S${k + 1}: ${s.length}`).join(' · ') + ' spots';
    else abCounts.textContent = 'computing…';
    const legendEl = document.getElementById('lasso-ab-legend');
    if (legendEl) {
      legendEl.innerHTML = wizardState.cloupePaths.map((_, k) =>
        `<span><i style="background:rgb(${sliceColorRgb(k)})"></i>Slice ${k + 1}</span>`).join('');
    }
    fetchLassoABComparison();
  }

  if (hasZone) {
    _renderRegionCounts(lassoRegions.zoneA, document.getElementById('lasso-zoneA-counts'), document.getElementById('lasso-zoneA-clusters'));
    _renderRegionCounts(lassoRegions.zoneB, document.getElementById('lasso-zoneB-counts'), document.getElementById('lasso-zoneB-clusters'));
    fetchLassoZoneComparison();
  }
}

let _toastTimer = null;
function showLassoToast(msg) {
  const el = document.getElementById('lasso-toast');
  el.textContent = msg;
  el.classList.add('visible');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.remove('visible'), 4000);
}

function _lassoSetLoading(on, txt) {
  const el = document.getElementById('lasso-loading');
  if (!el) return;
  el.classList.toggle('active', on);
  if (txt) document.getElementById('lasso-loading-txt').textContent = txt;
}

// A lasso over a large tissue region can select hundreds of spots — a GET
// query string that long overflows gunicorn's request-line size limit and
// comes back as an HTML error page, which r.json() then fails to parse (surfaces
// as a generic "error" status with no indication of the real cause). POST
// puts the index lists in the body instead, which has no such limit.
function _postJson(url, body) {
  return fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then(r => r.json());
}

// Subset comparison (Universe/Local) and Zone vs Zone share the exact same
// shape — two independently-drawn regions within one capture, compared via
// /api/cloupe_gene_compare (which doesn't know or care about containment
// semantics, just computes fold-change between two spot-index sets) — so one
// parameterized function serves both instead of two near-identical copies.
// "Slice vs Slice" (ab) doesn't fit this shape (one loop split by source,
// always cross-capture, different request params) and keeps its own
// fetchLassoABComparison below.
function fetchLassoRegionComparison(aKey, bKey, opts) {
  const { canvasId, statusId, aLabel, bLabel, aColor, bColor, msgDrawBoth, msgDrawB, msgDrawAFirst } = opts;
  const chartEl  = document.getElementById(canvasId);
  const statusEl = document.getElementById(statusId);
  const regionA = lassoRegions[aKey], regionB = lassoRegions[bKey];
  _lassoSetLoading(false);
  if (!expCloupePath) {
    statusEl.textContent = 'no Visium data';
    chartEl.getContext('2d').clearRect(0, 0, chartEl.width, chartEl.height);
    return;
  }
  if (!regionA.spots?.length || !regionB.spots?.length) {
    statusEl.textContent = regionA.poly && regionB.poly
      ? msgDrawBoth
      : regionA.poly ? msgDrawB : msgDrawAFirst;
    chartEl.getContext('2d').clearRect(0, 0, chartEl.width, chartEl.height);
    return;
  }
  statusEl.textContent = '';
  _lassoSetLoading(true, `Comparing ${regionB.spots.length} vs ${regionA.spots.length} spots…`);
  requestAnimationFrame(() => setTimeout(() => {
    // The Z slider shows one slice's spots at a time in multi-capture mode
    // (see _spotVisible()), so a lasso selection is always single-source —
    // route to whichever cloupe file is active, using each spot's own local
    // index (src_idx) rather than its position in the merged array.
    const path = wizardState.crossCloupeMode === 'merged'
      ? wizardState.cloupePaths[expZSlice]
      : expCloupePath;
    const aIdxs = regionA.spots.map(i => expSpots[i].src_idx ?? i);
    const bIdxs = regionB.spots.map(i => expSpots[i].src_idx ?? i);
    _postJson(KAIRNS_BASE + '/api/cloupe_gene_compare', { path, uni: aIdxs.join(','), loc: bIdxs.join(','), n: 12 })
      .then(d => { _lassoSetLoading(false); drawLassoCompareChart(d, { canvasId, statusId, aLabel, bLabel, aColor, bColor }); })
      .catch(() => { _lassoSetLoading(false); statusEl.textContent = 'error'; });
  }, 0));
}

function fetchLassoComparison() {
  fetchLassoRegionComparison('uni', 'loc', {
    canvasId: 'lasso-gene-chart', statusId: 'lasso-gene-status',
    aLabel: 'Universe', bLabel: 'Local',
    aColor: 'rgba(68,136,221,0.45)', bColor: 'rgba(240,192,64,0.85)',
    msgDrawBoth: 'draw both regions over tissue', msgDrawB: 'draw Local region', msgDrawAFirst: 'draw Universe first',
  });
}

// "Slice vs Slice" mode: one loop, one lassoed region's gene expression
// shown across every aligned slice at once — via the N-way backend endpoint
// (each slice's spots come from a different .cloupe file with unrelated
// gene indices, and there's no single "enrichment ratio" once more than 2
// series are being compared — see load_gene_expr_compare_multi).
function _lassoChainSources() {
  return wizardState.cloupePaths.map((path, k) => ({
    path, indices: (expLassoChainSpotsBySlice[k] || []).map(i => expSpots[i].src_idx),
  }));
}

function fetchLassoABComparison() {
  const chartEl  = document.getElementById('lasso-ab-gene-chart');
  const statusEl = document.getElementById('lasso-ab-gene-status');
  const hasAnySpots = expLassoChainSpotsBySlice.some(s => s?.length);
  if (!expLassoChainSpotsBySlice.length || !hasAnySpots) {
    statusEl.textContent = expLassoABPoly
      ? 'no spots from any slice in this loop'
      : 'draw one loop over tissue';
    chartEl.getContext('2d').clearRect(0, 0, chartEl.width, chartEl.height);
    return;
  }
  statusEl.textContent = '';
  const counts = expLassoChainSpotsBySlice.map(s => (s || []).length);
  _lassoSetLoading(true, `Comparing ${counts.join('/')} spots across ${counts.length} slices…`);
  requestAnimationFrame(() => setTimeout(() => {
    _postJson(KAIRNS_BASE + '/api/cloupe_gene_compare_multi', { sources: _lassoChainSources(), n: 12 })
      .then(d => {
        _lassoSetLoading(false);
        drawLassoCompareChartMulti(d, { canvasId: 'lasso-ab-gene-chart', statusId: 'lasso-ab-gene-status' });
      })
      .catch(() => { _lassoSetLoading(false); statusEl.textContent = 'error'; });
  }, 0));
}

// Zone vs Zone: same shared function as Subset comparison — see
// fetchLassoRegionComparison. Just Zone A in the "aKey" slot and Zone B in
// "bKey" so the chart reads "enriched in Zone B".
function fetchLassoZoneComparison() {
  fetchLassoRegionComparison('zoneA', 'zoneB', {
    canvasId: 'lasso-zone-gene-chart', statusId: 'lasso-zone-gene-status',
    aLabel: 'Zone A', bLabel: 'Zone B',
    aColor: 'rgba(255,110,199,0.45)', bColor: 'rgba(160,229,72,0.85)',
    msgDrawBoth: 'draw both zones over tissue', msgDrawB: 'draw Zone B', msgDrawAFirst: 'draw Zone A first',
  });
}

// ── CSV export ────────────────────────────────────────────────────────────
// Full (uncapped) differential-expression table for whichever comparison is
// currently on screen — reuses the exact spot-index sets the sidebar chart
// already computed, just routed to /api/cloupe_gene_compare_csv instead of
// the JSON endpoint, so the download always matches what's drawn.

// CSV downloads use the same POST-body approach as _postJson above (large
// lasso selections would otherwise overflow a GET request line) — fetch the
// CSV as a Blob, then trigger a save via an object URL rather than
// navigating an <a href> to the endpoint directly (which would have to be a
// GET to work as a plain link).
function _downloadCsvViaPost(body, filename, url = KAIRNS_BASE + '/api/cloupe_gene_compare_csv') {
  fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
    .then(r => r.blob())
    .then(blob => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    })
    .catch(() => showLassoToast('CSV export failed'));
}

// Shared by Subset comparison and Zone vs Zone's CSV export — see
// fetchLassoRegionComparison for why "A vs B" (downloadLassoABCsv) doesn't
// use this same helper.
function downloadLassoRegionCsv(aKey, bKey, aLabel, bLabel, filename, emptyMsg) {
  const regionA = lassoRegions[aKey], regionB = lassoRegions[bKey];
  if (!regionA.spots?.length || !regionB.spots?.length) { showLassoToast(emptyMsg); return; }
  const path = wizardState.crossCloupeMode === 'merged'
    ? wizardState.cloupePaths[expZSlice]
    : expCloupePath;
  const aIdxs = regionA.spots.map(i => expSpots[i].src_idx ?? i);
  const bIdxs = regionB.spots.map(i => expSpots[i].src_idx ?? i);
  _downloadCsvViaPost(
    { path, uni: aIdxs.join(','), loc: bIdxs.join(','), a_label: aLabel, b_label: bLabel },
    filename);
}

function downloadLassoCsv() {
  downloadLassoRegionCsv('uni', 'loc', 'Universe', 'Local', 'kairns_Local_vs_Universe.csv', 'draw both regions first');
}

function downloadLassoABCsv() {
  if (!expLassoChainSpotsBySlice.some(s => s?.length)) { showLassoToast('draw a loop first'); return; }
  const labels = wizardState.cloupePaths.map((_, k) => `Slice_${k + 1}`);
  _downloadCsvViaPost(
    { sources: _lassoChainSources(), labels },
    'kairns_slice_comparison.csv',
    KAIRNS_BASE + '/api/cloupe_gene_compare_multi_csv');
}

function downloadLassoZoneCsv() {
  downloadLassoRegionCsv('zoneA', 'zoneB', 'Zone_A', 'Zone_B', 'kairns_Zone_B_vs_Zone_A.csv', 'draw both zones first');
}

// ── Session save / restore ────────────────────────────────────────────────
// "Reproducibility" here means saving the *recipe* (which files, which
// flips/method, which lasso regions, which view settings) rather than a
// snapshot of computed data (masks, spot lists) — the segmentation and
// alignment pipeline is deterministic given the same inputs, and both
// /api/electrode_spatial_coords and /api/cloupe_merge_spots already
// self-heal a cold cache (recompute + write back) on first use after this
// session's cache-write-back fixes, so replaying the recipe through
// startExploreStep() reproduces the exact same alignment without needing to
// serialize any large binary state or survive a server restart.
const SESSION_FILE_VERSION = 1;

function serializeSessionState() {
  return {
    version: SESSION_FILE_VERSION,
    savedAt: new Date().toISOString(),
    wizardState: JSON.parse(JSON.stringify(wizardState)),
    // Only meaningful (and only restorable) when alignMethod === 'manual' —
    // the manual override is itself just 4 numbers fed through
    // manual_alignment_from_canvas() server-side, so replaying it is exact.
    manualAlign: wizardState.alignMethod === 'manual'
      ? { angle: manualAlign.angle, scaleT1: manualAlign.scaleT1, canvasTx: manualAlign.canvasTx, canvasTy: manualAlign.canvasTy }
      : null,
    explore: {
      zSlice: expZSlice,
      showOutlines: expShowOutlines,
      projZoom: expProjZoom, projPanX: expProjPanX, projPanY: expProjPanY,
      background: {
        src: expBgSrc, scale: expBgScale, rotDeg: expBgRotDeg, opacity: expBgOpacity,
        offsetX: expBgOffsetX, offsetY: expBgOffsetY, flipX: expBgFlipX, flipY: expBgFlipY,
      },
      lassoMode,
      // Every lassoRegions entry (uni/loc/zoneA/zoneB) is captured generically
      // by this loop — a future two-independent-regions mode's polygon is
      // included automatically, no new field to remember here. "ab" isn't in
      // lassoRegions (see its declaration) so it's saved separately.
      lasso: {
        regions: Object.fromEntries(Object.entries(lassoRegions).map(([k, r]) => [k, r.poly])),
        abPoly: expLassoABPoly,
      },
    },
  };
}

// ── Continuous autosave ────────────────────────────────────────────────
// Persists the exact same recipe serializeSessionState() already builds for
// the manual "Save Session" download — just POSTed server-side, per
// experiment, debounced ~1.5s after the last change, instead of requiring
// an explicit click + remembering a downloaded file. The manual Save/Load
// Session buttons are untouched and still work exactly as before; this is
// additive, not a replacement.
//
// `stage` is passed explicitly by every call site rather than inferred from
// which fields happen to be populated — 'select' for Step 1 progress
// (before alignment is confirmed/Explore is reached), 'explore' once
// Explore has actually been entered. See browser.py's load_session()/
// save_session() for the server-side half, and _resumeToSelectStep()/
// restoreSessionState() for how each stage gets resumed.
// _autosaveStage is tracked alongside the timer (not just captured inside
// the setTimeout closure) so _flushAutosave() can fire early — with the
// right stage — when the experiment is about to change. Without this, a
// pending debounced write for experiment A would fire *after* Step 1 has
// already reset wizardState to experiment B, silently saving B's fresh
// state under A's session file instead of A's actual last edit (fetch
// inside the timeout always reads wizardState.expName live, at fire time).
let _autosaveTimer = null;
let _autosaveStage  = null;

// ── Where a session lives ─────────────────────────────────────────────
// Normally on the server, per experiment (shared with the desktop app's
// home page). On a read-only host (KAIRNS_READONLY, set by browser.html)
// the server's saved session is only the starting point: every save goes to
// this browser's localStorage instead, so a visitor's changes are theirs
// alone and nothing they do is written to the server. The home page reads
// the same key (index.html) to show local progress and to discard it.
function _localSessionKey(expName) { return 'kairns:' + KAIRNS_BASE + ':session:' + expName; }

// "View results" (?view=site, offered by a read-only host's home page): the
// site's saved analysis for an experiment, opened as a sandbox — visitors
// can explore it, but nothing is kept, so viewing never overwrites their own
// walkthrough (which a restore's autosave otherwise would).
let _viewOnly = false;

function _localSession(expName) {
  if (!KAIRNS_READONLY) return null;
  try {
    const raw = localStorage.getItem(_localSessionKey(expName));
    return raw ? JSON.parse(raw) : null;
  } catch (e) { return null; }   // storage blocked/corrupt: fall back to the server's copy
}

function _storeSession(expName, payload) {
  if (_viewOnly) return Promise.resolve();
  if (KAIRNS_READONLY) {
    try { localStorage.setItem(_localSessionKey(expName), JSON.stringify(payload)); }
    catch (e) { /* storage full or blocked: progress lasts for this visit only */ }
    return Promise.resolve();
  }
  return fetch(KAIRNS_BASE + '/api/session/' + encodeURIComponent(expName), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }).catch(() => {});  // best-effort — a failed autosave shouldn't interrupt the user with an alert
}

async function _loadSession(expName) {
  const local = _localSession(expName);
  if (local) return local;
  return fetch(KAIRNS_BASE + '/api/session/' + encodeURIComponent(expName))
    .then(r => r.ok ? r.json() : null)
    .catch(() => null);
}

function scheduleAutosave(stage) {
  if (!wizardState.expName) return;  // nothing to key the save on yet
  _autosaveStage = stage;
  clearTimeout(_autosaveTimer);
  _autosaveTimer = setTimeout(_flushAutosave, 1500);
}

// Sends whatever autosave is currently pending immediately, using
// wizardState as it stands right now — called both by the debounce timer
// itself and explicitly by _setExperiment(), right before it resets
// wizardState to a newly-applied experiment.
// Returns the in-flight fetch (or an already-resolved promise if there was
// nothing pending) — saveAndExit() below awaits it so a "leave now" click
// can't race its own save against the navigation that follows.
function _flushAutosave() {
  clearTimeout(_autosaveTimer);
  _autosaveTimer = null;
  if (!wizardState.expName || !_autosaveStage) return Promise.resolve();
  const stage = _autosaveStage;
  _autosaveStage = null;
  return _storeSession(wizardState.expName, { ...serializeSessionState(), stage });
}

// The "← All experiments" exit affordance every wizard view carries in its
// topbar — leaving the wizard should never require clicking "← Back"
// repeatedly just to reach the home page. Review/cloupe-align/pipeline
// don't otherwise trigger their own autosave (only Step 1 and Explore
// interactions do — see scheduleAutosave() call sites), so this forces one
// last save of wherever wizardState currently stands before navigating away,
// tagged 'explore' if Explore has actually been reached, else 'select' (the
// only two stages resume targets — see _initFromQueryParams()). That means
// leaving mid-review/cloupe-align/pipeline resumes back at Step 1 with every
// choice made there intact, not exactly mid-step — an acceptable trade,
// since those stages re-run their own (idempotent) computation on re-entry
// anyway rather than resuming a frozen snapshot of it.
async function saveAndExit() {
  const stage = document.getElementById('explore-view').classList.contains('active') ? 'explore' : 'select';
  scheduleAutosave(stage);
  await _flushAutosave();
  location.href = KAIRNS_BASE + '/';
}

function downloadSessionState() {
  if (!wizardState.expName) { showLassoToast('nothing to save yet'); return; }
  const state = serializeSessionState();
  const blob = new Blob([JSON.stringify(state, null, 2)], { type: 'application/json' });
  const url  = URL.createObjectURL(blob);
  const name = wizardState.expName.replace(/[^A-Za-z0-9_-]+/g, '_');
  const ts   = state.savedAt.replace(/[:.]/g, '-');
  const a = document.createElement('a');
  a.href = url; a.download = `kairns_${name}_${ts}.json`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  showLassoToast('Session saved');
}

function loadSessionFile(input) {
  const file = input.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      restoreSessionState(JSON.parse(reader.result));
    } catch (e) {
      alert('Could not read session file: ' + e.message);
    }
  };
  reader.readAsText(file);
  input.value = '';  // allow re-selecting the same file again later
}

// Bounded poll rather than a fixed delay — startExploreStep() kicks off
// several uncoordinated async fetches (spots, BRW summary, electrode
// projection) with no promise the caller can await, so we wait for their
// result variables to actually be populated instead of guessing a duration.
function _pollUntilReady(check, cb, timeoutMs = 20000, intervalMs = 250) {
  const deadline = Date.now() + timeoutMs;
  (function tick() {
    if (check()) { cb(); return; }
    if (Date.now() > deadline) { console.warn('Session restore: timed out waiting for data to load'); cb(); return; }
    setTimeout(tick, intervalMs);
  })();
}

function restoreSessionState(saved) {
  if (!saved || saved.version !== SESSION_FILE_VERSION || !saved.wizardState) {
    alert('Unrecognized or incompatible session file.');
    return;
  }
  Object.assign(wizardState, saved.wizardState);

  // Jump straight to the explore view, same DOM state _showStep() produces
  // in reverse — see startExploreStep()'s "#explore-view.active" CSS rule
  // and the shared ".wizard-view.active" one for the other steps.
  document.querySelectorAll('.wizard-view').forEach(el => el.classList.remove('active'));
  document.getElementById('explore-view').classList.add('active');

  startExploreStep();

  // The saved view settings (Z-slice, outlines, zoom/pan, background, lasso)
  // can only be applied once startExploreStep()'s data has loaded, and
  // applying them overwrites the controls — so anything changed in the
  // meantime would be silently undone. Cover the view until then.
  _setRestoring(true);
  _pollUntilReady(
    () => expSpots !== null && (!wizardState.meaPath || expElecSp !== null),
    () => _finishSessionRestore(saved),
  );
}

function _setRestoring(on) {
  const view = document.getElementById('explore-view');
  let cover = document.getElementById('exp-restoring');
  if (on && !cover) {
    cover = document.createElement('div');
    cover.id = 'exp-restoring';
    cover.innerHTML = '<div class="exp-restoring-msg"><span class="exp-restoring-spin"></span>Restoring session…</div>';
    view.appendChild(cover);
  } else if (!on && cover) {
    cover.remove();
  }
  view.classList.toggle('restoring', on);
}

// Resume progress that never reached Explore (saved with stage:'select') —
// applies that experiment's fresh defaults first (so every default it
// populates — photo lists, flip/rotation resets, the "+ Add extra spatial
// slices"/"+ Add MEA alignment" toggle visibility — happens exactly as a
// fresh Step 1 visit would), then overlays the saved wizardState fields on
// top, then re-syncs the DOM controls _setExperiment() just reset back to
// defaults. Deliberately does NOT call submitSelectStep()/startReviewStep()
// or touch /pipeline_stream — unlike restoreSessionState()'s Explore case
// there's no expensive computation to silently replay; the user re-triggers
// alignment explicitly, same as any normal Step 1 visit.
function _resumeToSelectStep(saved) {
  const expName = saved.wizardState && saved.wizardState.expName;
  if (!expName || !_setExperiment(expName)) return;

  Object.assign(wizardState, saved.wizardState);
  document.getElementById('exp-name-display').textContent = wizardState.expName || '';

  const syncFlipControls = () => {
    ['mea-flip-x','mea-flip-y','spatial-flip-x','spatial-flip-y'].forEach(id => {
      const map = { 'mea-flip-x':'meaFlipX', 'mea-flip-y':'meaFlipY', 'spatial-flip-x':'spatialFlipX', 'spatial-flip-y':'spatialFlipY' };
      document.getElementById(id).checked = wizardState[map[id]];
    });
    _updateRotateBtn('mea');
    _updateRotateBtn('spatial');

    const photos = document.getElementById('select-photos');
    if (wizardState.includeCaptureB) {
      photos.classList.add('captureb-visible');
      const bBtn = document.getElementById('captureb-toggle-btn');
      bBtn.textContent = '− Remove extra spatial slices';
      bBtn.classList.add('captureb-on');
      document.getElementById('spatial-header-label').textContent = 'Spatial - Slice 1';
      _rebuildSliceCards();
    }
    if (wizardState.meaPath) {
      photos.classList.add('mea-visible');
      const mBtn = document.getElementById('mea-toggle-btn');
      mBtn.textContent = '− Remove MEA alignment';
      mBtn.classList.add('mea-on');
    }
    refreshSelectPhotos();
  };

  // _setupSliceCardsUI() (triggered by _setExperiment() above, for
  // multi-capture experiments only) asynchronously fetches the anchor's
  // default reference photo and overwrites wizardState.spatialPath with it
  // — a real race against the Object.assign overlay above, since that fetch
  // resolves after this function's synchronous body has already returned.
  // Re-apply the saved value + re-sync once more, after that fetch has had
  // time to land, so the restored choice (not the fresh default) wins.
  syncFlipControls();
  if (wizardState.cloupeList.length >= 2) {
    setTimeout(() => {
      wizardState.spatialPath = saved.wizardState.spatialPath;
      syncFlipControls();
    }, 400);
  }
  showLassoToast('Resumed — Step 1');
}

function _finishSessionRestore(saved) {
  const ex = saved.explore || {};

  const afterAlign = () => {
    if (wizardState.crossCloupeMode === 'merged' && ex.zSlice) {
      expZSlice = ex.zSlice;
      const slider = document.getElementById('exp-zslice-slider');
      if (slider) slider.value = ex.zSlice;
      _updateZSliceLabel();
      updateSpatialPanelImage();
    }

    expShowOutlines = !!ex.showOutlines;
    const outlinesChk = document.getElementById('exp-outlines-toggle');
    if (outlinesChk) outlinesChk.checked = expShowOutlines;
    const outlinesLegend = document.getElementById('exp-outlines-legend');
    if (outlinesLegend) outlinesLegend.style.display = expShowOutlines ? 'inline-flex' : 'none';

    expProjZoom = ex.projZoom ?? 1;
    expProjPanX = ex.projPanX ?? 0;
    expProjPanY = ex.projPanY ?? 0;

    _restoreBackgroundImage(ex.background);

    lassoMode = ex.lassoMode || 'subset';
    const lasso = ex.lasso || {};
    const savedRegions = lasso.regions || {};
    for (const key of Object.keys(lassoRegions)) {
      lassoRegions[key].poly = savedRegions[key] || null;
      lassoRegions[key].spots = null;
      lassoRegions[key].elecs = null;
    }
    expLassoABPoly = lasso.abPoly || null;
    expLassoChainSpotsBySlice = [];
    computeLassoSelections();  // also renders projected canvas + lasso sidebar

    renderExpCanvas();
    renderSpatialCanvas();
    showLassoToast('Session restored');
  };
  const finish = () => {
    try { afterAlign(); } finally { _setRestoring(false); }
  };

  // Explore's small "MEA -> Spatial Alignment" preview panel is normally
  // populated by initManualAlign() during the Step 2 pipeline stream — a
  // resumed session skips that stream entirely (jumps straight into
  // Explore), so without this fetch the panel just sits empty. Runs
  // independently of afterAlign() below — purely decorative, so a failure
  // here shouldn't block anything else from restoring.
  _restoreAlignmentAnimation(saved);

  // Manual alignment is the one piece that isn't reproduced just by
  // reloading the same files/flips — restore the 4 numbers into manualAlign
  // (so _manualAlignQs() picks them up, and the Step 2 pipe-view slider UI
  // would show the right values if the user goes back there) and re-fetch
  // the electrode projection with them, since startExploreStep()'s own
  // automatic fetch already ran with align_method=manual before manualAlign
  // held these values and so came back algorithmic (snug) — see
  // _manualAlignQs() for why this doesn't depend on a POST to
  // /api/manual_alignment landing on the same gunicorn worker as this GET.
  if (wizardState.alignMethod === 'manual' && saved.manualAlign && wizardState.meaPath && wizardState.spatialPath) {
    const ma = saved.manualAlign;
    manualAlign.angle = ma.angle; manualAlign.scaleT1 = ma.scaleT1;
    manualAlign.canvasTx = ma.canvasTx; manualAlign.canvasTy = ma.canvasTy;
    const flipQs = `&mea_rotation=${wizardState.meaRotation}&mea_flip_x=${wizardState.meaFlipX?'1':'0'}&mea_flip_y=${wizardState.meaFlipY?'1':'0'}` +
                   `&spatial_rotation=${wizardState.spatialRotation}&spatial_flip_x=${wizardState.spatialFlipX?'1':'0'}&spatial_flip_y=${wizardState.spatialFlipY?'1':'0'}`;
    fetch(`${KAIRNS_BASE}/api/electrode_spatial_coords?mea=${encodeURIComponent(wizardState.meaPath)}` +
          `&spatial=${encodeURIComponent(wizardState.spatialPath)}` +
          `&brw=${encodeURIComponent(wizardState.brwPath || '')}${flipQs}&align_method=manual${_manualAlignQs()}`)
      .then(r => r.json())
      .then(d => { expElecSp = d.electrodes; expOutlines = d.outlines || null; finish(); })
      .catch(finish);
  } else {
    finish();
  }
}

function _restoreAlignmentAnimation(saved) {
  if (!wizardState.meaPath || !wizardState.spatialPath) return;
  const flipQs = `&mea_rotation=${wizardState.meaRotation}&mea_flip_x=${wizardState.meaFlipX?'1':'0'}&mea_flip_y=${wizardState.meaFlipY?'1':'0'}` +
                 `&spatial_rotation=${wizardState.spatialRotation}&spatial_flip_x=${wizardState.spatialFlipX?'1':'0'}&spatial_flip_y=${wizardState.spatialFlipY?'1':'0'}`;
  const isManual = wizardState.alignMethod === 'manual' && saved.manualAlign;
  const methodQs = isManual
    ? `&align_method=manual&manual_angle=${saved.manualAlign.angle}&manual_scale_t1=${saved.manualAlign.scaleT1}` +
      `&manual_canvas_tx=${saved.manualAlign.canvasTx}&manual_canvas_ty=${saved.manualAlign.canvasTy}`
    : `&align_method=${wizardState.alignMethod || 'snug'}`;
  fetch(`${KAIRNS_BASE}/api/alignment_animation?mea=${encodeURIComponent(wizardState.meaPath)}` +
        `&spatial=${encodeURIComponent(wizardState.spatialPath)}${flipQs}${methodQs}`)
    .then(r => r.json())
    .then(d => {
      if (d.error) return;
      manualAlign.meaPhotoSrc = d.mea_photo;
      manualAlign.spatialPhotoSrc = d.spatial_photo;
      if (isManual) manualAlign.lastManualAnim = d.alignment;
      else manualAlign.snugAnim = d.alignment;
      _syncExploreAnimToMethod();
    })
    .catch(() => {});
}

// Restores background image + its transform in one atomic step — deliberately
// doesn't call onBgImgSelect() (it forces the transform back to defaults) or
// depend on the <select> already being populated (loadBgImageList() runs
// async from startExploreStep() too, so its <option>s may not exist yet);
// the picker/sliders are synced to match once they are, but that's cosmetic
// and doesn't gate the actual image load/render below.
function _restoreBackgroundImage(bg) {
  expBgSrc = (bg && bg.src) || null;
  expBgImg = null;
  expBgScale   = bg?.scale   ?? 1;
  expBgRotDeg  = bg?.rotDeg  ?? 0;
  expBgOpacity = bg?.opacity ?? 0.6;
  expBgOffsetX = bg?.offsetX ?? 0;
  expBgOffsetY = bg?.offsetY ?? 0;
  expBgFlipX   = !!bg?.flipX;
  expBgFlipY   = !!bg?.flipY;

  if (!expBgSrc) { renderProjectedCanvas(); return; }

  const img = new Image();
  img.onload = () => {
    expBgImg = img;
    expBgNaturalW = img.naturalWidth;
    expBgNaturalH = img.naturalHeight;
    renderProjectedCanvas();
  };
  img.src = KAIRNS_BASE + '/img?path=' + encodeURIComponent(expBgSrc);

  const deadline = Date.now() + 5000;
  (function syncPicker() {
    const sel = document.getElementById('bg-img-select');
    const hasOption = sel && sel.querySelector(`option[value="${CSS.escape(expBgSrc)}"]`);
    if (!hasOption && Date.now() < deadline) { setTimeout(syncPicker, 200); return; }
    if (hasOption) sel.value = expBgSrc;
    const scaleEl = document.getElementById('bg-scale'), rotEl = document.getElementById('bg-rot'),
          opEl = document.getElementById('bg-opacity'),
          flipXEl = document.getElementById('bg-flip-x'), flipYEl = document.getElementById('bg-flip-y');
    if (scaleEl) scaleEl.value = expBgScale;
    if (rotEl)   rotEl.value   = expBgRotDeg;
    if (opEl)    opEl.value    = expBgOpacity;
    if (flipXEl) flipXEl.checked = expBgFlipX;
    if (flipYEl) flipYEl.checked = expBgFlipY;
    const scaleVal = document.getElementById('bg-scale-val'), rotVal = document.getElementById('bg-rot-val'),
          opVal = document.getElementById('bg-opacity-val');
    if (scaleVal) scaleVal.textContent = expBgScale.toFixed(2) + '×';
    if (rotVal)   rotVal.textContent   = expBgRotDeg.toFixed(0) + '°';
    if (opVal)    opVal.textContent    = Math.round(expBgOpacity * 100) + '%';
  })();
}

// opts lets the "A vs B" cross-capture comparison reuse this same drawing
// routine into its own canvas/status elements with capture-labeled colors,
// instead of the default Universe(blue)/Local(gold) same-capture styling.
function drawLassoCompareChart(data, opts = {}) {
  const {
    canvasId = 'lasso-gene-chart', statusId = 'lasso-gene-status',
    aLabel = 'Universe', bLabel = 'Local',
    aColor = 'rgba(68,136,221,0.45)', bColor = 'rgba(240,192,64,0.85)',
  } = opts;
  const c      = document.getElementById(canvasId);
  const status = document.getElementById(statusId);
  const N = data.genes.length;
  if (!N) { status.textContent = 'no differentially expressed genes'; c.getContext('2d').clearRect(0,0,c.width,c.height); return; }
  status.textContent = `${bLabel} ${data.n_loc} vs ${aLabel} ${data.n_uni} spots`;
  // n_pos leading rows are enriched toward bLabel, the rest toward aLabel
  // (see _rank_both_tails in cloupe_reader.py) — both tails, not just one.
  const nPos = data.n_pos ?? N;

  const W = c.parentElement.clientWidth - 16 || 198;
  const rowH = 22;
  const AXIS_H = 16;  // bottom margin for the x-axis caption below the bars
  c.width = W; c.height = N * rowH + AXIS_H;
  const ctx = c.getContext('2d');
  ctx.fillStyle = '#05050f'; ctx.fillRect(0, 0, W, N * rowH + AXIS_H);

  const LABEL_W = 68, FOLD_W = 34;
  const barW = W - LABEL_W - FOLD_W - 4;
  const maxM = Math.max(...data.loc_means, ...data.uni_means, 0.001);

  for (let i = 0; i < N; i++) {
    const y = i * rowH;
    const mid = y + rowH / 2;

    // Gene label
    ctx.fillStyle = '#666'; ctx.font = '10px system-ui'; ctx.textAlign = 'right';
    const g = data.genes[i]; ctx.fillText(g.length > 10 ? g.slice(0,10) : g, LABEL_W - 4, mid + 4);

    // "a" bar (thin top half)
    const uf = Math.min(data.uni_means[i] / maxM, 1);
    ctx.fillStyle = aColor;
    ctx.fillRect(LABEL_W, y + 3, Math.round(barW * uf), rowH / 2 - 3);

    // "b" bar (bottom half)
    const lf = Math.min(data.loc_means[i] / maxM, 1);
    ctx.fillStyle = bColor;
    ctx.fillRect(LABEL_W, y + rowH / 2, Math.round(barW * lf), rowH / 2 - 2);

    // Fold-change
    ctx.fillStyle = '#aaa'; ctx.textAlign = 'left'; ctx.font = '9px system-ui';
    ctx.fillText(`${data.enrichment[i]}×`, LABEL_W + barW + 4, mid + 4);
  }

  // Divider between the two tails — rows above are enriched toward bLabel
  // (e.g. Local), rows below toward aLabel (e.g. Universe). Without this,
  // the flip from "enriched in B" to "enriched in A" is only visible by
  // reading which half-bar is longer on each row.
  if (nPos > 0 && nPos < N) {
    const divY = nPos * rowH;
    ctx.strokeStyle = '#333'; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, divY + 0.5); ctx.lineTo(W, divY + 0.5); ctx.stroke();
  }

  // X-axis caption — bar length encodes mean UMI count per spot (see
  // load_gene_expr_compare), scaled 0..maxM across barW; make that explicit
  // rather than leaving the bars' unit unlabeled. Left-aligned single line
  // (rather than separate 0/max tick labels) since barW is often too narrow
  // for both a numeric scale and a caption without them overlapping.
  ctx.fillStyle = '#444'; ctx.font = '8px system-ui'; ctx.textAlign = 'left';
  ctx.fillText(`mean UMI count / spot (max ${maxM.toFixed(1)})`, LABEL_W, N * rowH + 12);
}

// N-way counterpart of drawLassoCompareChart — used by the multi-capture
// "Slice vs Slice" lasso mode, where a single lassoed region's expression is
// shown across every aligned slice at once rather than one A/B pair. This is
// genuinely different layout code, not a parameterization of the function
// above: each gene's row divides into N side-by-side sub-bars (one per
// slice, colored via sliceColorRgb() — the same identity used by the Step 1
// slice cards, the Z slider, and Explore's spot dots) instead of two fixed
// half-height bars, and there's no single "fold-change" column — that only
// means something for a 2-series ratio; genes here are ranked by
// coefficient of variation across all N slices instead (see
// load_gene_expr_compare_multi), so a small legend takes the place of the
// old per-row fold-change number.
function drawLassoCompareChartMulti(data, opts = {}) {
  const { canvasId = 'lasso-ab-gene-chart', statusId = 'lasso-ab-gene-status' } = opts;
  const c      = document.getElementById(canvasId);
  const status = document.getElementById(statusId);
  const N = data.genes.length;
  const nSeries = data.n.length;
  if (!N) {
    status.textContent = 'no genes vary across these slices';
    c.getContext('2d').clearRect(0, 0, c.width, c.height);
    return;
  }
  status.textContent = data.n.map((n, k) => `S${k + 1}: ${n}`).join(' · ') + ' spots';

  const W = c.parentElement.clientWidth - 16 || 198;
  const rowH = Math.max(18, nSeries * 5 + 8);
  const LEGEND_H = 14;
  const AXIS_H = 16;
  c.width = W; c.height = N * rowH + LEGEND_H + AXIS_H;
  const ctx = c.getContext('2d');
  ctx.fillStyle = '#05050f'; ctx.fillRect(0, 0, W, c.height);

  // Small legend row above the bars — N slice-colored swatches, since there's
  // no per-row label distinguishing series the way aLabel/bLabel did for 2.
  let lx = 4;
  ctx.font = '8px system-ui'; ctx.textBaseline = 'middle';
  for (let s = 0; s < nSeries; s++) {
    ctx.fillStyle = `rgb(${sliceColorRgb(s)})`;
    ctx.fillRect(lx, LEGEND_H / 2 - 3, 6, 6);
    ctx.fillStyle = '#888'; ctx.textAlign = 'left';
    const label = `S${s + 1}`;
    ctx.fillText(label, lx + 9, LEGEND_H / 2);
    lx += 9 + ctx.measureText(label).width + 8;
  }
  ctx.textBaseline = 'alphabetic';

  const LABEL_W = 68;
  const barW = W - LABEL_W - 4;
  const maxM = Math.max(...data.means.flat(), 0.001);
  const subH = (rowH - 4) / nSeries;

  for (let i = 0; i < N; i++) {
    const y = LEGEND_H + i * rowH;

    ctx.fillStyle = '#666'; ctx.font = '10px system-ui'; ctx.textAlign = 'right';
    const g = data.genes[i];
    ctx.fillText(g.length > 10 ? g.slice(0, 10) : g, LABEL_W - 4, y + rowH / 2 + 3);

    for (let s = 0; s < nSeries; s++) {
      const v = data.means[i][s] || 0;
      const frac = Math.min(v / maxM, 1);
      ctx.fillStyle = `rgb(${sliceColorRgb(s)})`;
      ctx.fillRect(LABEL_W, y + 2 + s * subH, Math.round(barW * frac), Math.max(1, subH - 1));
    }
  }

  ctx.fillStyle = '#444'; ctx.font = '8px system-ui'; ctx.textAlign = 'left';
  ctx.fillText(`mean UMI count / spot (max ${maxM.toFixed(1)})`, LABEL_W, N * rowH + LEGEND_H + 12);
}

function findNearestSpot(cx, cy, sdp, threshold) {
  if (!expSpots) return null;
  let best = null, bestD = threshold;
  for (let i = 0; i < expSpots.length; i++) {
    if (!_spotVisible(expSpots[i])) continue;
    const p = spotToCanvas(expSpots[i], sdp);
    const d = Math.hypot(cx - p.x, cy - p.y);
    if (d < bestD) { best = i; bestD = d; }
  }
  return best;
}

function spatialCanvasCoords(e) {
  const c    = document.getElementById('exp-spatial-canvas');
  const rect = c.getBoundingClientRect();
  return {
    cx: (e.clientX - rect.left)  * (c.width  / rect.width),
    cy: (e.clientY - rect.top)   * (c.height / rect.height),
  };
}

function onSpatialMove(e) {
  if (expMode !== 'inspect') return;
  const { cx, cy } = spatialCanvasCoords(e);
  const sdp = getSpatialDrawParams();
  const threshold = Math.max(8, sdp.sc * 25);
  const hit = findNearestSpot(cx, cy, sdp, threshold);
  if (hit !== expHovSpot) {
    expHovSpot = hit;
    renderSpatialCanvas();
    renderProjectedCanvas();
    if (hit !== null && expPinnedSpot === null) showSpotInfo(hit);
  }
}

function onSpatialLeave() {
  if (expMode !== 'inspect') return;
  if (expHovSpot !== null) { expHovSpot = null; renderSpatialCanvas(); renderProjectedCanvas(); }
  if (expPinnedSpot === null) {
    document.getElementById('exp-spot-detail').textContent =
      expSpots ? `${_visibleSpotCount()} spots — hover to explore` : '—';
    clearGeneChart();
  }
}

function onSpatialClick(e) {
  const { cx, cy } = spatialCanvasCoords(e);
  const sdp = getSpatialDrawParams();
  const threshold = Math.max(8, sdp.sc * 25);
  const hit = findNearestSpot(cx, cy, sdp, threshold);
  if (hit !== null) {
    pinSpot(hit);
  } else {
    expPinnedSpot = null;
    renderSpatialCanvas();
    renderProjectedCanvas();
    document.getElementById('exp-spot-detail').textContent =
      expSpots ? `${_visibleSpotCount()} spots — hover to explore` : '—';
    clearGeneChart();
    updateDetailVisibility();
  }
}

function showSpotInfo(idx) {
  const s = expSpots[idx];
  const prefix = wizardState.crossCloupeMode === 'merged' ? `[${s.source.toUpperCase()}] ` : '';
  document.getElementById('exp-spot-detail').textContent = `${prefix}${s.barcode.slice(0,16)}`;
}

async function loadAndDrawGeneExpr(spotIdx) {
  const s = expSpots?.[spotIdx];
  if (!s) return;
  const path = _spotCloupePath(s);
  if (!path) return;
  const localIdx = s.src_idx ?? spotIdx;   // merged-array index vs. this cloupe's own local index
  try {
    const data = await fetch(
      `${KAIRNS_BASE}/api/cloupe_gene_expr?path=${encodeURIComponent(path)}&spot=${localIdx}&n=15`
    ).then(r => r.json());
    drawGeneChart(data);
  } catch (err) { console.error(err); }
}

function drawGeneChart(data) {
  const c    = document.getElementById('exp-gene-chart');
  const body = document.getElementById('exp-detail-body');
  const N    = Math.min(data.genes.length, 15);
  if (N === 0) { clearGeneChart(); return; }
  setDetailMode('gene');

  const W   = body.clientWidth  || 400;
  const H   = body.clientHeight || 200;
  c.width   = W; c.height = H;
  const ctx = c.getContext('2d');
  ctx.fillStyle = '#05050f';
  ctx.fillRect(0, 0, W, H);

  const rowH    = Math.floor(H / N);
  const LABEL_W = 90;
  const barArea = W - LABEL_W - 48;
  const maxVal  = data.values[0] || 1;

  for (let i = 0; i < N; i++) {
    const y    = i * rowH;
    const gene = data.genes[i];
    const val  = data.values[i];
    const frac = val / maxVal;
    const mid  = y + rowH / 2;

    ctx.fillStyle = '#444';
    ctx.font      = `${Math.min(12, rowH - 2)}px system-ui`;
    ctx.textAlign = 'right';
    ctx.fillText(gene.length > 12 ? gene.slice(0, 12) : gene, LABEL_W - 4, mid + 4);

    const blue = Math.round(60 + frac * 160);
    ctx.fillStyle = `rgba(${blue},${Math.round(120 + frac * 80)},220,0.9)`;
    ctx.fillRect(LABEL_W, y + 3, Math.round(barArea * frac), rowH - 6);

    ctx.fillStyle = '#555';
    ctx.textAlign = 'left';
    ctx.fillText(val, LABEL_W + Math.round(barArea * frac) + 4, mid + 4);
  }

  const s = expSpots?.[expPinnedSpot ?? expHovSpot];
  document.getElementById('exp-spot-detail').textContent =
    s ? `${s.barcode.slice(0,16)} · ${data.total_umi} UMI` : `${data.total_umi} UMI`;
}

function clearGeneChart() {
  const c = document.getElementById('exp-gene-chart');
  c.getContext('2d').clearRect(0, 0, c.width, c.height);
  if (expDetailMode === 'gene') setDetailMode(null);
}

function clearTraceChart() {
  const c = document.getElementById('exp-trace');
  c.getContext('2d').clearRect(0, 0, c.width, c.height);
  if (expDetailMode === 'trace') setDetailMode(null);
}

// Entry point. Reads ?experiment=<name>&resume=1 (set by the home page's
// per-experiment resume links) to jump straight to wherever that
// experiment's saved progress left off. Experiment choice happens once, on
// the home page, before this page ever loads — there's no in-page fallback
// for picking one, so a missing/unknown ?experiment= sends the user back
// there rather than leaving Step 1 blank with no way to fill it in.
// Read-only host only: a note in the header saying which of the home page's
// two ways in this is — the lab's saved results (a sandbox) or the visitor's
// own walkthrough (kept in this browser).
function _showModeNote(expName) {
  if (!KAIRNS_READONLY) return;
  const note = document.createElement('span');
  note.className = 'mode-note';
  const enc = encodeURIComponent(expName);
  if (_viewOnly) {
    const mine = _localSession(expName);
    const href = mine ? `${KAIRNS_BASE}/browser/?experiment=${enc}&resume=1` : `${KAIRNS_BASE}/browser/?experiment=${enc}`;
    note.innerHTML = `Viewing the lab's saved results &mdash; changes here aren't kept. <a href="${href}">${mine ? 'Continue your walkthrough' : 'Walk through it yourself'} &rarr;</a>`;
  } else {
    note.textContent = 'Your walkthrough \u00b7 saved in this browser';
  }
  document.querySelector('header').appendChild(note);
}

async function _initFromQueryParams() {
  await loadExperiments();
  const params = new URLSearchParams(location.search);
  const expName = params.get('experiment');
  if (!expName || !_experiments.some(e => e.name === expName)) {
    location.replace(KAIRNS_BASE + '/');
    return;
  }
  if (params.get('view') === 'site') {
    _viewOnly = true;
    _showModeNote(expName);
    const siteSaved = await fetch(KAIRNS_BASE + '/api/session/' + encodeURIComponent(expName))
      .then(r => r.ok ? r.json() : null)
      .catch(() => null);
    if (siteSaved && siteSaved.stage === 'explore') { restoreSessionState(siteSaved); return; }
    if (siteSaved && siteSaved.stage === 'select')  { _resumeToSelectStep(siteSaved); return; }
    _setExperiment(expName);
    return;
  }
  _showModeNote(expName);
  if (params.get('resume') === '1') {
    const saved = await _loadSession(expName);
    if (saved && saved.stage === 'explore') { restoreSessionState(saved); return; }
    if (saved && saved.stage === 'select')  { _resumeToSelectStep(saved); return; }
  }
  _setExperiment(expName);
}
_initFromQueryParams();
