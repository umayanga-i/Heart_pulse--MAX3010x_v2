"""Real HTTP smoke checks; optional installed-Chrome UI checks. Synthetic data only."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import numpy as np
import httpx

ROOT=Path(__file__).resolve().parent.parent


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--browser',action='store_true')
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pleth-check-') as temporary:
        temp=Path(temporary)
        t=np.arange(6000)/200
        csv=temp/'demo.csv'
        csv.write_text('# fs_measured=200\nir\n'+'\n'.join(map(str,100000+1000*np.sin(2*np.pi*1.2*t))))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        base=f'http://127.0.0.1:{port}'
        env=dict(os.environ,APP_PASSWORD='smoke-browser-password',ESP_API_KEY='smoke-device-key',SESSION_SECRET='smoke-signing-secret-'+'x'*40,COOKIE_SECURE='false',DATA_DIR=str(temp/'data'),MPLCONFIGDIR=str(temp/'mpl'),OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
        with (temp/'server.log').open('w') as log:
            server=subprocess.Popen([sys.executable,'-m','uvicorn','app.main:create_app','--factory','--host','127.0.0.1','--port',str(port),'--no-access-log'],cwd=ROOT,env=env,stdout=log,stderr=log)
            try:
                with httpx.Client(base_url=base,timeout=60,headers={'X-Requested-With':'Pleth'}) as client:
                    for _ in range(100):
                        try:
                            if client.get('/healthz').status_code==200:break
                        except httpx.ConnectError:pass
                        if server.poll() is not None:raise RuntimeError((temp/'server.log').read_text())
                        time.sleep(.1)
                    else:raise RuntimeError('Server not ready')
                    assert client.get('/').status_code==200
                    assert client.get('/api/recordings').status_code==401
                    assert client.post('/api/login',json={'password':env['APP_PASSWORD']}).status_code==200
                    r=client.post('/api/recordings',files={'file':('demo.csv',csv.read_bytes(),'text/csv')})
                    assert r.status_code==201,r.text
                    web_id=r.json()['id']
                    # Exercise the exact raw-device curl upload path, with throwaway credentials.
                    result=subprocess.run(['curl','--fail-with-body','--silent','--show-error','-X','POST','-H','X-API-Key: '+env['ESP_API_KEY'],'-H','X-Age: 25','-H','X-Gender: male','--data-binary','@'+str(csv),base+'/api/esp/upload'],check=True,capture_output=True,text=True)
                    esp_id=json.loads(result.stdout)['id']
                    assert len(client.get('/api/recordings').json())==2
                    assert client.patch('/api/recordings/'+web_id,json={'name':'Synthetic resting session','subject_name':'Demo subject','age':25,'gender':'other','notes':'Fictional test recording.'}).status_code==200
                    assert client.post(f'/api/recordings/{web_id}/reanalyze',json={'start':5,'end':25}).status_code==200
                    detail=client.get('/api/recordings/'+web_id).json()
                    assert detail['analysis']['t'][0]==5
                    assert 70<=detail['analysis']['summary']['mean_hr_bpm']<=74
                    for kind in ('original','analysis_overview','analysis_zoom_zip'):
                        assert client.get(f'/api/recordings/{web_id}/download?type={kind}').status_code==200
                    print('HTTP PASS: health, browser upload, curl ESP upload, list, metadata/rename, reanalysis, three downloads.')
                    if args.browser:browser_checks(base,csv,client,web_id,esp_id)
                    for rid in [r['id'] for r in client.get('/api/recordings').json()]:
                        assert client.delete('/api/recordings/'+rid).status_code==204
                    assert client.get('/api/recordings').json()==[]
                    print('HTTP PASS: deleted only the synthetic fixtures in the temporary data directory.')
            finally:
                server.terminate()
                try:server.wait(timeout=10)
                except subprocess.TimeoutExpired:server.kill();server.wait()


def browser_checks(base,csv,client,web_id,esp_id):
    from playwright.sync_api import sync_playwright, expect
    screenshots=ROOT/'docs'/'verification'
    screenshots.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1440,'height':1050},device_scale_factor=1)
        page=context.new_page()
        errors=[];external=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('request',lambda request:external.append(request.url) if not request.url.startswith((base,'data:','blob:')) else None)
        page.goto(base)
        page.locator('#password').fill('smoke-browser-password')
        page.locator('#login-form button').click()
        expect(page.locator('#viewer')).to_be_visible()
        page.wait_for_function("document.querySelector('#overview').data?.length===6")
        # A real browser multipart upload, including XHR processing progress handling.
        page.locator('#file').set_input_files(str(csv))
        expect(page.locator('#upload-state')).to_be_hidden(timeout=60000)
        expect(page.locator('#count')).to_have_text('3',timeout=60000)
        page.wait_for_function("document.querySelector('#zoom').data?.length===2")
        page.evaluate("theme('light')")
        page.screenshot(path=str(screenshots/'desktop-light.png'),full_page=True)
        page.locator('#theme').click()
        page.screenshot(path=str(screenshots/'desktop-dark.png'),full_page=True)
        # Typed metadata survives a poll; an ESP upload appears within the poll interval.
        field=page.locator('[name=notes]');field.fill('Unsaved draft survives refresh')
        r=client.post('/api/esp/upload',content=csv.read_bytes(),headers={'X-API-Key':'smoke-device-key','X-Device-Id':'demo-poll'})
        assert r.status_code==201
        expect(page.locator('#count')).to_have_text('4',timeout=15000)
        expect(field).to_have_value('Unsaved draft survives refresh')
        # Delay A at the browser boundary, select B immediately, then release A.
        def delayed(route):
            time.sleep(.5)
            try:route.continue_()
            except Exception:pass
        page.route('**/api/recordings/'+web_id,delayed)
        page.evaluate('(ids)=>{selectRecording(ids[0]);selectRecording(ids[1]);}',[web_id,esp_id])
        expect(page.locator('#source')).to_have_text('ESP')
        page.wait_for_timeout(800)
        assert page.evaluate('state.selected')==esp_id
        assert page.evaluate('state.detail.id')==esp_id
        page.unroute('**/api/recordings/'+web_id,delayed)
        # Bad range keeps the readable chart.
        page.locator('#range-form [name=start]').fill('999')
        page.locator('#range-form [name=end]').fill('1000')
        page.locator('#range-form button[type=submit]').click()
        expect(page.locator('#range-status')).to_contain_text('Previous analysis',timeout=60000)
        assert page.locator('#overview .main-svg').count()>0
        # Mobile drawer, close, and responsive content without horizontal page overflow.
        page.set_viewport_size({'width':390,'height':844})
        page.locator('#drawer-open').click()
        expect(page.locator('#sidebar')).to_be_in_viewport()
        page.wait_for_timeout(300)
        page.screenshot(path=str(screenshots/'mobile-drawer-dark.png'),full_page=False)
        page.locator('#drawer-close').click()
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        page.locator('#theme').click()
        page.evaluate('window.scrollTo(0,0)')
        page.wait_for_timeout(350)
        page.screenshot(path=str(screenshots/'mobile-light.png'),full_page=True)
        page.locator('#file').set_input_files({'name':'bad.csv','mimeType':'text/csv','buffer':b'missing\n0\n'})
        expect(page.locator('#upload-error')).to_contain_text('numeric ir',timeout=60000)
        expect(page.locator('#viewer')).to_be_visible()
        page.locator('#logout').click()
        expect(page.locator('#login-dialog')).to_be_visible()
        assert page.evaluate('state.rows.length')==0
        assert page.evaluate('document.querySelector("#overview").data===undefined')
        assert not errors,errors
        assert not external,external
        print('BROWSER PASS: login, multipart upload, desktop/mobile, both themes, drawer, ESP polling, draft preservation, A/B selection race, failed range, invalid CSV error, logout clears chart data, no external requests, no JS errors.')
        context.close();browser.close()


if __name__=='__main__':main()
