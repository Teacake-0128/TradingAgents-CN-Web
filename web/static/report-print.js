// TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
let printReportData;
let chartReady;
function preparePrintTables() {
  // Keep the first label column on each necessary block of a wide table.
  document.querySelectorAll('#report-content table').forEach(table => {
    const rows = [...table.rows];
    const count = rows[0]?.cells.length || 0;
    if (count <= 5) return;
    const wrap = table.closest('.table-wrap');
    const fragment = document.createDocumentFragment();
    for (let start = 1; start < count; start += 4) {
      const clone = table.cloneNode(true);
      [...clone.rows].forEach(row => [...row.cells].forEach((cell,index) => {
        if (index !== 0 && (index < start || index >= start + 4)) cell.remove();
      }));
      const caption = document.createElement('p');
      caption.className = 'table-continuation';
      caption.textContent = `宽表分块 ${Math.ceil(start / 4)} · 保留项目列与全部数据`;
      fragment.append(caption, clone);
    }
    wrap.replaceChildren(fragment);
  });
}
function compatibleSnapshot(snapshot, report) {
  if (!snapshot || snapshot.ticker !== report.ticker || snapshot.endDate !== report.date) return false;
  const data = snapshot.data;
  if (!data || (data.as_of && data.as_of !== report.date) || data.ticker !== report.ticker || !Array.isArray(data.candles) || !data.candles.length) return false;
  if (data.candles.some(c => !/^\d{4}-\d{2}-\d{2}$/.test(c.date) || c.date > report.date ||
      !['open','close','low','high','volume'].every(k => typeof c[k] === 'number' && Number.isFinite(c[k])) ||
      Math.min(c.open,c.close,c.low,c.high) <= 0 || c.volume < 0 || c.low > Math.min(c.open,c.close) || c.high < Math.max(c.open,c.close))) return false;
  return typeof snapshot.image === 'string' && snapshot.image.length <= 10000000 && /^data:image\/png;base64,[a-zA-Z0-9+/=]+$/.test(snapshot.image);
}
async function installChart(snapshot) {
  if (!compatibleSnapshot(snapshot, printReportData)) {
    document.getElementById('chart-note').textContent = '行情图未提供或标的 / 分析日期不一致，已省略图表；完整报告正文保持不变。';
    return;
  }
  const image = document.getElementById('chart-image');
  image.src = snapshot.image;
  try { await image.decode(); } catch (_) { return; }
  document.getElementById('report-chart').hidden = false;
  document.getElementById('chart-note').hidden = true;
  const data = snapshot.data;
  const dates = data.candles.map(c => c.date).sort();
  document.getElementById('chart-caption').textContent = `${snapshot.label || data.ticker} · 行情整体数据范围 ${dates[0]} 至 ${dates.at(-1)} · 币种 ${data.currency || '未注明'} · 来源 ${data.source || '未注明'} · ${data.adjustment === 'none' ? '不复权' : data.adjustment || '复权方式未注明'} · 图片保留网页当前缩放范围；标价为整体行情最后一日`;
}
function initializePrintReport(report) {
  printReportData = report;
  document.getElementById('report-content').innerHTML = simpleMarkdown(composeReport(report.sections));
  preparePrintTables();
  const origin = window.location.origin;
  let resolveChart;
  chartReady = new Promise(resolve => { resolveChart = resolve; });
  const receive = async event => {
    if (event.origin !== origin || event.source !== window.opener || event.data?.type !== 'report-chart' || event.data.runId !== report.runId) return;
    window.removeEventListener('message', receive);
    await installChart(event.data.snapshot);
    resolveChart();
  };
  window.addEventListener('message', receive);
  if (window.opener) window.opener.postMessage({type:'report-ready',runId:report.runId},origin);
  setTimeout(() => { window.removeEventListener('message',receive); resolveChart(); },2500);
  chartReady.then(() => {
    const button = document.getElementById('print-button');
    button.disabled = false;
    button.textContent = '导出PDF / 打印';
    if (new URLSearchParams(window.location.search).get('print') === '1') printReport();
  });
}
async function printReport() {
  await chartReady;
  if (document.fonts?.ready) await document.fonts.ready;
  window.print();
}
