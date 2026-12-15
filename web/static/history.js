// TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
let historyRequestVersion = 0;
async function loadCompletedRuns(page = 1) {
  const version = ++historyRequestVersion;
  const list = document.getElementById('history-list');
  const pages = document.getElementById('history-pages');
  list.textContent = '正在读取已保存报告…'; pages.replaceChildren();
  try {
    const response = await fetch(`/api/completed-runs?page=${page}&per_page=20`);
    if (!response.ok) throw new Error('读取失败');
    const data = await response.json();
    if (version !== historyRequestVersion) return;
    list.replaceChildren();
    if (!data.runs.length) list.textContent = '暂无已完成分析。完成后的报告会保存在这里。';
    data.runs.forEach(run => {
      const card = document.createElement('article'); card.className = 'history-card';
      const info = document.createElement('div');
      const title = document.createElement('h3'); title.textContent = `${run.ticker} · ${run.analysis_date}`;
      const stamp = document.createElement('p');
      const date = new Date(run.completed_at); stamp.textContent = `完成时间：${Number.isNaN(date.getTime()) ? run.completed_at : date.toLocaleString('zh-CN')}`;
      info.append(title, stamp); card.append(info);
      const actions = document.createElement('div'); actions.className = 'history-actions';
      if (run.has_report) {
        const overview = document.createElement('button');
        overview.textContent = '研究概览';
        overview.onclick = () => openOverview(run);
        actions.append(overview);
      }
      [['查看报告',false],['导出PDF / 打印',true]].forEach(([label,print]) => {
        const button = document.createElement('button'); button.textContent = label;
        button.disabled = !run.has_report;
        button.onclick = () => print ? openReportWindow(run.run_id, true, true) : openReportWindow(run.run_id, false, true);
        actions.append(button);
      });
      if (!run.has_report) { const note = document.createElement('p'); note.textContent = '此历史任务没有可导出的保存正文。'; info.append(note); }
      card.append(actions); list.append(card);
    });
    const label = document.createElement('span'); label.textContent = `共 ${data.total} 份 · 第 ${data.page} 页`; pages.append(label);
    [['上一页',page-1,page<=1],['下一页',page+1,!data.has_more]].forEach(([title,next,disabled]) => {
      const button = document.createElement('button'); button.textContent=title;button.disabled=disabled;
      button.onclick=()=>loadCompletedRuns(next);pages.append(button);
    });
  } catch (error) {
    if (version !== historyRequestVersion) return;
    list.textContent = '已完成报告读取失败，请点击“刷新列表”重试。';
  }
}
