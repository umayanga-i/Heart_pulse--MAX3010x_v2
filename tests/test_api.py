import io
import csv
import json
import zipfile
import pytest
from fastapi.testclient import TestClient
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return dict(data_dir=tmp_path/'data', app_password='test-password', esp_api_key='test-device-key', session_secret='s'*48, secure_cookie=False)


@pytest.fixture
def client(settings):
    with TestClient(create_app(**settings)) as c:
        yield c


def login(client):
    response = client.post('/api/login', json={'password':'test-password'}, headers={'X-Requested-With':'Pleth'})
    assert response.status_code == 200
    client.headers['X-Requested-With'] = 'Pleth'


def upload(client, path):
    response = client.post('/api/recordings', files={'file':('same.csv',path.read_bytes(),'text/csv')})
    # These regression cases exercise the original V1 waveform contract.
    if response.status_code == 201:
        rid = response.json()['id']
        assert client.post(f'/api/recordings/{rid}/reanalyze', json={'version':'v1'}).status_code == 200
    return response


def test_subject_measurements_and_full_export(client, settings, csv_factory):
    login(client)
    path = csv_factory()
    rid = upload(client, path).json()['id']
    url = f'/api/recordings/{rid}'
    details = {'subject_name':'Demo', 'height_cm':172.5, 'weight_kg':68.4, 'notes':'=SUM(1,2)'}
    assert client.patch(url,json=details).status_code == 200
    for key in ('height_cm','weight_kg'):
        for value in (0,-1,'NaN','Infinity',1001):
            assert client.patch(url,json={key:value}).status_code == 400
    response = client.get(url+'/download?type=all')
    assert response.status_code == 200
    assert response.headers['content-type'] == 'application/zip'
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.read('original.csv') == path.read_bytes()
        metadata = json.loads(archive.read('recording.json'))
        for key,value in details.items(): assert metadata[key] == value
        rows = list(csv.DictReader(io.StringIO(archive.read('recording.csv').decode())))
        assert rows[0]['height_cm'] == '172.5'
        assert rows[0]['notes'] == "'=SUM(1,2)"
        waveform = list(csv.DictReader(io.StringIO(archive.read('waveform.csv').decode())))
        assert len(waveform) == 6000
        assert any(row['is_peak'] == '1' for row in waveform)
        assert json.loads(archive.read('result.json'))['summary']
        assert archive.read('signal.npz').startswith(b'PK')
        for suffix in ('overview','zoom_start','zoom_middle','zoom_end'):
            assert archive.read(f'analysis_{suffix}.png').startswith(b'\x89PNG')
    with TestClient(create_app(**settings)) as restarted:
        assert restarted.get(url+'/download?type=all').status_code == 401
        login(restarted)
        saved = restarted.get(url).json()
        assert saved['height_cm'] == 172.5 and saved['weight_kg'] == 68.4
    assert client.patch(url,json={'height_cm':None,'weight_kg':None}).status_code == 200
    assert client.get(url).json()['height_cm'] is None


def test_measurements_migrate_existing_database(tmp_path):
    import sqlite3
    from app.storage import Storage
    with sqlite3.connect(tmp_path/'recordings.sqlite3') as db:
        db.execute('CREATE TABLE recordings (id TEXT, created_at TEXT)')
    storage = Storage(tmp_path)
    with storage.connect() as db:
        columns = {row['name'] for row in db.execute('PRAGMA table_info(recordings)')}
    assert {'height_cm','weight_kg'} <= columns
    Storage(tmp_path)  # Migration is safe to repeat.


def test_age_twelve_and_specific_validation_errors(client, csv_factory):
    login(client)
    rid = upload(client,csv_factory()).json()['id']
    url = f'/api/recordings/{rid}'
    form = dict(subject_name='',age=12,height_cm=None,weight_kg=None,gender='unspecified',notes='')
    for age in (12,'12',' 12 '):
        response = client.patch(url,json={**form,'age':age})
        assert response.status_code == 200, response.text
        assert response.json()['age'] == 12
    for age in (12.5,'12.5',True,121,-1):
        response = client.patch(url,json={'age':age})
        assert response.status_code == 400
        assert response.json()['detail'].startswith('Age:')
    response = client.patch(url,json={**form,'weight_kg':0})
    assert response.status_code == 400
    assert 'Weight (kg):' in response.json()['detail']
    assert 'Age:' not in response.json()['detail']
    assert client.get(url).json()['age'] == 12


def test_browser_lifecycle(client, settings, csv_factory):
    assert client.get('/healthz').json() == {'status':'ok'}
    assert client.get('/api/recordings').status_code == 401
    login(client)
    path = csv_factory()
    one = upload(client, path)
    assert one.status_code == 201, one.text
    rid = one.json()['id']
    second = upload(client, path).json()['id']
    assert rid != second
    assert len(client.get('/api/recordings').json()) == 2
    detail = client.get(f'/api/recordings/{rid}').json()
    assert detail['source'] == 'web'
    assert 70 <= detail['analysis']['summary']['mean_hr_bpm'] <= 74
    response = client.patch(f'/api/recordings/{rid}', json={'name':'Renamed', 'subject_name':'Demo', 'age':25, 'gender':'male', 'notes':'Synthetic'})
    assert response.status_code == 200
    assert response.json()['name'] == 'Renamed'
    assert client.patch(f'/api/recordings/{rid}',json={'age':200}).status_code == 400
    response = client.post(f'/api/recordings/{rid}/reanalyze', json={'start':10,'end':20})
    assert response.status_code == 200, response.text
    data = client.get(f'/api/recordings/{rid}').json()
    assert data['duration'] == 30
    assert data['analysis']['t'][0] == 10
    overview = client.get(f'/api/recordings/{rid}/download?type=analysis_overview').content
    assert overview.startswith(b'\x89PNG')
    archive = client.get(f'/api/recordings/{rid}/download?type=analysis_zoom_zip')
    assert len(zipfile.ZipFile(io.BytesIO(archive.content)).namelist()) == 3
    assert client.get(f'/api/recordings/{rid}/download?type=original').content == path.read_bytes()
    before = client.get(f'/api/recordings/{rid}').json()
    assert client.post(f'/api/recordings/{rid}/reanalyze',json={'start':99,'end':100}).status_code == 400
    assert client.get(f'/api/recordings/{rid}').json() == before
    assert client.get(f'/api/recordings/{rid}/download?type=analysis_overview').content == overview
    with TestClient(create_app(**settings)) as restarted:
        login(restarted)
        assert len(restarted.get('/api/recordings').json()) == 2
        assert restarted.get(f'/api/recordings/{rid}').json()['notes'] == 'Synthetic'
    assert client.delete(f'/api/recordings/{rid}').status_code == 204
    assert client.get(f'/api/recordings/{rid}').status_code == 404
    assert client.get(f'/api/recordings/{second}').status_code == 200
    assert not (settings['data_dir']/rid).exists()


def test_esp_auth_and_upload(client, csv_factory):
    path = csv_factory()
    assert client.post('/api/esp/upload',content=path.read_bytes()).status_code == 401
    assert client.post('/api/esp/upload',content=b'',headers={'X-API-Key':'wrong'}).status_code == 401
    response = client.post('/api/esp/upload',content=path.read_bytes(),headers={'X-API-Key':'test-device-key','X-Device-Id':'demo','X-Age':'25','X-Gender':'male'})
    assert response.status_code == 201, response.text
    login(client)
    detail = client.get('/api/recordings/'+response.json()['id']).json()
    assert detail['source'] == 'esp'
    assert detail['name'].startswith('ESP_demo_')
    assert detail['age'] == 25


def test_esp_filename_is_portal_name(client, csv_factory):
    response = client.post('/api/esp/upload', content=csv_factory().read_bytes(), headers={
        'X-API-Key':'test-device-key', 'X-Device-Id':'demo', 'X-Filename':'r0025.csv',
    })
    assert response.status_code == 201, response.text
    login(client)
    assert client.get('/api/recordings').json()[0]['name'] == 'r0025'
    assert client.get('/api/recordings/'+response.json()['id']).json()['name'] == 'r0025'


def test_validation_and_bounds(client, csv_factory):
    login(client)
    assert upload(client,csv_factory(seconds=2)).status_code == 400
    assert client.post('/api/recordings',files={'file':('bad.csv',b'nope\nhello','text/csv')}).status_code == 400
    assert client.post('/api/recordings',files={'file':('bad.txt',b'ir\n1','text/plain')}).status_code == 400
    assert client.post('/api/esp/upload',content=b'x'*(10*1024*1024+1),headers={'X-API-Key':'test-device-key'}).status_code == 413
    assert client.get('/api/recordings/not-a-uuid').status_code == 400
    # A five-second recording with few beats is retained with null estimates.
    r = upload(client,csv_factory(seconds=6,constant=True))
    assert r.status_code == 201
    assert client.get('/api/recordings/'+r.json()['id']).json()['analysis']['summary']['mean_hr_bpm'] is None


def test_login_limit_and_csrf(client):
    for _ in range(5):
        assert client.post('/api/login',json={'password':'wrong'},headers={'X-Requested-With':'Pleth'}).status_code == 401
    assert client.post('/api/login',json={'password':'test-password'},headers={'X-Requested-With':'Pleth'}).status_code == 429


def test_csrf_and_cookie(client):
    assert client.post('/api/login',json={'password':'test-password'}).status_code == 403
    login(client)
    cookie = client.cookies.get('pleth_session')
    assert cookie
    client.headers.pop('X-Requested-With')
    assert client.post('/api/logout').status_code == 403
    client.headers['X-Requested-With']='Pleth'
    assert client.post('/api/logout').status_code == 200
    assert client.get('/api/recordings').status_code == 401


def test_esp_rate_limit(client):
    for _ in range(5):
        assert client.post('/api/esp/upload',headers={'X-API-Key':'bad'}).status_code == 401
    assert client.post('/api/esp/upload',headers={'X-API-Key':'test-device-key'}).status_code == 429


def test_partial_analysis_failure_keeps_previous(client, csv_factory, monkeypatch):
    login(client)
    path=csv_factory()
    rid=upload(client,path).json()['id']
    prior=client.get(f'/api/recordings/{rid}').json()
    png=client.get(f'/api/recordings/{rid}/download?type=analysis_overview').content
    import app.storage as module
    def fail(*args,**kwargs): raise ValueError('Synthetic plot failure')
    monkeypatch.setattr(module,'save_snapshots',fail)
    assert client.post(f'/api/recordings/{rid}/reanalyze',json={'start':5,'end':20}).status_code==400
    assert client.get(f'/api/recordings/{rid}').json()==prior
    assert client.get(f'/api/recordings/{rid}/download?type=analysis_overview').content==png
    assert client.get(f'/api/recordings/{rid}/download?type=original').content==path.read_bytes()


def test_chunked_oversize(client):
    def chunks():
        for _ in range(11): yield b'x'*(1024*1024)
    response=client.post('/api/esp/upload',content=chunks(),headers={'X-API-Key':'test-device-key'})
    assert response.status_code==413


def test_zoom_exact_and_bounded(client,csv_factory):
    login(client)
    rid=upload(client,csv_factory()).json()['id']
    data=client.get(f'/api/recordings/{rid}/signal?start=10&window=10').json()
    assert data['t'][0]==10
    assert len(data['t'])==2000
    assert all(10<=v<20 for v in data['peak_t'])
    assert client.get(f'/api/recordings/{rid}/signal?window=-1').status_code==400


def test_bad_session_and_cross_origin(client):
    client.cookies.set('pleth_session','malformed.notasignature')
    assert client.get('/api/recordings').status_code==401
    assert client.post('/api/login',json={'password':'test-password'},headers={'X-Requested-With':'Pleth','Origin':'https://evil.example'}).status_code==403


def test_analysis_serialized_and_queue_bounded(client,csv_factory,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    login(client)
    path=csv_factory()
    storage=client.app.state.storage
    def upload(client, path):
        return client.post('/api/recordings', files={'file':('same.csv',path.read_bytes(),'text/csv')})
    original=storage.prepare
    release=threading.Event()
    started=threading.Event()
    mutex=threading.Lock()
    counts={'active':0,'maximum':0}
    def prepare(*args,**kwargs):
        with mutex:
            counts['active']+=1
            counts['maximum']=max(counts['maximum'],counts['active'])
        started.set()
        assert release.wait(10)
        try:return original(*args,**kwargs)
        finally:
            with mutex:counts['active']-=1
    monkeypatch.setattr(storage,'prepare',prepare)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first=pool.submit(upload,client,path)
        assert started.wait(10)
        second=pool.submit(upload,client,path)
        third=pool.submit(upload,client,path)
        # One queued request and one rejection must complete before analysis is released.
        import time
        deadline=time.monotonic()+10
        while not (second.done() or third.done()) and time.monotonic()<deadline:time.sleep(.01)
        rejected=second if second.done() else third
        try:assert rejected.result(timeout=1).status_code==503
        finally:release.set()
        assert first.result(timeout=30).status_code==201
        other=third if rejected is second else second
        assert other.result(timeout=30).status_code==201
    assert counts['maximum']==1
