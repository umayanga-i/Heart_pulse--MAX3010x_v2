'use strict';
const $ = id=>document.getElementById(id);
const state={rows:[],selected:null,detail:null,version:0,fetch:null,zoomFetch:null,zoomVersion:0,loggedIn:false,uploading:false,listFetch:null,analyzing:false};
const make=(tag,text,className)=>{const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;};
const fmt=(v,d=1)=>v===null||v===undefined?'n/a':Number(v).toFixed(d);
const date=value=>new Date(value).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'});
function message(text,isError=false){$('message').textContent=text;$('message').hidden=!text;$('message').className=isError?'error':'';}
function showLogin(){
  stopPlayback();
  hideSavedToast();
  $('details-dialog').close();
  state.loggedIn=false;state.rows=[];state.selected=null;state.detail=null;state.version++;state.fetch?.abort();state.zoomFetch?.abort();
  $('sidebar').inert=true;$('viewer').hidden=true;$('empty').hidden=false;$('loading').hidden=true;$('logout').hidden=true;
  for(const id of ['overview','zoom','spo2-chart'])if($(id).data)Plotly.purge(id);
  for(const id of ['recording-title','uploaded','chips','metrics','warnings'])$(id).replaceChildren();
  $('recordings').replaceChildren();$('count').textContent='0';$('details-form').reset();$('rename-input').hidden=true;
  for(const el of document.querySelectorAll('.upload-trigger'))el.disabled=true;
  if(!$('login-dialog').open)$('login-dialog').showModal();
}
async function api(path,options={}){
  const headers={'X-Requested-With':'Pleth',...(options.headers||{})};
  if(options.body && !(options.body instanceof FormData))headers['Content-Type']='application/json';
  const response=await fetch(path,{...options,headers,credentials:'same-origin'});
  if(response.status===401 && path!='/api/login')showLogin();
  if(!response.ok){let detail;try{detail=(await response.json()).detail;}catch{detail='The server could not complete the request.';}throw new Error(typeof detail==='string'?detail:'Please check your input.');}
  return response.status===204?null:response.json();
}
function authenticated(){state.loggedIn=true;$('sidebar').inert=matchMedia('(max-width:760px)').matches;$('logout').hidden=false;for(const el of document.querySelectorAll('.upload-trigger'))el.disabled=false;if($('login-dialog').open)$('login-dialog').close();}
function download(id,type){return `/api/recordings/${id}/download?type=${type}`;}
function renderList(){
  // Polling cannot close an open item menu or replace a field being edited.
  if($('recordings').querySelector('details[open]'))return;
  const search=$('search').value.toLowerCase();
  const rows=state.rows.filter(r=>(r.name+' '+(r.subject_name||'')).toLowerCase().includes(search));
  $('count').textContent=String(state.rows.length);
  const items=rows.map(row=>{
    const item=make('div',undefined,'record-item'+(row.id===state.selected?' selected':''));
    const select=make('button',undefined,'record-select');select.setAttribute('aria-pressed',String(row.id===state.selected));
    select.append(make('strong',row.name),make('small',date(row.created_at)));
    select.addEventListener('click',()=>selectRecording(row.id));
    const menu=make('details',undefined,'item-menu'),summary=make('summary','⋮');summary.setAttribute('aria-label','Actions for '+row.name);
    const content=make('div',undefined,'menu-content');
    const action=(label,handler,danger=false)=>{const button=make('button',label,danger?'danger':'');button.addEventListener('click',async()=>{menu.open=false;try{await handler();}catch(error){message(error.message,true);}});content.append(button);};
    action('Rename',async()=>{await selectRecording(row.id);if(state.selected===row.id)startRename();});
    action('Subject details',async()=>{await selectRecording(row.id);if(state.selected===row.id&&state.detail){$('details-dialog').showModal();$('details-form').elements.subject_name.focus();}});
    for(const [label,type] of [['Export all data (ZIP)','all'],['Download CSV','original'],['Download overview PNG','analysis_overview']]){const link=make('a',label);link.href=download(row.id,type);link.download='';content.append(link);}
    action('Delete recording',()=>deleteRecording(row),true);menu.append(summary,content);
    const meta=make('div',undefined,'record-meta');meta.append(make('span',row.source==='esp'?'ESP':'Web','badge'),make('span',PlethCharts.time(row.duration)),make('span',`${fmt(row.mean_hr,0)} bpm`,'badge hr-badge'));
    item.append(select,menu,meta);return item;
  });
  if(!items.length)items.push(make('p',search?'No matching recordings.':'No recordings yet.','muted'));
  $('recordings').replaceChildren(...items);
}
async function refreshList(){
  if(!state.loggedIn || state.listFetch)return;
  state.listFetch=api('/api/recordings');
  try{const rows=await state.listFetch;if(!state.loggedIn)return;state.rows=rows;renderList();if(state.selected&&!state.rows.some(r=>r.id===state.selected)){stopPlayback();state.selected=null;state.detail=null;state.version++;$('viewer').hidden=true;$('empty').hidden=false;}}
  catch(error){if(state.loggedIn)message('Could not refresh recordings. '+error.message,true);}
  finally{state.listFetch=null;}
}
function closeDrawer(){document.body.classList.remove('drawer-open');$('backdrop').hidden=true;$('drawer-open').setAttribute('aria-expanded','false');if(matchMedia('(max-width:760px)').matches)$('sidebar').inert=true;}
async function selectRecording(id){
  $('details-dialog').close();
  stopPlayback();
  const version=++state.version;state.fetch?.abort();state.zoomFetch?.abort();state.zoomVersion++;
  const controller=new AbortController();state.fetch=controller;state.selected=id;state.detail=null;
  $('viewer').hidden=true;$('loading').hidden=false;$('empty').hidden=true;$('rename-input').hidden=true;$('recording-title').hidden=false;message('');renderList();closeDrawer();
  try{
    let detail=await api('/api/recordings/'+id,{signal:controller.signal});
    if(version!==state.version||state.selected!==id)return;
    if(detail.analysis_version!=='v3'||detail.analysis.metrics_source!=='v1'||!detail.analysis.spo2){
      detail=await api(`/api/recordings/${id}/reanalyze`,{method:'POST',body:JSON.stringify({version:'v3',start:detail.analysis_start,end:detail.analysis_end}),signal:controller.signal});
    }
    if(version!==state.version||state.selected!==id)return;
    state.detail=detail;$('recording-title').textContent=detail.name;$('source').textContent=detail.source==='esp'?'ESP':'Web';$('uploaded').textContent='Uploaded '+date(detail.created_at);
    for(const key of ['subject_name','age','height_cm','weight_kg','gender','notes'])$('details-form').elements[key].value=detail[key]??(key==='gender'?'unspecified':'');
    $('details-status').textContent='';$('details-status').classList.remove('error');hideSavedToast();$('range-status').textContent='';
    for(const [control,type] of [['download-all','all'],['download-overview','analysis_overview'],['download-zooms','analysis_zoom_zip'],['download-csv','original']])$(control).href=download(id,type);
    $('viewer').hidden=false;await renderAnalysis(detail,version);
  }catch(error){if(error.name!=='AbortError'&&version===state.version){message(error.message,true);$('empty').hidden=false;}}
  finally{if(version===state.version)$('loading').hidden=true;}
}
document.addEventListener('click',event=>{
  if(!$('settings-menu').contains(event.target))$('settings-menu').open=false;
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape'&&$('settings-menu').open){
    $('settings-menu').open=false;$('settings-menu').querySelector('summary').focus();
  }
});
const metricHelp={
  'Mean HR':'Average pulse rate in beats per minute: 60,000 divided by the mean accepted inter-beat interval in milliseconds.',
  'SpO₂':'Mean estimated oxygen saturation from the linear formula 110 − 25R over the selected range. Uncalibrated red/IR estimate; expand Estimated SpO₂ to compare both formulas.',
  'Beats used / rejected':'Number of inter-beat intervals accepted or rejected by the signal filter. The detected count is pulse peaks; the first peak starts the first interval.'
};
function updateWarningVisibility(){
  $('warnings').hidden=$('hide-warnings').checked||!$('warnings').childElementCount;
}
try{$('hide-warnings').checked=localStorage.getItem('pleth-hide-warnings')==='true';}catch{}
$('hide-warnings').addEventListener('change',()=>{
  try{localStorage.setItem('pleth-hide-warnings',String($('hide-warnings').checked));}catch{}
  updateWarningVisibility();
});
async function renderAnalysis(detail,version){
  if(version!==state.version)return;
  stopPlayback();
  const a=detail.analysis,s=a.summary,algorithm=detail.analysis_version||'v1';
  for(const b of document.querySelectorAll('[data-analysis-version]'))b.setAttribute('aria-pressed',String(b.dataset.analysisVersion===algorithm));
  $('version-description').textContent={v1:'V1 · Zero-phase analysis',v2:'V2 · Monitor display with beat analysis',v3:'V3 · Monitor pleth · 60 Hz'}[algorithm];
  $('filter-description').textContent=algorithm==='v1'?'0.5–5 Hz · zero-phase filtered':'0.5–5 Hz · causal filtered · 60 Hz';
  $('metrics').hidden=false;$('prv-note').hidden=false;
  $('prv-note').textContent=algorithm==='v3'?'Metrics from V1 zero-phase analysis · PRV from PPG, not ECG-HRV':'PRV from PPG, not ECG-HRV';
  $('version-status').textContent='';
  $('chips').replaceChildren(...[`${fmt(a.fs)} Hz · ${{forced:'forced',measured:'measured',host_time:'host-time',nominal:'nominal',default:'default'}[a.fs_source]}`,PlethCharts.time(a.duration)+' duration',a.total_samples.toLocaleString()+' samples'].map(t=>make('span',t,'chip')));
  $('metrics').replaceChildren(...[['Mean HR',fmt(s.mean_hr_bpm),'bpm',''],['SpO₂',fmt(a.spo2?.summary?.linear?.mean),'%','Estimated · linear'],['Beats used / rejected',`${s.beats_used} / ${s.beats_rejected}`,'',`${s.beats} detected`]].map(([label,value,unit,note])=>{const card=make('div',undefined,'metric'),number=make('div',value,'metric-value');card.tabIndex=0;const help=make('span',metricHelp[label],'metric-tooltip');help.id='metric-help-'+label.split(' ')[0].toLowerCase();help.setAttribute('role','tooltip');card.setAttribute('aria-describedby',help.id);card.append(help);number.append(make('small',unit));card.append(make('div',label,'metric-label'),number);if(note)card.append(make('div',note,'metric-note'));return card;}));
  $('warnings').replaceChildren(...a.warnings.map(w=>make('p',w)));updateWarningVisibility();
  $('range-form').elements.start.value=detail.analysis_start??'';$('range-form').elements.end.value=detail.analysis_end??'';
  $('window').value=Math.min(algorithm==='v3'?10:15,a.analysis_end-a.analysis_start);$('zoom-start').min=a.analysis_start;$('zoom-start').value=a.analysis_start;
  await PlethCharts.overview(a,detail.id+':'+algorithm+':'+version+':'+a.analysis_start+':'+a.analysis_end);
  if(version===state.version)await renderSpo2(a.spo2);
  if(version===state.version)await updateZoom();
}
$('spo2-panel').addEventListener('toggle',()=>{
  if($('spo2-panel').open&&state.detail)renderSpo2(state.detail.analysis.spo2);
});
async function renderSpo2(data){
  const ready=data?.status==='ready';
  $('spo2-status').textContent=ready?'':data?.message||'Reanalyze this recording to calculate SpO₂.';
  $('spo2-status').hidden=ready;
  $('spo2-chart').hidden=!ready;$('spo2-metrics').replaceChildren();
  if(!ready){if($('spo2-chart').data)Plotly.purge('spo2-chart');return;}
  for(const [key,label] of [['linear','SpO₂ · 110 − 25R'],['quadratic','SpO₂ · Maxim quadratic'],['ratio','Ratio R']]){
    const values=data.summary[key],card=make('div',undefined,'metric');
    card.append(make('div',label,'metric-label'),make('div',fmt(values.mean,key==='ratio'?3:1)+(key==='ratio'?'':'%'),'metric-value'),make('div',`Mean · min ${fmt(values.min,2)} / max ${fmt(values.max,2)}`,'metric-note'));
    $('spo2-metrics').append(card);
  }
  if($('spo2-panel').open)await PlethCharts.spo2(data);
}
let zoomTimer, playbackFrame, playbackFetch, playbackRun=0, playing=false;
function stopPlayback(){
  playing=false;playbackRun++;cancelAnimationFrame(playbackFrame);playbackFetch?.abort();
  $('zoom-play').textContent='▶ Play';
  $('zoom-play').setAttribute('aria-label','Play pulse plot');
  $('zoom-play').setAttribute('aria-pressed','false');
}
async function togglePlayback(){
  if(playing){stopPlayback();return;}
  if(!state.detail)return;
  clearTimeout(zoomTimer);state.zoomFetch?.abort();state.zoomVersion++;
  const run=++playbackRun,id=state.selected,a=state.detail.analysis;
  const active=()=>playing&&run===playbackRun;
  const span=a.analysis_end-a.analysis_start;
  const windowSize=Math.min(span,Math.max(.1,Number($('window').value)||15));
  const lastStart=a.analysis_end-windowSize;
  let position=Math.max(a.analysis_start,Math.min(lastStart,Number($('zoom-start').value)));
  if(position>=lastStart)position=a.analysis_start;
  $('window').value=windowSize;$('zoom-start').max=lastStart;
  playing=true;
  $('zoom-play').textContent='Ⅱ Pause';
  $('zoom-play').setAttribute('aria-label','Pause pulse plot');
  $('zoom-play').setAttribute('aria-pressed','true');
  let bufferEnd=position,ready=null,prefetching=false,lastFrame;
  // Fetch ahead in bounded chunks; frames only move the local chart's time axis.
  async function buffer(start){
    const end=Math.min(a.analysis_end,start+windowSize+30);
    playbackFetch=new AbortController();
    const data=await api(`/api/recordings/${id}/signal?start=${start}&window=${end-start}`,{signal:playbackFetch.signal});
    return {data,end};
  }
  function showPosition(){
    $('zoom-start').value=position;
    $('zoom-label').textContent=PlethCharts.time(position)+' – '+PlethCharts.time(position+windowSize);
  }
  function fail(error){
    if(active()){stopPlayback();if(error.name!=='AbortError')message('Pulse playback could not load. '+error.message,true);}
  }
  async function advance(now){
    if(!active())return;
    try{
      if(ready){
        const next=ready;ready=null;
        await PlethCharts.bufferZoom(next.data);
        if(!active())return;
        bufferEnd=next.end;
      }
      // Use elapsed time so playback speed is independent of rendering speed.
      const elapsed=lastFrame===undefined?0:(now-lastFrame)/1000;
      lastFrame=now;
      position=Math.min(lastStart,bufferEnd-windowSize,position+elapsed);
      showPosition();
      await PlethCharts.moveZoom(position,position+windowSize);
      if(!active())return;
      if(position>=lastStart){stopPlayback();return;}
      if(!prefetching&&!ready&&bufferEnd<a.analysis_end&&bufferEnd-position-windowSize<10){
        prefetching=true;
        buffer(position).then(next=>{if(active())ready=next;}).catch(fail).finally(()=>{prefetching=false;});
      }
      playbackFrame=requestAnimationFrame(advance);
    }catch(error){fail(error);}
  }
  try{
    const first=await buffer(position);
    if(!active())return;
    bufferEnd=first.end;
    await PlethCharts.zoom(first.data,position,position+windowSize,id+':play:'+run);
    if(!active())return;
    await PlethCharts.lockZoomScale();
    if(!active())return;
    showPosition();playbackFrame=requestAnimationFrame(advance);
  }catch(error){fail(error);}
}
async function updateZoom(){
  if(!state.detail)return;
  const id=state.selected,version=state.version,zv=++state.zoomVersion,a=state.detail.analysis;
  state.zoomFetch?.abort();const controller=new AbortController();state.zoomFetch=controller;
  const span=a.analysis_end-a.analysis_start;
  let windowSize=Number($('window').value);if(!Number.isFinite(windowSize)||windowSize<=0)windowSize=15;
  windowSize=Math.min(Math.max(.1,windowSize),span);$('window').value=windowSize;
  const start=Math.min(Math.max(Number($('zoom-start').value),a.analysis_start),a.analysis_end-windowSize);
  $('zoom-start').max=Math.max(a.analysis_start,a.analysis_end-windowSize);$('zoom-start').value=start;
  $('zoom-label').textContent=PlethCharts.time(start)+' – '+PlethCharts.time(start+windowSize);
  try{const data=await api(`/api/recordings/${id}/signal?start=${start}&window=${windowSize}`,{signal:controller.signal});if(version===state.version&&zv===state.zoomVersion)await PlethCharts.zoom(data,start,start+windowSize,id+':'+zv);}
  catch(error){if(error.name!=='AbortError'&&version===state.version){stopPlayback();message('Zoom could not load. '+error.message,true);}}
}
function startRename(){if(!state.detail)return;$('recording-title').hidden=true;$('rename-input').hidden=false;$('rename-input').value=state.detail.name;$('rename-input').focus();$('rename-input').select();}
let renaming=false;
async function finishRename(cancel=false){
  if(renaming||$('rename-input').hidden)return;
  const id=state.selected,version=state.version,value=$('rename-input').value.trim();
  if(cancel){$('rename-input').hidden=true;$('recording-title').hidden=false;return;}
  if(!value){message('Recording name cannot be empty.',true);return;}
  renaming=true;
  try{await api('/api/recordings/'+id,{method:'PATCH',body:JSON.stringify({name:value})});if(version===state.version){state.detail.name=value;$('recording-title').textContent=value;$('rename-input').hidden=true;$('recording-title').hidden=false;}await refreshList();}
  catch(error){message(error.message,true);}finally{renaming=false;}
}
async function deleteRecording(row){
  if(!confirm(`Delete “${row.name}”? This permanently removes its CSV, details and analysis files.`))return;
  await api('/api/recordings/'+row.id,{method:'DELETE'});
  if(state.selected===row.id){stopPlayback();state.fetch?.abort();state.zoomFetch?.abort();state.selected=null;state.detail=null;state.version++;$('viewer').hidden=true;$('empty').hidden=false;$('loading').hidden=true;}
  await refreshList();message('Recording deleted.');
}
function upload(file){
  if(!file||state.uploading||!state.loggedIn)return;
  $('upload-error').hidden=true;
  if(!file.name.toLowerCase().endsWith('.csv')||file.size>10*1024*1024){$('upload-error').textContent='Choose a CSV file up to 10 MB.';$('upload-error').hidden=false;return;}
  state.uploading=true;$('upload-state').hidden=false;$('upload-progress').value=0;$('upload-label').textContent='Uploading…';
  for(const el of document.querySelectorAll('.upload-trigger'))el.disabled=true;
  const xhr=new XMLHttpRequest();xhr.open('POST','/api/recordings');xhr.setRequestHeader('X-Requested-With','Pleth');xhr.timeout=300000;
  xhr.upload.onprogress=event=>{if(event.lengthComputable){$('upload-progress').value=event.loaded/event.total*100;$('upload-label').textContent=`Uploading ${Math.round(event.loaded/event.total*100)}%`;}};
  xhr.upload.onload=()=>{$('upload-progress').removeAttribute('value');$('upload-label').textContent='Processing signal and generating PNGs…';};
  const finish=()=>{state.uploading=false;$('upload-state').hidden=true;$('file').value='';for(const el of document.querySelectorAll('.upload-trigger'))el.disabled=!state.loggedIn;};
  const fail=text=>{$('upload-error').textContent=text+' You can select the file to retry.';$('upload-error').hidden=false;};
  xhr.onload=async()=>{finish();if(xhr.status===401){showLogin();return;}let data;try{data=JSON.parse(xhr.responseText);}catch{data={detail:'Unexpected server response.'};}if(xhr.status>=200&&xhr.status<300){await refreshList();await selectRecording(data.id);}else fail(typeof data.detail==='string'?data.detail:'Upload failed.');};
  xhr.onerror=()=>{finish();fail('Connection lost. Refresh the list before retrying to avoid a duplicate upload.');};xhr.ontimeout=()=>{finish();fail('Processing took too long. Refresh the list before retrying.');};
  const form=new FormData();form.append('file',file);xhr.send(form);
}
$('login-dialog').addEventListener('cancel',event=>event.preventDefault());
$('login-form').addEventListener('submit',async event=>{event.preventDefault();const button=event.submitter;button.disabled=true;$('login-error').hidden=true;try{await api('/api/login',{method:'POST',body:JSON.stringify({password:$('password').value})});$('password').value='';authenticated();await refreshList();if(state.rows.length)await selectRecording(state.rows[0].id);}catch(error){$('login-error').textContent=error.message;$('login-error').hidden=false;}finally{button.disabled=false;}});
$('logout').addEventListener('click',async()=>{try{await api('/api/logout',{method:'POST'});showLogin();}catch(error){message(error.message,true);}});
let savedToastTimer;
function hideSavedToast(){clearTimeout(savedToastTimer);$('saved-toast').hidden=true;}
function showSavedToast(){hideSavedToast();$('saved-toast').hidden=false;savedToastTimer=setTimeout(hideSavedToast,3000);}
$('details-close').addEventListener('click',()=>$('details-dialog').close());
$('details-form').addEventListener('input',()=>{$('details-status').classList.remove('error');$('details-status').textContent='Unsaved changes';});
$('details-form').addEventListener('submit',async event=>{event.preventDefault();const id=state.selected,version=state.version,form=event.currentTarget,button=event.submitter;const values=Object.fromEntries(new FormData(form));for(const key of ['age','height_cm','weight_kg'])values[key]=values[key]===''?null:Number(values[key]);for(const key of Object.keys(values))if((values[key]??'')===(state.detail?.[key]??''))delete values[key];button.disabled=true;try{await api('/api/recordings/'+id,{method:'PATCH',body:JSON.stringify(values)});if(version===state.version){Object.assign(state.detail,values);$('details-status').classList.remove('error');$('details-status').textContent='Details saved';$('details-dialog').close();showSavedToast();if(button.value==='export'){const link=document.createElement('a');link.href=download(id,'all');link.download='';document.body.append(link);link.click();link.remove();}}await refreshList();}catch(error){if(version===state.version){$('details-status').textContent=error.message;$('details-status').classList.add('error');}}finally{button.disabled=false;}});
async function applyRange(full=false,algorithm=null){
  if(state.analyzing||!state.detail)return;
  stopPlayback();clearTimeout(zoomTimer);state.zoomFetch?.abort();state.zoomVersion++;
  const id=state.selected,version=++state.version;
  const form=$('range-form'),values={
    start:algorithm?state.detail.analysis_start:full||form.elements.start.value===''?null:Number(form.elements.start.value),
    end:algorithm?state.detail.analysis_end:full||form.elements.end.value===''?null:Number(form.elements.end.value),
    version:algorithm||state.detail.analysis_version||'v1'
  };
  state.analyzing=true;
  const controls=[...form.querySelectorAll('button'),...document.querySelectorAll('[data-analysis-version]')];
  for(const b of controls)b.disabled=true;
  $('range-status').textContent='Analyzing…';$('version-status').textContent='Generating '+values.version.toUpperCase()+' plots…';
  const chartCards=document.querySelectorAll('.chart-card');for(const card of chartCards)card.inert=true;
  try{
    const detail=await api(`/api/recordings/${id}/reanalyze`,{method:'POST',body:JSON.stringify(values)});
    if(version===state.version&&id===state.selected){
      state.detail={...state.detail,...detail};await renderAnalysis(state.detail,version);
      $('range-status').textContent='Analysis updated.';$('version-status').textContent=values.version.toUpperCase()+' plots ready.';
    }
    await refreshList();
  }catch(error){if(version===state.version){$('range-status').textContent=error.message+' Previous analysis is still shown.';$('version-status').textContent='Could not change analysis. Previous plots are still shown.';}}
  finally{state.analyzing=false;for(const b of controls)b.disabled=false;for(const card of chartCards)card.inert=false;}
}
for(const button of document.querySelectorAll('[data-analysis-version]'))button.addEventListener('click',()=>{
  if(button.dataset.analysisVersion!==(state.detail?.analysis_version||'v1'))applyRange(false,button.dataset.analysisVersion);
});
$('range-form').addEventListener('submit',event=>{event.preventDefault();applyRange();});$('range-reset').addEventListener('click',()=>applyRange(true));
$('recording-title').addEventListener('click',startRename);$('rename-input').addEventListener('blur',()=>finishRename());$('rename-input').addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();finishRename();}if(event.key==='Escape')finishRename(true);});
$('search').addEventListener('input',renderList);
for(const el of document.querySelectorAll('.upload-trigger'))el.addEventListener('click',()=>$('file').click());$('file').addEventListener('change',()=>upload($('file').files[0]));
for(const name of ['dragover','dragleave','drop'])$('dropzone').addEventListener(name,event=>{event.preventDefault();$('dropzone').classList.toggle('dragover',name==='dragover');if(name==='drop')upload(event.dataTransfer.files[0]);});
$('zoom-play').addEventListener('click',togglePlayback);
$('window').addEventListener('change',()=>{stopPlayback();updateZoom();});$('zoom-start').addEventListener('input',()=>{stopPlayback();clearTimeout(zoomTimer);zoomTimer=setTimeout(updateZoom,100);});
for(const [id,direction] of [['zoom-back',-1],['zoom-next',1]])$(id).addEventListener('click',()=>{stopPlayback();$('zoom-start').value=Number($('zoom-start').value)+direction*Number($('window').value);updateZoom();});
$('drawer-open').addEventListener('click',()=>{$('sidebar').inert=false;document.body.classList.add('drawer-open');$('backdrop').hidden=false;$('drawer-open').setAttribute('aria-expanded','true');$('drawer-close').focus();});
$('drawer-close').addEventListener('click',()=>{closeDrawer();$('drawer-open').focus();});$('backdrop').addEventListener('click',closeDrawer);
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&document.body.classList.contains('drawer-open')){closeDrawer();$('drawer-open').focus();}if(event.key==='Tab'&&document.body.classList.contains('drawer-open')){const focusable=[...$('sidebar').querySelectorAll('button:not([disabled]),input:not([hidden]),summary,a')].filter(el=>el.offsetParent!==null);const first=focusable[0],last=focusable.at(-1);if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}}});
matchMedia('(max-width:760px)').addEventListener('change',()=>{closeDrawer();$('sidebar').inert=!state.loggedIn||matchMedia('(max-width:760px)').matches;});
function theme(value){document.documentElement.dataset.theme=value;$('theme').textContent=value==='dark'?'Light mode':'Dark mode';try{localStorage.setItem('pleth-theme',value);}catch{}}
let initialTheme;try{initialTheme=localStorage.getItem('pleth-theme');}catch{}theme(initialTheme||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light'));
$('theme').addEventListener('click',async()=>{stopPlayback();theme(document.documentElement.dataset.theme==='dark'?'light':'dark');if(state.detail){await PlethCharts.overview(state.detail.analysis,state.selected);await updateZoom();await renderSpo2(state.detail.analysis.spo2);}});
setInterval(refreshList,10000);
(async()=>{try{state.rows=await api('/api/recordings');authenticated();renderList();if(state.rows.length)await selectRecording(state.rows[0].id);}catch{showLogin();}})();
