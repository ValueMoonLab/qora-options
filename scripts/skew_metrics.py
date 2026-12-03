#!/usr/bin/env python3
"""30 天恒定到期 skew 三件套：skew_25d / risk_reversal / butterfly。

输入：合并表 ``$QORA_DATA_DIR/etf_option_iv.parquet``（可用 --src 覆盖）。
输出：``$QORA_DATA_DIR/skew_metrics.parquet``，列：
``date, underlying, skew_25d, risk_reversal, butterfly``。

定义（均在 30 天恒定到期口径下，复用 iv_skew 的 expiry_date / interp_side /
per_expiry_metrics / constant_maturity_30）：
- ``IV25c`` = 0.25Δ call 的 IV，``IV25p`` = 0.25Δ put 的 IV，
  ``ATM`` = 0.50Δ call 与 put IV 的均值（单项缺失时为另一项）。
- ``skew_25d      = IV25p - IV25c``
- ``risk_reversal = IV25c - IV25p``（与 skew_25d 符号相反）
- ``butterfly     = (IV25c + IV25p) / 2 - ATM``

Δ 插值只在当日该 (underlying, expiry) 的实测 |Δ| 覆盖区间内进行，区间外为
NaN、不外推；三件套的任一分量缺失时该值为 NaN。逐到期指标再按 iv_skew 的
30 天恒定到期逻辑换算（ATM 总方差插值，RR/BF 线性；区间外回退最近期限）。

内存安全：先用 ``pyarrow`` 只读 date 列得到日期清单，再按日期窗口用
``pq.read_table(filters=...)`` 分批读取所需列，绝不一次性载入全量合并表。

用法: python3 scripts/skew_metrics.py [--src FILE] [--out FILE] [--days N]
"""
import argparse
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent))
import iv_skew  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
SRC = DATA / "etf_option_iv.parquet"
OUT = DATA / "skew_metrics.parquet"

READ_COLS = ["date", "underlying", "expiry", "cp", "delta", "iv"]
OUT_COLS = ["date", "underlying", "skew_25d", "risk_reversal", "butterfly"]


def _empty_out():
    return pd.DataFrame({
        "date": pd.Series(dtype="datetime64[ns]"),
        "underlying": pd.Series(dtype="object"),
        "skew_25d": pd.Series(dtype="float64"),
        "risk_reversal": pd.Series(dtype="float64"),
        "butterfly": pd.Series(dtype="float64"),
    })


def unique_dates(src):
    """只读 date 一列，返回升序唯一交易日（内存开销与全表行数线性但仅一列）。"""
    dates = pd.to_datetime(pq.read_table(src, columns=["date"])
                           .column("date").to_pandas())
    return np.sort(pd.Index(dates.dropna().unique()).to_numpy())


def read_window(src, dates):
    """读取给定日期窗口内所需的 6 列，并精确过滤到 dates 集合。"""
    lo = pd.Timestamp(dates[0]).to_pydatetime()
    hi = (pd.Timestamp(dates[-1]) + pd.Timedelta(days=1)).to_pydatetime()
    table = pq.read_table(
        src, columns=READ_COLS,
        filters=[("date", ">=", lo), ("date", "<", hi)])
    df = table.to_pandas()
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    wanted = pd.DatetimeIndex(pd.to_datetime(dates)).normalize()
    return df[df["date"].isin(wanted)].copy()


def metrics_window(df):
    """单窗口原始期权链 -> 30 天恒定到期三件套。"""
    per = iv_skew.per_expiry_metrics(iv_skew.prepare_iv(df))
    cm = iv_skew.constant_maturity_30(per)
    if cm.empty:
        return _empty_out()
    return pd.DataFrame({
        "date": cm["date"].to_numpy(),
        "underlying": cm["underlying"].to_numpy(),
        "skew_25d": (-cm["rr25_30"]).to_numpy(),
        "risk_reversal": cm["rr25_30"].to_numpy(),
        "butterfly": cm["bf25_30"].to_numpy(),
    })


def main(src=SRC, out=OUT, days=None, chunk_days=20):
    src, out = Path(src), Path(out)
    if not src.exists():
        raise SystemExit(f"找不到 {src}，请先运行 scripts/merge_iv.py")
    if days is not None and days <= 0:
        raise SystemExit("--days 必须为正整数")
    if chunk_days <= 0:
        raise SystemExit("--chunk-days 必须为正整数")

    dates = unique_dates(src)
    if days is not None:
        dates = dates[-days:]
    frames = []
    for start in range(0, len(dates), chunk_days):
        chunk = dates[start:start + chunk_days]
        frames.append(metrics_window(read_window(src, chunk)))
    res = (pd.concat(frames, ignore_index=True) if frames else _empty_out())
    res = res.sort_values(["date", "underlying"], kind="mergesort").reset_index(drop=True)

    out.parent.mkdir(parents=True, exist_ok=True)
    res.to_parquet(out, index=False)
    summary = {"days": len(dates), "rows": len(res), "out": str(out)}
    if len(res):
        print(f"处理 {len(dates)} 个交易日 -> {len(res):,} 行 -> {out}")
        last = (res[res.date == res.date.max()].set_index("underlying")
                [["skew_25d", "risk_reversal", "butterfly"]])
        print(f"\n== {res.date.max().date()} 30 天恒定到期三件套")
        print(last.round(4).to_string())
    else:
        print(f"没有可用结果，已写入空表 -> {out}")
    return summary


def cli():
    ap = argparse.ArgumentParser(description="30 天恒定到期 skew 三件套")
    ap.add_argument("--src", default=str(SRC), help="合并后的 IV parquet")
    ap.add_argument("--out", default=str(OUT), help="输出 parquet")
    ap.add_argument("--days", type=int, default=None, help="只处理最近 N 个交易日")
    ap.add_argument("--chunk-days", type=int, default=20,
                    help="每批读取的交易日数（控制内存峰值）")
    a = ap.parse_args()
    main(a.src, a.out, a.days, a.chunk_days)


if __name__ == "__main__":
    cli()
