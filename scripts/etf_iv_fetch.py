#!/usr/bin/env python3
"""SSE 期权隐含波动率曲面采集：按日抓上交所期权风险指标，落 parquet。

用法: python3 scripts/etf_iv_fetch.py 20261101 20261130 [--out-dir DIR]

日文件默认写入 $QORA_DATA_DIR/etf_option_iv/iv_YYYYMMDD.parquet，
数据根目录由环境变量 QORA_DATA_DIR 指定（默认 ./data）。
"""
import argparse
import os
import time
from pathlib import Path

import akshare as ak
import pandas as pd
import requests

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
OUT = DATA / "etf_option_iv"

# akshare 默认不设超时，SSE 限速时会把进程挂死；统一加超时
_orig = requests.Session.request


def _req(self, *a, **kw):
    kw.setdefault("timeout", (10, 40))
    return _orig(self, *a, **kw)


requests.Session.request = _req


def trade_days(start, end):
    cal = ak.tool_trade_date_hist_sina()
    d = pd.to_datetime(cal["trade_date"]).dt.strftime("%Y%m%d")
    return [x for x in d if start <= x <= end]


def parse(df):
    cid = df["CONTRACT_ID"].astype(str)
    out = pd.DataFrame({
        "date": df["TRADE_DATE"],
        "security_id": df["SECURITY_ID"],
        "contract": cid,
        "underlying": cid.str[:6],
        "cp": cid.str[6].map({"C": "call", "P": "put"}),
        "expiry": cid.str[7:11],
        "strike": cid.str[-4:].astype(float) / 1000,
        "delta": pd.to_numeric(df["DELTA_VALUE"], errors="coerce"),
        "gamma": pd.to_numeric(df["GAMMA_VALUE"], errors="coerce"),
        "vega": pd.to_numeric(df["VEGA_VALUE"], errors="coerce"),
        "theta": pd.to_numeric(df["THETA_VALUE"], errors="coerce"),
        "iv": pd.to_numeric(df["IMPLC_VOLATLTY"], errors="coerce"),
    })
    return out


def main(start, end, out_dir=OUT):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    days = trade_days(start, end)
    print(f"交易日 {len(days)} 天: {days[0]} ~ {days[-1]}", flush=True)
    got, fail = 0, []
    for i, d in enumerate(days):
        path = out_dir / f"iv_{d}.parquet"
        if path.exists():
            got += 1
            continue
        for attempt in range(3):
            try:
                raw = ak.option_risk_indicator_sse(date=d)
                if raw is None or raw.empty:
                    raise ValueError("empty")
                df = parse(raw)
                df.to_parquet(path, index=False, compression="snappy")
                got += 1
                print(f"[{i+1}/{len(days)}] {d} rows={len(df)}", flush=True)
                break
            except Exception as e:
                if attempt == 2:
                    fail.append((d, type(e).__name__))
                    print(f"[{i+1}/{len(days)}] {d} FAIL {type(e).__name__}", flush=True)
                else:
                    time.sleep(2 * (attempt + 1))
    print(f"完成 {got} 天, 失败 {len(fail)}: {fail[:5]}", flush=True)


def cli():
    ap = argparse.ArgumentParser(description="按日采集上交所 ETF 期权风险指标到 parquet")
    ap.add_argument("start", help="起始交易日 YYYYMMDD")
    ap.add_argument("end", help="结束交易日 YYYYMMDD")
    ap.add_argument("--out-dir", default=str(OUT),
                    help="日文件输出目录（默认 $QORA_DATA_DIR/etf_option_iv）")
    a = ap.parse_args()
    main(a.start, a.end, a.out_dir)


if __name__ == "__main__":
    cli()
