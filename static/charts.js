/* Plotly is served locally. All signal analysis stays in Python. */
'use strict';
window.PlethCharts = (() => {
  const config = {responsive:true,displaylogo:false,scrollZoom:true,modeBarButtonsToRemove:['lasso2d','select2d','toImage']};
  const time = seconds => {
    seconds = Math.max(0,Math.round(seconds));
    const h = Math.floor(seconds/3600), m = Math.floor(seconds%3600/60), s = seconds%60;
    return h ? `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}` : `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
  };
  function colors() {
    const css = getComputedStyle(document.documentElement);
    return {text:css.getPropertyValue('--text').trim(),bg:css.getPropertyValue('--surface').trim(),grid:css.getPropertyValue('--grid').trim(),teal:css.getPropertyValue('--teal').trim()};
  }
  function ticks(start,end) {
    const steps = [1,2,5,10,15,30,60,120,300,600,900,1800,3600,7200,14400,86400];
    const step = steps.find(v=>v>=(end-start)/7) || 86400;
    const values=[];
    for(let x=Math.ceil(start/step)*step; x<=end && values.length<100; x+=step) values.push(x);
    return {tickmode:'array',tickvals:values,ticktext:values.map(time)};
  }
  const base = () => {
    const c=colors();
    return {paper_bgcolor:c.bg,plot_bgcolor:c.bg,font:{family:'system-ui, sans-serif',color:c.text,size:12},margin:{l:65,r:20,t:28,b:40},hovermode:'x unified',showlegend:false};
  };
  function timeAxis(start,end){return {range:[start,end],gridcolor:colors().grid,zeroline:false,...ticks(start,end)};}
  function markers(x,y,name,color,symbol,xaxis='x',yaxis='y'){
    return {x,y,name,mode:'markers',type:'scatter',marker:{color,size:6,symbol},xaxis,yaxis,hovertemplate:'%{y:.2f}<extra>'+name+'</extra>'};
  }
  function trackTime(id, axes, start,end){
    const element=document.getElementById(id);
    element.removeAllListeners('plotly_relayout');
    element.on('plotly_relayout',event=>{
      const axis = axes.find(a=>event[a+'.range[0]']!==undefined || event[a+'.autorange']);
      if(!axis)return;
      const left=event[axis+'.autorange']?start:event[axis+'.range[0]'];
      const right=event[axis+'.autorange']?end:event[axis+'.range[1]'];
      const update={};
      for(const name of axes){for(const [key,value] of Object.entries(ticks(left,right)))update[name+'.'+key]=value;}
      Plotly.relayout(element,update);
    });
  }
  async function overview(data, identity){
    const c=colors(), start=data.analysis_start,end=data.analysis_end;
    const valid = data.valid_ibi;
    const pick=(values,accepted)=>values.filter((_,i)=>Boolean(valid[i])===accepted);
    const traces=[
      {x:data.t,y:data.ppg,type:'scatter',mode:'lines',line:{color:c.teal,width:1},name:'PPG',hovertemplate:'%{y:.2f}<extra>'+ (data.ylabel||'PPG')+'</extra>'},
      markers(data.peak_t,data.peak_ppg,'Detected beat','#e14d50','triangle-down'),
      markers(pick(data.t_ibi,true),pick(data.hr,true),'Beat HR','#929ca7','circle','x2','y2'),
      {x:data.t_ibi,y:data.hr_smooth,xaxis:'x2',yaxis:'y2',mode:'lines',line:{color:'#e14d50',width:2},name:'Smoothed HR'},
      {x:pick(data.t_ibi,true),y:pick(data.ibi,true),xaxis:'x3',yaxis:'y3',mode:'lines+markers',line:{color:'#23a579',width:1},marker:{size:3},name:'Valid IBI'},
      markers(pick(data.t_ibi,false),pick(data.ibi,false),'Rejected IBI','#e14d50','x','x3','y3')
    ];
    const layout={...base(),uirevision:identity,xaxis:{...timeAxis(start,end),domain:[0,1],anchor:'y',showticklabels:false,matches:'x3'},xaxis2:{...timeAxis(start,end),domain:[0,1],anchor:'y2',showticklabels:false,matches:'x3'},xaxis3:{...timeAxis(start,end),domain:[0,1],anchor:'y3',title:{text:'Elapsed time'}},yaxis:{domain:[.59,1],title:{text:data.ylabel||'PPG (a.u.)'},gridcolor:c.grid,zeroline:false},yaxis2:{domain:[.31,.51],title:{text:'HR (bpm)'},gridcolor:c.grid,zeroline:false},yaxis3:{domain:[0,.23],title:{text:'IBI (ms)'},gridcolor:c.grid,zeroline:false}};
    if(data.analysis_version==='v3'){
      traces.splice(1);
      layout.xaxis={...timeAxis(start,end),title:{text:'Elapsed time'}};
      layout.yaxis.domain=[0,1];
      delete layout.xaxis2;delete layout.xaxis3;delete layout.yaxis2;delete layout.yaxis3;
    }
    await Plotly.react('overview',traces,layout,config);
    trackTime('overview',data.analysis_version==='v3'?['xaxis']:['xaxis','xaxis2','xaxis3'],start,end);
  }
  async function zoom(data,start,end,identity){
    const c=colors();
    await Plotly.react('zoom',[
      {x:data.t,y:data.ppg,type:'scatter',mode:'lines',line:{color:c.teal,width:1.5},name:'PPG'},
      markers(data.peak_t,data.peak_ppg,'Detected beat','#e14d50','triangle-down')
    ],{...base(),margin:{l:60,r:15,t:10,b:35},uirevision:identity,xaxis:timeAxis(start,end),yaxis:{gridcolor:c.grid,zeroline:false,title:{text:data.ylabel||'PPG'}}},config);
    trackTime('zoom',['xaxis'],start,end);
  }
  async function spo2(data){
    const start=data.t[0],end=data.t.at(-1),c=colors();
    const trace=(y,name,color,xaxis,yaxis)=>({x:data.t,y,name,xaxis,yaxis,type:'scatter',mode:'lines+markers',marker:{size:3},line:{color,width:1.5},connectgaps:false});
    await Plotly.react('spo2-chart',[
      trace(data.ratio,'Ratio R','#8e44ad','x','y'),
      trace(data.linear,'110 − 25R','#c0392b','x2','y2'),
      trace(data.quadratic,'Maxim quadratic','#2471a3','x2','y2')
    ],{...base(),showlegend:true,legend:{orientation:'h',y:1.12},margin:{l:65,r:20,t:45,b:45},
      xaxis:{...timeAxis(start,end),anchor:'y',matches:'x2',showticklabels:false},
      xaxis2:{...timeAxis(start,end),anchor:'y2',title:{text:'Elapsed time'}},
      yaxis:{domain:[.6,1],title:{text:'Ratio R'},gridcolor:c.grid},
      yaxis2:{domain:[0,.45],title:{text:'Estimated SpO₂ (%)'},gridcolor:c.grid}
    },config);
  }
  // Keep the amplitude scale stable while swapping buffered signal chunks.
  function lockZoomScale(){return Plotly.relayout('zoom',{'yaxis.autorange':false});}
  function bufferZoom(data){
    return Plotly.restyle('zoom',{x:[data.t,data.peak_t],y:[data.ppg,data.peak_ppg]},[0,1]);
  }
  function moveZoom(start,end){
    const axis=timeAxis(start,end);
    return Plotly.relayout('zoom',{'xaxis.range':[start,end],'xaxis.tickmode':axis.tickmode,'xaxis.tickvals':axis.tickvals,'xaxis.ticktext':axis.ticktext});
  }
  return {overview,zoom,time,lockZoomScale,bufferZoom,moveZoom,spo2};
})();
