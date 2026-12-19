import numpy as np
import pytest
from analyze import analyze_file


def test_sine(csv_factory):
    result = analyze_file(csv_factory())
    assert 70 <= result['summary']['mean_hr_bpm'] <= 74
    assert result['total_samples'] == 6000
    assert result['duration'] == 30


def test_ir_only(csv_factory):
    result = analyze_file(csv_factory(columns=False))
    assert result['fs'] == 200
    assert result['fs_source'] == 'default'
    assert result['summary']['beats'] > 5


def test_few_beats(csv_factory):
    result = analyze_file(csv_factory(seconds=2, columns=False))
    assert result['warnings']
    for key in ('mean_hr_bpm', 'sdnn_ms', 'rmssd_ms'):
        assert result['summary'][key] is None


@pytest.mark.parametrize('header,columns,forced,rate,source', [
    ('# fs_measured=180 fs_nominal=190\n', True, 210, 210, 'forced'),
    ('# fs_measured=180 fs_nominal=190\n', True, None, 180, 'measured'),
    ('# fs_nominal=190\n', True, None, 200, 'host_time'),
    ('# fs_nominal=190\n', False, None, 190, 'nominal'),
    ('', False, None, 200, 'default'),
])
def test_rate_precedence(csv_factory, header, columns, forced, rate, source):
    result = analyze_file(csv_factory(header=header, columns=columns), fs=forced)
    assert result['fs'] == pytest.approx(rate)
    assert result['fs_source'] == source


def test_bad_host_falls_back(tmp_path):
    path = tmp_path / 'bad-clock.csv'
    path.write_text('# fs_nominal=150\nhost_time,ir\n' + '\n'.join(f'0,{100000+i%100}' for i in range(1000)))
    result = analyze_file(path)
    assert result['fs'] == 150
    assert result['fs_source'] == 'nominal'


def test_slice_clock(csv_factory):
    result = analyze_file(csv_factory(), start=10, end=20)
    assert result['t'][0] == 10
    assert result['duration'] == 30
    np.testing.assert_array_equal(result['t_ibi'], result['t'][result['peaks'][1:]])


@pytest.mark.parametrize('offset', [100000, 262143])
def test_constant(csv_factory, offset):
    result = analyze_file(csv_factory(constant=True, offset=offset))
    assert np.isfinite(result['ppg']).all()
    assert (result['ppg'] == 0).all()
    assert result['summary']['mean_hr_bpm'] is None
    assert any('constant' in w.lower() for w in result['warnings'])


@pytest.mark.parametrize('offset,warning', [(1000, 'low IR'), (263500, 'saturated')])
def test_thresholds(csv_factory, offset, warning):
    assert any(warning in w for w in analyze_file(csv_factory(offset=offset))['warnings'])


def test_validation(tmp_path, csv_factory):
    path = tmp_path / 'bad.csv'
    path.write_text('foo\nhello\n')
    with pytest.raises(ValueError, match='ir'):
        analyze_file(path)
    with pytest.raises(ValueError):
        analyze_file(csv_factory(), start=100)


def test_research_math_matches_preserved_original(csv_factory):
    """Regression against the supplied research process, not a second implementation."""
    import runpy
    from pathlib import Path
    import pandas as pd
    original=runpy.run_path(str(Path(__file__).resolve().parents[1]/'docs/design/analyze.original.py'))
    path=csv_factory()
    ir=pd.read_csv(path)['ir'].to_numpy()
    expected=original['process'](ir)
    actual=analyze_file(path,fs=200)
    for key,value in zip(('ppg','peaks','ibi','t_ibi','valid_ibi'),expected):
        np.testing.assert_allclose(actual[key],value,rtol=1e-12,atol=1e-12)
