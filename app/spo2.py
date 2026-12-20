"""Uncalibrated ratio-of-ratios estimates from paired raw red/IR samples."""
import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt


def estimate(path, start=None, end=None):
    result = dict(status='unavailable', message='', t=[], ratio=[], linear=[], quadratic=[],
                  summary={}, valid_windows=0, rejected_windows=0)

    def unavailable(message):
        result['message'] = message
        return result

    df = pd.read_csv(path, comment='#', encoding='utf-8-sig',
                     usecols=lambda c: c in ('host_time', 'red', 'ir'))
    if not {'host_time', 'red', 'ir'} <= set(df.columns):
        return unavailable('SpO₂ requires host_time, red and ir columns in the original CSV.')
    values = df.apply(pd.to_numeric, errors='coerce').to_numpy(dtype=float)
    if len(df) < 2 or not np.isfinite(values).all():
        return unavailable('SpO₂ requires finite numeric timestamps and red/IR samples.')
    host = df.host_time.to_numpy(dtype=float)
    dt = np.diff(host)
    if np.any(dt <= 0):
        return unavailable('SpO₂ requires strictly increasing host_time timestamps in seconds.')
    fs = 1 / np.median(dt)
    if not np.isfinite(fs) or not 10 < fs <= 5000:
        return unavailable('SpO₂ requires a timestamp-derived sampling rate above 10 and at most 5000 Hz.')
    t = host - host[0]
    mask = (t >= (start or 0)) & (t <= (end if end is not None else t[-1]))
    t = t[mask]
    red = df.red.to_numpy(dtype=float)[mask]
    ir = df.ir.to_numpy(dtype=float)[mask]
    window, hop = int(5 * fs), int(fs)
    if len(t) <= window:
        return unavailable('SpO₂ needs more than 5 seconds of paired samples in the selected range.')
    b, a = butter(2, [0.5/(fs/2), 5/(fs/2)], btype='band')
    acr, aci = filtfilt(b, a, red), filtfilt(b, a, ir)
    ratios, times = [], []
    for offset in range(0, len(t)-window, hop):
        sl = slice(offset, offset+window)
        r, i = red[sl], ir[sl]
        valid = (np.all((r > 0) & (r < 262143) & (i > 0) & (i < 262143))
                 and np.ptp(r) > 0 and np.ptp(i) > 0
                 and np.all(np.diff(t[sl]) <= 1.5/fs))
        ratio = np.nan
        if valid:
            denominator = np.std(aci[sl]) / np.mean(i)
            if denominator > np.finfo(float).eps:
                ratio = (np.std(acr[sl]) / np.mean(r)) / denominator
        times.append(t[offset]+2.5)
        ratios.append(ratio if np.isfinite(ratio) else np.nan)
    ratios = np.asarray(ratios)
    linear = 110 - 25*ratios
    quadratic = -45.060*ratios**2 + 30.354*ratios + 94.845
    valid = np.isfinite(ratios) & np.isfinite(linear) & np.isfinite(quadratic)
    result.update(t=times, ratio=ratios, linear=linear, quadratic=quadratic,
                  fs=float(fs), valid_windows=int(valid.sum()), rejected_windows=int((~valid).sum()))
    if not valid.any():
        return unavailable('No usable SpO₂ windows: check red/IR variation, clipping, timestamps and signal levels.')
    for name, data in (('ratio', ratios), ('linear', linear), ('quadratic', quadratic)):
        result['summary'][name] = dict(mean=float(data[valid].mean()),
                                      min=float(data[valid].min()), max=float(data[valid].max()))
    result.update(status='ready', message='Uncalibrated estimates from 5-second windows, stepped every 1 second. Not for medical decisions. Values are not clipped to a physiological range.')
    return result
