#!/usr/bin/env python3
"""VRP = 30 天恒定到期 ATM IV − 已实现波动率（年化）。

用法: python3 scripts/iv_vrp.py [--src FILE] [--out FILE] [--ts-out FILE] [--data-dir DIR]

数据流：
- 输入 IV30：``$QORA_DATA_DIR/etf_iv_skew.parquet`` 的 ``atm30`` 列（即
  ``iv_skew.constant_maturity_30`` 口径：30 天恒定到期 ATM，总方差插值）。
  **VRP 的 IV30 续用该 atm30，不另算**。
- 输入已实现波动率：``etf_daily.get_etf_daily`` 的 ETF 日线（自动缓存 + 双源
  em→sina）。对收盘价取对数收益 ``r_t = ln(close_t / close_{t-1})``，滚动样本标准差
  （``ddof=1``）再乘 ``sqrt(252)`` 年化，窗口 5/10/20（另保留 60 供参考）。

输出：
- ``etf_iv_vrp.parquet``（--out）：保留原有报表列（atm30/rv10/rv20/rv60/
  vrp20/vrp10/vrp_ratio 等），并新增 rv5/vrp5。
- ``vrp_ts.parquet``（--ts-out）：逐日滚动序列，列
  ``date, underlying, iv30, rv5, rv10, rv20, vrp5, vrp10, vrp20,
  vrp20_p25, vrp20_p50, vrp20_p75, vrp20_pct``，其中 ``iv30 = atm30``、
  ``vrpN = iv30 - rvN``。

分位口径（vrp20_p25 / p50 / p75 / pct）：
- 对每个 underlying 按日期升序，在 ``vrp20`` 上做 **250 个交易日滚动窗口**，
  ``min_periods=60``（含当日）。
- ``vrp20_p25/50/75`` 为窗口内 ``vrp20`` 的 25/50/75 分位（pandas 线性插值）。
- ``vrp20_pct`` 为当日 ``vrp20`` 在窗口内 ``<= 当日值`` 的样本占比（0~1）。

NaN 语义：数据缺失一律保留 NaN，不填充、不外推。窗口内有效样本 < 60 时上述分位
与 ``vrp20_pct`` 均为 NaN；``rvN`` 需要 N+1 个收盘价，样本不足时为 NaN，
``vrpN`` 随之 NaN。
"""
import argparse
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import etf_daily  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
SKEW = DATA / "etf_iv_skew.parquet"
OUT = DATA / "etf_iv_vrp.parquet"
TS_OUT = DATA / "vrp_ts.parquet"
ETF = {"510050": "sh510050", "510300": "sh510300", "510500": "sh510500",
       "588000": "sh588000", "588080": "sh588080"}

RV_WINDOWS = (5, 10, 20, 60)
ANN = float(np.sqrt(252))
TS_COLS = ["date", "underlying", "iv30", "rv5", "rv10", "rv20", "vrp5",
           "vrp10", "vrp20", "vrp20_p25", "vrp20_p50", "vrp20_p75", "vrp20_pct"]


def rv_from_closes(df):
    """由 (date, close) 日线计算对数收益的滚动年化波动率。

    返回列 ``date, rv5, rv10, rv20, rv60``。``rvN`` = 对数收益滚动 N 日样本标准差
    （ddof=1）× sqrt(252)；样本不足 N+1 个收盘价时为 NaN（不外推）。
    """
    d = df[["date", "close"]].copy()
    d["date"] = pd.to_datetime(d["date"]).dt.normalize()
    d["close"] = pd.to_numeric(d["close"], errors="coerce").astype(float)
    d = d.dropna(subset=["date", "close"]).sort_values("date", kind="mergesort")
    d = d.drop_duplicates(subset="date", keep="last").reset_index(drop=True)
    r = np.log(d["close"] / d["close"].shift(1))
    out = d[["date"]].copy()
    for n in RV_WINDOWS:
        out[f"rv{n}"] = (r.rolling(n).std() * ANN).to_numpy()
    return out


def rv_series(sym, data_dir=None):
    """经 etf_daily（自动缓存 + em→sina 双源）取日线并计算滚动 RV。"""
    return rv_from_closes(etf_daily.get_etf_daily(sym, data_dir=data_dir))


def _cdf_last(w):
    """窗口内 ``<= 末值`` 的占比（末值为 NaN 或全 NaN 时返回 NaN）。"""
    if len(w) == 0 or np.isnan(w[-1]):
        return np.nan
    vals = w[~np.isnan(w)]
    if len(vals) == 0:
        return np.nan
    return float((vals <= w[-1]).mean())


def add_rolling_quantiles(ts, window=250, min_periods=60):
    """给 ``vrp20`` 增加 250 日滚动分位与当日分位（按 underlying 分组）。"""
    if ts.empty:
        out = ts.copy()
        for c in ("vrp20_p25", "vrp20_p50", "vrp20_p75", "vrp20_pct"):
            out[c] = pd.Series(dtype="float64")
        return out[TS_COLS]
    parts = []
    for _u, g in ts.groupby("underlying", sort=False):
        g = g.sort_values("date").copy()
        roll = g["vrp20"].rolling(window, min_periods=min_periods)
        g["vrp20_p25"] = roll.quantile(0.25)
        g["vrp20_p50"] = roll.quantile(0.50)
        g["vrp20_p75"] = roll.quantile(0.75)
        g["vrp20_pct"] = roll.apply(_cdf_last, raw=True)
        parts.append(g)
    out = pd.concat(parts, ignore_index=True)
    out = out.sort_values(["date", "underlying"]).reset_index(drop=True)
    return out[TS_COLS]


def _empty_ts():
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in TS_COLS}
                        | {"date": pd.Series(dtype="datetime64[ns]"),
                           "underlying": pd.Series(dtype="object")})[TS_COLS]


def main(skew=SKEW, out=OUT, ts_out=TS_OUT, data_dir=None):
    skew, out, ts_out = Path(skew), Path(out), Path(ts_out)
    if not skew.exists():
        raise SystemExit(f"找不到 {skew}，请先运行 scripts/iv_skew.py")
    cm = pd.read_parquet(skew)
    cm["date"] = pd.to_datetime(cm.date)

    out_rows = []
    ts_rows = []
    for u in ETF:
        sub = cm[cm.underlying == u]
        if sub.empty:
            continue
        rv = rv_series(u, data_dir=data_dir)
        m = sub.merge(rv, on="date", how="left")
        m["vrp20"] = m.atm30 - m.rv20
        m["vrp10"] = m.atm30 - m.rv10
        m["vrp5"] = m.atm30 - m.rv5
        m["vrp_ratio"] = m.atm30 / m.rv20
        out_rows.append(m)
        ts_rows.append(m.rename(columns={"atm30": "iv30"})[
            ["date", "underlying", "iv30", "rv5", "rv10", "rv20",
             "vrp5", "vrp10", "vrp20"]])

    df = pd.concat(out_rows, ignore_index=True) if out_rows else pd.DataFrame(
        columns=["date", "underlying", "atm30", "rv20", "vrp20", "vrp_ratio"])
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)

    ts = pd.concat(ts_rows, ignore_index=True) if ts_rows else _empty_ts()
    ts = add_rolling_quantiles(ts)
    ts_out.parent.mkdir(parents=True, exist_ok=True)
    ts.to_parquet(ts_out, index=False)

    if df.empty:
        print(f"== 无 IV30 数据，仅写出空表 -> {out} / {ts_out}")
        return df, ts

    # ---- 以下为原有打印报表（列不删，行为兼容）----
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

    print(f"\n滚动序列（250日窗口, min_periods=60）-> {ts_out} | {len(ts)} 行")
    return df, ts


def cli():
    ap = argparse.ArgumentParser(description="计算 VRP（ATM30 IV − 滚动已实现波动率）")
    ap.add_argument("--src", default=str(SKEW), help="skew parquet")
    ap.add_argument("--out", default=str(OUT), help="输出 VRP parquet")
    ap.add_argument("--ts-out", default=str(TS_OUT), help="输出滚动序列 parquet")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR；ETF 缓存在其 etf_daily/ 下）")
    a = ap.parse_args()
    main(a.src, a.out, a.ts_out, data_dir=a.data_dir)


if __name__ == "__main__":
    cli()
