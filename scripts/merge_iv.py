#!/usr/bin/env python3
"""按年分批合并全部日文件，控制内存峰值。

用法: python3 scripts/merge_iv.py [--src-dir DIR] [--out FILE]

默认从 $QORA_DATA_DIR/etf_option_iv 读取日文件，合并到
$QORA_DATA_DIR/etf_option_iv.parquet。
"""
import argparse
import glob
import os
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
SRC = DATA / "etf_option_iv"
OUT = DATA / "etf_option_iv.parquet"


def main(src_dir=SRC, out=OUT):
    src_dir = Path(src_dir)
    out = Path(out)
    files = sorted(glob.glob(os.path.join(str(src_dir), "iv_*.parquet")))
    if not files:
        raise SystemExit(f"未找到日文件: {src_dir}/iv_*.parquet（先运行 etf_iv_fetch.py）")
    out.parent.mkdir(parents=True, exist_ok=True)

    writer = None
    total = 0
    by_year = {}
    for f in files:
        by_year.setdefault(os.path.basename(f)[3:7], []).append(f)

    for year, fs in sorted(by_year.items()):
        parts = [pd.read_parquet(f) for f in fs]
        df = pd.concat(parts, ignore_index=True)
        df["date"] = pd.to_datetime(df["date"])
        for c in ("underlying", "expiry", "cp", "contract"):
            df[c] = df[c].astype(str)
        tbl = pa.Table.from_pandas(df, preserve_index=False)
        if writer is None:
            writer = pq.ParquetWriter(out, tbl.schema)
        writer.write_table(tbl)
        total += len(df)
        print(f"{year}: {len(fs)} 天 {len(df):,} 行", flush=True)
        del parts, df, tbl

    if writer:
        writer.close()
    print(f"合并完成 {total:,} 行 -> {out} ({os.path.getsize(out)/1e6:.0f}MB)")


def cli():
    ap = argparse.ArgumentParser(description="合并全部日 IV parquet")
    ap.add_argument("--src-dir", default=str(SRC), help="日文件目录")
    ap.add_argument("--out", default=str(OUT), help="合并输出文件")
    a = ap.parse_args()
    main(a.src_dir, a.out)


if __name__ == "__main__":
    cli()
