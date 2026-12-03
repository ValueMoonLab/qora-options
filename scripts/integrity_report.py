#!/usr/bin/env python3
"""日文件数据完整性聚合报告（只输出聚合统计，不输出任何行情数值）。

扫描日文件目录（默认 $QORA_DATA_DIR/etf_option_iv/iv_*.parquet），逐文件用
``pq.read_schema`` 探测列、只读需要的列，生成：

- $QORA_DATA_DIR/reports/integrity_YYYYMMDD.md
- $QORA_DATA_DIR/reports/integrity_YYYYMMDD.json

用法: python3 scripts/integrity_report.py [--iv-dir DIR] [--out-dir DIR]
        [--since YYYYMMDD] [--calendar auto|none] [--top-gaps N]

安全约定：报告只含日期、计数、比例等聚合量；**绝不输出 IV/Delta/Strike 的
数值，也不输出任何单合约数据行**。列名缺失的维度标 None 并注明跳过，不崩。
"""
import argparse
import datetime as dt
import json
import logging
import os
import re
import statistics
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trading_calendar  # noqa: E402

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
DEFAULT_IV_DIR = DATA / "etf_option_iv"
DEFAULT_OUT_DIR = DATA / "reports"
FILE_RE = re.compile(r"^iv_(\d{8})\.parquet$")

log = logging.getLogger("qora.integrity")

# 列名候选（比较前统一去空格/下划线/连字符并转小写）
COLUMN_CANDIDATES = {
    "underlying": ("underlying", "underlyingcode", "标的", "标的代码", "标的证券",
                   "标的证券代码", "securityunderlying"),
    "expiry": ("expiry", "expirydate", "expiration", "expirationdate", "到期日",
               "到期月份", "行权月份", "maturity"),
    "delta": ("delta", "期权delta", "δ"),
    "iv": ("iv", "impliedvol", "impliedvolatility", "隐含波动率", "隐波"),
    "date": ("date", "tradedate", "日期", "交易日期"),
}


def _norm(name):
    return re.sub(r"[\s_\-]", "", str(name)).lower()


def detect_columns(columns):
    """大小写/下划线不敏感地探测各维度列名；找不到记 None。"""
    norm_map = {}
    for col in columns:
        norm_map.setdefault(_norm(col), col)
    found = {}
    for dim, cands in COLUMN_CANDIDATES.items():
        found[dim] = next((norm_map[c] for c in cands if c in norm_map), None)
    return found


def _pct(num, den):
    if den is None or den <= 0:
        return None
    return round(num / den * 100.0, 2)


def _safe_stats(values):
    vals = [v for v in values if v is not None]
    if not vals:
        return {"median": None, "min": None, "max": None}

    def tidy(x):
        x = round(float(x), 2)
        return int(x) if x.is_integer() else x

    return {
        "median": tidy(statistics.median(vals)),
        "min": tidy(min(vals)),
        "max": tidy(max(vals)),
    }


def _scan_files(iv_dir, since):
    iv_dir = Path(iv_dir)
    files = []
    if not iv_dir.exists():
        log.warning("日文件目录不存在: %s", iv_dir)
        return files
    with os.scandir(iv_dir) as it:
        for entry in it:
            m = FILE_RE.match(entry.name)
            if not m or not entry.is_file():
                continue
            day = m.group(1)
            if since and day < since:
                continue
            files.append((day, Path(entry.path)))
    files.sort(key=lambda item: item[0])
    return files


def _underlying_counts(df, col):
    if not col or not len(df):
        return {}
    s = df[col].dropna().astype("string").str.strip()
    s = s[s.ne("")]
    return {str(k): int(v) for k, v in s.value_counts().items()}


def _calendar_days(mode, data_root, first, last):
    """返回 (交易日列表或 None, 校验状态文本)。任何失败都不抛。"""
    if mode == "none":
        return None, "未校验（--calendar none）"
    path = Path(data_root) / "calendar" / "trading_days.parquet"
    if path.exists():
        try:
            return trading_calendar._load_local(path), f"已校验（本地日历 {path}）"
        except Exception as exc:  # noqa: BLE001 - 日历不可用不应中断报告
            log.warning("本地日历读取失败(%s)，尝试 akshare", exc)
    try:
        days = trading_calendar.get_trade_days(first, last)
        return days, "已校验（akshare 拉取）"
    except Exception as exc:  # noqa: BLE001 - 断网/无缓存都只降级为未校验
        log.warning("交易日历不可用(%s: %s)，本报告日历校验标未校验",
                    type(exc).__name__, exc)
        return None, f"未校验（日历不可用：{type(exc).__name__}）"


def _git_commit(repo_root):
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root), capture_output=True, text=True, timeout=10,
            check=False,
        )
        return out.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001 - 无 git/无仓库都记 unknown
        return "unknown"


def _fmt_date(day):
    return day or "—"


def _fmt_ratio(value):
    return "—" if value is None else f"{value:.2f}%"


def build_report(iv_dir, out_dir, since=None, calendar_mode="auto", top_gaps=20,
                 data_root=None):
    """扫描并构建报告字典；不写文件（便于测试）。"""
    data_root = Path(data_root) if data_root is not None else DATA
    files = _scan_files(iv_dir, since)
    log.info("扫描 %d 个日文件", len(files))

    missing_counts = {dim: 0 for dim in ("underlying", "expiry", "delta", "iv")}
    date_missing_files = 0
    day_stats = {}
    underlying_days = {}
    total_bytes = 0
    last_mtime = None
    scanned = 0

    for day, path in files:
        try:
            schema = pq.read_schema(path)
            cols = detect_columns(schema.names)
            for dim in missing_counts:
                if not cols[dim]:
                    missing_counts[dim] += 1
            if not cols["date"]:
                date_missing_files += 1
            table = pq.read_table(
                path, columns=[c for c in (cols["underlying"], cols["expiry"],
                                           cols["delta"], cols["iv"]) if c])
            rows = table.num_rows
            df = table.to_pandas() if table.num_columns else pd.DataFrame()
            expiries = None
            if cols["expiry"] and rows:
                s = df[cols["expiry"]].dropna().astype("string").str.strip()
                expiries = int(s[s.ne("")].nunique())
            delta_pct = None
            if cols["delta"] and rows:
                delta = pd.to_numeric(df[cols["delta"]], errors="coerce")
                delta_pct = _pct(int(delta.abs().notna().sum()), rows)
            iv_missing_pct = None
            if cols["iv"] and rows:
                iv = pd.to_numeric(df[cols["iv"]], errors="coerce")
                iv_missing_pct = _pct(int(iv.isna().sum()), rows)
            if cols["underlying"]:
                for key in _underlying_counts(df, cols["underlying"]):
                    underlying_days.setdefault(key, set()).add(day)
            day_stats[day] = {
                "rows": rows,
                "expiries": expiries,
                "delta_coverage_pct": delta_pct,
                "iv_missing_pct": iv_missing_pct,
            }
            stat = path.stat()
            total_bytes += stat.st_size
            mtime = stat.st_mtime
            last_mtime = mtime if last_mtime is None else max(last_mtime, mtime)
            scanned += 1
        except Exception as exc:  # noqa: BLE001 - 单个坏文件不拖垮全量扫描
            log.warning("%s 读取失败(%s: %s)，跳过", path.name, type(exc).__name__, exc)

    days_sorted = sorted(day_stats)
    first_day = days_sorted[0] if days_sorted else None
    last_day = days_sorted[-1] if days_sorted else None
    actual_days = len(days_sorted)

    missing_dims = [dim for dim, n in missing_counts.items() if n]
    missing_dimension_files = {dim: n for dim, n in missing_counts.items() if n}
    if date_missing_files:
        log.info("%d 个文件无 date 列，使用文件名日期", date_missing_files)

    calendar_days = None
    calendar_status = "未校验（无数据区间）"
    expected_days = None
    gap_count = None
    coverage_pct = None
    missing_days = []
    if first_day and last_day:
        calendar_days, calendar_status = _calendar_days(
            calendar_mode, data_root, first_day, last_day)
        if calendar_days is not None:
            expected = [d for d in calendar_days if first_day <= d <= last_day]
            expected_days = len(expected)
            actual_set = set(days_sorted)
            missing_days = [d for d in expected if d not in actual_set]
            gap_count = len(missing_days)
            coverage_pct = _pct(actual_days, expected_days)

    years = sorted({d[:4] for d in missing_days})
    gaps_by_year = []
    for year in years:
        dates = [d for d in missing_days if d.startswith(year)]
        gaps_by_year.append({
            "year": year,
            "gap_days": len(dates),
            "dates": dates[:max(top_gaps, 0)],
        })

    underlying_coverage = []
    for key in sorted(underlying_days):
        seen = sorted(underlying_days[key])
        underlying_coverage.append({
            "underlying": key,
            "days": len(seen),
            "ratio_pct": _pct(len(seen), actual_days),
            "first_date": seen[0],
            "last_date": seen[-1],
        })

    rows_median = statistics.median(
        [v["rows"] for v in day_stats.values()]) if day_stats else None
    anomalies = []
    if rows_median and rows_median > 0:
        low, high = rows_median * 0.5, rows_median * 1.5
        for day in days_sorted:
            rows = day_stats[day]["rows"]
            if rows < low or rows > high:
                anomalies.append({"date": day, "rows": rows})

    daily_quality = {
        "rows": _safe_stats([v["rows"] for v in day_stats.values()]),
        "expiries": _safe_stats([v["expiries"] for v in day_stats.values()]),
        "delta_coverage_pct": _safe_stats(
            [v["delta_coverage_pct"] for v in day_stats.values()]),
        "iv_missing_pct": _safe_stats(
            [v["iv_missing_pct"] for v in day_stats.values()]),
    }

    now = dt.datetime.now().astimezone()
    last_mtime_iso = (dt.datetime.fromtimestamp(last_mtime).astimezone().isoformat(
        timespec="seconds") if last_mtime is not None else None)
    lineage = {
        "generated_at": now.isoformat(timespec="seconds"),
        "git_commit": _git_commit(Path(__file__).resolve().parents[1]),
        "pandas_version": pd.__version__,
        "pyarrow_version": __import__("pyarrow").__version__,
        "scanned_files": scanned,
        "total_bytes": total_bytes,
        "last_mtime": last_mtime_iso,
    }

    report = {
        "report": "integrity",
        "scope": {
            "iv_dir": str(iv_dir),
            "out_dir": str(out_dir),
            "since": since,
            "calendar_mode": calendar_mode,
            "top_gaps": top_gaps,
        },
        "summary": {
            "first_date": first_day,
            "last_date": last_day,
            "actual_days": actual_days,
            "expected_days": expected_days,
            "gap_count": gap_count,
            "coverage_pct": coverage_pct,
            "calendar_status": calendar_status,
        },
        "missing_dimensions": missing_dims,
        "missing_dimension_files": missing_dimension_files,
        "underlying_coverage": underlying_coverage,
        "gaps_by_year": gaps_by_year,
        "daily_quality": daily_quality,
        "anomalies": anomalies,
        "caveats": [
            "IV 为交易所风险指标模型口径（非市场成交价反推），仅代表模型估计。",
            "每日仅一个收盘快照；不含盘中数据，不做日内推断。",
            "缺失日期/缺失维度一律跳过，不填充、不插补、不外推。",
            "曲面可视化仅在观测区间内插值，区间外输出空值，不外推。",
            "本报告只含聚合计数与比例，不含任何 IV/Delta/Strike 数值或单合约数据行。",
        ],
        "lineage": lineage,
        "self_review": "待人工填写",
    }
    return report


def render_markdown(report):
    s = report["summary"]
    line = []
    line.append("# 期权日文件数据完整性报告")
    line.append("")
    line.append(f"生成时间：{report['lineage']['generated_at']}")
    line.append("")
    line.append("## 1. 摘要")
    line.append(f"- 数据区间：{_fmt_date(s['first_date'])} → {_fmt_date(s['last_date'])}")
    line.append(f"- 实际交易日文件数：{s['actual_days']}")
    line.append(f"- 日历应有交易日数：{s['expected_days'] if s['expected_days'] is not None else '未校验'}")
    line.append(f"- 缺口数：{s['gap_count'] if s['gap_count'] is not None else '未校验'}")
    line.append(f"- 覆盖率：{_fmt_ratio(s['coverage_pct']) if s['coverage_pct'] is not None else '未校验'}")
    line.append(f"- 日历校验：{s['calendar_status']}")
    dims = report["missing_dimensions"]
    if dims:
        detail = "、".join(
            f"{dim}（该维度缺失，跳过；{report['missing_dimension_files'][dim]} 个文件）"
            for dim in dims)
    else:
        detail = "无"
    line.append(f"- 缺失维度：{detail}")
    line.append("")
    line.append("## 2. 分标的覆盖")
    line.append("")
    line.append("| 标的 | 出现日数 | 占实际日数 | 首次出现 | 末次出现 |")
    line.append("|---|---:|---:|---|---|")
    for item in report["underlying_coverage"]:
        line.append(f"| {item['underlying']} | {item['days']} | "
                    f"{_fmt_ratio(item['ratio_pct'])} | {item['first_date']} | "
                    f"{item['last_date']} |")
    if not report["underlying_coverage"]:
        line.append("| （underlying 维度缺失，跳过） | — | — | — | — |")
    line.append("")
    line.append("## 3. 按年缺口分布")
    line.append("")
    if report["gaps_by_year"]:
        line.append("| 年份 | 缺口天数 |")
        line.append("|---|---:|")
        for item in report["gaps_by_year"]:
            line.append(f"| {item['year']} | {item['gap_days']} |")
        line.append("")
        for item in report["gaps_by_year"]:
            shown = "、".join(item["dates"]) if item["dates"] else "（无）"
            extra = item["gap_days"] - len(item["dates"])
            tail = f" … 另 {extra} 天未列出" if extra > 0 else ""
            line.append(f"- {item['year']}：缺 {item['gap_days']} 天 —— {shown}{tail}")
    elif s["gap_count"] is None:
        line.append("- 日历未校验，无法计算缺口；仅列出实际存在的日期区间。")
    else:
        line.append("- 无缺口。")
    line.append("")
    line.append("## 4. 每日质量聚合")
    line.append("")
    line.append("| 指标 | 中位 | 最小 | 最大 |")
    line.append("|---|---:|---:|---:|")
    dq = report["daily_quality"]

    def row(name, key, suffix=""):
        st = dq[key]
        line.append(f"| {name} | {st['median']}{suffix} | {st['min']}{suffix} | "
                    f"{st['max']}{suffix} |")

    row("每日行数", "rows")
    row("每日到期数（expiry 去重）", "expiries")
    row("delta 覆盖率（abs 非空）", "delta_coverage_pct", "%")
    row("IV 缺失比例", "iv_missing_pct", "%")
    line.append("")
    line.append("> 以上均为跨日聚合统计，不逐日罗列，也不输出任何 IV 数值。")
    line.append("")
    line.append("## 5. 异常日（行数偏离中位数 ±50%）")
    line.append("")
    if report["anomalies"]:
        for item in report["anomalies"]:
            line.append(f"- {item['date']}：{item['rows']} 行")
    else:
        line.append("- 无异常日。")
    line.append("")
    line.append("## 6. 口径与限制")
    line.append("")
    for caveat in report["caveats"]:
        line.append(f"- {caveat}")
    line.append("")
    line.append("## 7. 数据血缘")
    line.append("")
    lg = report["lineage"]
    line.append(f"- 生成时间：{lg['generated_at']}")
    line.append(f"- git commit：{lg['git_commit']}")
    line.append(f"- pandas / pyarrow：{lg['pandas_version']} / {lg['pyarrow_version']}")
    line.append(f"- 扫描文件数：{lg['scanned_files']}")
    line.append(f"- 总字节数：{lg['total_bytes']}")
    line.append(f"- 最后 mtime：{lg['last_mtime'] or '—'}")
    line.append("")
    line.append("## 8. 自评（待人工填写）")
    line.append("")
    line.append("_待人工填写。_")
    line.append("")
    return "\n".join(line)


def extract_summary(markdown_text):
    """返回 md 中「摘要」一节全文（含标题，到下一个二级标题前）。"""
    match = re.search(r"^## 1\. 摘要\n(.*?)(?=^## )", markdown_text, re.M | re.S)
    if not match:
        return markdown_text
    return "## 1. 摘要\n" + match.group(1).rstrip() + "\n"


def write_report(report, markdown_text, out_dir, day_tag):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"integrity_{day_tag}.md"
    json_path = out_dir / f"integrity_{day_tag}.json"
    for path, text in ((md_path, markdown_text),
                       (json_path, json.dumps(report, ensure_ascii=False,
                                              indent=2, allow_nan=False) + "\n")):
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    return md_path, json_path


def main(iv_dir=None, out_dir=None, since=None, calendar_mode="auto", top_gaps=20,
         data_root=None, day_tag=None):
    iv_dir = Path(iv_dir) if iv_dir is not None else DEFAULT_IV_DIR
    out_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUT_DIR
    report = build_report(iv_dir, out_dir, since=since,
                          calendar_mode=calendar_mode, top_gaps=top_gaps,
                          data_root=data_root)
    markdown_text = render_markdown(report)
    day_tag = day_tag or dt.datetime.now().strftime("%Y%m%d")
    md_path, json_path = write_report(report, markdown_text, out_dir, day_tag)
    log.info("报告已写入 %s / %s", md_path, json_path)
    print(f"报告已写入 {md_path} 与 {json_path}", flush=True)
    print(extract_summary(markdown_text), flush=True)
    return report


def cli():
    ap = argparse.ArgumentParser(description="日文件数据完整性聚合报告")
    ap.add_argument("--iv-dir", default=str(DEFAULT_IV_DIR), help="日文件目录")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="报告输出目录")
    ap.add_argument("--since", default=None,
                    help="只统计 >= 该日（YYYYMMDD）的文件，用于增量")
    ap.add_argument("--calendar", choices=("auto", "none"), default="auto",
                    help="auto=优先本地日历再试 akshare；none=不校验")
    ap.add_argument("--top-gaps", type=int, default=20,
                    help="按年缺口每段最多列出的日期数（默认 20）")
    a = ap.parse_args()
    if a.since is not None and not re.fullmatch(r"\d{8}", a.since):
        ap.error("--since 需为 YYYYMMDD")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    main(a.iv_dir, a.out_dir, since=a.since, calendar_mode=a.calendar,
         top_gaps=a.top_gaps)


if __name__ == "__main__":
    cli()
