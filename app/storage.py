"""SQLite metadata and atomic generations of derived files."""
from pathlib import Path
from contextlib import contextmanager
import json
import os
import shutil
import sqlite3
import uuid
import numpy as np
import matplotlib.pyplot as plt
from analyze import overview_figure, save_snapshots
from .analysis import run, write_pleth
from analyze_v3 import monitor_style_plot

OUTPUTS = ['analysis_overview.png', 'analysis_zoom_start.png', 'analysis_zoom_middle.png', 'analysis_zoom_end.png', 'result.json']


def clean(value):
    if isinstance(value, np.ndarray): return clean(value.tolist())
    if isinstance(value, dict): return {k:clean(v) for k,v in value.items()}
    if isinstance(value, (list, tuple)): return [clean(v) for v in value]
    if isinstance(value, (np.integer, np.bool_)): return value.item()
    if isinstance(value, (float, np.floating)): return float(value) if np.isfinite(value) else None
    return value


def display_indices(values, limit=8000):
    """Retain local extrema to avoid aliasing long waveform overviews."""
    if len(values) <= limit: return np.arange(len(values))
    width = int(np.ceil(len(values)/(limit//3)))
    selected = []
    for start in range(0,len(values),width):
        chunk = values[start:start+width]
        finite = np.flatnonzero(np.isfinite(chunk))
        if len(finite):
            selected.extend((start+int(finite[np.argmin(chunk[finite])]),
                             start+int(finite[np.argmax(chunk[finite])])))
        invalid = np.flatnonzero(~np.isfinite(chunk))
        if len(invalid): selected.append(start+int(invalid[0]))
    return np.unique([0,*selected,len(values)-1])


def display_result(result):
    """Bound chart transport only; analysis and the zoom data stay full resolution."""
    data = {k:v for k,v in result.items() if k not in ('ir','t_mon','pleth','pleth_valid')}
    indices = display_indices(result['ppg'])
    peak_step = max(1,int(np.ceil(len(result['peaks'])/8000)))
    peaks = result['peaks'][::peak_step]
    data['peak_t'] = result['t'][peaks]
    data['peak_ppg'] = result['ppg'][peaks]
    data['t'], data['ppg'] = result['t'][indices], result['ppg'][indices]
    data['peaks'] = []  # display markers use exact peak_t / peak_ppg, not remapped indices
    beat_step = max(1,int(np.ceil(len(result['ibi'])/8000)))
    for key in ('ibi','t_ibi','valid_ibi','hr','hr_smooth'):
        data[key] = result[key][::beat_step]
    data['display_decimation'] = max(1,int(np.ceil(len(result['t'])/8000)))
    data['analysis_start'] = float(result['t'][0])
    data['analysis_end'] = float(result['t'][-1])
    return clean(data)


class Storage:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = self.root/'recordings.sqlite3'
        with self.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS recordings (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL, source TEXT NOT NULL,
                device_id TEXT, subject_name TEXT, age INTEGER, gender TEXT, notes TEXT,
                fs REAL, duration REAL, total_samples INTEGER, mean_hr REAL, sdnn REAL, rmssd REAL,
                analysis_start REAL, analysis_end REAL, status TEXT, generation TEXT NOT NULL)''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(recordings)')}
            for column in ('height_cm','weight_kg'):
                if column not in columns:
                    db.execute(f'ALTER TABLE recordings ADD COLUMN {column} REAL')
            if 'analysis_version' not in columns:
                db.execute("ALTER TABLE recordings ADD COLUMN analysis_version TEXT NOT NULL DEFAULT 'v1'")
        # SQLite is the authority after a process interruption; repair canonical links.
        for row in self.list():
            self.point(row['id'], row['generation'])

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db: yield db
        finally:
            db.close()

    def list(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT * FROM recordings ORDER BY created_at DESC')]

    def get(self, rid):
        with self.connect() as db:
            row = db.execute('SELECT * FROM recordings WHERE id=?',(rid,)).fetchone()
            return dict(row) if row else None

    def point(self, rid, generation):
        folder = self.root/rid
        temporary = folder/('.current-'+uuid.uuid4().hex)
        temporary.symlink_to('generations/'+generation, target_is_directory=True)
        os.replace(temporary, folder/'current')
        for name in OUTPUTS:
            link = folder/name
            if not link.is_symlink(): link.symlink_to('current/'+name)

    def prepare(self, rid, start=None, end=None, version=None):
        folder = self.root/rid
        version = version or (self.get(rid) or {}).get('analysis_version', 'v3')
        result = run(folder/'original.csv', start=start, end=end, version=version)
        if result['duration'] < 5:
            raise ValueError('Recording is shorter than 5 seconds. Please record at least 5 seconds.')
        generation = uuid.uuid4().hex
        stage = folder/('stage-'+generation)
        stage.mkdir()
        try:
            view = dict(t=result['t'], y=result['ppg'], pk_t=result['t'][result['peaks']],
                        pk_y=result['ppg'][result['peaks']], ylabel=result['ylabel'])
            if version == 'v3':
                monitor_style_plot(result['t'], result['ppg'], 'recording start', stage/'analysis_overview.png')
            else:
                fig = overview_figure(*(result[k] for k in ('t','ppg','peaks','ibi','t_ibi','valid_ibi')),fs=result['output_fs'], view=view)
                try: fig.savefig(stage/'analysis_overview.png', dpi=150)
                finally: plt.close(fig)
            save_snapshots(result['t'],result['ppg'],result['peaks'],10,str(stage/'analysis'),view=view)
            if version != 'v1':
                write_pleth(result, stage/'monitor_style.csv')
            np.savez(stage/'signal.npz', t=result['t'], ppg=result['ppg'], peaks=result['peaks'])
            (stage/'result.json').write_text(json.dumps(display_result(result),allow_nan=False),encoding='utf-8')
            (folder/'generations').mkdir(exist_ok=True)
            stage.rename(folder/'generations'/generation)
            return generation, result
        except BaseException:
            plt.close('all')
            shutil.rmtree(stage,ignore_errors=True)
            raise

    def publish(self, rid, generation, result, metadata=None, start=None, end=None):
        summary = result['summary']
        values = dict(fs=result['fs'],duration=result['duration'],total_samples=result['total_samples'],
                      mean_hr=summary['mean_hr_bpm'],sdnn=summary['sdnn_ms'],rmssd=summary['rmssd_ms'],
                      analysis_start=start,analysis_end=end,status='ready',generation=generation,
                      analysis_version=result['analysis_version'])
        old = self.get(rid)
        try:
            self.point(rid,generation)
            with self.connect() as db:
                if metadata is not None:
                    values = dict(metadata, **values)
                    columns = ','.join(values)
                    db.execute(f'INSERT INTO recordings ({columns}) VALUES ({",".join("?" for _ in values)})',list(values.values()))
                else:
                    db.execute('UPDATE recordings SET '+','.join(k+'=?' for k in values)+' WHERE id=?', [*values.values(),rid])
        except BaseException:
            if old: self.point(rid,old['generation'])
            raise
        # Old derived generations are private implementation artifacts, never originals.
        for path in (self.root/rid/'generations').iterdir():
            if path.name != generation: shutil.rmtree(path,ignore_errors=True)

    def edit(self, rid, values):
        if values:
            with self.connect() as db:
                db.execute('UPDATE recordings SET '+','.join(k+'=?' for k in values)+' WHERE id=?',[*values.values(),rid])
        return self.get(rid)

    def result(self, row):
        return json.loads((self.root/row['id']/'generations'/row['generation']/'result.json').read_text())

    def delete(self, rid):
        # Caller holds the mutation lock. Remove DB reference before removing the folder.
        with self.connect() as db: db.execute('DELETE FROM recordings WHERE id=?',(rid,))
        shutil.rmtree(self.root/rid)
