"""Pleth private web and device upload service (one uvicorn worker)."""
import asyncio
from datetime import datetime, timezone
import io
import csv
import json
import os
from pathlib import Path
import re
import shutil
import uuid
import zipfile
from typing import Literal

import numpy as np
from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError, ConfigDict, field_validator
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from .auth import Auth
from .storage import Storage, clean, display_indices

LIMIT = 10 * 1024 * 1024
ROOT = Path(__file__).resolve().parent.parent
UUID4 = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')


class Details(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str | None = Field(default=None, min_length=1, max_length=160)
    subject_name: str | None = Field(default=None, max_length=160)
    age: int | None = Field(default=None, ge=0, le=120, strict=True)
    height_cm: float | None = Field(default=None, gt=0, le=300, allow_inf_nan=False)
    weight_kg: float | None = Field(default=None, gt=0, le=1000, allow_inf_nan=False)
    gender: str = 'unspecified'
    notes: str | None = Field(default=None, max_length=5000)

    @field_validator('age', mode='before')
    @classmethod
    def age_value(cls, v):
        # Form clients may send integer ages as text; never truncate decimals.
        if isinstance(v,str):
            v = v.strip()
            if not v: return None
            if re.fullmatch(r'[0-9]+',v): return int(v)
        return v

    @field_validator('name','subject_name','notes')
    @classmethod
    def trim(cls, v):
        if v is not None and not v.strip():
            if v == '': return v
            raise ValueError('Text must not be blank.')
        return v.strip() if v is not None else None

    @field_validator('gender')
    @classmethod
    def gender_value(cls, v):
        if v not in ('male','female','other','unspecified'):
            raise ValueError('Choose male, female, other or unspecified.')
        return v


class Range(BaseModel):
    version: Literal['v1', 'v2', 'v3'] | None = None
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, ge=0)


class BodyTooLarge(Exception): pass


class BoundsMiddleware:
    """Enforce length even for chunked requests; admit at most two expensive jobs."""
    def __init__(self, app):
        self.app = app
        self.jobs = 0

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope,receive,send)
        path, method = scope['path'], scope['method']
        job = method == 'POST' and (path in ('/api/recordings','/api/esp/upload') or path.endswith('/reanalyze'))
        maximum = LIMIT + 65536 if path == '/api/recordings' else LIMIT if path == '/api/esp/upload' else 32768
        headers = dict(scope.get('headers',[]))
        try: length = int(headers.get(b'content-length', b'0'))
        except ValueError: length = maximum+1
        if length > maximum:
            return await JSONResponse({'detail':'Upload exceeds the 10 MB limit.'},status_code=413)(scope,receive,send)
        if job and self.jobs >= 2:
            return await JSONResponse({'detail':'Analysis queue is full. Please retry shortly.'},status_code=503,headers={'Retry-After':'5'})(scope,receive,send)
        if job: self.jobs += 1
        count = 0
        async def bounded():
            nonlocal count
            message = await receive()
            count += len(message.get('body',b''))
            if count > maximum: raise BodyTooLarge()
            return message
        try:
            await self.app(scope,bounded,send)
        finally:
            if job: self.jobs -= 1


def create_app(data_dir=None, app_password=None, esp_api_key=None, session_secret=None, secure_cookie=None):
    auth = Auth(app_password or os.getenv('APP_PASSWORD',''),esp_api_key or os.getenv('ESP_API_KEY',''),session_secret or os.getenv('SESSION_SECRET',''))
    storage = Storage(data_dir or os.getenv('DATA_DIR', str(ROOT/'data')))
    secure = secure_cookie if secure_cookie is not None else os.getenv('COOKIE_SECURE','true').lower() == 'true'
    # Single process only. Every Matplotlib operation runs under analysis_lock.
    analysis_lock = asyncio.Lock()
    state_lock = asyncio.Lock()
    app = FastAPI(title='Pleth',docs_url=None,redoc_url=None,openapi_url=None)
    app.add_middleware(BoundsMiddleware)
    app.state.storage = storage

    @app.exception_handler(BodyTooLarge)
    async def too_large(request, exc):
        return JSONResponse({'detail':'Upload exceeds the 10 MB limit.'},status_code=413)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({'detail':'Invalid request parameters.'},status_code=400)

    @app.middleware('http')
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers['X-Content-Type-Options']='nosniff'
        response.headers['Referrer-Policy']='no-referrer'
        response.headers['X-Frame-Options']='DENY'
        response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        response.headers['Cache-Control']='no-store'
        return response

    def csrf(request):
        if request.headers.get('X-Requested-With') != 'Pleth':
            raise HTTPException(403,'Missing browser request protection header.')
        origin = request.headers.get('origin')
        if origin and origin.rstrip('/') != str(request.base_url).rstrip('/'):
            raise HTTPException(403,'Cross-origin request rejected.')

    async def browser(request: Request):
        if not auth.verify(request.cookies.get('pleth_session','')):
            raise HTTPException(401,'Please sign in.')
        if request.method not in ('GET','HEAD'): csrf(request)

    async def device(request: Request):
        auth.credential('esp',request.client.host if request.client else 'unknown',request.headers.get('X-API-Key'))

    def recording(rid):
        if not UUID4.fullmatch(rid): raise HTTPException(400,'Invalid recording ID.')
        row = storage.get(rid)
        if not row: raise HTTPException(404,'Recording not found.')
        return row

    def public(row):
        return {k:v for k,v in row.items() if k != 'generation'}

    async def details_body(request, model):
        try: return model.model_validate(await request.json())
        except ValidationError as exc:
            labels = {'age':'Age','height_cm':'Height (cm)','weight_kg':'Weight (kg)',
                      'subject_name':'Subject name','gender':'Gender','notes':'Notes',
                      'name':'Recording name','start':'Analysis start','end':'Analysis end'}
            errors = []
            for error in exc.errors():
                field = str(error['loc'][0]) if error['loc'] else 'Details'
                label = labels.get(field,field)
                message = 'must be a whole number from 0 to 120' if field == 'age' else error['msg']
                errors.append(f'{label}: {message}.')
            raise HTTPException(400,' '.join(errors))
        except (ValueError,TypeError):
            raise HTTPException(400,'Invalid details. Send a JSON object with the subject fields.')

    async def do_analysis(rid, start=None, end=None, metadata=None, version=None):
        # Cancellation must not release the lock while a worker still uses Matplotlib.
        async with analysis_lock:
            async with state_lock:
                if metadata is None: recording(rid)
            try:
                generation, result = await run_in_threadpool(storage.prepare,rid,start,end,version)
                async with state_lock:
                    await run_in_threadpool(storage.publish,rid,generation,result,metadata,start,end)
            except (ValueError,UnicodeError) as exc:
                raise HTTPException(400,str(exc))
            return public(storage.get(rid))

    async def save_upload(body, metadata):
        rid = str(uuid.uuid4())
        folder = storage.root/rid
        folder.mkdir(exist_ok=False)
        try:
            (folder/'original.csv').write_bytes(body)
            metadata.update(id=rid,created_at=datetime.now(timezone.utc).isoformat())
            await do_analysis(rid,metadata=metadata)
        except BaseException:
            if not storage.get(rid): shutil.rmtree(folder,ignore_errors=True)
            raise
        return {'id':rid}

    @app.get('/healthz')
    async def health(): return {'status':'ok'}

    @app.post('/api/login')
    async def login(request: Request):
        csrf(request)
        try:
            body = await request.json()
            password = body.get('password','')
        except (ValueError,AttributeError):
            raise HTTPException(400,'Enter a password.')
        auth.credential('login',request.client.host if request.client else 'unknown',password)
        response = JSONResponse({'ok':True})
        response.set_cookie('pleth_session',auth.cookie(),max_age=43200,httponly=True,secure=secure,samesite='strict')
        return response

    @app.post('/api/logout',dependencies=[Depends(browser)])
    async def logout():
        response = JSONResponse({'ok':True})
        response.delete_cookie('pleth_session',secure=secure,httponly=True,samesite='strict')
        return response

    @app.get('/api/recordings',dependencies=[Depends(browser)])
    async def listing():
        async with state_lock: return [public(row) for row in storage.list()]

    @app.post('/api/recordings',dependencies=[Depends(browser)],status_code=201)
    async def upload(request: Request):
        try:
            async with request.form(max_files=1,max_fields=8,max_part_size=8192) as form:
                file = form.get('file')
                if not isinstance(file,UploadFile) or not (file.filename or '').lower().endswith('.csv'):
                    raise HTTPException(400,'Choose a .csv file with a numeric ir column.')
                body = await file.read(LIMIT+1)
                if len(body)>LIMIT: raise HTTPException(413,'Upload exceeds the 10 MB limit.')
                values = {key:form[key] for key in ('name','subject_name','age','height_cm','weight_kg','gender','notes') if key in form}
                for key in ('height_cm','weight_kg'):
                    if values.get(key) == '': values[key] = None
                if 'age' in values:
                    try: values['age'] = int(values['age']) if values['age'] != '' else None
                    except (ValueError,TypeError): raise HTTPException(400,'Age must be an integer from 0 to 120.')
                try: metadata = Details.model_validate(values).model_dump()
                except ValidationError: raise HTTPException(400,'Invalid recording details; check age, height, weight, gender and text lengths.')
                metadata['name'] = metadata['name'] or Path(file.filename.replace('\\','/')).stem[:160] or 'Recording'
        except BodyTooLarge: raise
        metadata.update(source='web',device_id=None)
        return await save_upload(body,metadata)

    @app.post('/api/esp/upload',dependencies=[Depends(device)],status_code=201)
    async def esp_upload(request: Request):
        content = bytearray()
        async for chunk in request.stream():
            if len(content)+len(chunk)>LIMIT: raise HTTPException(413,'Upload exceeds the 10 MB limit.')
            content.extend(chunk)
        filename = request.headers.get('X-Filename')
        if filename is not None and not filename.lower().endswith('.csv'):
            raise HTTPException(400,'X-Filename must end in .csv.')
        device_id = request.headers.get('X-Device-Id','device')
        if len(device_id)>100: raise HTTPException(400,'Device ID is too long.')
        values = dict(subject_name=request.headers.get('X-Subject-Name'),gender=request.headers.get('X-Gender','unspecified'))
        if request.headers.get('X-Age'):
            try: values['age'] = int(request.headers['X-Age'])
            except ValueError: raise HTTPException(400,'Age must be an integer from 0 to 120.')
        try: metadata = Details.model_validate(values).model_dump()
        except ValidationError: raise HTTPException(400,'Invalid age, gender or subject name.')
        name = Path(filename.replace('\\','/')).name[:-4].strip()[:160] if filename else ''
        if not name:
            name = f'ESP_{device_id}_{datetime.now(timezone.utc):%Y-%m-%d_%H-%M-%S}'
        metadata.update(name=name,source='esp',device_id=device_id)
        return await save_upload(content,metadata)

    @app.get('/api/recordings/{rid}',dependencies=[Depends(browser)])
    async def detail(rid: str):
        async with state_lock:
            row = recording(rid)
            return {**public(row),'analysis':await run_in_threadpool(storage.result,row)}

    @app.get('/api/recordings/{rid}/signal',dependencies=[Depends(browser)])
    async def signal(rid: str,start: float=0,window: float=10):
        if not np.isfinite(start) or not np.isfinite(window) or window <= 0 or start < 0:
            raise HTTPException(400,'Choose a positive window and a non-negative start.')
        async with state_lock:
            row = recording(rid)
            def extract():
                with np.load(storage.root/rid/'generations'/row['generation']/'signal.npz') as archive:
                    t, ppg, peaks = archive['t'],archive['ppg'],archive['peaks']
                    left,right = np.searchsorted(t,[start,start+window])
                    indices = display_indices(ppg[left:right])+left
                    selected = peaks[(peaks>=left)&(peaks<right)]
                    step = max(1,int(np.ceil(len(selected)/8000)))
                    selected=selected[::step]
                    return clean(dict(t=t[indices],ppg=ppg[indices],peak_t=t[selected],peak_ppg=ppg[selected],
                                      ylabel='PPG (a.u.)' if row['analysis_version'] == 'v1' else 'Pleth (monitor counts)'))
            return await run_in_threadpool(extract)

    @app.patch('/api/recordings/{rid}',dependencies=[Depends(browser)])
    async def edit(rid: str,request: Request):
        values = (await details_body(request,Details)).model_dump(exclude_unset=True)
        if 'name' in values and (values['name'] is None or not values['name'].strip()):
            raise HTTPException(400,'Recording name cannot be empty.')
        async with state_lock:
            recording(rid)
            return public(storage.edit(rid,values))

    @app.post('/api/recordings/{rid}/reanalyze',dependencies=[Depends(browser)])
    async def reanalyze(rid: str,request: Request):
        recording(rid)
        values = await details_body(request,Range)
        await do_analysis(rid,values.start,values.end,version=values.version)
        async with state_lock:
            row = recording(rid)
            return {**public(row),'analysis':await run_in_threadpool(storage.result,row)}

    @app.delete('/api/recordings/{rid}',dependencies=[Depends(browser)],status_code=204)
    async def delete(rid: str):
        # Deletion waits for active analysis and cannot remove files in use by it.
        async with analysis_lock:
            async with state_lock:
                recording(rid)
                await run_in_threadpool(storage.delete,rid)
        return Response(status_code=204)

    @app.get('/api/recordings/{rid}/download',dependencies=[Depends(browser)])
    async def download(rid: str,type: str='original'):
        async with state_lock:
            row = recording(rid)
            folder = storage.root/rid
            generated = folder/'generations'/row['generation']
            if type == 'original':
                body, media, filename = await run_in_threadpool((folder/'original.csv').read_bytes),'text/csv','original.csv'
            elif type == 'analysis_overview':
                body, media, filename = await run_in_threadpool((generated/'analysis_overview.png').read_bytes),'image/png','analysis_overview.png'
            elif type == 'all':
                def full_archive():
                    buffer = io.BytesIO()
                    with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED) as z:
                        z.write(folder/'original.csv','original.csv')
                        metadata = public(row)
                        z.writestr('recording.json',json.dumps(metadata,ensure_ascii=False,indent=2,allow_nan=False))
                        # JSON preserves exact text; protect CSV text from spreadsheet formulas.
                        table = io.StringIO()
                        writer = csv.writer(table)
                        writer.writerow(metadata.keys())
                        writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v for v in metadata.values()])
                        z.writestr('recording.csv',table.getvalue())
                        for name in ('result.json','signal.npz','analysis_overview.png','analysis_zoom_start.png','analysis_zoom_middle.png','analysis_zoom_end.png'):
                            z.write(generated/name,name)
                        if (generated/'monitor_style.csv').exists():
                            z.write(generated/'monitor_style.csv', 'monitor_style.csv')
                        with np.load(generated/'signal.npz') as signal:
                            table = io.StringIO()
                            writer = csv.writer(table)
                            writer.writerow(['time_seconds','ppg','is_peak'])
                            peaks = set(signal['peaks'].tolist())
                            writer.writerows((t,p,int(i in peaks)) for i,(t,p) in enumerate(zip(signal['t'],signal['ppg'])))
                            z.writestr('waveform.csv',table.getvalue())
                    return buffer.getvalue()
                body,media,filename = await run_in_threadpool(full_archive),'application/zip',f'recording-{rid}.zip'
            elif type == 'analysis_zoom_zip':
                def archive():
                    buffer = io.BytesIO()
                    with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED) as z:
                        for part in ('start','middle','end'):
                            file = generated/f'analysis_zoom_{part}.png'
                            z.write(file,file.name)
                    return buffer.getvalue()
                body,media,filename = await run_in_threadpool(archive),'application/zip','analysis_zoom.zip'
            else: raise HTTPException(400,'Choose original, analysis_overview, analysis_zoom_zip or all.')
        return Response(body,media_type=media,headers={'Content-Disposition':f'attachment; filename="{filename}"'})

    app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')

    @app.get('/')
    async def index(): return FileResponse(ROOT/'static'/'index.html')

    return app
