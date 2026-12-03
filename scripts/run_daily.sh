#!/usr/bin/env bash
# 每日数据流水线：fetch -> merge -> check，串行执行并留痕。
# 用法: bash scripts/run_daily.sh [YYYYMMDD]（默认今天）
#
# 约定：
# - set -u（不用 set -e），每步独立记录，失败后继续下一步。
# - 每步覆盖写 $QORA_DATA_DIR/logs/last_status.json，并追加 daily_history.jsonl。
# - 任一步失败：有 QORA_ALERT_WEBHOOK 时 curl POST {"title","step","error"}，
#   投递失败不阻断；未设置只写本地日志。
# - fetch 失败仍继续 merge（用存量数据）；最终 exit code 全成 0，任一失败 1。

set -u
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT" || exit 1

PY="${PYTHON:-python3}"
DATA_DIR="${QORA_DATA_DIR:-./data}"
DAY="${1:-$(date +%Y%m%d)}"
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

echo "== run_daily $DAY (data: $DATA_DIR) =="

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

# ---- 4) integrity（可选，失败只记状态，不影响主流程 exit code）---------
integrity_out=$("$PY" scripts/integrity_report.py --calendar auto 2>&1)
rc=$?
if [ "$rc" -eq 0 ]; then
  write_status "integrity" "true" ""
  echo "-- integrity OK"
else
  write_status "integrity" "false" "integrity_report exit $rc: $integrity_out"
  echo "-- integrity FAILED (exit $rc)，不影响主流程"
fi

echo "== run_daily $DAY done, exit=$OVERALL =="
exit "$OVERALL"
