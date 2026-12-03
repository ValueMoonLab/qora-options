#!/usr/bin/env bash
# 每日数据流水线：fetch -> merge -> check -> 分析链 -> integrity，串行执行并留痕。
# 用法: bash scripts/run_daily.sh [YYYYMMDD]（默认今天）
#
# 分析链（位于 check 之后、integrity 之前，integrity 始终最后）：
#   moneyness   -> term_structure_by_moneyness.parquet（读日文件，--days）
#   iv_skew     -> etf_iv_skew.parquet + etf_iv_skew_by_expiry.parquet
#   skew_metrics-> skew_metrics.parquet（读合并表，--days）
#   iv_vrp      -> etf_iv_vrp.parquet + vrp_ts.parquet（输入是 iv_skew 的 atm30）
#   signals     -> signals.csv（读 vrp_ts + by_expiry）
# 依赖：iv_skew 必须先于 iv_vrp/signals；skew_metrics 与 moneyness 互不依赖。
# （iv_vrp 的 --src 默认是 etf_iv_skew.parquet，由 iv_skew 产出，不是 skew_metrics。）
#
# 步骤开关（默认开；值 0/false/off 关闭，其余视为开；关闭的步骤只 echo 跳过原因，
# 不写失败状态）：
#   QORA_STEP_MONEYNESS / QORA_STEP_SKEW（同时控制 skew_metrics）/
#   QORA_STEP_VRP / QORA_STEP_SIGNALS / QORA_STEP_INTEGRITY
# fetch / merge / check 为必跑步骤，不提供开关。
# 分析链与 integrity 的失败只记状态、不改变主流程 OVERALL（fetch/merge/check 失败仍置 1）。
#
# 其他环境变量：
#   QORA_DATA_DIR      数据根目录（默认 ./data），各步透传
#   QORA_ANALYZE_DAYS  分析链 --days（默认 60，仅透传给支持 --days 的脚本）
#   PYTHON             解释器（默认 python3）
#
# 约定：
# - set -u（不用 set -e），每步独立记录，失败后继续下一步。
# - 每步覆盖写 $QORA_DATA_DIR/logs/last_status.json（记录最近一步），并追加 daily_history.jsonl。
# - 分析链任一步失败：有 QORA_ALERT_WEBHOOK 时 curl POST，投递失败不阻断；未设置只写本地日志。
# - fetch 失败仍继续 merge（用存量数据）；最终 exit code 全成 0，fetch/merge/check 任一失败 1。

set -u
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT" || exit 1

PY="${PYTHON:-python3}"
DATA_DIR="${QORA_DATA_DIR:-./data}"
export QORA_DATA_DIR="$DATA_DIR"
DAY="${1:-$(date +%Y%m%d)}"
ANALYZE_DAYS="${QORA_ANALYZE_DAYS:-60}"
STATUS="$DATA_DIR/logs/last_status.json"
HISTORY="$DATA_DIR/logs/daily_history.jsonl"
ALERT_LOG="$DATA_DIR/logs/alerts.log"
mkdir -p "$DATA_DIR/logs" "$DATA_DIR/quarantine"

OVERALL=0

write_status() {
  local step="$1" ok="$2" err="$3"
  "$PY" - "$STATUS" "$HISTORY" "$step" "$ok" "$err" <<'PY' || true
import json
import sys
from datetime import datetime

status_path, history_path, step, ok, err = sys.argv[1:6]
rec = {
    "step": step,
    "ok": ok == "true",
    "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
    "error": err if err else None,
}
with open(status_path, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
with open(history_path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
PY
}

notify() {
  local step="$1" err="$2"
  local hook="${QORA_ALERT_WEBHOOK:-}"
  if [ -z "$hook" ]; then
    "$PY" - "$ALERT_LOG" "每日流水线失败: $step" "$step: $err" <<'PY' || true
import json
import sys
from datetime import datetime

path, title, detail = sys.argv[1:4]
rec = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"),
       "title": title, "detail": detail}
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
PY
    return 0
  fi
  local payload
  payload=$("$PY" -c 'import json,sys; print(json.dumps({"title": sys.argv[1], "step": sys.argv[2], "error": sys.argv[3]}, ensure_ascii=False))' \
    "每日流水线失败: $step" "$step" "$err")
  curl -sS -m 10 -X POST -H 'Content-Type: application/json' \
    -d "$payload" "$hook" >/dev/null 2>&1 || true
}

# 步骤开关：未设置=开；0/false/off（大小写不敏感）=关。
step_enabled() {
  local name="$1" val
  val="$(printf '%s' "${!name:-1}" | tr '[:upper:]' '[:lower:]')"
  case "$val" in
    0|false|off) return 1 ;;
    *) return 0 ;;
  esac
}

# 运行一个可选步骤：失败只记状态/告警并继续；不影响 OVERALL。
# 用法: run_optional_step <step> <label> <cmd...>
run_optional_step() {
  local step="$1" label="$2"
  shift 2
  local out rc
  out=$("$@" 2>&1)
  rc=$?
  [ -n "$out" ] && echo "$out"
  if [ "$rc" -eq 0 ]; then
    write_status "$step" "true" ""
    echo "-- $step OK"
  else
    write_status "$step" "false" "$label exit $rc: $out"
    notify "$step" "$label exit $rc: $out"
    echo "-- $step FAILED (exit $rc)，继续后续步骤"
  fi
  return 0
}

echo "== run_daily $DAY (data: $DATA_DIR, analyze_days: $ANALYZE_DAYS) =="

# ---- 1) fetch ---------------------------------------------------------
"$PY" scripts/etf_iv_fetch.py "$DAY" "$DAY"
rc=$?
if [ "$rc" -eq 0 ]; then
  write_status "fetch" "true" ""
  echo "-- fetch OK"
else
  OVERALL=1
  write_status "fetch" "false" "etf_iv_fetch exit $rc"
  notify "fetch" "etf_iv_fetch exit $rc"
  echo "-- fetch FAILED (exit $rc)，继续 merge 用存量数据"
fi

# ---- 2) merge ---------------------------------------------------------
"$PY" scripts/merge_iv.py
rc=$?
if [ "$rc" -eq 0 ]; then
  write_status "merge" "true" ""
  echo "-- merge OK"
else
  OVERALL=1
  write_status "merge" "false" "merge_iv exit $rc"
  notify "merge" "merge_iv exit $rc"
  echo "-- merge FAILED (exit $rc)"
fi

# ---- 3) check ---------------------------------------------------------
check_out=$("$PY" scripts/daily_check.py "$DAY" 2>&1)
rc=$?
echo "$check_out"
if [ "$rc" -eq 0 ]; then
  write_status "check" "true" ""
  echo "-- check OK"
else
  OVERALL=1
  write_status "check" "false" "daily_check exit $rc: $check_out"
  notify "check" "daily_check exit $rc: $check_out"
  echo "-- check FAILED (exit $rc)"
fi

# ---- 4) 分析链（失败只记状态，不影响主流程 exit code）-------------------
if step_enabled QORA_STEP_MONEYNESS; then
  run_optional_step "moneyness" "moneyness" \
    "$PY" scripts/moneyness.py --days "$ANALYZE_DAYS"
else
  echo "-- moneyness SKIPPED (QORA_STEP_MONEYNESS=${QORA_STEP_MONEYNESS:-})"
fi

if step_enabled QORA_STEP_SKEW; then
  # 先产 etf_iv_skew.parquet（iv_vrp 与 signals 的输入），再产 skew_metrics.parquet。
  run_optional_step "skew" "iv_skew" "$PY" scripts/iv_skew.py
  run_optional_step "skew_metrics" "skew_metrics" \
    "$PY" scripts/skew_metrics.py --days "$ANALYZE_DAYS"
else
  echo "-- skew/skew_metrics SKIPPED (QORA_STEP_SKEW=${QORA_STEP_SKEW:-})"
fi

if step_enabled QORA_STEP_VRP; then
  run_optional_step "vrp" "iv_vrp" "$PY" scripts/iv_vrp.py
else
  echo "-- vrp SKIPPED (QORA_STEP_VRP=${QORA_STEP_VRP:-})"
fi

if step_enabled QORA_STEP_SIGNALS; then
  run_optional_step "signals" "signals" "$PY" scripts/signals.py
else
  echo "-- signals SKIPPED (QORA_STEP_SIGNALS=${QORA_STEP_SIGNALS:-})"
fi

# ---- 5) integrity（可选，失败只记状态，不影响主流程 exit code）---------
if step_enabled QORA_STEP_INTEGRITY; then
  integrity_out=$("$PY" scripts/integrity_report.py --calendar auto 2>&1)
  rc=$?
  if [ "$rc" -eq 0 ]; then
    write_status "integrity" "true" ""
    echo "-- integrity OK"
  else
    write_status "integrity" "false" "integrity_report exit $rc: $integrity_out"
    echo "-- integrity FAILED (exit $rc)，不影响主流程"
  fi
else
  echo "-- integrity SKIPPED (QORA_STEP_INTEGRITY=${QORA_STEP_INTEGRITY:-})"
fi

echo "== run_daily $DAY done, exit=$OVERALL =="
exit "$OVERALL"
