#!/usr/bin/env python3
"""每 2 小时报告期权 IV 补缺进度（零 token，纯脚本）。"""
import datetime as dt
import glob
import json
import os
import subprocess

D = "/root/.hermes/data/etf_option_iv"
TOTAL = 2868
NOW = dt.datetime.now()
n = len(glob.glob(f"{D}/iv_*.parquet"))
st = f"{D}/.progress_state.json"

prev = None
if os.path.exists(st):
    try:
        prev = json.load(open(st))
    except Exception:
        prev = None

rate = None
if prev and n > prev.get("n", 0):
    hours = (NOW - dt.datetime.fromisoformat(prev["t"])).total_seconds() / 3600
    if hours > 0.05:
        rate = (n - prev["n"]) / hours  # 天/小时

json.dump({"t": NOW.isoformat(), "n": n}, open(st, "w"))

run = subprocess.run(["pgrep", "-c", "-f", "gap_fill.py"], capture_output=True, text=True)
alive = int((run.stdout or "0").strip() or 0) > 0

pct = n / TOTAL * 100
line = f"📊 期权IV采集 {n}/{TOTAL}（{pct:.0f}%）"
if rate:
    left = (TOTAL - n) / rate
    eta = NOW + dt.timedelta(hours=left)
    line += f" | 近2小时 +{int(round(rate*2))} 天 | 剩约 {left:.0f} 小时 → {eta.strftime('%m-%d %H:%M')}"
else:
    line += " | 速度待测（首次基线）"
line += " | 进程正常" if alive else " | ⚠️ 进程未运行，cron 会在 15 分钟内拉起"
print(line)