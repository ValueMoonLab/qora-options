#!/usr/bin/env python3
"""每日流水线自检：读当日 _meta 与合并文件当日行数。

用法: python3 scripts/daily_check.py [YYYYMMDD]

失败（退出码 1）条件：_meta 缺失、合并文件缺失、当日 0 行、5 标的任一 0 行、
_meta partial=True。成功退出 0。结果以 JSON 打印，便于 run_daily.sh 记录。
"""
import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import iv_schema  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))


def check(day, data_dir=None):
    data_dir = Path(data_dir) if data_dir is not None else DATA
    result = {
        "day": day,
        "ok": False,
        "reasons": [],
        "rows": 0,
        "underlying_rows": {u: 0 for u in sorted(iv_schema.UNDERLYINGS)},
        "partial": None,
    }
    meta_path = data_dir / "_meta" / f"{day}.json"
    merged_path = data_dir / "etf_option_iv.parquet"

    meta = None
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            result["reasons"].append(f"_meta 不可读: {type(exc).__name__}")
    else:
        result["reasons"].append("_meta 缺失")

    if meta is not None:
        result["partial"] = bool(meta.get("partial", False))

    if not merged_path.exists():
        result["reasons"].append("合并文件缺失")
    else:
        try:
            day_ts = pd.Timestamp(datetime.strptime(day, "%Y%m%d"))
        except ValueError:
            result["reasons"].append("日期格式非法")
            day_ts = None
        if day_ts is not None:
            df = pd.read_parquet(merged_path, columns=["date", "underlying"])
            today = df[pd.to_datetime(df["date"]).dt.normalize() == day_ts]
            result["rows"] = int(len(today))
            if len(today):
                counts = today["underlying"].astype(str).value_counts()
                for u in result["underlying_rows"]:
                    result["underlying_rows"][u] = int(counts.get(u, 0))

    if result["rows"] == 0:
        result["reasons"].append("当日 0 行")
    zero = [u for u, n in result["underlying_rows"].items() if n == 0]
    if zero:
        result["reasons"].append("标的行数为 0: " + ",".join(zero))
    if result["partial"]:
        result["reasons"].append("_meta partial=True")

    result["ok"] = not result["reasons"]
    return result


def main(day):
    result = check(day)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


def cli():
    ap = argparse.ArgumentParser(description="每日数据自检")
    ap.add_argument("day", nargs="?", default=datetime.now().strftime("%Y%m%d"),
                    help="日期 YYYYMMDD（默认今天）")
    a = ap.parse_args()
    sys.exit(main(a.day))


if __name__ == "__main__":
    cli()
