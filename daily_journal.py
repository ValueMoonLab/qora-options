#!/usr/bin/env python3
"""每日决策日志：即使不操作，也把“为什么不做”写进台账。"""
import datetime as dt
import os

import pandas as pd

J = "/root/.hermes/data/paper/journal.csv"
V = "/root/.hermes/local_finance_db/etf_iv_vrp.parquet"
NM = {"510050": "上证50ETF", "510300": "沪深300ETF", "510500": "中证500ETF",
      "588000": "科创50ETF", "588080": "科创50ETF(深)"}

v = pd.read_parquet(V)
v["date"] = pd.to_datetime(v["date"])
last = v[v.date == v.date.max()].set_index("underlying")
rows = []
for u in ["510050", "510300", "510500", "588000", "588080"]:
    if u not in last.index:
        continue
    s = v[v.underlying == u]
    iv = float(last.atm30[u])
    ivp = float((s.atm30 <= iv).mean() * 100)
    vrp = float(last.vrp20[u]) * 100
    ok = ivp > 50 and vrp > 0
    rows.append((u, iv, ivp, vrp, ok))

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
if os.path.exists(J):
    old = pd.read_csv(J)
    dup = old[(old.ts.str.startswith(today)) & (old.kind.isin(["无操作", "候选"]))]
else:
    old, dup = pd.DataFrame(columns=["ts", "kind", "target", "detail", "reason", "evidence"]), pd.DataFrame()

if dup.empty:
    new = pd.DataFrame([{
        "ts": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "kind": kind, "target": "全标的", "detail": detail, "reason": reason, "evidence": ev,
    }])
    pd.concat([old, new], ignore_index=True).to_csv(J, index=False)
    print(f"[journal] {kind} | {detail}")
else:
    print("[journal] 今日已记录，跳过")