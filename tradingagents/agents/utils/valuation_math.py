# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Arithmetic for analyst-supplied inputs, never a market data receipt."""
import math

from langchain_core.tools import tool


@tool
def valuation_math(basis: str, price: float | None = None, eps_ttm: float | None = None,
                   book_per_share: float | None = None, net_income: float | None = None,
                   opening_equity: float | None = None, closing_equity: float | None = None,
                   fcfe_per_share: float | None = None, growth: float | None = None,
                   discount: float | None = None, terminal_growth: float | None = None) -> str:
    """Compute PE/PB, period ROE and optional 5-year equity DCF sensitivity.
    Cite sources, dates and assumptions in basis. Use same currency/share basis,
    period parent profit and beginning/end parent equity in the same units.
    DCF requires positive annual free cash flow to equity per share, growth,
    cost of equity and terminal growth in decimals. Omit unsupported inputs.
    """
    inputs = {k: v for k, v in locals().items() if k != 'basis' and v is not None}
    if not basis.strip() or not all(math.isfinite(x) for x in inputs.values()):
        return '计算受限：缺少依据或数值无效。'
    if any(abs(x) > 1e30 or 0 < abs(x) < 1e-20 for x in inputs.values()):
        return '计算受限：输入超出支持范围。'
    lines = []
    if price is not None and price > 0:
        for label, divisor in [('PE（价格 ÷ TTM每股收益）', eps_ttm), ('PB（价格 ÷ 每股净资产）', book_per_share)]:
            if divisor and divisor > 0:
                lines.append(f'{label} {price/divisor:.2f} 倍')
    if net_income is not None and min(opening_equity or 0, closing_equity or 0) > 0:
        lines.append(f'期间 ROE（归母净利 ÷ 期初期末归母权益均值，未年化）{net_income/((opening_equity+closing_equity)/2):.2%}')
    if None not in (fcfe_per_share, growth, discount, terminal_growth):
        if fcfe_per_share > 0 and -1 < growth <= 10 and terminal_growth > -1 and max(0, terminal_growth) < discount <= 10:
            lines.append('每股股权现金流折现情景（前五年现值之和 + 第六年现金流 ÷（折现率 − 永续增长率）折现至今）')
            for rate in (discount-.01, discount, discount+.01):
                if rate <= max(0, terminal_growth):
                    continue
                ratio = (1+growth)/(1+rate)
                pv = sum(ratio**year for year in range(1,6))
                pv += ratio**5 * (1+terminal_growth)/(rate-terminal_growth)
                lines.append(f'折现率 {rate:.2%}，每股 {pv*fcfe_per_share:.2f}')
        else:
            lines.append('折现条件无效，未估值。')
    return '\n'.join(['情景计算，输入由模型提供，未经独立核验。', basis, str(inputs),
                      *(lines or ['无适用指标，请检查分母及输入。'])])
