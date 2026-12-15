// TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
const el = id => document.getElementById(id);
const narrow = matchMedia('(max-width:850px)');
const reduced = matchMedia('(prefers-reduced-motion:reduce)');
let library = [], selectedRun, pageName, currentSeries, chartRequest, overviewVersion = 0, libraryVersion = 0;
let favorites = [];
try { favorites = JSON.parse(localStorage.getItem('ta-stars') || '[]'); } catch {}
if (!Array.isArray(favorites)) favorites = [];
const pageTitles = {home:'研究首页', stars:'自选股', history:'研究记录', resume:'断点续做', live:'研究进度'};
function side(open) {
  const key = narrow.matches ? 'drawer' : 'collapsed';
  if (open === undefined) document.body.classList.toggle(key);
  else document.body.classList.toggle(key, narrow.matches ? open : !open);
}
function showPage(name) {
  pageName = name;
  document.querySelectorAll('.screen').forEach(node => node.hidden = node.id !== name);
  document.querySelectorAll('[data-page]').forEach(node => node.classList.toggle('chosen',node.dataset.page === name));
  el('crumb').textContent = pageTitles[name];
  el('favorite').hidden = el('share').hidden = name !== 'home' || !selectedRun;
  if (narrow.matches) side(false);
  if (name === 'history') loadCompletedRuns(1);
  if (name === 'resume') refreshRuns();
  if (name === 'live') klineChart?.resize();
  if (name === 'stars') renderRecent();
  window.scrollTo(0,0);
}
function configure(settings, ticker) {
  if (running) {showPage('live'); showToast('请先暂停当前研究，再调整设置。','error'); return;}
  if (narrow.matches) side(false);
  if (!settings) {
    el('cfg-ticker').value = ticker || selectedRun?.ticker || el('cfg-ticker').value;
    el('cfg-date').value = new Date().toLocaleDateString('sv-SE');
  }
  document.querySelector('.model-settings').open = settings;
  el('setup').showModal();
  el('config-fields').scrollTop = 0;
  if (settings) document.querySelector('.model-settings').scrollIntoView({block:'center'});
  else el('cfg-ticker').select();
}
function favorite() {
  if (!selectedRun) return;
  const t = selectedRun.ticker;
  const next = favorites.includes(t) ? favorites.filter(x => x !== t) : [...favorites,t];
  try {localStorage.setItem('ta-stars',JSON.stringify(next)); favorites = next;}
  catch {showToast('浏览器无法保存自选股','error');}
  renderRecent();
}
async function shareReport() {
  try {
    await navigator.clipboard.writeText(location.origin+'/api/runs/'+selectedRun.run_id+'/report');
    showToast('已复制报告链接，仅供本机打开。','success');
  } catch {showToast('浏览器无法复制链接','error');}
}
function renderRecent() {
  const query = el('lookup').value.trim().toUpperCase();
  const marked = favorites.includes(selectedRun?.ticker);
  el('favorite').setAttribute('aria-pressed', String(marked));
  el('favorite').setAttribute('aria-label', marked ? '移出自选股' : '加入自选股');
  for (const box of ['recent','star-list']) {
    const list = el(box);
    list.replaceChildren();
    const seen = new Set();
    for (const r of library) {
      if (box === 'star-list' && !favorites.includes(r.ticker)) continue;
      if (box === 'recent' && !(r.ticker+' '+r.name).toUpperCase().includes(query)) continue;
      if (seen.has(r.ticker)) continue;
      seen.add(r.ticker);
      const b = document.createElement('button');
      b.classList.toggle('chosen',r.run_id === selectedRun?.run_id);
      const label = document.createElement('span');
      const sub = document.createElement('small');
      label.textContent = r.name || r.ticker;
      sub.textContent = r.name ? r.ticker : r.analysis_date;
      label.append(sub);
      b.append(label);
      if (r.spark) b.append(r.spark.cloneNode(true));
      b.onclick = () => openOverview(r);
      list.append(b);
      if (box === 'recent' && !query && seen.size >= 6) break;
    }
    if (!seen.size) list.textContent = box === 'star-list' ? '在研究首页点星标，把股票加入自选。' : '暂无匹配记录';
  }
}
async function refreshLibrary(afterRun=false) {
  const version = ++libraryVersion;
  const rows = [];
  try {
    for (let i=1;;i++) {
      const res = await fetch('/api/completed-runs?per_page=100&page='+i);
      if (!res.ok) throw Error();
      const data = await res.json();
      if (version !== libraryVersion) return;
      rows.push(...data.runs.filter(r=>r.has_report));
      if (!data.has_more) break;
    }
    library = rows;
    renderRecent();
    if (afterRun && pageName === 'history') loadCompletedRuns(1);
    if (pageName === 'home' && !selectedRun || afterRun && pageName === 'live') homePage();
  } catch {
    if (!selectedRun) el('overview').innerHTML = '<h2>暂时无法读取研究记录</h2><button onclick="refreshLibrary()">重试</button>';
  }
}
function homePage() {
  if (library.length) return openOverview(library[0]);
  showPage('home');
  el('overview').innerHTML = '<div class="welcome"><h1>开始第一份研究</h1><p>输入股票代码，选择你关心的分析视角。</p><button onclick="configure(false)">新建研究</button></div>';
}
async function openOverview(run) {
  const version = ++overviewVersion;
  selectedRun = run;
  currentSeries = null;
  chartRequest?.abort();
  showPage('home');
  renderRecent();
  const box = el('overview');
  box.innerHTML = '<p class="loading">正在打开研究报告…</p>';
  try {
    const res = await fetch('/api/runs/'+run.run_id+'/sections');
    if (!res.ok) throw Error();
    const {sections} = await res.json();
    if (version !== overviewVersion) return;
    const text = sections.final_trade_decision || sections.investment_plan || Object.values(sections).find(Boolean) || '';
    const excerpt = text.replace(/[*#]/g,'').split(/Executive Summary[:：]|执行摘要[:：]/i).at(-1).trim().split(/\n\s*\n/)[0];
    box.innerHTML = `<div class="identity"><h1></h1><span></span></div>
    <div class="quote"><strong id="price">—</strong><span id="move"></span><small id="asof"></small></div>
    <div class="periods"><div id="intervals"></div><div id="modes"><button aria-pressed="true" aria-label="折线图"><svg viewBox="0 0 24 24"><path d="M2 18l7-9 5 5 8-11"/></svg></button><button aria-pressed="false" aria-label="K线图"><svg viewBox="0 0 24 24"><path d="M7 3v4m0 10v4m10-20v5m0 7v5"/><rect x="4" y="7" width="6" height="10"/><rect x="14" y="6" width="6" height="7"/></svg></button></div></div>
    <div id="plot"><canvas aria-label="历史价格走势"></canvas><output hidden></output><span></span></div>
    <div class="brief-title"><h2>研究摘要</h2><button id="pdf"><svg><use href="#i-download"/></svg>导出 PDF</button></div>
    <div class="brief"><div><p></p><button id="read">阅读完整报告  ›</button></div><dl></dl></div>`;
    box.querySelector('h1').textContent = run.name || run.ticker;
    box.querySelector('.identity span').textContent = run.name ? run.ticker : '';
    el('asof').textContent = '分析日期 · '+run.analysis_date;
    box.querySelector('.brief p').textContent = excerpt.slice(0,240)+(excerpt.length>240?'…':'');
    const statusLine = text.split('## 证据与数据质量审查')[1];
    if (statusLine && /关键缺口|核对冲突|核对通过/.test(statusLine)) {
      const badge=document.createElement('small');
      badge.textContent=/关键缺口|核对冲突/.test(statusLine)?'需复核数据':'部分字段已核对';
      el('pdf').before(badge);
    }
    el('read').onclick = () => openReportWindow(run.run_id,false,true);
    el('pdf').onclick = () => openReportWindow(run.run_id,true,true);
    const metrics = [['分析日期',run.analysis_date],['报告章节',Object.values(sections).filter(Boolean).length+' 篇']];
    function updateFacts(items) {
      const dl=box.querySelector('dl');
      dl.replaceChildren();
      for (const [key,value] of items) {
        const cell=document.createElement('div'), dt=document.createElement('dt'), dd=document.createElement('dd');
        dt.textContent=key;dd.textContent=value;cell.append(dt,dd);dl.append(cell);
      }
    }
    updateFacts(metrics);
    initPlot(run, items=>updateFacts([...metrics,...items]));
  } catch {if(version===overviewVersion) box.innerHTML='<p>报告暂时无法打开。</p><button onclick="homePage()">重试</button>';}
}
let plotObserver;
function initPlot(run, facts) {
  const plot=el('plot'), canvas=plot.querySelector('canvas'), hint=plot.querySelector('output'), status=plot.querySelector('span');
  const buttons = [...el('modes').children];
  let mode=0, points=[], data, width, height, frameId;
  const fmt = x => Number(x.toFixed(4)).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:4});
  function draw(animate=false) {
    if (!points.length || !plot.clientWidth || !plot.isConnected) return;
    width=plot.clientWidth; height=plot.clientHeight;
    const ratio=2, ctx=canvas.getContext('2d');
    canvas.width=width*ratio; canvas.height=height*ratio;
    ctx.scale(ratio,ratio);
    const right=width-66, bottom=height-36;
    const high=Math.max(...points.map(p=>mode?p.high:p.close)), low=Math.min(...points.map(p=>mode?p.low:p.close));
    const spread=high-low || high*.02 || 1;
    const y=n=>18+(high-n)/spread*(bottom-30);
    const x=i=>8+(right-16)*(i+.5)/points.length;
    ctx.font='12px system-ui';ctx.fillStyle='#76767f';ctx.textBaseline='middle';
    for(let i=0;i<5;i++){
      const n=high-spread*i/4;
      ctx.fillText(n.toFixed(spread<.04?4:2),right+7,y(n));
      ctx.strokeStyle='#8d96a53b';ctx.setLineDash([3,4]);ctx.beginPath();ctx.moveTo(0,y(n));ctx.lineTo(right,y(n));ctx.stroke();
    }
    ctx.setLineDash([]);
    const count=Math.min(points.length,width<500?3:5);
    for(let i=0;i<count;i++){
      const j=Math.round(i*(points.length-1)/Math.max(1,count-1));
      ctx.fillText(points[j].date.slice(points.length>250?2:5),Math.min(right-54,Math.max(2,x(j)-16)),height-16);
    }
    if(mode){
      points.forEach((p,i)=>{
        ctx.fillStyle=ctx.strokeStyle=p.close>=p.open?'#e54648':'#14986c';
        const bar=Math.max(1,(right-16)/points.length*.65);
        ctx.beginPath();ctx.moveTo(x(i),y(p.low));ctx.lineTo(x(i),y(p.high));ctx.stroke();
        ctx.fillRect(x(i)-bar/2,y(Math.max(p.open,p.close)),bar,Math.max(1,Math.abs(y(p.close)-y(p.open))));
      });
    }else{
      const last=points.length-1;
      ctx.beginPath();points.forEach((p,i)=>ctx.lineTo(x(i),y(p.close)));
      ctx.lineWidth=2;ctx.lineJoin='round';ctx.strokeStyle='#087aff';ctx.stroke();
      ctx.lineTo(x(last),bottom);ctx.lineTo(x(0),bottom);ctx.closePath();
      const fill=ctx.createLinearGradient(0,0,0,bottom);
      fill.addColorStop(0,'#007aff49');fill.addColorStop(1,'#007aff03');ctx.fillStyle=fill;ctx.fill();
      for(const radius of [11,4.5]){
        ctx.beginPath();ctx.arc(x(last),y(points[last].close),radius,0,Math.PI*2);
        ctx.fillStyle=radius===11?'#007aff20':'#007aff';ctx.fill();
      }
    }
    if(animate && !reduced.matches) canvas.animate([{clipPath:'inset(0 100% 0 0)',opacity:.4},{clipPath:'inset(0)',opacity:1}],{duration:520,easing:'cubic-bezier(.2,.7,.3,1)'});
    currentSeries={id:run.run_id,canvas,data:{...data,candles:points},label:run.ticker+' · '+(mode?'K线':'收盘价')};
  }
  plotObserver?.disconnect();
  plotObserver=new ResizeObserver(()=>{cancelAnimationFrame(frameId);frameId=requestAnimationFrame(()=>draw());});
  plotObserver.observe(plot);
  canvas.onpointermove=e=>{
    if(!points.length)return;
    const i=Math.min(points.length-1,Math.max(0,Math.floor((e.offsetX-8)/(width-82)*points.length)));
    const p=points[i];
    hint.textContent=p.date+'　开 '+fmt(p.open)+'　高 '+fmt(p.high)+'　低 '+fmt(p.low)+'　收 '+fmt(p.close);
    hint.hidden=false;hint.style.left=Math.max(0,Math.min(width-hint.offsetWidth,e.offsetX-60))+'px';
  };
  canvas.onpointerleave=()=>hint.hidden=true;
  buttons.forEach((b,i)=>b.onclick=()=>{mode=i;buttons.forEach(x=>x.setAttribute('aria-pressed',String(x===b)));draw(true);});
  async function period(b,days){
    [...el('intervals').children].forEach(n=>n.setAttribute('aria-pressed',String(n===b)));
    if(!data || data.candles.length<days && data.requested<days) {
      chartRequest?.abort();
      const request = chartRequest = new AbortController();
      currentSeries=null;points=[];canvas.hidden=true;hint.hidden=true;
      facts([]);status.textContent='正在读取历史行情…';
      try {
        const res=await fetch('/api/kline/'+encodeURIComponent(run.ticker)+'?days='+Math.max(250,days)+'&end_date='+run.analysis_date,{signal:request.signal});
        const result=await res.json();
        if(request.signal.aborted || !plot.isConnected)return;
        if(!res.ok || !result.candles?.length || result.ticker!==run.ticker || result.as_of!==run.analysis_date) throw Error();
        data={...result,requested:Math.max(250,days)};
      }catch{
        if(!request.signal.aborted)status.textContent='行情暂不可用，点击周期重试';
        return;
      }
    }
    chartRequest?.abort();
    status.textContent='';canvas.hidden=false;
    points=data.candles.slice(-days);
    const last=points.at(-1), prev=points.at(-2);
    el('move').textContent="";
    el('price').textContent=fmt(last.close)+' '+(data.currency||'');
    if(prev?.close){
      const delta=last.close-prev.close, prefix=delta>=0?'+':'';
      el('move').textContent=prefix+fmt(delta)+'  ('+prefix+(delta/prev.close*100).toFixed(2)+'%)';
      el('move').style.color=delta>=0?'#e03b37':'#139261';
    }
    el('asof').textContent=last.date+' · '+(data.adjustment==='none'?'不复权':'复权');
    facts([['区间最高',fmt(Math.max(...points.map(c=>c.high)))],['区间最低',fmt(Math.min(...points.map(c=>c.low)))]]);
    draw(true);
    const sample=data.candles.slice(-60).map(c=>c.close);
    const lo=Math.min(...sample), range=Math.max(...sample)-lo||1;
    const spark=document.createElementNS('http://www.w3.org/2000/svg','svg');
    spark.setAttribute('viewBox','0 0 80 32');
    const path=document.createElementNS(spark.namespaceURI,'polyline');
    path.setAttribute('points',sample.map((n,i)=>[i*78/(sample.length-1||1),29-(n-lo)/range*26].join(',')).join(' '));
    spark.append(path);run.spark=spark;renderRecent();
  }
  for(const [text,days] of [['1周',5],['1月',20],['3个月',60],['6个月',120],['1年',250],['2年',500],['5年',1250]]){
    const b=document.createElement('button');b.textContent=text;b.onclick=()=>period(b,days);el('intervals').append(b);
  }
  el('intervals').children[2].click();
}
function archiveSnapshot(id){
  if(currentSeries?.id!==id)return null;
  const {data,label,canvas}=currentSeries;
  return {ticker:data.ticker,endDate:data.as_of,data,label,image:canvas.toDataURL()};
}
function addDiscard(row,record){
  const b=document.createElement('button');
  b.className='trash';b.innerHTML='<svg><use href="#i-trash"/></svg>删除';
  b.onclick=()=>{
    const id=record.run_id;
    el('discard-name').textContent=record.config.ticker+' · '+record.config.analysis_date+' · 已保存 '+(record.completed_reports||[]).length+' 个步骤';
    el('discard').showModal();
    el('confirm').onclick=async()=>{
      el('confirm').disabled=true;
      try{
        const res=await fetch('/api/runs/'+encodeURIComponent(id),{method:'DELETE',headers:{'X-Discard-Run':id}});
        if(!res.ok)throw Error((await res.json()).error);
        if(activeRunId===id){
          streamGeneration++;streamController?.abort();activeRunId=null;
          onComplete();fullReport='';reportSections={};renderFullReport();updateStats({});buildProgressGrid(true);
          el('messages-list').replaceChildren();el('kline-wrap').style.display='none';
          klineController?.abort();klineVersion++;klineSnapshot=null;
          setRunState('idle','准备就绪');switchTab('progress');
        }
        try {if(localStorage.getItem('tradingagents-active-run')===id)localStorage.removeItem('tradingagents-active-run');}catch{}
        if(!reduced.matches)await row.animate([{opacity:1},{opacity:0,transform:'translateX(18px)'}],180).finished;
        showToast('已删除该断点','success');
      }catch(err){showToast(err.message||'删除失败，请重试','error');}
      finally{el('confirm').disabled=false;el('discard').close();refreshRuns();}
    };
  };
  row.append(b);
}
el('lookup').oninput=renderRecent;
el('lookup').onkeydown=e=>{
  if(e.key==='Enter'&&el('lookup').value.trim()){
    const first=el('recent').querySelector('button');
    if(first)first.click();else configure(false,el('lookup').value.trim());
  }
};
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&narrow.matches)side(false);});
el('history').append(el('tab-history'));
el('tab-history').classList.remove('tab-content');
el('view-history').hidden=true;
document.querySelector('.current-research').append(el('btn-stop'));
showPage('home');
refreshLibrary();
