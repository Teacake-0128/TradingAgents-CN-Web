# TradingAgents CN Web edition | adapted from or added to TauricResearch/TradingAgents (Apache-2.0).
"""Run the optional native THS library in a killable, bounded process.

The C library can ignore Python socket timeouts. Keep its connection and
credentials inside the child; stdout contains only a small JSON protocol.
"""
from __future__ import annotations

from datetime import datetime
import json
import logging
import os
import sys

ALLOWED_METHODS = {
    "news", "ths_concept", "ths_industry", "block_constituents",
    "wencai_nlp", "klines", "market_data_cn",
}


def _decode(value):
    if isinstance(value, dict) and set(value) == {"datetime"}:
        return datetime.fromisoformat(value["datetime"])
    return value


def main():
    logging.disable(logging.CRITICAL)
    try:
        request = json.load(sys.stdin)
        method = request["method"]
        if method not in ALLOWED_METHODS:
            raise ValueError("Unsupported SDK method")
        from thsdk import THS
        username, password = os.getenv("THS_USERNAME"), os.getenv("THS_PASSWORD")
        client = THS({"username": username, "password": password,
                      "mac": os.getenv("THS_MAC")}) if username and password else THS()
        connected = client.connect(max_retries=1)
        if getattr(connected, "error", None):
            raise ConnectionError("THS connection failed")
        args = [_decode(value) for value in request.get("args", [])]
        kwargs = {key: _decode(value) for key, value in request.get("kwargs", {}).items()}
        response = getattr(client, method)(*args, **kwargs)
        frame = getattr(response, "df", None)
        if getattr(response, "error", None) or frame is None or frame.empty:
            raise ValueError("SDK returned no valid data")
        result = {"ok": True, "frame": frame.to_json(orient="split", date_format="iso")}
    except Exception as exc:
        # Exception messages may contain authentication details.
        result = {"ok": False, "error": type(exc).__name__}
    print("SDK_RESULT " + json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
