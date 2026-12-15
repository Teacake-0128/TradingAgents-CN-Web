# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Do not inject live-only tools into historical analyses."""
import pandas as pd
from .config import get_config


def historical_live_notice():
    day = get_config().get('analysis_date')
    if not day:
        return None
    try:
        requested = pd.Timestamp(day).date()
    except (ValueError, TypeError):
        return 'NO_DATA_AVAILABLE: 无效的分析基准日，未请求实时数据。'
    today = pd.Timestamp.now(tz='Asia/Shanghai').date()
    if requested < today:
        return ('NO_DATA_AVAILABLE: 此工具只提供当前数据，不能用于历史分析日 ' + str(day)
                + '。未请求实时结果，避免把之后的信息带入历史判断。')
    return None
