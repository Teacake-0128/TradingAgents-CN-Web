// TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
function composeReport(reportSections) {
  const titles = {
    market_report: '## 市场分析',
    sentiment_report: '## 新闻语气与情绪代理',
    news_report: '## 新闻分析',
    fundamentals_report: '## 基本面分析',
    compliance_report: '## 合规核查',
    modeler_report: '## 财务建模',
    valuation_report: '## 估值分析',
    competitive_report: '## 竞争格局',
    catalyst_report: '## 催化剂追踪',
    investment_plan: '## 研究团队决策',
    trader_investment_plan: '## 交易团队计划',
    final_trade_decision: '## 投资组合管理决策',
  };

  const order = ['market_report', 'sentiment_report', 'news_report', 'fundamentals_report',
                 'compliance_report', 'modeler_report', 'valuation_report', 'competitive_report', 'catalyst_report',
                 'investment_plan', 'trader_investment_plan', 'final_trade_decision'];

  return order
    .filter(key => reportSections[key])
    .map(key => `${titles[key] || '## ' + key}\n\n${reportSections[key]}`)
    .join('\n\n---\n\n');

}

function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}

function simpleMarkdown(text) {
  if (!text) return '';
  const lines = String(text).replace(/\r\n?/g, '\n').split('\n');
  const inline = value => {
    const code = [];
    let html = escapeHtml(value).replace(/`([^`]+)`/g, (_, content) => {
      code.push(`<code>${content}</code>`);
      return `\u0000${code.length - 1}\u0000`;
    });
    html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_, label, url) => `<a href="${url.replace(/"/g, '&quot;')}" rel="noreferrer">${label}</a>`)
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/\*(.+?)\*/g, '<em>$1</em>');
    return html.replace(/\u0000(\d+)\u0000/g, (_, index) => code[Number(index)]);
  };
  const cells = line => line.trim().replace(/^\|/, '').replace(/\|$/, '').split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, '|'));
  const tableAt = index => lines[index]?.includes('|') && lines[index + 1]?.includes('-') && cells(lines[index + 1]).every(cell => /^:?-{3,}:?$/.test(cell));
  const rule = line => /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line);
  const list = line => /^\s*(?:[-*+]\s+|\d+[.)]\s+)/.test(line);
  const blockAt = index => /^\s*#{1,6}\s+|^\s*```|^\s*>/.test(lines[index]) || rule(lines[index]) || list(lines[index]) || tableAt(index);
  const blocks = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) { index++; continue; }
    if (/^\s*```/.test(line)) {
      const code = [];
      index++;
      while (index < lines.length && !/^\s*```/.test(lines[index])) code.push(lines[index++]);
      if (index < lines.length) index++;
      blocks.push(`<pre><code>${escapeHtml(code.join('\n'))}</code></pre>`);
      continue;
    }
    const heading = line.match(/^\s*(#{1,6})\s+(.+)$/);
    if (heading) { blocks.push(`<h${heading[1].length}>${inline(heading[2])}</h${heading[1].length}>`); index++; continue; }
    if (rule(line)) { blocks.push('<hr>'); index++; continue; }
    if (tableAt(index)) {
      const headers = cells(line);
      const alignment = cells(lines[index + 1]).map(cell => cell.endsWith(':') ? (cell.startsWith(':') ? 'center' : 'right') : 'left');
      index += 2;
      const rows = [];
      while (index < lines.length && lines[index].trim() && lines[index].includes('|')) {
        const values = cells(lines[index++]);
        rows.push(`<tr>${headers.map((_, column) => `<td style="text-align:${alignment[column] || 'left'}">${inline(values[column] || '')}</td>`).join('')}</tr>`);
      }
      blocks.push(`<div class="table-wrap"><table><thead><tr>${headers.map((header,column) => `<th style="text-align:${alignment[column] || 'left'}">${inline(header)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`);
      continue;
    }
    if (list(line)) {
      const ordered = /^\s*\d+[.)]\s+/.test(line);
      const tag = ordered ? 'ol' : 'ul';
      const items = [];
      while (index < lines.length && (ordered ? /^\s*\d+[.)]\s+/ : /^\s*[-*+]\s+/).test(lines[index])) {
        items.push(`<li>${inline(lines[index++].replace(/^\s*(?:[-*+]|\d+[.)])\s+/, ''))}</li>`);
      }
      blocks.push(`<${tag}>${items.join('')}</${tag}>`);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const quote = [];
      while (index < lines.length && /^\s*>/.test(lines[index])) quote.push(inline(lines[index++].replace(/^\s*>\s?/, '')));
      blocks.push(`<blockquote>${quote.join('<br>')}</blockquote>`);
      continue;
    }
    const paragraph = [inline(line)];
    index++;
    while (index < lines.length && lines[index].trim() && !blockAt(index)) paragraph.push(inline(lines[index++]));
    blocks.push(`<p>${paragraph.join('<br>')}</p>`);
  }
  return blocks.join('\n');
}

