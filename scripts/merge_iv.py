#!/usr/bin/env python3
"""按年分批合并全部日文件，控制内存峰值；带数据质量闸门。

用法: python3 scripts/merge_iv.py [--src-dir DIR] [--out FILE] [--data-dir DIR]

默认从 $QORA_DATA_DIR/etf_option_iv 读取日文件，合并到
$QORA_DATA_DIR/etf_option_iv.parquet。

质量约定（第1期任务B）：
- 日文件先做 md5 校验（与 _meta/YYYYMMDD.json 的 _checksum 比对）；不匹配
  整日隔离到 quarantine/iv_YYYYMMDD.checksum.parquet 并跳过，不合并。
- iv_schema.validate() 拆干净/脏行；脏行隔离到
  quarantine/iv_YYYYMMDD.dirty.parquet（含 reason 列），不静默丢。
- _meta 的 partial 标志落到该日所有行的 partial 列（历史日默认 False）。
- qc_flag 规则：iv<=0 / iv>3.0 / delta∉[0,1] / 跨相邻交易日 iv 相对跳变>50%；
  多规则用分号连接，无问题为空串。打标不删行。
- 跳变检测使用跨年保留的 prev_map（{(underlying,expiry,contract): iv}），
  只存 dict 不存整表，按年分批写 ParquetWriter 的内存结构保持不变。
"""
import argparse
import glob
import hashlib
import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alerts  # noqa: E402
import iv_schema  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
SRC = DATA / "etf_option_iv"
OUT = DATA / "etf_option_iv.parquet"

log = logging.getLogger("qora.merge")


def file_md5(path):
    """流式读取文件计算 md5（不整文件载入内存）。"""
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def day_from_name(path):
    m = re.search(r"iv_(\d{8})\.parquet$", os.path.basename(str(path)))
    return m.group(1) if m else None


def load_meta(data_dir, day):
    p = Path(data_dir) / "_meta" / f"{day}.json"
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("%s _meta 不可读(%s)，跳过 md5 校验", day, type(exc).__name__)
        return None


def quarantine_path(data_dir, day, kind):
    qdir = Path(data_dir) / "quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    return qdir / f"iv_{day}.{kind}"


def quarantine_checksum(path, data_dir, day, reason):
    dest = quarantine_path(data_dir, day, "checksum.parquet")
    shutil.move(str(path), str(dest))
    quarantine_path(data_dir, day, "checksum.reason.txt").write_text(
        reason, encoding="utf-8")
    return dest


def _qc_flags(df, prev_map):
    """计算当日 qc_flag 并更新 prev_map（跨日 carry-over）。"""
    n = len(df)
    flags = [[] for _ in range(n)]
    iv = pd.to_numeric(df["iv"], errors="coerce").to_numpy(dtype=float)
    delta = pd.to_numeric(df["delta"], errors="coerce").to_numpy(dtype=float)

    for i in np.flatnonzero(iv <= 0):
        flags[i].append("iv_nonpositive")
    for i in np.flatnonzero(iv > 3.0):
        flags[i].append("iv_gt_300pct")
    bad_delta = (~np.isnan(delta)) & ((delta < 0.0) | (delta > 1.0))
    for i in np.flatnonzero(bad_delta):
        flags[i].append("delta_out_of_range")

    keys = list(zip(df["underlying"].astype(str).tolist(),
                    df["expiry"].astype(str).tolist(),
                    df["contract"].astype(str).tolist()))
    for i, key in enumerate(keys):
        prev = prev_map.get(key)
        if (prev is not None and np.isfinite(prev) and prev > 0
                and np.isfinite(iv[i]) and iv[i] > 0
                and abs(iv[i] / prev - 1.0) > 0.5):
            flags[i].append("iv_jump")

    for key, value in zip(keys, iv):
        prev_map[key] = float(value)
    return [";".join(f) for f in flags]


def _update_stats(data_dir, checksum_fail, quarantined_rows):
    """读-改-写 fetch_stats.json，保留未知键。"""
    p = Path(data_dir) / "logs" / "fetch_stats.json"
    stats = {}
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stats = loaded
        except (OSError, ValueError) as exc:
            log.warning("fetch_stats 读取失败(%s)，按空统计累加", exc)
    for key in ("success", "fail", "empty", "schema_drift"):
        stats.setdefault(key, 0)
    stats["checksum_fail"] = int(stats.get("checksum_fail", 0)) + int(checksum_fail)
    stats["quarantined_rows"] = (
        int(stats.get("quarantined_rows", 0)) + int(quarantined_rows))
    stats.setdefault("last_run", None)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(stats, ensure_ascii=False, indent=2, sort_keys=True),
                   encoding="utf-8")
    os.replace(tmp, p)
    return stats


def main(src_dir=SRC, out=OUT, data_dir=None):
    """合并入口；返回汇总 dict（便于测试断言）。"""
    src_dir = Path(src_dir)
    out = Path(out)
    data_dir = Path(data_dir) if data_dir is not None else DATA

    files = sorted(glob.glob(os.path.join(str(src_dir), "iv_*.parquet")))
    if not files:
        raise SystemExit(f"未找到日文件: {src_dir}/iv_*.parquet（先运行 etf_iv_fetch.py）")
    out.parent.mkdir(parents=True, exist_ok=True)

    # ---- 阶段 1：校验文件名 + md5，生成按日期排序的有效文件列表 ----------
    valid = []
    checksum_fail = 0
    for path in files:
        day = day_from_name(path)
        if day is None:
            log.warning("跳过无法识别日期的文件: %s", path)
            continue
        meta = load_meta(data_dir, day)
        if meta is None:
            log.info("%s 无 _meta（历史文件），跳过 md5 校验", day)
        else:
            expected = str(meta.get("_checksum") or "").strip().lower()
            if not expected:
                log.warning("%s _meta 缺少 _checksum，跳过 md5 校验", day)
            else:
                actual = file_md5(path)
                if actual != expected:
                    reason = (f"_meta _checksum={expected} 与实际 md5={actual} 不一致；"
                              f"文件已隔离，未合并")
                    dest = quarantine_checksum(path, data_dir, day, reason)
                    checksum_fail += 1
                    log.error("%s md5 校验失败，隔离到 %s", day, dest)
                    alerts.send_alert(
                        "merge_iv 日文件 md5 校验失败",
                        f"{day} 文件已隔离到 {dest.name}，当日不参与合并")
                    continue
        valid.append((day[:4], day, path, meta))

    valid.sort(key=lambda item: item[1])

    # ---- 阶段 2：逐日读取/校验/打标，按年分批写 --------------------------
    writer = None
    writer_year = None
    total = 0
    quarantined_rows = 0
    prev_map = {}
    days_merged = 0

    for year, day, path, meta in valid:
        df = pd.read_parquet(path)
        clean, dirty, reasons = iv_schema.validate(df)

        if len(dirty):
            dest = quarantine_path(data_dir, day, "dirty.parquet")
            dirty.to_parquet(dest, index=False)
            quarantined_rows += len(dirty)
            log.warning("%s 隔离 %d 行脏数据 -> %s (%s)",
                        day, len(dirty), dest, reasons)

        if clean.empty:
            print(f"{day}: 无干净行（脏 {len(dirty)} 行），跳过", flush=True)
            continue

        partial = bool(meta.get("partial", False)) if meta else False
        clean = clean.copy()
        clean["partial"] = partial
        clean["qc_flag"] = pd.Series(_qc_flags(clean, prev_map), dtype="string")
        clean = clean[list(iv_schema.OUT_SCHEMA.names)]

        if year != writer_year:
            if writer is not None:
                writer.close()
            writer = None
            writer_year = year
        table = pa.Table.from_pandas(clean, schema=iv_schema.OUT_SCHEMA,
                                     preserve_index=False)
        if writer is None:
            writer = pq.ParquetWriter(out, iv_schema.OUT_SCHEMA)
        writer.write_table(table)

        total += len(clean)
        days_merged += 1
        print(f"{day}: {len(clean):,} 行{'(partial)' if partial else ''}", flush=True)

    if writer is not None:
        writer.close()

    _update_stats(data_dir, checksum_fail, quarantined_rows)
    summary = {
        "rows": total,
        "days_merged": days_merged,
        "checksum_fail": checksum_fail,
        "dirty_rows": quarantined_rows,
        "out": str(out),
    }
    if total == 0:
        log.warning("没有可合并的干净行，未生成 %s", out)
    else:
        print(f"合并完成 {total:,} 行 -> {out} "
              f"({os.path.getsize(out)/1e6:.0f}MB)", flush=True)
    if checksum_fail or quarantined_rows:
        print(f"质量闸门: md5 失败 {checksum_fail} 天, 隔离脏行 {quarantined_rows}",
              flush=True)
    return summary


def cli():
    ap = argparse.ArgumentParser(description="合并全部日 IV parquet（带质量闸门）")
    ap.add_argument("--src-dir", default=str(SRC), help="日文件目录")
    ap.add_argument("--out", default=str(OUT), help="合并输出文件")
    ap.add_argument("--data-dir", default=None,
                    help="_meta/quarantine/logs 根目录（默认 $QORA_DATA_DIR）")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    main(a.src_dir, a.out, a.data_dir)


if __name__ == "__main__":
    cli()
