#!/usr/bin/env python3
"""轻量手写 schema 校验（不引入 pandera，服务器内存 3.6G 禁重型包）。

IV_SCHEMA 描述合并库的 12 列与目标类型；validate(df) 把日文件拆成
(clean_df, dirty_df, reasons)：

- 列缺失 / 数值列不可 coerce / 关键列空值 / underlying 不在 5 标的集合 /
  date 不可解析 -> 该行进入 dirty_df，并追加 ``reason`` 列（多条用分号连接）。
- delta/gamma/vega/theta/strike 允许 NaN（真实库 delta 无空值，但采集侧
  ``errors="coerce"`` 可能产生 NaN），只要求可转 float。
- clean_df 固定为 12 列：date 为 datetime64[ms]，5 个 string 列，6 个 double 列。

本模块不做任何 IO，也不依赖 akshare；合成测试数据只写入 pytest tmp_path。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pyarrow as pa

UNDERLYINGS = frozenset({"510050", "510300", "510500", "588000", "588080"})

# 真实合并库列顺序（date timestamp[ms] + 5 string + 6 double）
COLUMNS = (
    "date",
    "security_id",
    "contract",
    "underlying",
    "cp",
    "expiry",
    "strike",
    "delta",
    "gamma",
    "vega",
    "theta",
    "iv",
)
STRING_COLS = ("security_id", "contract", "underlying", "cp", "expiry")
DOUBLE_COLS = ("strike", "delta", "gamma", "vega", "theta", "iv")
REQUIRED_NON_NULL = ("date",) + STRING_COLS + ("iv",)
OPTIONAL_NUMERIC = ("strike", "delta", "gamma", "vega", "theta")

IV_SCHEMA = {
    "date": "datetime64[ms]",
    "security_id": "string",
    "contract": "string",
    "underlying": "string",
    "cp": "string",
    "expiry": "string",
    "strike": "float64",
    "delta": "float64",
    "gamma": "float64",
    "vega": "float64",
    "theta": "float64",
    "iv": "float64",
}

# 合并输出 schema：12 列 + partial(bool) + qc_flag(string)
OUT_SCHEMA = pa.schema(
    [
        ("date", pa.timestamp("ms")),
        ("security_id", pa.large_string()),
        ("contract", pa.large_string()),
        ("underlying", pa.large_string()),
        ("cp", pa.large_string()),
        ("expiry", pa.large_string()),
        ("strike", pa.float64()),
        ("delta", pa.float64()),
        ("gamma", pa.float64()),
        ("vega", pa.float64()),
        ("theta", pa.float64()),
        ("iv", pa.float64()),
        ("partial", pa.bool_()),
        ("qc_flag", pa.large_string()),
    ]
)


def empty_frame(with_reason=False):
    """返回带规范 dtype 的空表（测试与空日文件分支复用）。"""
    data = {}
    for col in COLUMNS:
        dtype = "datetime64[ms]" if col == "date" else (
            "string" if col in STRING_COLS else "float64")
        data[col] = pd.Series(dtype=dtype)
    if with_reason:
        data["reason"] = pd.Series(dtype="string")
    return pd.DataFrame(data)


def _mark(flags, reasons, mask, reason):
    mask = np.asarray(mask, dtype=bool)
    hits = int(mask.sum())
    if not hits:
        return
    reasons[reason] = reasons.get(reason, 0) + hits
    for i in np.flatnonzero(mask):
        flags[i].append(reason)


def validate(df):
    """校验并拆分日文件。

    返回 ``(clean_df, dirty_df, reasons)``：

    - clean_df：规范 12 列、可安全写入合并库的干净行；
    - dirty_df：原始列 + ``reason`` 列（供隔离文件落盘）；
    - reasons：{reason: 命中行数}，便于日志/统计。
    """
    reasons = {}
    if df is None:
        return empty_frame(), empty_frame(True), reasons
    n = len(df)
    if n == 0:
        return empty_frame(), empty_frame(True), reasons

    flags = [[] for _ in range(n)]
    work = {}

    missing = [c for c in COLUMNS if c not in df.columns]
    for col in missing:
        _mark(flags, reasons, np.ones(n, dtype=bool), f"missing_column:{col}")

    # date ---------------------------------------------------------------
    if "date" in df.columns:
        dt = pd.to_datetime(df["date"], errors="coerce")
        _mark(flags, reasons, dt.isna().to_numpy(), "date_invalid")
    else:
        dt = pd.Series(pd.NaT, index=df.index)
    work["date"] = dt

    # string 列 -----------------------------------------------------------
    for col in STRING_COLS:
        if col not in df.columns:
            work[col] = pd.Series(pd.NA, index=df.index, dtype="string")
            continue
        s = df[col].astype("string")
        null_mask = (s.isna() | s.str.strip().eq("")).to_numpy()
        _mark(flags, reasons, null_mask, f"null_value:{col}")
        work[col] = s.mask(pd.Series(null_mask, index=df.index))

    # double 列 -----------------------------------------------------------
    for col in DOUBLE_COLS:
        if col not in df.columns:
            work[col] = pd.Series(np.nan, index=df.index, dtype="float64")
            continue
        raw = df[col]
        conv = pd.to_numeric(raw, errors="coerce")
        bad = (raw.notna() & conv.isna()).to_numpy()
        _mark(flags, reasons, bad, f"type_coerce:{col}")
        if col == "iv":
            _mark(flags, reasons, conv.isna().to_numpy(), "iv_missing")
        work[col] = conv.astype("float64")

    # underlying 白名单 ----------------------------------------------------
    if "underlying" in df.columns:
        u = work["underlying"]
        invalid = (u.notna() & ~u.isin(UNDERLYINGS)).to_numpy()
        _mark(flags, reasons, invalid, "underlying_invalid")

    clean_mask = np.array([not f for f in flags], dtype=bool)
    dirty_mask = ~clean_mask

    if clean_mask.any():
        rows = np.flatnonzero(clean_mask)
        clean = pd.DataFrame({col: work[col].to_numpy()[rows] for col in COLUMNS})
        clean["date"] = pd.to_datetime(clean["date"]).astype("datetime64[ms]")
        for col in STRING_COLS:
            clean[col] = clean[col].astype("string")
        for col in DOUBLE_COLS:
            clean[col] = clean[col].astype("float64")
    else:
        clean = empty_frame()

    if dirty_mask.any():
        dirty_rows = np.flatnonzero(dirty_mask)
        dirty = df.iloc[dirty_rows].copy()
        # 用数组按位置赋值，避免 dirty 保留原索引导致 Series 对齐成 NA
        dirty["reason"] = [";".join(flags[i]) for i in dirty_rows]
        dirty["reason"] = dirty["reason"].astype("string")
        dirty = dirty.reset_index(drop=True)
    else:
        dirty = empty_frame(True)

    return clean.reset_index(drop=True), dirty, reasons
