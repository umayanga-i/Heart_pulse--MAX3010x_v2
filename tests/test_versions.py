import io
import json
import zipfile
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from app.main import create_app
from app.analysis import run
from analyze_v3 import convert_pleth


def test_switch_versions_and_exports(tmp_path, csv_factory):
    path = csv_factory()
    settings = dict(data_dir=tmp_path/'data', app_password='test', esp_api_key='device',
                    session_secret='s'*48, secure_cookie=False)
    with TestClient(create_app(**settings)) as client:
        client.headers['X-Requested-With'] = 'Pleth'
        assert client.post('/api/login', json={'password':'test'}).status_code == 200
        rid = client.post('/api/recordings', files={'file':('signal.csv',path.read_bytes())}).json()['id']
        url = '/api/recordings/'+rid
        assert client.get(url).json()['analysis_version'] == 'v3'
        for version in ('v2','v3','v1'):
            response = client.post(url+'/reanalyze',json={'version':version,'start':5,'end':25})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result['analysis_version'] == result['analysis']['analysis_version'] == version
            expected = run(path,5,25,version)
            signal = client.get(url+'/signal?start=5&window=21').json()
            np.testing.assert_allclose(signal['t'],expected['t'])
            np.testing.assert_allclose(np.array(signal['ppg'],dtype=float),expected['ppg'],equal_nan=True)
            if version == 'v3':
                assert result['analysis']['summary'] == run(path,5,25,'v1')['summary']
                assert result['analysis']['metrics_source'] == 'v1'
                assert not signal['peak_t']
            with zipfile.ZipFile(io.BytesIO(client.get(url+'/download?type=all').content)) as archive:
                assert json.loads(archive.read('recording.json'))['analysis_version'] == version
                assert archive.read('original.csv') == path.read_bytes()
                if version != 'v1':
                    table = pd.read_csv(io.BytesIO(archive.read('monitor_style.csv')))
                    np.testing.assert_array_equal(table.pleth_raw,expected['pleth'])
            # Range-only requests retain the current version.
            assert client.post(url+'/reanalyze',json={'start':6,'end':24}).json()['analysis_version'] == version
        before = client.get(url).json()
        assert client.post(url+'/reanalyze',json={'version':'v4'}).status_code == 400
        assert client.post(url+'/reanalyze',json={'version':'v3','start':999}).status_code == 400
        assert client.get(url).json() == before


@pytest.mark.parametrize('constant', [False,True])
def test_v3_attachment_conversion(csv_factory, constant):
    path = csv_factory(constant=constant)
    ir = pd.read_csv(path).ir.to_numpy()
    result = run(path,version='v3')
    t,pleth,valid = convert_pleth(ir,200)
    np.testing.assert_array_equal(result['pleth'],pleth)
    np.testing.assert_allclose(result['t'],t)
    np.testing.assert_allclose(result['ppg'],np.where(valid,pleth,np.nan),equal_nan=True)
    if constant:
        assert not valid.any()


def test_decimation_preserves_valid_extrema_and_blanks():
    from app.storage import display_indices
    values = np.tile([np.nan, 10., 250., 90.], 5000)
    displayed = values[display_indices(values)]
    assert len(displayed) <= 8000
    assert np.nanmin(displayed) == 10
    assert np.nanmax(displayed) == 250
    assert np.isnan(displayed).any()
