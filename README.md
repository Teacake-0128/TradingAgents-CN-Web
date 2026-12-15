# TradingAgents CN Web

**为中国 A 股特化的多智能体投研工作台，配有专门开发的中文网页版。**

从一只股票和一个分析日期开始，在同一页面查看 K 线、跟踪各分析师的进度、阅读多空双方的理由，再把研究报告导出为 PDF。保留命令行入口，也可以全程用浏览器操作。

[快速启动](#快速启动) · [A 股数据源与接口](docs/data.md) · [协作开发](CONTRIBUTING.md) · [隐私与安全](SECURITY.md)

## 这一版做了什么

| 研究环节 | A 股与 Web 版的处理 |
| --- | --- |
| 识别股票 | 识别沪、深、北市场代码，包括带前后缀的代码。保留前导零，例如 `000001` |
| 核对行情 | 新浪与腾讯日线交叉检查，标明行情来源、不复权口径与成交量单位。单源可用时保留核验限制 |
| 阅读财报 | 以披露日期裁剪数据，避免在历史分析中直接使用当时还没披露的报表 |
| 追踪事件 | 对照个股新闻、上市公司公告线索与市场快讯。公告线索需要回到原文核实 |
| 跟踪研究 | 专门开发的 Flask 网页通过 SSE 推送进度，支持暂停、断点续做、历史记录和打印导出 |

## 快速启动

建议使用 macOS 或 Linux 和 Python 3.12 以上版本。Windows 请使用 WSL2，网页任务管理依赖 Unix 文件锁。以下命令在同一个终端中运行。

```bash
git clone https://github.com/Teacake-0128/TradingAgents-CN-Web.git
cd TradingAgents-CN-Web
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e .
cp .env.example .env
python web/app.py
```

打开 [本地研究工作台](http://127.0.0.1:8787)。第一次可以先用 [600519 最近 20 根日线](http://127.0.0.1:8787/api/kline/600519?days=20) 检查行情通不通，这一步无需模型密钥。

1. 在项目根目录的 `.env` 中填写自己的 `DEEPSEEK_API_KEY` 或 `OPENAI_API_KEY`，保存后重启服务。已有配置时跳过上面的复制命令。
2. 在网页的模型设置中选择对应服务商及可用模型。若默认显示 ChatGPT，可切换服务商。登录能力取决于账户和服务可用性。
3. 输入股票代码和分析日期，选择分析师后开始研究。先用少量分析师试跑，模型调用可能产生费用。
4. 在「研究记录」里查看已完成的报告。导出 PDF 时，在浏览器打印对话框选择保存为 PDF。

需要更换行情源或接入自己的数据服务？见 [A 股接口指南](docs/data.md)。命令行用户可以在虚拟环境里运行 `tradingagents --help`。

## 协作与致谢

本项目由仓库维护者独立维护，基于 [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents) 的源代码和多智能体研究框架进行二次开发，与上游团队无官方隶属关系。感谢原作者和社区公开框架与研究成果。

**AI 编程协作者 · OpenAI Codex** 参与了本次开源整理、A 股数据源配置、网页访问保护、测试与文档编写。

原论文 · Yijia Xiao, Edward Sun, Di Luo, Wei Wang. [TradingAgents: Multi-Agents LLM Financial Trading Framework](https://arxiv.org/abs/2412.20138), 2024. 代码采用 [Apache 2.0](LICENSE)。

仅供研究和学习。模型可能误读信息，公开数据源可能延迟、中断或修订。历史分析无法保证完全消除前视偏差。输出不构成投资建议。
