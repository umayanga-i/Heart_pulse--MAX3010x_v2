import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt
from app.spo2 import estimate
from app.analysis import run


def recording(tmp_path):
    fs=100
    t=np.arange(2000)/fs
    df=pd.DataFrame(dict(host_time=t,red=80000+400*np.sin(2*np.pi*1.2*t),ir=100000+1000*np.sin(2*np.pi*1.2*t)))
    path=tmp_path/'paired.csv'
    df.to_csv(path,index=False)
    return path,df


def test_matches_supplied_algorithm(tmp_path):
    path,d=recording(tmp_path)
    fs=1/np.median(np.diff(d.host_time))
    b,a=butter(2,[0.5/(fs/2),5/(fs/2)],btype='band')
    acr=filtfilt(b,a,d.red.values);aci=filtfilt(b,a,d.ir.values)
    ratios=[];times=[]
    for s in range(0,len(d)-int(5*fs),int(fs)):
        sl=slice(s,s+int(5*fs))
        ratios.append((np.std(acr[sl])/np.mean(d.red.values[sl]))/(np.std(aci[sl])/np.mean(d.ir.values[sl])))
        times.append(d.host_time.values[s]+2.5)
    ratios=np.array(ratios)
    actual=estimate(path)
    assert actual['status']=='ready'
    np.testing.assert_allclose(actual['ratio'],ratios,rtol=1e-6)
    np.testing.assert_allclose(actual['t'],times)
    np.testing.assert_allclose(actual['linear'],110-25*ratios,rtol=1e-6)
    np.testing.assert_allclose(actual['quadratic'],-45.060*ratios**2+30.354*ratios+94.845,rtol=1e-6)
    for version in ('v1','v2','v3'):
        result=run(path,5,15,version)['spo2']
        assert result['status']=='ready'
        assert min(result['t'])>=7.5 and max(result['t'])<=12.5


def test_missing_and_unusable_data(tmp_path):
    path,d=recording(tmp_path)
    d.drop(columns='red').to_csv(path,index=False)
    assert estimate(path)['status']=='unavailable'
    for column,value in [('red',80000),('ir',0),('red',262143),('red','bad'),('host_time',1)]:
        bad=d.copy();bad[column]=value;bad.to_csv(path,index=False)
        assert estimate(path)['status']=='unavailable'
    d.to_csv(path,index=False)
    assert estimate(path,0,4)['status']=='unavailable'


def test_epoch_clock_and_gap(tmp_path):
    path,d=recording(tmp_path)
    d.host_time+=1700000000
    d.loc[1000:,'host_time']+=2
    d.to_csv(path,index=False)
    result=estimate(path)
    assert result['status']=='ready'
    assert max(result['t'])<30
    assert result['rejected_windows']>0
