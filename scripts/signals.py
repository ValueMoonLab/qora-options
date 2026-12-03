#!/usr/bin/env python3
"""波动率信号日志（**只写 CSV 台账，绝不做任何交易/下单动作**）。

输入（默认在 ``$QORA_DATA_DIR`` 下）：
- ``vrp_ts.parquet``：``scripts/iv_vrp.py`` 产出的滚动序列表，至少含
  ``date, underlying, iv30, vrp20, vrp20_pct``。
- ``etf_iv_skew_by_expiry.parquet``：``scripts/iv_skew.py`` 产出的逐到期表，
  含 ``date, underlying, expiry, dte, atm_iv``（期限结构）。

CLI: ``--data-dir/--out/--iv-pct-thr(默认0.8)/--vrp-pct-thr(默认0.2)``。

两个信号（互不依赖，可同日并存）：

1. ``卖波拥挤``（SIG_SELL）
   对每个 underlying，用 **截至当日的全部 iv30 历史**（expanding，min_periods=60）
   算当日分位 ``iv30_pct`` = 历史中 ``iv30 <= 当日 iv30`` 的占比（0~1）。
   触发条件：``iv30_pct > iv_pct_thr`` **且** ``vrp20_pct < vrp_pct_thr``
   （均严格不等；等于阈值不触发）。任一分位为 NaN（样本不足）不触发。

2. ``事件冲击``（SIG_EVENT）
   期限结构状态定义（逐 ``(date, underlying)``）：在 ``atm_iv`` 非 NaN 的到期中，
   取 ``dte`` 最小（近月）与最大（远月）两个到期（至少需要 2 个不同期限）；
   ``slope = atm_iv(远) - atm_iv(近)``。``slope > 0`` 为 Contango，``slope < 0``
   为 Backwardation，``slope == 0`` 为中性。
   触发：「前一交易日 Contango 且当日 Backwardation」的单日翻转。
   前一交易日 = 该 underlying 交易日序列中的上一行；若上一行缺失（无期限结构数据）
   或为中性，则不触发。交易日序列取 ``vrp_ts`` 与逐到期表日期的并集，以识别缺失日。

输出：``signals.csv``（--out 可改），列
``date, underlying, signal, iv30, iv30_pct, vrp20, vrp20_pct, slope_prev,
slope_today``；每个信号只填自身证据列，其余留空。追加写：按
``date+underlying+signal`` 去重，重跑同日同标的同信号不重复；文件不存在则建表头。

本模块只产出信息日志，不含任何下单/仓位/交易指令。
"""
import argparse
import os
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
VRP_TS = DATA / "vrp_ts.parquet"
BY_EXPIRY = DATA / "etf_iv_skew_by_expiry.parquet"
OUT = DATA / "signals.csv"

SIGNAL_COLS = ["date", "underlying", "signal", "iv30", "iv30_pct", "vrp20",
               "vrp20_pct", "slope_prev", "slope_today"]
SIG_SELL = "卖波拥挤"
SIG_EVENT = "事件冲击"
IV_PCT_MIN_PERIODS = 60


def _cdf_last(w):
    """窗口内 ``<= 末值`` 的占比；末值为 NaN 或全 NaN 返回 NaN。"""
    if len(w) == 0 or np.isnan(w[-1]):
        return np.nan
    vals = w[~np.isnan(w)]
    if len(vals) == 0:
        return np.nan
    return float((vals <= w[-1]).mean())


def compute_iv_pct(vrp_ts, min_periods=IV_PCT_MIN_PERIODS):
    """对每个 underlying 按日期升序，expanding 计算当日 iv30_pct（0~1）。"""
    parts = []
    for _u, g in vrp_ts.groupby("underlying", sort=False):
        g = g.sort_values("date").copy()
        g["iv30_pct"] = g["iv30"].expanding(min_periods=min_periods).apply(
            _cdf_last, raw=True)
        parts.append(g)
    return pd.concat(parts, ignore_index=True)


def detect_sell_crowding(vrp_ts, iv_pct_thr=0.8, vrp_pct_thr=0.2):
    """信号1：iv30_pct > 阈值 且 vrp20_pct < 阈值（严格不等）。"""
    t = compute_iv_pct(vrp_ts)
    if "vrp20_pct" not in t.columns:
        t["vrp20_pct"] = np.nan
    if "vrp20" not in t.columns:
        t["vrp20"] = np.nan
    hit = t[(t["iv30_pct"] > iv_pct_thr) & (t["vrp20_pct"] < vrp_pct_thr)]
    hit = hit.copy()
    hit["signal"] = SIG_SELL
    hit["slope_prev"] = np.nan
    hit["slope_today"] = np.nan
    return hit[SIGNAL_COLS]


def term_slopes(by_expiry):
    """逐 ``(date, underlying)`` 计算期限结构 slope = atm_iv(远) - atm_iv(近)。

    仅用 atm_iv 非 NaN 的到期；需至少 2 个不同 dte。返回
    ``date, underlying, slope``（无法计算的组合不出现）。
    """
    be = by_expiry.copy()
    be["date"] = pd.to_datetime(be["date"])
    be = be.dropna(subset=["atm_iv"])
    rows = []
    for (d, u), g in be.groupby(["date", "underlying"], sort=False):
        g = g.sort_values("dte")
        if g["dte"].nunique() < 2:
            continue
        near = g.loc[g["dte"].idxmin()]
        far = g.loc[g["dte"].idxmax()]
        rows.append({"date": d, "underlying": u,
                     "slope": float(far["atm_iv"] - near["atm_iv"])})
    return pd.DataFrame(rows, columns=["date", "underlying", "slope"])


def detect_event_shock(by_expiry, vrp_ts):
    """信号2：前一交易日 Contango 且当日 Backwardation 的单日翻转。"""
    slopes = term_slopes(by_expiry)
    v_dates = {}
    for u, g in vrp_ts.groupby("underlying"):
        v_dates[u] = set(pd.to_datetime(g["date"]))
    s_by_u = {}
    for u, g in slopes.groupby("underlying"):
        s_by_u[u] = g.set_index("date")["slope"].sort_index()

    out = []
    for u in sorted(set(v_dates) | set(s_by_u)):
        dates = set(v_dates.get(u, set())) | set(
            s_by_u.get(u, pd.Series(dtype="float64")).index)
        if not dates:
            continue
        idx = pd.DatetimeIndex(sorted(dates))
        s = s_by_u.get(u, pd.Series(dtype="float64")).reindex(idx)
        prev = s.shift(1)
        mask = ((s < 0) & (prev > 0)).fillna(False).to_numpy()
        for d in idx[mask]:
            out.append({"date": d, "underlying": u,
                        "slope_prev": float(prev.loc[d]),
                        "slope_today": float(s.loc[d])})
    df = pd.DataFrame(out, columns=["date", "underlying",
                                    "slope_prev", "slope_today"])
    if df.empty:
        return pd.DataFrame(columns=SIGNAL_COLS)
    df["signal"] = SIG_EVENT
    for c in ("iv30", "iv30_pct", "vrp20", "vrp20_pct"):
        df[c] = np.nan
    return df[SIGNAL_COLS]


def build_signals(vrp_ts, by_expiry, iv_pct_thr=0.8, vrp_pct_thr=0.2):
    """合并两路信号为待落库 DataFrame（未去重）。"""
    sell = detect_sell_crowding(vrp_ts, iv_pct_thr, vrp_pct_thr)
    event = (detect_event_shock(by_expiry, vrp_ts) if len(by_expiry)
             else pd.DataFrame(columns=SIGNAL_COLS))
    parts = [f for f in (sell, event) if len(f)]
    if not parts:
        return pd.DataFrame(columns=SIGNAL_COLS)
    out = pd.concat(parts, ignore_index=True)[SIGNAL_COLS]
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out = out.sort_values(["date", "underlying", "signal"]).reset_index(drop=True)
    return out


def write_signals(new, path):
    """追加写 signals.csv，按 date+underlying+signal 去重（幂等）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 0:
        old = pd.read_csv(path, dtype={"date": str, "underlying": str,
                                       "signal": str})
        for c in SIGNAL_COLS:
            if c not in old.columns:
                old[c] = np.nan
        old = old[SIGNAL_COLS]
    else:
        old = pd.DataFrame(columns=SIGNAL_COLS)
    combined = pd.concat([old, new[SIGNAL_COLS]], ignore_index=True)
    combined["date"] = combined["date"].astype(str)
    combined = combined.drop_duplicates(
        subset=["date", "underlying", "signal"], keep="first")
    combined = combined.sort_values(
        ["date", "underlying", "signal"]).reset_index(drop=True)
    combined.to_csv(path, index=False, na_rep="")
    return combined


def main(data_dir=None, out=None, vrp_ts=None, by_expiry=None,
         iv_pct_thr=0.8, vrp_pct_thr=0.2):
    dd = Path(data_dir) if data_dir is not None else DATA
    vrp_path = Path(vrp_ts) if vrp_ts is not None else dd / "vrp_ts.parquet"
    be_path = (Path(by_expiry) if by_expiry is not None
               else dd / "etf_iv_skew_by_expiry.parquet")
    out_path = Path(out) if out is not None else dd / "signals.csv"
    if not vrp_path.exists():
        raise SystemExit(f"找不到 {vrp_path}，请先运行 scripts/iv_vrp.py")
    vt = pd.read_parquet(vrp_path)
    vt["date"] = pd.to_datetime(vt["date"])
    for c in ("iv30", "vrp20", "vrp20_pct"):
        if c not in vt.columns:
            vt[c] = np.nan
    if be_path.exists():
        be = pd.read_parquet(be_path)
        if len(be):
            be["date"] = pd.to_datetime(be["date"])
    else:
        print(f"[signals] WARN 缺少期限结构 {be_path}，跳过事件冲击信号")
        be = pd.DataFrame(columns=["date", "underlying", "expiry", "dte",
                                   "atm_iv"])
    new = build_signals(vt, be, iv_pct_thr=iv_pct_thr,
                        vrp_pct_thr=vrp_pct_thr)
    combined = write_signals(new, out_path)
    print(f"[signals] 新增信号 {len(new)} 条 | 累计 {len(combined)} 条 -> {out_path}")
    if len(new):
        print(new.to_string(index=False))
    return combined


def cli():
    ap = argparse.ArgumentParser(description="波动率信号日志（只写 CSV，不交易）")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR，否则 ./data）")
    ap.add_argument("--out", default=None, help="输出 CSV（默认 <data-dir>/signals.csv）")
    ap.add_argument("--vrp-ts", default=None, help="覆盖 vrp_ts.parquet 路径")
    ap.add_argument("--by-expiry", default=None, help="覆盖期限结构 parquet 路径")
    ap.add_argument("--iv-pct-thr", type=float, default=0.8, help="IV30 分位阈值")
    ap.add_argument("--vrp-pct-thr", type=float, default=0.2, help="VRP20 分位阈值")
    a = ap.parse_args()
    main(data_dir=a.data_dir, out=a.out, vrp_ts=a.vrp_ts,
         by_expiry=a.by_expiry, iv_pct_thr=a.iv_pct_thr,
         vrp_pct_thr=a.vrp_pct_thr)


if __name__ == "__main__":
    cli()
