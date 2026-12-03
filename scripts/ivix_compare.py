#!/usr/bin/env python3
"""官方 iVIX 段 vs 参数化复现 qivix 的对照与差异归因。

背景与口径
----------
- 官方数据只包含一段可确认的官方序列：``2015-06-26 -> 2018-02-14``（约 648
  个交易日）。该窗口之外的行来源不明（第三方续算），本脚本读入官方表后**立即
  按窗口过滤**，绝不使用窗口外的任何行。
- 复现侧读取 ``$QORA_DATA_DIR/qivix_ts.parquet``；变体以文件中实际存在为准
  （通常为 default / settle / roll3 / roll14 / rate_implied / trunc_zero）。
- 两侧按日期取交集对齐，缺失不填充；任一侧缺失的日期直接不参与当日统计。
- 展期事件日取 ``opt_daily/opt_basic_50etf.parquet`` 中 ``delist_date``
  （最后交易日）的去重集合；换月效应用官方日期序列作为交易日历，定位事件日
  前后各 3 个交易日。

输出（默认写到 ``$QORA_DATA_DIR/reports/``）
-------------------------------------------
- ``ivix_compare.json``：结构化全部数字。
- ``ivix_compare.md``：归因表（中性措辞，仅描述“差异 / 敏感性”）。

重要声明
--------
官方 iVIX 算法细节并未完全公开；本复现是参数化近似，**不代表官方口径**。
报告只量化差异与参数敏感性，不对任何一方作可靠性判断。首日 ``2015-06-26``
因数据源行权价缺失跳过。

内存纪律
--------
官方表与 qivix 表本身都很小（官方原始 ~2853 行，窗口内 648 行；qivix 数千
行），因此按需整表读取，但官方表读入后立即过滤窗口；不做逐日全量历史加载。

用法
----
``python3 scripts/ivix_compare.py``
``python3 scripts/ivix_compare.py --data-dir ./data --official /path/official.parquet \
    --out-dir ./data/reports``
"""
from __future__ import annotations

import argparse
import json
import math
import os
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
DEFAULT_OFFICIAL = Path("/root/.hermes/data/ivix_official_50etf.parquet")
QIVIX_NAME = "qivix_ts.parquet"
BASIC_REL = Path("opt_daily") / "opt_basic_50etf.parquet"
REPORT_JSON = "ivix_compare.json"
REPORT_MD = "ivix_compare.md"

# 官方可确认窗口（含端点）。
OFFICIAL_START = date(2015, 6, 26)
OFFICIAL_END = date(2018, 2, 14)

# 事件分段（含端点）。
SEGMENTS = [
    ("crash2015", date(2015, 6, 26), date(2015, 9, 30)),
    ("fuse201601", date(2016, 1, 1), date(2016, 1, 31)),
    ("lowvol2016_2017", date(2016, 2, 1), date(2017, 12, 31)),
    ("plunge201802", date(2018, 2, 1), date(2018, 2, 14)),
]

EXPECTED_VARIANTS = [
    "default", "settle", "roll3", "roll14", "rate_implied", "trunc_zero",
]
DEFAULT_VARIANT = "default"
ROLL_WINDOW = 3


# ---------------------------------------------------------------- helpers


def _ts(value) -> pd.Timestamp:
    return pd.Timestamp(value).normalize()


def _coerce_official(official_df: pd.DataFrame) -> pd.DataFrame:
    """标准化官方表为 date/close，去重排序；不在此处做窗口过滤。"""
    out = official_df.loc[:, ["date", "close"]].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    out["close"] = pd.to_numeric(out["close"], errors="coerce")
    out = out.replace([np.inf, -np.inf], np.nan)
    out = out.dropna(subset=["date", "close"]).drop_duplicates("date", keep="last")
    return out.sort_values("date").reset_index(drop=True)


def _coerce_qivix(qivix_df: pd.DataFrame) -> pd.DataFrame:
    """标准化 qivix 表为 date(datetime)/variant_id/qivix。"""
    out = qivix_df.copy()
    if pd.api.types.is_datetime64_any_dtype(out["date"]):
        out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    else:
        out["date"] = pd.to_datetime(
            out["date"].astype(str), format="%Y%m%d", errors="coerce")
    out["variant_id"] = out["variant_id"].astype(str)
    out["qivix"] = pd.to_numeric(out["qivix"], errors="coerce")
    out = out.replace([np.inf, -np.inf], np.nan)
    out = out.dropna(subset=["date", "qivix"]).drop_duplicates(
        ["date", "variant_id"], keep="last")
    return out


# ---------------------------------------------------------------- loaders


def load_official(path, start=OFFICIAL_START, end=OFFICIAL_END) -> pd.DataFrame:
    """读取官方 iVIX 并**立即**过滤到可确认窗口；窗口外行全部丢弃。"""
    df = pd.read_parquet(path, columns=["date", "close"])
    df = _coerce_official(df)
    start_ts, end_ts = _ts(start), _ts(end)
    df = df[(df["date"] >= start_ts) & (df["date"] <= end_ts)]
    return df.sort_values("date").reset_index(drop=True)


def load_qivix(path) -> pd.DataFrame:
    """读取参数化复现结果（长表），返回标准化后的 date/variant_id/qivix。"""
    df = pd.read_parquet(path)
    return _coerce_qivix(df)


def load_roll_days(path, start=OFFICIAL_START, end=OFFICIAL_END) -> list:
    """读取合约最后交易日集合，限定在官方窗口内。"""
    df = pd.read_parquet(path, columns=["delist_date"])
    dates = pd.to_datetime(
        df["delist_date"].astype(str), format="%Y%m%d", errors="coerce")
    dates = dates.dropna().dt.normalize()
    start_ts, end_ts = _ts(start), _ts(end)
    dates = dates[(dates >= start_ts) & (dates <= end_ts)]
    return sorted(set(dates.tolist()))


# ---------------------------------------------------------------- metrics


def pair_frame(rep, off) -> pd.DataFrame:
    """按日期（索引）取交集并对齐；数组输入按位置对齐。"""
    if isinstance(rep, pd.Series) and isinstance(off, pd.Series):
        pair = pd.concat(
            [rep.rename("rep"), off.rename("off")], axis=1, join="inner")
    else:
        pair = pd.DataFrame({"rep": list(rep), "off": list(off)})
    pair = pair.replace([np.inf, -np.inf], np.nan).dropna()
    return pair.astype(float)


def metrics(rep, off) -> dict:
    """复现 vs 官方：pearson / MAE / RMSE / 均值差(复现-官方) / 样本数。"""
    pair = pair_frame(rep, off)
    n = int(len(pair))
    if n == 0:
        return {"pearson": None, "mae": None, "rmse": None,
                "mean_diff": None, "n": 0}
    diff = pair["rep"] - pair["off"]
    mae = float(diff.abs().mean())
    rmse = float(math.sqrt(float((diff ** 2).mean())))
    mean_diff = float(diff.mean())
    pearson = None
    if n >= 2:
        rep_std = float(pair["rep"].std(ddof=0))
        off_std = float(pair["off"].std(ddof=0))
        if rep_std > 0.0 and off_std > 0.0:
            r = pair["rep"].corr(pair["off"])
            if r is not None and not pd.isna(r):
                pearson = float(r)
    return {"pearson": pearson, "mae": mae, "rmse": rmse,
            "mean_diff": mean_diff, "n": n}


def diff_metrics(rep, off) -> dict:
    """变体 vs default：MAE / RMSE / 均值差(变体-default) / 最大绝对差 / n。"""
    pair = pair_frame(rep, off)
    n = int(len(pair))
    if n == 0:
        return {"mae": None, "rmse": None, "mean_diff": None,
                "max_abs_diff": None, "n": 0}
    diff = pair["rep"] - pair["off"]
    return {
        "mae": float(diff.abs().mean()),
        "rmse": float(math.sqrt(float((diff ** 2).mean()))),
        "mean_diff": float(diff.mean()),
        "max_abs_diff": float(diff.abs().max()),
        "n": n,
    }


def slice_window(series: pd.Series, start, end) -> pd.Series:
    """按 [start, end]（含端点）截取序列。"""
    start_ts, end_ts = _ts(start), _ts(end)
    mask = (series.index >= start_ts) & (series.index <= end_ts)
    return series[mask]


# ---------------------------------------------------------------- variants


def variant_series(qivix_df: pd.DataFrame) -> dict:
    """把长表拆成 variant_id -> date 索引的 qivix Series。"""
    df = _coerce_qivix(qivix_df)
    out = {}
    for variant_id, sub in df.groupby("variant_id", sort=False):
        series = sub.set_index("date")["qivix"].sort_index()
        out[str(variant_id)] = series
    return out


def _variant_order(series_map: dict) -> list:
    ordered = [v for v in EXPECTED_VARIANTS if v in series_map]
    ordered += [v for v in series_map if v not in EXPECTED_VARIANTS]
    return ordered


def closest_to_official(sensitivity: dict) -> dict:
    """按 MAE / RMSE 判断哪个变体口径最接近官方（仅描述接近程度）。"""
    rows = []
    for variant_id, entry in sensitivity.items():
        official = entry.get("vs_official") or {}
        if official.get("mae") is not None and official.get("rmse") is not None:
            rows.append((variant_id, official["mae"], official["rmse"]))
    if not rows:
        return {"by_mae": None, "by_mae_value": None,
                "by_rmse": None, "by_rmse_value": None}
    by_mae = min(rows, key=lambda item: item[1])
    by_rmse = min(rows, key=lambda item: item[2])
    return {"by_mae": by_mae[0], "by_mae_value": by_mae[1],
            "by_rmse": by_rmse[0], "by_rmse_value": by_rmse[2]}


def compute_sensitivity(official_df, qivix_df):
    """各变体 vs default 与各变体 vs 官方的总体敏感性表。"""
    off = _coerce_official(official_df).set_index("date")["close"].sort_index()
    series_map = variant_series(qivix_df)
    if DEFAULT_VARIANT not in series_map:
        raise ValueError("qivix 数据缺少 default 变体，无法计算敏感性")
    default = series_map[DEFAULT_VARIANT]
    sensitivity = {}
    for variant_id in _variant_order(series_map):
        vs_default = None
        if variant_id != DEFAULT_VARIANT:
            vs_default = diff_metrics(series_map[variant_id], default)
        sensitivity[variant_id] = {
            "vs_default": vs_default,
            "vs_official": metrics(series_map[variant_id], off),
        }
    return sensitivity, closest_to_official(sensitivity)


# ---------------------------------------------------------------- roll effect


def roll_window_dates(roll_days, trading_days, k: int = ROLL_WINDOW) -> set:
    """以交易日历定位事件日前后各 k 个交易日（含端点），返回日期集合。"""
    trading = pd.DatetimeIndex(sorted({_ts(d) for d in trading_days}))
    window = set()
    if len(trading) == 0:
        return window
    for roll_day in roll_days:
        rd = _ts(roll_day)
        pos = int(trading.searchsorted(rd))
        if pos >= len(trading):
            center = len(trading) - 1
        elif trading[pos] == rd:
            center = pos
        elif pos == 0:
            center = 0
        else:
            left, right = trading[pos - 1], trading[pos]
            center = pos - 1 if (rd - left) <= (right - rd) else pos
        lo = max(0, center - k)
        hi = min(len(trading), center + k + 1)
        window.update(trading[lo:hi].tolist())
    return window


def roll_attribution(rep, off, roll_days, trading_days,
                     k: int = ROLL_WINDOW) -> dict:
    """|偏差| 在换月事件日±k 交易日 vs 其他日的均值对比。"""
    pair = pair_frame(rep, off)
    n = int(len(pair))
    if n == 0:
        return {"k": int(k), "n_roll_days": 0, "n_other_days": 0,
                "roll_mean_abs_dev": None, "other_mean_abs_dev": None,
                "diff": None, "ratio": None}
    window = roll_window_dates(roll_days, trading_days, k)
    in_roll = pair.index.isin(sorted(window))
    dev = (pair["rep"] - pair["off"]).abs()
    roll_vals = dev[in_roll]
    other_vals = dev[~in_roll]
    roll_mean = float(roll_vals.mean()) if len(roll_vals) else None
    other_mean = float(other_vals.mean()) if len(other_vals) else None
    diff = None
    ratio = None
    if roll_mean is not None and other_mean is not None:
        diff = roll_mean - other_mean
        if other_mean != 0:
            ratio = roll_mean / other_mean
    return {
        "k": int(k),
        "n_roll_days": int(in_roll.sum()),
        "n_other_days": int((~in_roll).sum()),
        "roll_mean_abs_dev": roll_mean,
        "other_mean_abs_dev": other_mean,
        "diff": diff,
        "ratio": ratio,
    }


# ---------------------------------------------------------------- report


def build_report(official_df, qivix_df, roll_days,
                 official_path=None, qivix_path=None) -> dict:
    """组装全部对照与归因数字。"""
    off_df = _coerce_official(official_df)
    off = off_df.set_index("date")["close"].sort_index()
    series_map = variant_series(qivix_df)
    if DEFAULT_VARIANT not in series_map:
        raise ValueError("qivix 数据缺少 default 变体，无法计算总体对照")
    default = series_map[DEFAULT_VARIANT]
    order = _variant_order(series_map)
    trading_days = list(off.index)

    overall = metrics(default, off)

    segments = {}
    for name, start, end in SEGMENTS:
        seg = metrics(
            slice_window(default, start, end),
            slice_window(off, start, end),
        )
        segments[name] = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            **seg,
        }

    roll = roll_attribution(default, off, roll_days, trading_days,
                            k=ROLL_WINDOW)
    sensitivity, closest = compute_sensitivity(official_df, qivix_df)

    roll_days_in_window = [
        d for d in roll_days
        if _ts(OFFICIAL_START) <= _ts(d) <= _ts(OFFICIAL_END)
    ]

    meta = {
        "official_path": str(official_path) if official_path is not None else None,
        "qivix_path": str(qivix_path) if qivix_path is not None else None,
        "official_window": {
            "start": OFFICIAL_START.isoformat(),
            "end": OFFICIAL_END.isoformat(),
        },
        "official_rows_in_window": int(len(off)),
        "variants_present": order,
        "default_variant": DEFAULT_VARIANT,
        "roll_event_days_in_window": int(len(roll_days_in_window)),
        "roll_window_k": int(ROLL_WINDOW),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }

    notes = [
        "官方 iVIX 算法细节未公开；本复现为参数化近似，不代表官方口径。",
        "首日 2015-06-26 因数据源行权价缺失跳过；日期对齐取交集，缺失不填充。",
        "官方表仅使用 2015-06-26 至 2018-02-14 窗口内的行，窗口外行已丢弃。",
        "本文仅描述差异与参数敏感性，不对任何一方作可靠性判断。",
    ]

    return {
        "meta": meta,
        "overall_default_vs_official": overall,
        "segments": segments,
        "attribution_roll": roll,
        "variant_sensitivity": sensitivity,
        "closest_to_official": closest,
        "notes": notes,
    }


# ---------------------------------------------------------------- markdown


def _fmt(value, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return "—"
    return f"{number:.{digits}f}"


def render_markdown(report: dict) -> str:
    """把报告渲染成中性措辞的 markdown（差异 / 敏感性，不作可靠性判断）。"""
    lines = []
    lines.append("# 官方 iVIX 段 vs 参数化复现 qivix：对照与差异归因")
    lines.append("")
    lines.append(
        "> 官方 iVIX 算法细节未公开；本复现为参数化近似，**不代表官方口径**。"
        "以下仅描述差异与参数敏感性。")
    lines.append("")
    lines.append(
        "- 官方可确认窗口：2015-06-26 → 2018-02-14；窗口外行已丢弃。")
    lines.append(
        "- 首日 2015-06-26 因数据源行权价缺失跳过；对齐取交集，缺失不填充。")
    lines.append("")

    meta = report.get("meta", {})
    overall = report.get("overall_default_vs_official", {})

    lines.append("## 总体对照（default vs 官方 close）")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 样本数 n | {_fmt(overall.get('n'))} |")
    lines.append(f"| Pearson 相关 | {_fmt(overall.get('pearson'))} |")
    lines.append(f"| MAE（平均绝对差异） | {_fmt(overall.get('mae'))} |")
    lines.append(f"| RMSE（均方根差异） | {_fmt(overall.get('rmse'))} |")
    lines.append(f"| 均值差（复现-官方） | {_fmt(overall.get('mean_diff'))} |")
    lines.append("")

    lines.append("## 事件窗口分段")
    lines.append("")
    lines.append("| 分段 | 起 | 止 | n | Pearson | MAE | RMSE | 均值差（复现-官方） |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for name in [seg[0] for seg in SEGMENTS]:
        seg = report.get("segments", {}).get(name, {})
        lines.append(
            f"| {name} | {seg.get('start', '—')} | {seg.get('end', '—')} "
            f"| {_fmt(seg.get('n'))} | {_fmt(seg.get('pearson'))} "
            f"| {_fmt(seg.get('mae'))} | {_fmt(seg.get('rmse'))} "
            f"| {_fmt(seg.get('mean_diff'))} |")
    lines.append("")

    roll = report.get("attribution_roll", {})
    lines.append(f"## 归因①：换月效应（平均绝对偏差，事件日 ±{roll.get('k', 3)} 交易日）")
    lines.append("")
    lines.append("| 分组 | 天数 | 平均绝对偏差 |")
    lines.append("| --- | --- | --- |")
    lines.append(
        f"| 换月日 ±{roll.get('k', 3)} 交易日 | {_fmt(roll.get('n_roll_days'))} "
        f"| {_fmt(roll.get('roll_mean_abs_dev'))} |")
    lines.append(
        f"| 其他日 | {_fmt(roll.get('n_other_days'))} "
        f"| {_fmt(roll.get('other_mean_abs_dev'))} |")
    lines.append(
        f"| 差值（换月-其他） | — | {_fmt(roll.get('diff'))} |")
    lines.append("")

    sensitivity = report.get("variant_sensitivity", {})
    lines.append("## 归因②③④：参数敏感性（各变体 vs default，同日集合）")
    lines.append("")
    lines.append("| 变体 | n | MAE | RMSE | 均值差（变体-default） | 最大绝对差 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for variant_id, entry in sensitivity.items():
        vs_default = entry.get("vs_default")
        if vs_default is None:
            continue
        lines.append(
            f"| {variant_id} | {_fmt(vs_default.get('n'))} "
            f"| {_fmt(vs_default.get('mae'))} | {_fmt(vs_default.get('rmse'))} "
            f"| {_fmt(vs_default.get('mean_diff'))} "
            f"| {_fmt(vs_default.get('max_abs_diff'))} |")
    lines.append("")

    lines.append("## 各变体 vs 官方（总体）")
    lines.append("")
    lines.append("| 变体 | n | Pearson | MAE | RMSE | 均值差（变体-官方） |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for variant_id, entry in sensitivity.items():
        official = entry.get("vs_official", {})
        lines.append(
            f"| {variant_id} | {_fmt(official.get('n'))} "
            f"| {_fmt(official.get('pearson'))} | {_fmt(official.get('mae'))} "
            f"| {_fmt(official.get('rmse'))} "
            f"| {_fmt(official.get('mean_diff'))} |")
    lines.append("")

    closest = report.get("closest_to_official", {})
    if closest.get("by_mae") is not None:
        lines.append(
            f"- 按 MAE 最接近官方：`{closest.get('by_mae')}` "
            f"（{_fmt(closest.get('by_mae_value'))}）。")
    if closest.get("by_rmse") is not None:
        lines.append(
            f"- 按 RMSE 最接近官方：`{closest.get('by_rmse')}` "
            f"（{_fmt(closest.get('by_rmse_value'))}）。")
    lines.append("")

    lines.append("## 说明")
    lines.append("")
    for note in report.get("notes", []):
        lines.append(f"- {note}")
    lines.append("")
    lines.append(
        f"官方窗口内样本 {_fmt(meta.get('official_rows_in_window'))} 行；"
        f"变体：{', '.join(meta.get('variants_present', [])) or '—'}。")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- output


def _clean(obj):
    """把 numpy 标量与 NaN/Inf 归一化为 JSON 安全值。"""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.floating,)):
        obj = float(obj)
    if isinstance(obj, (np.integer,)):
        obj = int(obj)
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    return obj


def write_outputs(report: dict, out_dir) -> tuple:
    """写出 JSON + markdown 报告，返回两个路径。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / REPORT_JSON
    md_path = out_dir / REPORT_MD
    payload = json.dumps(_clean(report), ensure_ascii=False, indent=2,
                         allow_nan=False)
    json_path.write_text(payload + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


# ---------------------------------------------------------------- CLI


def main(data_dir=None, official=None, out_dir=None) -> dict:
    data_dir = Path(data_dir) if data_dir is not None else DATA
    official_path = Path(official) if official is not None else DEFAULT_OFFICIAL
    out_dir = Path(out_dir) if out_dir is not None else data_dir / "reports"

    if not official_path.exists():
        raise SystemExit(f"找不到官方 iVIX parquet：{official_path}")
    qivix_path = data_dir / QIVIX_NAME
    if not qivix_path.exists():
        raise SystemExit(f"找不到复现结果 parquet：{qivix_path}")
    basic_path = data_dir / BASIC_REL
    if not basic_path.exists():
        raise SystemExit(f"找不到合约基础表：{basic_path}")

    official_df = load_official(official_path)
    qivix_df = load_qivix(qivix_path)
    roll_days = load_roll_days(basic_path)

    report = build_report(official_df, qivix_df, roll_days,
                          official_path=official_path, qivix_path=qivix_path)
    json_path, md_path = write_outputs(report, out_dir)

    overall = report["overall_default_vs_official"]
    print(
        f"对齐样本 n={overall['n']}；Pearson={_fmt(overall['pearson'])} "
        f"MAE={_fmt(overall['mae'])} RMSE={_fmt(overall['rmse'])}")
    print(f"-> {json_path}")
    print(f"-> {md_path}")
    return report


def cli(argv=None) -> None:
    ap = argparse.ArgumentParser(
        description="官方 iVIX 段 vs 参数化复现 qivix 的对照与差异归因")
    ap.add_argument("--data-dir", default=None,
                    help="数据根目录（默认 $QORA_DATA_DIR 或 ./data）")
    ap.add_argument("--official", default=None,
                    help=f"官方 iVIX parquet（默认 {DEFAULT_OFFICIAL}）")
    ap.add_argument("--out-dir", default=None,
                    help="报告输出目录（默认 $QORA_DATA_DIR/reports）")
    args = ap.parse_args(argv)
    main(data_dir=args.data_dir, official=args.official, out_dir=args.out_dir)


if __name__ == "__main__":
    cli()
