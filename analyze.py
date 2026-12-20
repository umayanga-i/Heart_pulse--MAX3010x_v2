"""
PPG analysis for MAX30102 raw logs.

Usage:
  python analyze.py subject01.csv                      # analyze + interactive viewer
  python analyze.py subject01.csv --window 15          # 15 s scroll window
  python analyze.py subject01.csv --start 30 --end 120 # only analyze 30 s - 120 s
  python analyze.py subject01.csv --no-show            # save PNGs only (no window)
"""
import argparse
import re
import os
import matplotlib

# Imports are always headless. Only the interactive CLI selects a GUI backend.
matplotlib.use("Agg")
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MultipleLocator
from scipy.signal import butter, filtfilt, find_peaks

MAX_SAMPLES = 500_000  # bound processing memory on the 2 GB server


# ---------- time-axis helpers ----------
def fmt_time(x, _pos=None):
    """Seconds -> mm:ss or h:mm:ss tick labels."""
    x = max(x, 0)
    h, rem = divmod(int(round(x)), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def set_time_axis(ax, span_s):
    """Choose sensible tick spacing for the visible span."""
    steps = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600]
    target = span_s / 8
    major = next((s for s in steps if s >= target), steps[-1])
    ax.xaxis.set_major_locator(MultipleLocator(major))
    ax.xaxis.set_minor_locator(MultipleLocator(major / 5 if major >= 5 else major / 2))
    ax.xaxis.set_major_formatter(FuncFormatter(fmt_time))
    ax.grid(which="major", alpha=0.35)
    ax.grid(which="minor", alpha=0.12)


# ---------- load + QC ----------
def _rate(value):
    try:
        value = float(value)
        return value if np.isfinite(value) and 10 < value <= 5000 else None
    except (TypeError, ValueError):
        return None


def _read(path, fs=None):
    metadata = {}
    with open(path, encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.startswith("#"):
                break
            metadata.update(re.findall(r"(\w+)=([^\s]+)", line))
    try:
        df = pd.read_csv(path, comment="#", encoding="utf-8-sig",
                         usecols=lambda c: c in ("ir", "idx", "host_time"), nrows=MAX_SAMPLES+1)
    except (ValueError, pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeError) as exc:
        raise ValueError("Please upload a CSV with a numeric ir column.") from exc
    if "ir" not in df or len(df) < 2:
        raise ValueError("CSV needs a numeric ir column and at least two samples.")
    if len(df) > MAX_SAMPLES:
        raise ValueError(f"Recording exceeds {MAX_SAMPLES:,} samples; split it into smaller recordings.")
    try:
        ir = pd.to_numeric(df["ir"], errors="raise").to_numpy(dtype=float)
    except (ValueError, TypeError) as exc:
        raise ValueError("The ir column must contain only finite numeric samples.") from exc
    if not np.isfinite(ir).all():
        raise ValueError("The ir column must contain only finite numeric samples.")
    if fs is not None and _rate(fs) is None:
        raise ValueError("Sampling rate must be greater than 10 and at most 5000 Hz.")
    host_rate = None
    if "host_time" in df:
        host = pd.to_numeric(df["host_time"], errors="coerce").to_numpy(dtype=float)
        if np.isfinite(host).all() and np.all(np.diff(host) > 0):
            host_rate = _rate((len(host)-1)/(host[-1]-host[0]))
    candidates = [(fs, "forced"), (metadata.get("fs_measured"), "measured"),
                  (host_rate, "host_time"), (metadata.get("fs_nominal"), "nominal"), (200, "default")]
    rate, source = next((_rate(v), label) for v, label in candidates if _rate(v) is not None)
    warnings = []
    indices = np.arange(len(ir), dtype=float)
    if "idx" in df:
        idx = pd.to_numeric(df["idx"], errors="coerce").to_numpy(dtype=float)
        if np.isfinite(idx).all() and np.all(np.diff(idx) > 0) and np.all(idx == np.floor(idx)):
            indices = idx - idx[0]
            gaps = int(np.count_nonzero(np.diff(idx) != 1))
            if gaps:
                warnings.append(f"Sample counter has {gaps} gaps; inspect recording continuity.")
        else:
            warnings.append("Unusable sample counter; using consecutive sample times.")
    return indices/rate, ir, rate, source, warnings


def load(path, start=None, end=None, fs=None):
    """CLI-compatible loader; use analyze_file for metadata and warnings."""
    t, ir, _, _, _ = _read(path, fs)
    mask = np.ones(len(t), dtype=bool)
    if start is not None: mask &= t >= start
    if end is not None: mask &= t <= end
    return t[mask], ir[mask]


def analyze_file(csv_path, start=None, end=None, fs=None):
    t, ir, fs, source, warnings = _read(csv_path, fs)
    duration, total = float(t[-1]+1/fs), len(t)
    for value in (start, end):
        if value is not None and (not np.isfinite(value) or value < 0):
            raise ValueError("Analysis times must be finite, non-negative seconds.")
    if start is not None and end is not None and start >= end:
        raise ValueError("Analysis end must be after its start.")
    mask = np.ones(len(t), dtype=bool)
    if start is not None: mask &= t >= start
    if end is not None: mask &= t <= end
    t, ir = t[mask], ir[mask]
    if len(t) <= 15:
        raise ValueError("Selected range is too short for the filter; select more samples.")
    if ir.max() >= 262143:
        warnings.append("IR saturated; lower LED brightness and check the signal.")
    if ir.mean() < 20000:
        warnings.append("Low IR: finger missing or LED too dim (low IR signal).")
    if np.ptp(ir) == 0:
        warnings.append("Constant IR signal; check finger contact and sensor settings.")
    ppg, peaks, ibi, _, valid = process(ir, fs)
    t_ibi = t[peaks[1:]]
    summary = summarize(ibi, valid, len(peaks))
    if len(peaks) < 5 or valid.sum() < 2:
        warnings.append("Too few usable beats for estimates; record a longer, steady signal (at least 5 beats).")
    hr = 60000.0 / ibi
    smooth = pd.Series(np.where(valid, hr, np.nan)).rolling(10, center=True, min_periods=3).mean().to_numpy()
    hr_smooth = np.array([float(v) if np.isfinite(v) else None for v in smooth], dtype=object)
    return dict(t=t, ppg=ppg, peaks=peaks, ibi=ibi, t_ibi=t_ibi, valid_ibi=valid,
                hr=hr, hr_smooth=hr_smooth, summary=summary, warnings=warnings,
                fs=fs, fs_source=source, duration=duration, total_samples=total)


# ---------- processing ----------
def _bandpass(ir, fs, lo, hi):
    b, a = butter(2, [lo, hi], btype="band", fs=fs)
    x = -filtfilt(b, a, ir)               # invert: more blood = less reflected light
    std = np.std(x)
    return (x - np.mean(x)) / std if std > 0 else np.zeros(len(ir))


def process(ir, fs):
    if np.ptp(ir) == 0:
        ppg = np.zeros(len(ir))
    else:
        # Narrow band (0.5-5 Hz) only for beat detection: robust, no false peaks from the notch.
        det = _bandpass(ir, fs, 0.5, 5.0)
        # Wide band (0.4-16 Hz) for display/morphology: keeps dicrotic notch + diastolic peak.
        ppg = _bandpass(ir, fs, 0.4, min(16.0, 0.45 * fs))
    peaks, _ = find_peaks(det if np.ptp(ir) else ppg, distance=int(0.3 * fs), prominence=0.5)
    ibi = np.diff(peaks) / fs * 1000.0     # ms
    t_ibi = peaks[1:] / fs                 # time of the beat ending each interval

    med = pd.Series(ibi).rolling(5, center=True, min_periods=1).median().values
    valid = np.abs(ibi - med) < 0.2 * med
    return ppg, peaks, ibi, t_ibi, valid


def average_beat(ppg, fs, n=300):
    """Foot-to-foot aligned mean beat + second derivative (APG) for notch / diastolic peak."""
    from scipy.signal import savgol_filter
    feet, _ = find_peaks(-ppg, distance=int(0.4 * fs), prominence=0.5)
    B = []
    for f0, f1 in zip(feet[:-1], feet[1:]):
        if not 0.4 < (f1 - f0) / fs < 1.1: continue
        s = ppg[f0:f1 + 1]; s = (s - s.min()) / (s.max() - s.min())
        B.append(np.interp(np.linspace(0, 1, n), np.linspace(0, 1, len(s)), s))
    if len(B) < 5: return None
    B = np.array(B); avg = B.mean(0)
    return dict(x=np.linspace(0, 100, n), beats=B, mean=avg,
                apg=savgol_filter(avg, 41, 3, deriv=2))


def summarize(ibi, valid, n_peaks):
    x = ibi[valid]
    result = dict(beats=int(n_peaks), beats_used=int(valid.sum()),
                  beats_rejected=int((~valid).sum()), mean_hr_bpm=None, sdnn_ms=None, rmssd_ms=None)
    if n_peaks >= 5 and len(x) >= 2:
        result.update(mean_hr_bpm=float(60000/x.mean()), sdnn_ms=float(x.std(ddof=1)),
                      rmssd_ms=float(np.sqrt(np.mean(np.diff(x)**2))))
    return result


# ---------- plotting ----------
def overview_figure(t, ppg, peaks, ibi, t_ibi, valid, fs=200):
    dur = t[-1] - t[0]
    step = max(1, int(fs / 100))  # signal now reaches 16 Hz: keep >=100 Hz so the notch is not lost
    hr = 60000.0 / ibi
    hr_smooth = pd.Series(np.where(valid, hr, np.nan)).rolling(10, center=True, min_periods=3).mean()

    fig, axs = plt.subplots(3, 1, figsize=(14, 8), sharex=True,
                            gridspec_kw={"height_ratios": [2, 1.3, 1.3]})
    axs[0].plot(t[::step], ppg[::step], lw=0.6, color="tab:blue")
    axs[0].plot(t[peaks], ppg[peaks], "rv", ms=3)
    axs[0].set_ylabel("PPG (a.u.)"); axs[0].set_title("Overview")

    axs[1].plot(t_ibi[valid], hr[valid], ".", ms=3, color="tab:gray", alpha=0.6, label="beat-to-beat")
    axs[1].plot(t_ibi, hr_smooth, lw=1.8, color="tab:red", label="smoothed")
    axs[1].set_ylabel("HR (bpm)"); axs[1].legend(loc="upper right", ncol=2, fontsize=8)

    axs[2].plot(t_ibi[valid], ibi[valid], ".-", ms=3, lw=0.6, color="tab:green")
    if (~valid).any():
        axs[2].plot(t_ibi[~valid], ibi[~valid], "rx", ms=5, label="rejected")
        axs[2].legend(loc="upper right", fontsize=8)
    axs[2].set_ylabel("IBI (ms)"); axs[2].set_xlabel("Time (mm:ss)")

    set_time_axis(axs[2], dur)
    for ax in axs[:2]: set_time_axis(ax, dur)
    axs[2].set_xlim(t[0], t[-1])
    fig.tight_layout()
    return fig


def zoom_figure(t, ppg, peaks, window, save_prefix=None, show=True):
    """Scrollable zoom window with a slider."""
    from matplotlib.widgets import Slider
    t0, t1 = t[0], t[-1]
    window = min(window, t1 - t0)
    fig, ax = plt.subplots(figsize=(14, 4.5))
    plt.subplots_adjust(bottom=0.22)
    ax.plot(t, ppg, lw=1.0, color="tab:blue")
    ax.plot(t[peaks], ppg[peaks], "rv", ms=6)
    ax.set_ylabel("PPG (a.u.)"); ax.set_xlabel("Time (mm:ss)")
    ax.set_title(f"Zoom view ({window:.0f} s window): drag the slider")
    ax.set_ylim(ppg.min() * 1.05, ppg.max() * 1.05)

    def apply(start):
        ax.set_xlim(start, start + window)
        set_time_axis(ax, window)
        fig.canvas.draw_idle()

    apply(t0)
    if t1 - t0 > window:
        sax = plt.axes([0.12, 0.06, 0.76, 0.04])
        sl = Slider(sax, "Start (s)", t0, t1 - window, valinit=t0)
        sl.on_changed(apply)
        fig._slider = sl  # keep reference
    return fig


def save_snapshots(t, ppg, peaks, window, prefix):
    """Save zoom PNGs at start / middle / end of the recording."""
    dur = t[-1] - t[0]
    window = min(window, dur)
    for label, s in [("start", t[0]), ("middle", t[0] + (dur - window) / 2), ("end", t[-1] - window)]:
        fig, ax = plt.subplots(figsize=(14, 4))
        m = (t >= s) & (t <= s + window)
        ax.plot(t[m], ppg[m], lw=1.0)
        pk = peaks[(t[peaks] >= s) & (t[peaks] <= s + window)]
        ax.plot(t[pk], ppg[pk], "rv", ms=6)
        ax.set_xlim(s, s + window); set_time_axis(ax, window)
        ax.set_xlabel("Time (mm:ss)"); ax.set_ylabel("PPG (a.u.)"); ax.set_title(f"{label} segment")
        fig.tight_layout(); fig.savefig(f"{prefix}_zoom_{label}.png", dpi=150); plt.close(fig)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("csv")
    p.add_argument("--window", type=float, default=10.0, help="zoom window length in seconds")
    p.add_argument("--start", type=float, help="analyze from this time (s)")
    p.add_argument("--end", type=float, help="analyze up to this time (s)")
    p.add_argument("--no-show", action="store_true", help="save PNGs without opening windows")
    args = p.parse_args()

    if args.window <= 0 or not np.isfinite(args.window):
        p.error("--window must be a positive number")
    if not args.no_show:
        # Select a GUI only on explicit interactive execution, never on import.
        backend = os.environ.get("PPG_GUI_BACKEND", "TkAgg")
        plt.switch_backend(backend)
    result = analyze_file(args.csv, args.start, args.end)
    t, ppg, peaks, ibi, t_ibi, valid = (result[k] for k in ("t", "ppg", "peaks", "ibi", "t_ibi", "valid_ibi"))
    print(result["summary"])
    for warning in result["warnings"]: print("WARNING:", warning)

    prefix = args.csv.rsplit(".", 1)[0]
    f1 = overview_figure(t, ppg, peaks, ibi, t_ibi, valid, result["fs"])
    f1.savefig(f"{prefix}_overview.png", dpi=150)
    save_snapshots(t, ppg, peaks, args.window, prefix)
    ab = average_beat(ppg, result["fs"])
    if ab:
        fa, (a1, a2) = plt.subplots(1, 2, figsize=(14, 4.5))
        for b in ab["beats"]: a1.plot(ab["x"], b, color="g", alpha=0.1, lw=0.8)
        a1.plot(ab["x"], ab["mean"], "k", lw=2); a1.set_title("Aligned beats + mean"); a1.set_xlabel("% of beat")
        a2.plot(ab["x"], ab["apg"], color="m"); a2.axhline(0, color="gray", lw=0.5)
        a2.set_title("Second derivative (APG)"); a2.set_xlabel("% of beat")
        fa.tight_layout(); fa.savefig(f"{prefix}_morphology.png", dpi=150); plt.close(fa)
    print(f"Saved {prefix}_overview.png and {prefix}_zoom_*.png")

    if args.no_show:
        plt.close(f1)
    if not args.no_show:
        f2 = zoom_figure(t, ppg, peaks, args.window)
        plt.show()


if __name__ == "__main__":
    main()