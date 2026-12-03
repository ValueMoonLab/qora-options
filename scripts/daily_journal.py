#!/usr/bin/env python3
"""每日决策日志：即使不操作，也把“为什么不做”写进台账。

用法: python3 scripts/daily_journal.py [--vrp FILE] [--journal FILE]

默认读取 $QORA_DATA_DIR/etf_iv_vrp.parquet，追加到 $QORA_DATA_DIR/journal.csv。
VRP 文件不存在或为空时只提示并 exit 0，不编造记录。
"""
import argparse
import datetime as dt
import os
from pathlib import Path

import pandas as pd

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
V = DATA / "etf_iv_vrp.parquet"
J = DATA / "journal.csv"
NM = {"510050": "上证50ETF", "510300": "沪深300ETF", "510500": "中证500ETF",
      "588000": "科创50ETF", "588080": "科创50ETF(深)"}


def main(vrp=V, journal=J):
    vrp, journal = Path(vrp), Path(journal)
    if not vrp.exists():
        print(f"[journal] VRP 文件不存在: {vrp}，跳过（不生成记录）")
        return
    v = pd.read_parquet(vrp)
    if v is None or v.empty:
        print(f"[journal] VRP 文件为空: {vrp}，跳过（不生成记录）")
        return
    v["date"] = pd.to_datetime(v["date"])
    last = v[v.date == v.date.max()].set_index("underlying")
    rows = []
    for u in ["510050", "510300", "510500", "588000", "588080"]:
        if u not in last.index:
            continue
        s = v[v.underlying == u]
        iv = float(last.atm30[u])
        ivp = float((s.atm30 <= iv).mean() * 100)
        vrp_v = float(last.vrp20[u]) * 100
        ok = ivp > 50 and vrp_v > 0
        rows.append((u, iv, ivp, vrp_v, ok))

    if not rows:
        print("[journal] VRP 中无目标标的，跳过（不生成记录）")
        return

    qual = [r for r in rows if r[4]]
    if qual:
        detail = "；".join(f"{NM[r[0]]} IV分位{r[2]:.0f} VRP{r[3]:+.1f}" for r in qual)
        reason = "满足入场条件（IV 分位>50 且 VRP>0），但尚无通过回测的策略可执行，仍不建仓"
        kind = "候选"
    else:
        detail = "；".join(f"{NM[r[0]]} IV分位{r[2]:.0f} VRP{r[3]:+.1f}" for r in rows)
        reason = "全部标的未同时满足 IV 分位>50 与 VRP>0，按规则不建仓"
        kind = "无操作"

    ev = f"数据日期 {v.date.max().date()}；510050 {rows[0][1]:.1%} / 分位 {rows[0][2]:.0f} / VRP {rows[0][3]:+.1f}"

    today = dt.datetime.now().strftime("%Y-%m-%d")
    if journal.exists():
        old = pd.read_csv(journal)
        dup = old[(old.ts.astype(str).str.startswith(today)) & (old.kind.isin(["无操作", "候选"]))]
    else:
        old, dup = pd.DataFrame(columns=["ts", "kind", "target", "detail", "reason", "evidence"]), pd.DataFrame()

    if dup.empty:
        new = pd.DataFrame([{
            "ts": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "kind": kind, "target": "全标的", "detail": detail, "reason": reason, "evidence": ev,
        }])
        journal.parent.mkdir(parents=True, exist_ok=True)
        pd.concat([old, new], ignore_index=True).to_csv(journal, index=False)
        print(f"[journal] {kind} | {detail}")
    else:
        print("[journal] 今日已记录，跳过")


def cli():
    ap = argparse.ArgumentParser(description="每日决策日志")
    ap.add_argument("--vrp", default=str(V), help="VRP parquet")
    ap.add_argument("--journal", default=str(J), help="journal.csv 输出")
    a = ap.parse_args()
    main(a.vrp, a.journal)


if __name__ == "__main__":
    cli()
