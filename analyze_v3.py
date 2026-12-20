"""
Convert a raw MAX30102 recording into a monitor-style pleth file:  time, sample_index, pleth_raw, valid
(60 Hz, integer counts, beats pointing up) and draw the same figure as the monitor plot
("Pleth waveform (whole recording)" + "10-second zoom").

  python max_to_monitor.py subject04.csv                                   # causal band-pass 0.5-5 Hz (default)
  python max_to_monitor.py subject04.csv --monitor-csv Spo2_1_pleth.csv    # scale counts like THIS monitor file
  python max_to_monitor.py ppg_0003.csv --start-time 10:47:45              # new SD-card file + clock time
  python max_to_monitor.py subject04.csv monitor_filter.npz                # optional learned filter (compare.py --save-filter)

Why the pulse then looks like the monitor's:
  The monitor filters in ONE direction (causal). That phase distortion makes the signal fall faster after each
  peak (lower dicrotic shoulder). filtfilt (zero-phase), used for peak/IBI analysis in analyze.py, keeps the pulse
  symmetric and cannot do that. On subject04 vs the monitor: waveform correlation 0.89 (zero-phase) -> 0.96 (causal).

IMPORTANT
  * The raw red/IR file stays your research data. This output is a monitor-LOOKING copy for display/comparison.
  * pleth_raw is NOT calibrated: its mean/SD are copied from a monitor file (defaults 90 / 37 = Spo2_1_pleth.csv).
  * A causal filter shifts the waveform by a few tens of ms: do not take beat timing from this file.
  * Tuned on one subject/one monitor: check on a NEW simultaneous recording (python compare.py new_max.csv new_monitor.csv).
"""
import argparse
import re
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt, sosfilt, sosfilt_zi
from scipy.interpolate import CubicSpline
import matplotlib.pyplot as plt

FINGER_MIN, IR_SAT = 30000, 262143
OUT_FS = 60.0


def read_meta(path):
    meta = {}
    with open(path, "r", errors="ignore") as f:
        for line in f:
            if not line.startswith("#"):
                break
            for k, v in re.findall(r"(\w+)=([^\s]+)", line):
                meta[k] = v
    return meta


def design(x, k):
    pad = np.pad(x, (k, k))
    return np.stack([pad[k + s:k + s + len(x)] for s in range(-k, k + 1)], axis=1)


def causal_bandpass(x, fs, lo, hi, order=2):
    """One-directional band-pass; state starts at x[0] so the big DC level causes no start-up jump."""
    sos = butter(order, [lo, hi], btype="band", fs=fs, output="sos")
    return sosfilt(sos, x, zi=sosfilt_zi(sos) * x[0])[0]


def convert_pleth(ir, fs, lo=0.5, hi=5.0, order=2, mean=90.0, sd=37.0, edge=2.0):
    """Shared CLI/dashboard conversion; constant signals have no valid samples."""
    t = np.arange(len(ir)) / fs
    t60 = np.arange(0, t[-1], 1 / OUT_FS)
    x = -causal_bandpass(ir, fs, lo, hi, order)
    xs = CubicSpline(t, x)(t60)
    constant = np.ptp(ir) == 0 or xs.std() == 0
    z = np.zeros_like(xs) if constant else (xs - xs.mean()) / xs.std()
    pleth = np.clip(np.rint(mean + sd * z), 0, 255).astype(int)
    idx = np.minimum(np.rint(t60 * fs).astype(int), len(ir) - 1)
    valid = ((ir[idx] >= FINGER_MIN) & (ir[idx] < IR_SAT)
             & (t60 >= edge) & (t60 <= t[-1] - edge) & (not constant)).astype(int)
    return t60, pleth, valid


def monitor_style_plot(t, y, start_label, out_png, zoom_start=20.0, show=False):
    """Same figure as the monitor plot: whole recording on top, 10 s zoom below (14x7 in, 110 dpi)."""
    fig, ax = plt.subplots(2, 1, figsize=(14, 7))
    ax[0].plot(t, y, lw=0.5)
    ax[0].set_title("Pleth waveform (whole recording)")
    ax[0].set_xlabel(f"seconds from {start_label}")
    z0 = min(zoom_start, max(0.0, np.nanmax(t) - 10.0))
    m = (t >= z0) & (t <= z0 + 10.0)
    ax[1].plot(t[m], y[m])
    ax[1].set_title("10-second zoom")
    ax[1].set_xlabel("seconds")
    fig.tight_layout()
    fig.savefig(out_png, dpi=110)
    if show:
        plt.show()
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("max_csv")
    ap.add_argument("filter_npz", nargs="?", help="optional learned filter from compare.py --save-filter")
    ap.add_argument("--band", type=float, nargs=2, default=[0.5, 5.0], metavar=("LO", "HI"), help="causal band-pass (Hz)")
    ap.add_argument("--order", type=int, default=2)
    ap.add_argument("--monitor-csv", help="monitor file to copy the pleth_raw mean/SD from")
    ap.add_argument("--mean", type=float, default=90.0); ap.add_argument("--sd", type=float, default=37.0)
    ap.add_argument("--fs", type=float, help="force the MAX30102 sample rate (Hz)")
    ap.add_argument("--start-time", help="clock time of the first sample, HH:MM:SS[.mmm] (default: from host_time, else 00:00:00)")
    ap.add_argument("--edge", type=float, default=2.0, help="mark this many seconds at both ends valid=0 (filter start-up)")
    ap.add_argument("-o", "--out")
    ap.add_argument("--zoom-start", type=float, default=20.0, help="start (s) of the 10 s zoom panel (default 20, like the monitor plot)")
    ap.add_argument("--no-plot", action="store_true"); ap.add_argument("--show", action="store_true")
    args = ap.parse_args()

    meta = read_meta(args.max_csv)
    df = pd.read_csv(args.max_csv, comment="#")
    ir = df.ir.values.astype(float)
    start = None
    if args.fs:
        fs = args.fs
    elif "fs_measured" in meta:
        fs = float(meta["fs_measured"])
    elif "host_time" in df.columns:
        h = df.host_time.values
        fs = (len(df) - 1) / (h[-1] - h[0])
    else:
        fs = float(meta.get("fs_nominal", 200))
    if "host_time" in df.columns:
        start = datetime.fromtimestamp(df.host_time.iloc[0])
    if args.start_time:
        fmt = "%H:%M:%S.%f" if "." in args.start_time else "%H:%M:%S"
        start = datetime.strptime(args.start_time, fmt)
    if start is None:
        start = datetime.strptime("00:00:00", "%H:%M:%S")

    t = np.arange(len(ir)) / fs
    dur = t[-1]
    t60 = np.arange(0, dur, 1 / OUT_FS)

    if args.filter_npz:                                          # ---- learned filter (optional)
        d = np.load(args.filter_npz)
        k, lo, hi, w, fsc = int(d["K"]), float(d["lo"]), float(d["hi"]), d["w"], float(d["fsc"])
        mode = str(d["mode"]) if "mode" in d.files else "zerophase"
        if mode == "causal":
            x = -causal_bandpass(ir, fs, lo, hi)
        else:
            b, a = butter(2, [lo, hi], btype="band", fs=fs)
            x = -filtfilt(b, a, ir)
        tc = np.arange(0, np.floor(dur * fsc) + 1) / fsc
        xc = CubicSpline(t, x)(tc)
        xc = (xc - xc.mean()) / xc.std()
        z = CubicSpline(tc, design(xc, k) @ w)(t60)
        mean, sd = float(d["mon_mean"]), float(d["mon_sd"])
        how = f"learned filter ({mode} pre-filter {lo}-{hi} Hz, out-of-sample r {float(d['r_cv']):.3f})"
    else:                                                        # ---- default: causal band-pass
        lo, hi = args.band
        mean, sd = args.mean, args.sd
        if args.monitor_csv:
            m = pd.read_csv(args.monitor_csv).pleth_raw.values.astype(float)
            m = m[np.nonzero(m)[0][0]:]                          # skip the monitor's leading zeros
            mean, sd = float(m.mean()), float(m.std())
        how = f"causal band-pass order {args.order}, {lo}-{hi} Hz"

    if not args.filter_npz:
        t60, pleth, valid = convert_pleth(ir, fs, lo, hi, args.order, mean, sd, args.edge)
    else:
        pleth = np.clip(np.rint(mean + sd * z), 0, 255).astype(int)

    # valid flag: finger present, not saturated, away from the filter start-up / edges
    idx = np.minimum(np.rint(t60 * fs).astype(int), len(ir) - 1)
    if args.filter_npz:
        valid = ((ir[idx] >= FINGER_MIN) & (ir[idx] < IR_SAT) & (t60 >= args.edge) & (t60 <= dur - args.edge)).astype(int)

    stamps = [(start + timedelta(seconds=float(s))).strftime("%H:%M:%S.%f")[:-3] for s in t60]
    out = args.out or args.max_csv.rsplit(".", 1)[0] + "_monitor_style.csv"
    pd.DataFrame({"time": stamps, "sample_index": np.arange(len(t60)), "pleth_raw": pleth, "valid": valid}).to_csv(out, index=False)
    print(f"{len(ir)} samples @ {fs:.3f} Hz  ->  {len(t60)} samples @ {OUT_FS:.0f} Hz | {how}")
    print(f"pleth_raw {pleth.min()}..{pleth.max()} (mean {pleth.mean():.0f}, scaled to mean {mean:.0f} / SD {sd:.0f}), valid {valid.sum()}/{len(valid)}")
    print(f"Saved {out}")

    if not args.no_plot:                                         # invalid samples are left out, like the monitor's blank start
        yp = np.where(valid == 1, pleth, np.nan).astype(float)
        png = out.rsplit(".", 1)[0] + ".png"
        monitor_style_plot(t60, yp, start.strftime("%H:%M:%S"), png, args.zoom_start, args.show)
        print(f"Saved {png}")


if __name__ == "__main__":
    main()