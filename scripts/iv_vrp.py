#!/usr/bin/env python3
"""VRP = 30 天恒定到期 ATM IV − 已实现波动率(20日, 年化)。

用法: python3 scripts/iv_vrp.py [--src FILE] [--out FILE]

默认读取 $QORA_DATA_DIR/etf_iv_skew.parquet，输出 $QORA_DATA_DIR/etf_iv_vrp.parquet。
已实现波动率来自 akshare 的 ETF 日线（需要联网）。
"""
import argparse
import os
from pathlib import Path

import numpy as np
import pandas as pd
import akshare as ak

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
SKEW = DATA / "etf_iv_skew.parquet"
OUT = DATA / "etf_iv_vrp.parquet"
ETF = {"510050": "sh510050", "510300": "sh510300", "510500": "sh510500",
       "588000": "sh588000", "588080": "sh588080"}


def rv_series(sym):
    d = ak.fund_etf_hist_sina(symbol=sym)[["date", "close"]].copy()
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values("date")
    r = np.log(d.close / d.close.shift(1))
    for n in (10, 20, 60):
        d[f"rv{n}"] = r.rolling(n).std() * np.sqrt(252)
    return d[["date", "rv10", "rv20", "rv60"]]


def main(skew=SKEW, out=OUT):
    skew, out = Path(skew), Path(out)
    if not skew.exists():
        raise SystemExit(f"找不到 {skew}，请先运行 scripts/iv_skew.py")
    cm = pd.read_parquet(skew)
    cm["date"] = pd.to_datetime(cm.date)
    out_rows = []
    for u, sym in ETF.items():
        rv = rv_series(sym)
        m = cm[cm.underlying == u].merge(rv, on="date", how="left")
        m["vrp20"] = m.atm30 - m.rv20
        m["vrp10"] = m.atm30 - m.rv10
        m["vrp_ratio"] = m.atm30 / m.rv20
        out_rows.append(m)
    df = pd.concat(out_rows, ignore_index=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)

    last = df[df.date == df.date.max()].set_index("underlying")
    print("== 最新一日（%s）" % df.date.max().date())
    tab = last[["atm30", "rv20", "vrp20", "vrp_ratio"]].copy()
    tab["vrp分位"] = [float((df[df.underlying == u].vrp20.dropna() <= v).mean()) for u, v in tab.vrp20.items()]
    tab["rv20分位"] = [float((df[df.underlying == u].rv20.dropna() <= v).mean()) for u, v in tab.rv20.items()]
    print(tab.round(3).to_string())

    print("\n== VRP 历史特征")
    for u, s in df.groupby("underlying"):
        v = s.vrp20.dropna()
        print(f"{u}: 均值 {v.mean():+.3f} | 中位 {v.median():+.3f} | VRP>0 占比 {(v > 0).mean():.0%} | 最高 {v.max():+.3f} | 最低 {v.min():+.3f} | 样本 {len(v)}")

    print("\n== VRP 处于最低 20% 的日期（买波动便宜）")
    for u, s in df.groupby("underlying"):
        v = s.dropna(subset=["vrp20"])
        thr = v.vrp20.quantile(0.2)
        lo = v[v.vrp20 <= thr].sort_values("vrp20").head(3)
        print(u, "阈值", round(thr, 3), "|", ", ".join(f"{r.date.date()}:{r.vrp20:+.3f}" for r in lo.itertuples()))


def cli():
    ap = argparse.ArgumentParser(description="计算 VRP（ATM30 IV − 20 日已实现波动率）")
    ap.add_argument("--src", default=str(SKEW), help="skew parquet")
    ap.add_argument("--out", default=str(OUT), help="输出 VRP parquet")
    a = ap.parse_args()
    main(a.src, a.out)


if __name__ == "__main__":
    cli()
