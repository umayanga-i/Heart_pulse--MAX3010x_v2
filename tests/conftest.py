import numpy as np
import pytest


@pytest.fixture
def csv_factory(tmp_path):
    def make(seconds=30, fs=200, header='', columns=True, offset=100000, constant=False):
        t = np.arange(int(seconds * fs)) / fs
        rng = np.random.default_rng(42)
        ir = np.full(len(t), offset) if constant else offset + 1000 * np.sin(2*np.pi*1.2*t) + rng.normal(0, 20, len(t))
        path = tmp_path / f'signal-{len(list(tmp_path.glob("*.csv")))}.csv'
        with path.open('w') as out:
            out.write(header)
            out.write('idx,host_time,ir\n' if columns else 'ir\n')
            for i, value in enumerate(ir):
                out.write(f'{i},{t[i]:.6f},{value}\n' if columns else f'{value}\n')
        return path
    return make
