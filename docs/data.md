# A 股数据怎么接

## 在网页中更换数据源

默认 HTTP 路径无需行情密钥。在根目录 `.env` 修改以下变量，保存后重启 `python web/app.py`。名称区分大小写，按逗号分隔。列出的值也是各项支持的来源。

| 变量 | 默认顺序 | 用途 |
| --- | --- | --- |
| `TRADINGAGENTS_CN_PRICES` | `sina,tencent` | 不复权日线，第二个可用来源核对近期价格 |
| `TRADINGAGENTS_CN_STATEMENTS` | `sina,eastmoney` | 财务报表与披露日期 |
| `TRADINGAGENTS_CN_NEWS` | `sina,eastmoney_announcements` | 个股新闻、公告线索 |
| `TRADINGAGENTS_CN_GLOBAL_NEWS` | `sina,ths_http` | 财经快讯 |

例如把行情改为腾讯优先，使用 `TRADINGAGENTS_CN_PRICES=tencent,sina`。只填 `tencent` 会失去第二来源核验。超时秒数由 `TRADINGAGENTS_A_SHARE_TIMEOUT_SECONDS` 控制，默认 8。第三方接口可能限流，使用者需自行确认数据授权和使用条款。

## 读出本机日线

```bash
curl 'http://127.0.0.1:8787/api/kline/000001?days=30&end_date=2025-12-31'
```

`days` 取 1 到 1250，截止日期可省略，不能晚于今天。成功时看 `source`、`currency`、`adjustment`、`volume_unit` 与 `candles`。成交量为股，价格不复权。400 先检查代码、日期和天数，503 检查网络或切换来源。北交所代码可识别，实际覆盖取决于供应商。

## 增加自己的供应商

- [代码识别](../tradingagents/dataflows/symbol_utils.py) 与 [工具路由](../tradingagents/dataflows/interface.py) 决定是否进入 A 股分支。保留字符串代码，避免丢失深市前导零。
- [行情适配器](../tradingagents/dataflows/a_share_vendor.py) 中参照 `_sina_prices(symbol, start, end)`，将数据整理为 Date、Open、High、Low、Close、Volume，转换成交量单位后调用 `_validate_prices`。把函数注册到 `load_a_share_ohlcv` 的 prices 映射，再在本机配置来源名。图表与分析共用这个入口。
- [校验规则](../tradingagents/dataflows/a_share_checks.py) 和 [财报测试](../tests/test_a_share_statement_contract.py) 给出交叉核验及历史可见性的约束。新供应商应测试停牌、空响应、重复日期和披露日越界。

## 可选 SDK

[独立适配器](../tradingagents/dataflows/ashare_data.py) 支持 [AKShare](https://akshare.akfamily.xyz/) 与 [Tushare Pro](https://tushare.pro/)。在虚拟环境单独安装相应包，例如 `python -m pip install tushare`，在本机配置 `TUSHARE_TOKEN` 后运行以下 Python 示例。此调用使用供应商原始单位，不会自动替换网页的日线源。

```python
from dotenv import load_dotenv
from tradingagents.dataflows.ashare_data import AShareDataProvider

load_dotenv(".env")
feed = AShareDataProvider("tushare")
data = feed.get_stock_prices("600519.SH", "2025-12-01", "2025-12-31")
print(len(data["data"]) if data else "请核对接口权限和日期")
```

[通达信适配器](../tradingagents/dataflows/tdx_vendor.py) 依赖 tdxquant 与已启动的本地服务，默认 `TDX_BASE_URL=http://127.0.0.1:17709`。[同花顺桥接](../tradingagents/dataflows/sdk_bridge.py) 需要兼容的 thsdk 和相应授权，可配置 THS_USERNAME、THS_PASSWORD、THS_MAC。原生增强默认关闭。上述 SDK 均非基础网页的启动条件。
