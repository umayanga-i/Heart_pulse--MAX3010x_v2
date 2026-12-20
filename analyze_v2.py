"""
PPG analysis for MAX30102 raw logs  -  monitor-style display.

The waveform you SEE is filtered and plotted like the multiparameter monitor
(same as max_to_monitor.py):  one-directional (causal) band-pass, beats pointing up,
scaled to the monitor's mean/SD (0..255 counts), 60 Hz, "whole recording" + "10-second zoom".
The beat detection / IBI / HR numbers still come from a zero-phase (filtfilt) filter, because
a causal filter shifts the waveform by a few tens of ms and would spoil beat timing.

Usage:
  python analyze.py subject01.csv                      # analyze + interactive viewer (monitor style)
  python analyze.py subject01.csv --window 15          # 15 s scroll window
  python analyze.py subject01.csv --start 30 --end 120 # only analyze 30 s - 120 s
  python analyze.py subject01.csv --no-show            # save PNGs only (no window)
  python analyze.py subject01.csv --style analysis     # old look: zero-phase z-scored PPG
  python analyze.py subject01.csv --mean 90 --sd 37    # monitor scaling (defaults = Spo2_1_pleth.csv)
  python analyze.py subject01.csv --csv                # also write <name>_monitor_style.csv (time,sample_index,pleth_raw,valid)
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
from scipy.signal import butter, filtfilt, sosfilt, sosfilt_zi, find_peaks
from scipy.interpolate import CubicSpline

MAX_SAMPLES = 500_000  # bound processing memory on the 2 GB server

# monitor-style display settings (same defaults as max_to_monitor.py)
MON_FS = 60.0            # monitor output rate (Hz)
MON_BAND = (0.5, 5.0)    # causal band-pass (Hz)
MON_ORDER = 2
MON_MEAN, MON_SD = 90.0, 37.0   # copied from Spo2_1_pleth.csv; NOT calibrated
MON_EDGE = 2.0           # seconds at both ends hidden (filter start-up)
FINGER_MIN, IR_SAT = 30000, 262143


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


def analyze_file(csv_path, start=None, end=None, fs=None, mean=MON_MEAN, sd=MON_SD):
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
    if ir.max() >= IR_SAT:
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
    t_mon, pleth, pleth_valid = monitor_pleth(t, ir, fs, mean=mean, sd=sd)
    return dict(t=t, ppg=ppg, peaks=peaks, ibi=ibi, t_ibi=t_ibi, valid_ibi=valid,
                hr=hr, hr_smooth=hr_smooth, summary=summary, warnings=warnings,
                fs=fs, fs_source=source, duration=duration, total_samples=total,
                ir=ir, t_mon=t_mon, pleth=pleth, pleth_valid=pleth_valid)


# ---------- processing ----------
def process(ir, fs):
    """Zero-phase filter: symmetric pulses, exact beat timing (used for peaks / IBI / HR)."""
    b, a = butter(2, [0.5, 5.0], btype="band", fs=fs)
    ppg = np.zeros(len(ir)) if np.ptp(ir) == 0 else -filtfilt(b, a, ir)              # invert: more blood = less reflected light
    std = np.std(ppg)
    ppg = (ppg - np.mean(ppg)) / std if std > 0 else np.zeros(len(ir))

    peaks, _ = find_peaks(ppg, distance=int(0.3 * fs), prominence=0.5)
    ibi = np.diff(peaks) / fs * 1000.0     # ms
    t_ibi = peaks[1:] / fs                 # time of the beat ending each interval

    med = pd.Series(ibi).rolling(5, center=True, min_periods=1).median().values
    valid = np.abs(ibi - med) < 0.2 * med
    return ppg, peaks, ibi, t_ibi, valid


def causal_bandpass(x, fs, lo, hi, order=2):
    """One-directional band-pass (like a real monitor). Phase distortion makes the signal fall faster
    after each peak (lower dicrotic shoulder), as on the monitor. State starts at x[0] -> no start-up jump."""
    sos = butter(order, [lo, hi], btype="band", fs=fs, output="sos")
    return sosfilt(sos, x, zi=sosfilt_zi(sos) * x[0])[0]


def monitor_pleth(t, ir, fs, mean=MON_MEAN, sd=MON_SD, band=MON_BAND, order=MON_ORDER,
                  out_fs=MON_FS, edge=MON_EDGE):
    """Monitor-looking pleth: causal band-pass, inverted, 60 Hz, integer counts 0..255 (mean/SD copied from a
    monitor file). Returns (t60, pleth, valid) - valid=0 where the finger is missing / saturated / at the edges."""
    t60 = np.arange(t[0], t[-1], 1.0 / out_fs)
    if len(t60) < 2 or np.ptp(ir) == 0:
        return t60, np.full(len(t60), float(mean)), np.zeros(len(t60), dtype=int)
    x = -causal_bandpass(ir, fs, band[0], band[1], order)
    xs = CubicSpline(t, x)(t60)
    z = (xs - xs.mean()) / xs.std()
    pleth = np.clip(np.rint(mean + sd * z), 0, 255).astype(int)
    idx = np.clip(np.searchsorted(t, t60), 0, len(ir) - 1)
    valid = ((ir[idx] >= FINGER_MIN) & (ir[idx] < IR_SAT)
             & (t60 >= t[0] + edge) & (t60 <= t[-1] - edge)).astype(int)
    return t60, pleth, valid


def summarize(ibi, valid, n_peaks):
    x = ibi[valid]
    result = dict(beats=int(n_peaks), beats_used=int(valid.sum()),
                  beats_rejected=int((~valid).sum()), mean_hr_bpm=None, sdnn_ms=None, rmssd_ms=None)
    if n_peaks >= 5 and len(x) >= 2:
        result.update(mean_hr_bpm=float(60000/x.mean()), sdnn_ms=float(x.std(ddof=1)),
                      rmssd_ms=float(np.sqrt(np.mean(np.diff(x)**2))))
    return result


# ---------- display "view": what the top/zoom panels draw ----------
def make_view(result, style="monitor"):
    """Return dict(t, y, pk_t, pk_y, ylabel). 'monitor' = causal monitor-style pleth, 'analysis' = zero-phase z-score.
    Beat markers always come from the zero-phase detector; in monitor style each marker is snapped onto the nearest
    local maximum of the (slightly delayed) causal trace so it sits on the visible peak."""
    t, ppg, peaks = result["t"], result["ppg"], result["peaks"]
    if style == "analysis":
        return dict(t=t, y=ppg, pk_t=t[peaks], pk_y=ppg[peaks], ylabel="PPG (a.u.)")
    tm, y = result["t_mon"], np.where(result["pleth_valid"] == 1, result["pleth"], np.nan).astype(float)
    pk_t, pk_y = [], []
    for p in t[peaks]:
        m = (tm >= p - 0.10) & (tm <= p + 0.30)
        near = np.argmin(np.abs(tm - p)) if len(tm) else 0
        if m.any() and np.isfinite(y[near]) and np.isfinite(y[m]).any():   # skip beats in the hidden edge zone
            j = np.flatnonzero(m)[np.nanargmax(y[m])]
            pk_t.append(tm[j]); pk_y.append(y[j])
    return dict(t=tm, y=y, pk_t=np.array(pk_t), pk_y=np.array(pk_y), ylabel="pleth (monitor counts)")


# ---------- plotting ----------
def overview_figure(t, ppg, peaks, ibi, t_ibi, valid, fs=200, view=None):
    dur = t[-1] - t[0]
    step = max(1, int(fs / 50))  # signal is band-limited to 5 Hz, 50 Hz display is plenty
    hr = 60000.0 / ibi
    hr_smooth = pd.Series(np.where(valid, hr, np.nan)).rolling(10, center=True, min_periods=3).mean()
    if view is None:
        view = dict(t=t[::step], y=ppg[::step], pk_t=t[peaks], pk_y=ppg[peaks], ylabel="PPG (a.u.)")

    fig, axs = plt.subplots(3, 1, figsize=(14, 8), sharex=True,
                            gridspec_kw={"height_ratios": [2, 1.3, 1.3]})
    axs[0].plot(view["t"], view["y"], lw=0.6, color="tab:blue")
    axs[0].plot(view["pk_t"], view["pk_y"], "rv", ms=3)
    axs[0].set_ylabel(view["ylabel"]); axs[0].set_title("Pleth waveform (whole recording)")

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


def _ylim(view, lo_t, hi_t):
    m = (view["t"] >= lo_t) & (view["t"] <= hi_t) & np.isfinite(view["y"])
    if not m.any():
        return None
    a, b = view["y"][m].min(), view["y"][m].max()
    pad = 0.05 * max(b - a, 1e-9)
    return a - pad, b + pad


def zoom_figure(t, ppg, peaks, window, save_prefix=None, show=True, view=None):
    """Scrollable zoom window with a slider."""
    from matplotlib.widgets import Slider
    if view is None:
        view = dict(t=t, y=ppg, pk_t=t[peaks], pk_y=ppg[peaks], ylabel="PPG (a.u.)")
    t0, t1 = t[0], t[-1]
    window = min(window, t1 - t0)
    fig, ax = plt.subplots(figsize=(14, 4.5))
    plt.subplots_adjust(bottom=0.22)
    ax.plot(view["t"], view["y"], lw=1.0, color="tab:blue")
    ax.plot(view["pk_t"], view["pk_y"], "rv", ms=6)
    ax.set_ylabel(view["ylabel"]); ax.set_xlabel("Time (mm:ss)")
    ax.set_title(f"{window:.0f}-second zoom: drag the slider")

    def apply(start):
        ax.set_xlim(start, start + window)
        yl = _ylim(view, start, start + window)
        if yl: ax.set_ylim(*yl)
        set_time_axis(ax, window)
        fig.canvas.draw_idle()

    apply(t0)
    if t1 - t0 > window:
        sax = plt.axes([0.12, 0.06, 0.76, 0.04])
        sl = Slider(sax, "Start (s)", t0, t1 - window, valinit=t0)
        sl.on_changed(apply)
        fig._slider = sl  # keep reference
    return fig


def save_snapshots(t, ppg, peaks, window, prefix, view=None):
    """Save zoom PNGs at start / middle / end of the recording."""
    if view is None:
        view = dict(t=t, y=ppg, pk_t=t[peaks], pk_y=ppg[peaks], ylabel="PPG (a.u.)")
    dur = t[-1] - t[0]
    window = min(window, dur)
    for label, s in [("start", t[0]), ("middle", t[0] + (dur - window) / 2), ("end", t[-1] - window)]:
        fig, ax = plt.subplots(figsize=(14, 4))
        m = (view["t"] >= s) & (view["t"] <= s + window)
        ax.plot(view["t"][m], view["y"][m], lw=1.0)
        k = (view["pk_t"] >= s) & (view["pk_t"] <= s + window)
        ax.plot(view["pk_t"][k], view["pk_y"][k], "rv", ms=6)
        ax.set_xlim(s, s + window); set_time_axis(ax, window)
        yl = _ylim(view, s, s + window)
        if yl: ax.set_ylim(*yl)
        ax.set_xlabel("Time (mm:ss)"); ax.set_ylabel(view["ylabel"]); ax.set_title(f"{label} segment")
        fig.tight_layout(); fig.savefig(f"{prefix}_zoom_{label}.png", dpi=150); plt.close(fig)


def write_monitor_csv(result, path):
    """Monitor-format file: time, sample_index, pleth_raw, valid (60 Hz)."""
    tm = result["t_mon"]
    pd.DataFrame({"time_s": np.round(tm, 4), "sample_index": np.arange(len(tm)),
                  "pleth_raw": result["pleth"], "valid": result["pleth_valid"]}).to_csv(path, index=False)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("csv")
    p.add_argument("--window", type=float, default=10.0, help="zoom window length in seconds")
    p.add_argument("--start", type=float, help="analyze from this time (s)")
    p.add_argument("--end", type=float, help="analyze up to this time (s)")
    p.add_argument("--no-show", action="store_true", help="save PNGs without opening windows")
    p.add_argument("--style", choices=["monitor", "analysis"], default="monitor",
                   help="monitor (default): causal filter + monitor look; analysis: zero-phase z-score")
    p.add_argument("--mean", type=float, default=MON_MEAN, help="monitor-style pleth mean (counts)")
    p.add_argument("--sd", type=float, default=MON_SD, help="monitor-style pleth SD (counts)")
    p.add_argument("--csv-out", "--csv", dest="csv_out", action="store_true",
                   help="also write <name>_monitor_style.csv (60 Hz, time,sample_index,pleth_raw,valid)")
    args = p.parse_args()

    if args.window <= 0 or not np.isfinite(args.window):
        p.error("--window must be a positive number")
    if not args.no_show:
        # Select a GUI only on explicit interactive execution, never on import.
        backend = os.environ.get("PPG_GUI_BACKEND", "TkAgg")
        plt.switch_backend(backend)
    result = analyze_file(args.csv, args.start, args.end, mean=args.mean, sd=args.sd)
    t, ppg, peaks, ibi, t_ibi, valid = (result[k] for k in ("t", "ppg", "peaks", "ibi", "t_ibi", "valid_ibi"))
    print(result["summary"])
    for warning in result["warnings"]: print("WARNING:", warning)

    view = make_view(result, args.style)
    prefix = args.csv.rsplit(".", 1)[0]
    f1 = overview_figure(t, ppg, peaks, ibi, t_ibi, valid, result["fs"], view=view)
    f1.savefig(f"{prefix}_overview.png", dpi=150)
    save_snapshots(t, ppg, peaks, args.window, prefix, view=view)
    print(f"Saved {prefix}_overview.png and {prefix}_zoom_*.png  ({args.style} style)")
    if args.csv_out:
        write_monitor_csv(result, f"{prefix}_monitor_style.csv")
        print(f"Saved {prefix}_monitor_style.csv")

    if args.no_show:
        plt.close(f1)
    if not args.no_show:
        f2 = zoom_figure(t, ppg, peaks, args.window, view=view)
        plt.show()


if __name__ == "__main__":
    main()
