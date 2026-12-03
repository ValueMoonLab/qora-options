#!/usr/bin/env python3
"""把 IV 曲线标准化为固定 delta 点（10/25/50Δ），并插值出 30 天恒定到期 skew。

用法: python3 scripts/iv_skew.py [--src FILE] [--out FILE]

默认读取 $QORA_DATA_DIR/etf_option_iv.parquet，
输出 $QORA_DATA_DIR/etf_iv_skew.parquet 与 ..._by_expiry.parquet。
"""
import argparse
import calendar
import os
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
SRC = DATA / "etf_option_iv.parquet"
OUT = DATA / "etf_iv_skew.parquet"
TARGETS = (0.10, 0.25, 0.50)

PER_COLS = ["date", "underlying", "expiry", "dte", "t_years", "atm_iv",
            "iv_25c", "iv_25p", "iv_10c", "iv_10p", "rr_25", "bf_25", "skew_10"]
CM_COLS = ["date", "underlying", "atm30", "rr25_30", "bf25_30", "skew10_30"]


def expiry_date(code):
    """SSE ETF 期权：到期日为合约月第四个周三。"""
    y, m = 2000 + int(code[:2]), int(code[2:])
    c = calendar.monthcalendar(y, m)
    wed = [w[calendar.WEDNESDAY] for w in c if w[calendar.WEDNESDAY] != 0]
    return pd.Timestamp(year=y, month=m, day=wed[3])


def interp_side(sub, xcol):
    s = sub.dropna(subset=["iv", xcol]).sort_values(xcol)
    x = s[xcol].to_numpy(float)
    y = s.iv.to_numpy(float)
    keep = np.concatenate([[True], np.diff(x) > 1e-9])
    x, y = x[keep], y[keep]
    if len(x) < 2:
        return {t: np.nan for t in TARGETS}
    # 只在当日实测 delta 覆盖区间内插值，区间外一律 NaN（不外推、不填充）
    return {t: (float(np.interp(t, x, y)) if x[0] <= t <= x[-1] else np.nan) for t in TARGETS}


def prepare_iv(df):
    """统一 date、过滤 iv∈(0,3)、计算 |delta|（供逐到期与恒定到期计算复用）。"""
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df[(df.iv > 0) & (df.iv < 3)]
    df["adelta"] = df.delta.abs()
    return df


def per_expiry_metrics(df):
    """逐 (date, underlying, expiry) 标准化到 10/25/50Δ，返回 dte>=3 的逐到期表。

    df 需已通过 prepare_iv（含 date/underlying/expiry/cp/iv/adelta）。
    """
    rows = []
    for (d, u, e), g in df.groupby(["date", "underlying", "expiry"], sort=False):
        cp = interp_side(g[g.cp == "call"], "adelta")
        pp = interp_side(g[g.cp == "put"], "adelta")
        atm = np.nanmean([cp[0.50], pp[0.50]])
        c25, p25 = cp[0.25], pp[0.25]
        c10, p10 = cp[0.10], pp[0.10]
        t = (expiry_date(e) - d).days / 365.0
        rows.append({"date": d, "underlying": u, "expiry": e, "dte": (expiry_date(e) - d).days,
                     "t_years": t, "atm_iv": atm,
                     "iv_25c": c25, "iv_25p": p25, "iv_10c": c10, "iv_10p": p10,
                     "rr_25": (c25 - p25) if np.isfinite(c25) and np.isfinite(p25) else np.nan,
                     "bf_25": ((c25 + p25) / 2 - atm) if np.isfinite(c25) and np.isfinite(p25) and np.isfinite(atm) else np.nan,
                     "skew_10": (c10 - p10) if np.isfinite(c10) and np.isfinite(p10) else np.nan})
    per = pd.DataFrame(rows, columns=PER_COLS)
    return per[per["dte"] >= 3].reset_index(drop=True)


def constant_maturity_30(per, target_days=30):
    """把逐到期指标换算到 target_days（默认 30）恒定到期。

    ATM 在总方差空间线性插值；RR/BF 是有符号差值，直接线性插值。
    目标期限落在已挂牌期限区间外时回退到最近期限（不跨日填充、不编造）。
    返回列：date, underlying, atm30, rr25_30, bf25_30, skew10_30。
    """
    # 30 天恒定到期：ATM 在总方差空间线性插值；RR/BF 是有符号差值，直接线性插值。
    # 30 天落在已挂牌期限区间外时，回退到最近期限（不跨日填充、不编造）。
    cm = []
    for (d, u), g in per.groupby(["date", "underlying"]):
        g = g.dropna(subset=["atm_iv"]).sort_values("dte")
        if g.empty:
            continue
        T30 = target_days / 365.0
        rec = {"date": d, "underlying": u}
        for col, name in [("atm_iv", "atm30"), ("rr_25", "rr25_30"), ("bf_25", "bf25_30"), ("skew_10", "skew10_30")]:
            s = g.dropna(subset=[col])
            if len(s) >= 2 and s.dte.min() <= target_days <= s.dte.max():
                if col == "atm_iv":
                    w = s[col].to_numpy(float) ** 2 * s.t_years.to_numpy(float)
                    wv = np.interp(T30, s.t_years.to_numpy(float), w)
                    rec[name] = float(np.sqrt(max(wv, 0) / T30))
                else:
                    rec[name] = float(np.interp(float(target_days), s.dte.to_numpy(float), s[col].to_numpy(float)))
            elif len(s) >= 1:
                k = (s.dte - target_days).abs().idxmin()
                rec[name] = float(s.loc[k, col])
            else:
                rec[name] = np.nan
        cm.append(rec)
    return pd.DataFrame(cm, columns=CM_COLS)


def main(src=SRC, out=OUT):
    src, out = Path(src), Path(out)
    if not src.exists():
        raise SystemExit(f"找不到 {src}，请先运行 scripts/merge_iv.py")
    df = prepare_iv(pd.read_parquet(src))
    per = per_expiry_metrics(df)
    cm = constant_maturity_30(per)

    out.parent.mkdir(parents=True, exist_ok=True)
    by_expiry = out.with_name(out.stem + "_by_expiry.parquet")
    per.to_parquet(by_expiry, index=False)
    cm.to_parquet(out, index=False)
    print("逐到期", len(per), "| 恒定到期", len(cm), "| 日期", cm.date.min().date(), "->", cm.date.max().date())
    last = cm[cm.date == cm.date.max()].set_index("underlying")[["atm30", "rr25_30", "bf25_30", "skew10_30"]]
    print("\n== 最新一日 30 天恒定到期")
    print(last.round(3).to_string())
    print("\n== RR25 分位（负值=看跌 skew 更贵）")
    for u, s in cm.groupby("underlying"):
        s = s.dropna(subset=["rr25_30"]).sort_values("date")
        v = s.iloc[-1].rr25_30
        print(f"{u}: RR25 {v:+.3f} | 分位 {(s.rr25_30 <= v).mean():.0%} | 均值 {s.rr25_30.mean():+.3f} | 样本 {len(s)}")


def cli():
    ap = argparse.ArgumentParser(description="IV 标准化 + 30 天恒定到期 skew")
    ap.add_argument("--src", default=str(SRC), help="合并后的 parquet")
    ap.add_argument("--out", default=str(OUT), help="输出 skew parquet")
    a = ap.parse_args()
    main(a.src, a.out)


if __name__ == "__main__":
    cli()
