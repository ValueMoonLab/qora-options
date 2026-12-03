#!/usr/bin/env python3
"""报告期权 IV 补缺进度（纯脚本，不调用模型）。

用法: python3 scripts/progress_report.py [--data-dir DIR] [--total N] [--proc NAME]

--total 默认 0：不显示百分比/ETA，只显示已采集天数。
"""
import argparse
import datetime as dt
import glob
import json
import os
import subprocess
from pathlib import Path

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))


def main(data_dir=DATA, total=0, proc="gap_fill.py"):
    data_dir = Path(data_dir)
    d = data_dir / "etf_option_iv"
    now = dt.datetime.now()
    n = len(glob.glob(str(d / "iv_*.parquet")))
    st = data_dir / ".progress_state.json"

    prev = None
    if st.exists():
        try:
            prev = json.load(open(st))
        except Exception:
            prev = None

    rate = None
    if prev and n > prev.get("n", 0):
        hours = (now - dt.datetime.fromisoformat(prev["t"])).total_seconds() / 3600
        if hours > 0.05:
            rate = (n - prev["n"]) / hours  # 天/小时

    data_dir.mkdir(parents=True, exist_ok=True)
    json.dump({"t": now.isoformat(), "n": n}, open(st, "w"))

    run = subprocess.run(["pgrep", "-c", "-f", proc], capture_output=True, text=True)
    alive = int((run.stdout or "0").strip() or 0) > 0

    if total and total > 0:
        pct = n / total * 100
        line = f"📊 期权IV采集 {n}/{total}（{pct:.0f}%）"
        if rate:
            left = (total - n) / rate
            eta = now + dt.timedelta(hours=left)
            line += f" | 近2小时 +{int(round(rate*2))} 天 | 剩约 {left:.0f} 小时 → {eta.strftime('%m-%d %H:%M')}"
        else:
            line += " | 速度待测（首次基线）"
    else:
        line = f"📊 期权IV采集 已采集 {n} 天（未设 --total，不计算百分比/ETA）"
    line += " | 进程正常" if alive else " | ⚠️ 进程未运行"
    print(line)


def cli():
    ap = argparse.ArgumentParser(description="期权 IV 采集进度报告")
    ap.add_argument("--data-dir", default=str(DATA), help="数据根目录（默认 $QORA_DATA_DIR）")
    ap.add_argument("--total", type=int, default=0,
                    help="目标交易日总数；0 表示不显示百分比/ETA")
    ap.add_argument("--proc", default="gap_fill.py", help="用于检测运行状态的进程名")
    a = ap.parse_args()
    main(a.data_dir, a.total, a.proc)


if __name__ == "__main__":
    cli()
