#!/usr/bin/env python3
"""缺口补全：按交易日历找出所有缺失日期，新的优先，多轮重试，直到补齐。

用法: python3 scripts/gap_fill.py [--start YYYYMMDD] [--out-dir DIR]
"""
import argparse
import os
import sys
import time
from pathlib import Path

import pandas as pd

try:
    from etf_iv_fetch import parse, trade_days
except ImportError:  # 被别处 import 时，同目录脚本不在 sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from etf_iv_fetch import parse, trade_days

import akshare as ak

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
OUT = DATA / "etf_option_iv"
START = "20150209"


def missing(start, out_dir):
    days = trade_days(start, pd.Timestamp.now().strftime("%Y%m%d"))
    return [d for d in days if not (Path(out_dir) / f"iv_{d}.parquet").exists()]


def main(start=START, out_dir=OUT):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    done = 0
    m = []
    for p in range(4):
        m = missing(start, out_dir)
        if not m:
            break
        m.sort(reverse=True)
        print(f"第{p+1}轮：缺失 {len(m)} 天（{m[-1]}~{m[0]}）", flush=True)
        for d in m:
            try:
                raw = ak.option_risk_indicator_sse(date=d)
                if raw is None or raw.empty:
                    raise ValueError("empty")
                parse(raw).to_parquet(out_dir / f"iv_{d}.parquet", index=False, compression="snappy")
                done += 1
                if done % 20 == 0:
                    print(f"  {d} ok 本轮回补 {done}", flush=True)
            except Exception as e:
                print(f"  {d} FAIL {type(e).__name__}", flush=True)
        time.sleep(5)
    print(f"收工：本轮补 {done} 天，仍缺 {len(missing(start, out_dir))} 天", flush=True)


def cli():
    ap = argparse.ArgumentParser(description="按交易日历补齐缺失的日 IV 文件")
    ap.add_argument("--start", default=START, help="起始交易日 YYYYMMDD")
    ap.add_argument("--out-dir", default=str(OUT),
                    help="日文件目录（默认 $QORA_DATA_DIR/etf_option_iv）")
    a = ap.parse_args()
    main(a.start, a.out_dir)


if __name__ == "__main__":
    cli()
