#!/usr/bin/env python3
"""qora CLI：把现有脚本串成统一入口（只做路由，不采集、不计算）。

用法（在仓库根目录或任意目录执行均可，脚本会 cd 到仓库根）：

    python3 scripts/qora.py fetch [START] [END]     # 默认 START=END=今天（YYYYMMDD）
    python3 scripts/qora.py merge                   # scripts/merge_iv.py
    python3 scripts/qora.py surface [--days N] [--compare A B] [--snapshot YYYYMMDD,标的]
                                                    # viz/build_surface_anim.py（未知参数原样透传）
    python3 scripts/qora.py analyze [--days N]      # moneyness -> iv_skew -> skew_metrics -> iv_vrp -> signals
    python3 scripts/qora.py status [--history N]    # 读 $QORA_DATA_DIR/logs/last_status.json
    python3 scripts/qora.py report [EXTRA ...]      # scripts/integrity_report.py

- 子进程解释器取环境变量 PYTHON，未设置则用当前解释器 sys.executable。
- QORA_DATA_DIR 等环境变量原样继承给子进程；数据目录默认 ./data（相对仓库根）。
- analyze 单步失败只警告并继续；任一失败最终 exit 1（run_daily.sh 里分析链失败不影响主流程）。
- surface/report 的未知参数经 parse_known_args 原样透传给底层脚本，便于后续新增参数。
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _python():
    return os.environ.get("PYTHON") or sys.executable


def _run(script, args=()):
    """运行仓库内脚本，继承当前环境（含 QORA_DATA_DIR/PYTHON），返回 exit code。"""
    cmd = [_python(), str(ROOT / script), *[str(a) for a in args]]
    return subprocess.run(cmd, cwd=str(ROOT), env=os.environ.copy()).returncode


def _today():
    return date.today().strftime("%Y%m%d")


def cmd_fetch(args, extra):
    start = args.start or _today()
    end = args.end or start
    return _run("scripts/etf_iv_fetch.py", [start, end, *extra])


def cmd_merge(args, extra):
    return _run("scripts/merge_iv.py", extra)


def cmd_surface(args, extra):
    argv = ["--days", str(args.days)]
    if args.compare:
        argv += ["--compare", *args.compare]
    if args.snapshot:
        argv += ["--snapshot", args.snapshot]
    return _run("viz/build_surface_anim.py", [*argv, *extra])


ANALYZE_STEPS = (
    ("moneyness", "scripts/moneyness.py", ("--days",)),
    ("iv_skew", "scripts/iv_skew.py", ()),
    ("skew_metrics", "scripts/skew_metrics.py", ("--days",)),
    ("iv_vrp", "scripts/iv_vrp.py", ()),
    ("signals", "scripts/signals.py", ()),
)


def cmd_analyze(args, extra):
    failed = []
    for name, script, day_args in ANALYZE_STEPS:
        argv = list(extra)
        if "--days" in day_args:
            argv = ["--days", str(args.days), *argv]
        print(f"== {name}: {script}")
        rc = _run(script, argv)
        if rc != 0:
            failed.append(name)
            print(f"!! {name} 失败 (exit {rc})，继续下一步", file=sys.stderr)
    if failed:
        print(f"!! 分析链失败步骤: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


def cmd_status(args, extra):
    data_dir = Path(os.environ.get("QORA_DATA_DIR", "./data"))
    status_path = data_dir / "logs" / "last_status.json"
    if not status_path.exists():
        print(f"未找到 {status_path}，请先运行 bash scripts/run_daily.sh", file=sys.stderr)
        return 1
    try:
        rec = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"读取 {status_path} 失败: {exc}", file=sys.stderr)
        return 1
    print(f"step : {rec.get('step')}")
    print(f"ok   : {rec.get('ok')}")
    print(f"ts   : {rec.get('ts')}")
    if rec.get("error"):
        print(f"error: {rec['error']}")

    if args.history:
        history_path = data_dir / "logs" / "daily_history.jsonl"
        if not history_path.exists():
            print(f"（无历史文件 {history_path}）")
            return 0
        lines = [ln for ln in history_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        print(f"-- 最近 {min(args.history, len(lines))} 条历史")
        for line in lines[-args.history:]:
            try:
                h = json.loads(line)
            except json.JSONDecodeError:
                continue
            flag = "OK" if h.get("ok") else "FAIL"
            tail = f" | {h['error']}" if h.get("error") else ""
            print(f"{h.get('ts')} {h.get('step')} {flag}{tail}")
    return 0


def cmd_report(args, extra):
    return _run("scripts/integrity_report.py", extra)


def build_parser():
    ap = argparse.ArgumentParser(prog="qora", description="qora-options 统一脚本入口")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch", help="采集日文件（默认今天）")
    p.add_argument("start", nargs="?", default=None, help="起始日 YYYYMMDD")
    p.add_argument("end", nargs="?", default=None, help="结束日 YYYYMMDD")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("merge", help="合并日文件为单个 parquet")
    p.set_defaults(func=cmd_merge)

    p = sub.add_parser("surface", help="生成 3D IV 曲面动画")
    p.add_argument("--days", type=int, default=60, help="回放交易日数（默认 60）")
    p.add_argument("--compare", nargs=2, metavar=("A", "B"), default=None,
                   help="对比两个日期/标的（透传给底层脚本，后续实现）")
    p.add_argument("--snapshot", default=None, metavar="YYYYMMDD,SYMBOL",
                   help="单日快照（透传给底层脚本，后续实现）")
    p.set_defaults(func=cmd_surface)

    p = sub.add_parser("analyze", help="按依赖顺序跑分析链")
    p.add_argument("--days", type=int, default=60, help="只处理最近 N 个交易日（默认 60）")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("status", help="查看 last_status.json")
    p.add_argument("--history", type=int, default=0, help="同时显示最近 N 条 daily_history")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("report", help="生成数据完整性报告")
    p.set_defaults(func=cmd_report)
    return ap


def main(argv=None):
    ap = build_parser()
    args, extra = ap.parse_known_args(argv)
    return args.func(args, extra)


if __name__ == "__main__":
    sys.exit(main())
