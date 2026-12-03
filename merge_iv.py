#!/usr/bin/env python3
"""按年分批合并全部日文件，控制内存峰值。"""
import glob
import os

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

files = sorted(glob.glob("/root/.hermes/data/etf_option_iv/iv_*.parquet"))
out = "/root/.hermes/local_finance_db/etf_option_iv.parquet"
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