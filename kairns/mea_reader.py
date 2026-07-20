#!/usr/bin/env python3
"""
3Brain BRW (High-Density MEA) file reading utilities.

BRW files are HDF5. Key datasets:
  3BRecInfo/3BMeaStreams/Raw/Chs  — (N,) structured array with Row/Col per channel
  3BRecInfo/3BRecVars/...         — sampling rate, bit depth, voltage scale
  3BData/Raw                      — flat int16 array, row-major (n_frames × n_channels)
                                    reshaped to (n_frames, n_channels)

Voltage conversion: (raw - 2^(bit_depth-1)) × scale × signal_inversion  [µV]

Public API
----------
find_brw_files(experiment_dir)            -> list[Path]
load_summary(path)                        -> dict  electrode positions + full-recording RMS
                                              cached to <path>.summary.json
load_window_rms(path, t_center, window)   -> dict  per-channel RMS in [t±window/2]
load_trace(path, ch_idx, t_start, dur)    -> dict  downsampled voltage trace for one channel
"""

import h5py
import json
import numpy as np
from pathlib import Path


def find_brw_files(experiment_dir: Path) -> list[Path]:
    """Every .brw file anywhere under experiment_dir, recursively -- no
    imposed folder layout. Files under a "Processed" path component (the
    resampled, analysis-ready recordings) are ranked first: experiments
    commonly keep raw "Preprocessed" recordings alongside them, and since
    the frontend's _autoMatchBrw() auto-picks the first candidate, an
    unranked alphabetical sort would have it silently default to the raw
    file ("Preprocessed" < "Processed") instead of the one users expect."""
    all_brw = [p for p in experiment_dir.rglob("*") if p.is_file() and p.suffix.lower() == ".brw"]

    def _rank(p: Path) -> tuple:
        is_processed = any(part.lower() == "processed" for part in p.parts)
        return (0 if is_processed else 1, str(p))

    return sorted(all_brw, key=_rank)


def _open(path: Path):
    """Open a processed BRW file and return essential parameters."""
    f = h5py.File(str(path), "r")
    chs      = f["3BRecInfo/3BMeaStreams/Raw/Chs"][:]
    rv       = f["3BRecInfo/3BRecVars"]
    n_frames  = int(rv["NRecFrames"][0])
    n_chs     = len(chs)
    bit_depth = int(rv["BitDepth"][0])
    max_volt  = int(rv["MaxVolt"][0])
    min_volt  = int(rv["MinVolt"][0])
    sig_inv   = int(rv["SignalInversion"][0])
    srate     = float(rv["SamplingRate"][0])
    scale     = (max_volt - min_volt) / (2 ** bit_depth)
    offset    = 2 ** (bit_depth - 1)
    return f, chs, n_frames, n_chs, srate, scale, offset, sig_inv


def load_summary(path: Path) -> dict:
    """
    Electrode positions + full-recording RMS activity.
    Result is cached to <path>.summary.json so subsequent loads are instant.
    """
    cache = Path(str(path) + ".summary.json")
    if cache.exists():
        return json.loads(cache.read_text())

    f, chs, n_frames, n_chs, srate, scale, offset, sig_inv = _open(path)
    raw = f["3BData/Raw"]

    # Accumulate mean-square in 5-minute blocks to avoid loading all into RAM
    chunk_fr = int(5 * 60 * srate)
    rms_sq   = np.zeros(n_chs, dtype=np.float64)
    n_chunks = 0
    pos = 0
    while pos < n_frames:
        end = min(pos + chunk_fr, n_frames)
        n   = end - pos
        if n < chunk_fr // 10:   # skip very short tail (end-of-recording artifact)
            break
        data = (raw[pos * n_chs : end * n_chs]
                .reshape(n, n_chs).astype(np.float32) - offset) * scale * sig_inv
        rms_sq  += (data ** 2).mean(axis=0)
        n_chunks += 1
        pos = end

    rms = np.sqrt(rms_sq / n_chunks)

    result = {
        "channels": [
            {
                "ch_idx": int(i),
                "row":    int(chs[i]["Row"]),
                "col":    int(chs[i]["Col"]),
                "rms_uv": round(float(rms[i]), 3),
            }
            for i in range(n_chs)
        ],
        "n_frames":     int(n_frames),
        "srate":        float(srate),
        "duration_sec": float(n_frames / srate),
    }
    f.close()
    cache.write_text(json.dumps(result))
    return result


def load_window_rms(path: Path, t_center: float, window: float = 2.0) -> dict:
    """Per-channel RMS activity (µV) within a short window centred on t_center.

    Lets the browser recolour electrodes by "activity right now" as the user
    scrubs a time slider, rather than by fixed full-recording RMS.
    """
    f, chs, n_frames, n_chs, srate, scale, offset, sig_inv = _open(path)
    raw = f["3BData/Raw"]

    half     = window / 2.0
    fr_start = max(0, int((t_center - half) * srate))
    fr_end   = min(n_frames, int((t_center + half) * srate))
    n_fr     = max(1, fr_end - fr_start)

    data = (raw[fr_start * n_chs : fr_end * n_chs]
            .reshape(n_fr, n_chs).astype(np.float32) - offset) * scale * sig_inv
    rms = np.sqrt((data ** 2).mean(axis=0))
    f.close()

    return {"rms_uv": [round(float(x), 3) for x in rms], "t": t_center, "window": window}


def load_trace(
    path: Path,
    ch_idx: int,
    t_start: float,
    duration: float = 10.0,
    max_pts: int = 2000,
) -> dict:
    """Voltage trace for one channel, downsampled to max_pts for browser rendering."""
    f, chs, n_frames, n_chs, srate, scale, offset, sig_inv = _open(path)
    raw = f["3BData/Raw"]

    fr_start = max(0, int(t_start * srate))
    fr_end   = min(n_frames, int((t_start + duration) * srate))
    n_fr     = fr_end - fr_start

    data_flat = raw[fr_start * n_chs : fr_end * n_chs]
    all_ch    = (data_flat.reshape(n_fr, n_chs).astype(np.float32) - offset) * scale * sig_inv
    v = all_ch[:, ch_idx]

    if n_fr > max_pts:
        step = n_fr // max_pts
        v    = v[::step]
        n_fr = len(v)

    t_arr = (np.arange(n_fr) * (duration / n_fr) + t_start).tolist()
    f.close()

    return {
        "t":     t_arr,
        "v":     [round(float(x), 2) for x in v],
        "srate": float(srate),
        "row":   int(chs[ch_idx]["Row"]),
        "col":   int(chs[ch_idx]["Col"]),
    }
