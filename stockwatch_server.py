#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
個股買點觀測 · Python 資料橋接服務
=====================================
抓取台股 2454（聯發科）、2330（台積電）的：
    現價、昨收、月線 MA20、季線 MA60、布林下軌
並以帶有 CORS 標頭的 JSON 對外提供，讓買點觀測 HTML 自動帶入。

資料源：Yahoo Finance（透過 yfinance，於伺服器端抓取，不受瀏覽器 CORS 限制）
        台股報價通常延遲約 15 分鐘，對紀律型看盤足夠；均線每日收盤後才變。

安裝套件：
    pip install yfinance pandas

兩種用法
--------
1) 服務模式（推薦，最省事）：
       python3 stockwatch_server.py
   會在 http://localhost:8787/quotes 提供 JSON。
   HTML 開啟時會自動去打它。資料快取 5 分鐘，重複開不會狂抓。

2) 單次模式（適合排程每日跑一次，產生靜態檔）：
       python3 stockwatch_server.py --once
   會在同目錄寫出 data.json，HTML 也能直接讀這個檔。

排程（每日收盤後更新一次）
--------------------------
macOS / Linux crontab（每個交易日 14:00 跑一次）：
    0 14 * * 1-5  cd /你的路徑 && /usr/bin/python3 stockwatch_server.py --once
Windows 工作排程器：
    建立每日 14:00 觸發，動作執行 python stockwatch_server.py --once
"""

import sys
import json
import time
import datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import yfinance as yf

# ── 設定 ───────────────────────────────────────────────
PORT = 8787
CACHE_SECONDS = 300          # 服務模式下的快取秒數（避免頻繁抓取）
TICKERS = {"2454": "2454.TW", "2330": "2330.TW"}
BB_PERIOD = 20               # 布林通道週期
BB_MULT = 2.0                # 布林通道倍數（下軌 = 月線 − 2×標準差）
TZ = dt.timezone(dt.timedelta(hours=8))   # 台北時間


def _round(x, nd=2):
    try:
        return round(float(x), nd)
    except Exception:
        return None


def fetch_one(code: str, yf_symbol: str) -> dict:
    """抓單一檔並計算所有關卡數字。全部由日 K 歷史算出，穩定可靠。"""
    tk = yf.Ticker(yf_symbol)
    # 取近 6 個月日 K，足以算出季線(60日)與布林(20日)
    hist = tk.history(period="6mo", interval="1d", auto_adjust=False)
    if hist is None or hist.empty or len(hist) < 20:
        raise RuntimeError(f"{code} 歷史資料不足")

    close = hist["Close"].dropna()
    last_close = float(close.iloc[-1])
    prev_close = float(close.iloc[-2])

    ma20 = float(close.tail(20).mean())
    ma60 = float(close.tail(60).mean()) if len(close) >= 60 else float(close.mean())
    std20 = float(close.tail(BB_PERIOD).std(ddof=0))   # 用母體標準差，與多數看盤軟體一致
    bb_lower = ma20 - BB_MULT * std20

    # 盤中時嘗試用即時價覆蓋 last_close（更貼近當下）
    price = last_close
    try:
        fi = tk.fast_info
        lp = getattr(fi, "last_price", None) or fi.get("last_price")
        if lp:
            price = float(lp)
        pc = getattr(fi, "previous_close", None) or fi.get("previous_close")
        if pc:
            prev_close = float(pc)
    except Exception:
        pass  # 抓不到即時價就用日 K 收盤，沒關係

    return {
        "price": _round(price),
        "prev": _round(prev_close),
        "ma20": _round(ma20),
        "ma60": _round(ma60),
        "bbLower": _round(bb_lower),
    }


def build_payload() -> dict:
    stocks = {}
    errors = {}
    for code, sym in TICKERS.items():
        try:
            stocks[code] = fetch_one(code, sym)
        except Exception as e:
            errors[code] = str(e)
    return {
        "updated": dt.datetime.now(TZ).isoformat(timespec="seconds"),
        "stocks": stocks,
        "errors": errors or None,
    }


# ── 服務模式 ───────────────────────────────────────────
_cache = {"ts": 0.0, "data": None}


def get_cached() -> dict:
    now = time.time()
    if _cache["data"] is None or (now - _cache["ts"]) > CACHE_SECONDS:
        _cache["data"] = build_payload()
        _cache["ts"] = now
    return _cache["data"]


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body=b"", ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")   # 讓任何來源的 HTML 都能抓
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/quotes", "/", "/data.json"):
            data = get_cached()
            self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        elif path == "/refresh":
            _cache["ts"] = 0            # 強制重抓
            data = get_cached()
            self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        else:
            self._send(404, b'{"error":"not found"}')

    def log_message(self, *args):
        pass  # 靜音，避免洗版


def serve():
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"個股買點觀測服務已啟動  →  http://localhost:{PORT}/quotes")
    print(f"快取 {CACHE_SECONDS} 秒；強制刷新請開 http://localhost:{PORT}/refresh")
    print("按 Ctrl+C 停止。")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


def main():
    if "--once" in sys.argv:
        data = build_payload()
        with open("data.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        print("\n已寫出 data.json")
    else:
        serve()


if __name__ == "__main__":
    main()
