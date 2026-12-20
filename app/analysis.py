"""Dashboard adapters for the three independently selectable scripts."""
import numpy as np
import pandas as pd
import analyze
import analyze_v2
import analyze_v3
from .spo2 import estimate


def run(path, start=None, end=None, version='v3'):
    if version in ('v1', 'v2'):
        module = analyze if version == 'v1' else analyze_v2
        result = module.analyze_file(path, start=start, end=end)
        view = module.make_view(result, 'analysis' if version == 'v1' else 'monitor')
        result.update(t=view['t'], ppg=view['y'],
                      peaks=np.searchsorted(view['t'], view['pk_t']), ylabel=view['ylabel'])
        result['output_fs'] = result['fs'] if version == 'v1' else 60.0
        if version == 'v2':
            result['warnings'].append('Monitor counts are uncalibrated. HR/IBI use the zero-phase signal; displayed beat markers are aligned to the causal waveform.')
    elif version == 'v3':
        # Reuse upload validation, but preserve the attachment's consecutive clock.
        _, ir, fs, source, warnings = analyze._read(path)
        t = np.arange(len(ir)) / fs
        duration, total = float(t[-1] + 1/fs), len(ir)
        if any(v is not None and (not np.isfinite(v) or v < 0) for v in (start, end)):
            raise ValueError('Analysis times must be finite, non-negative seconds.')
        if start is not None and end is not None and start >= end:
            raise ValueError('Analysis end must be after its start.')
        mask = (t >= (start or 0)) & (t <= (end if end is not None else t[-1]))
        t, ir = t[mask], ir[mask]
        if len(t) <= 15 or t[-1] - t[0] < 1/60:
            raise ValueError('Selected range is too short for the filter; select more samples.')
        tm, pleth, valid = analyze_v3.convert_pleth(ir, fs)
        warnings.append('V3 is an uncalibrated monitor-style display (60 Hz, mean 90 / SD 37). HR/IBI metrics come from V1 zero-phase analysis, not the causal display waveform.')
        if not valid.any():
            warnings.append('No valid pleth samples in this range; check recording length, finger contact and saturation.')
        empty = np.array([], dtype=float)
        result = dict(t=tm+t[0], ppg=np.where(valid == 1, pleth, np.nan), peaks=np.array([], dtype=int),
                      ibi=empty, t_ibi=empty, valid_ibi=np.array([], dtype=bool), hr=empty, hr_smooth=empty,
                      summary=analyze.summarize(empty, np.array([], dtype=bool), 0),
                      fs=fs, fs_source=source, duration=duration, total_samples=total,
                      output_fs=60.0, ylabel='Pleth (monitor counts)', warnings=warnings,
                      pleth=pleth, pleth_valid=valid.astype(int), t_mon=tm+t[0])
    else:
        raise ValueError('Choose analysis version v1, v2 or v3.')
    if version == 'v3':
        metrics = analyze.analyze_file(path, start=start, end=end)
        for key in ('summary', 'ibi', 't_ibi', 'valid_ibi', 'hr', 'hr_smooth'):
            result[key] = metrics[key]
        result['warnings'] = list(dict.fromkeys(result['warnings'] + metrics['warnings']))
    result['metrics_source'] = 'v1' if version == 'v3' else version
    result['analysis_version'] = version
    result['spo2'] = estimate(path, start=start, end=end)
    return result


def write_pleth(result, path):
    pd.DataFrame(dict(time_s=result['t_mon'], sample_index=np.arange(len(result['t_mon'])),
                      pleth_raw=result['pleth'], valid=result['pleth_valid'])).to_csv(path, index=False)
