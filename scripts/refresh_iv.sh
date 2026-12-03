#!/bin/bash
set -eu
# 一条命令刷新整条链：合并 → 标准化 → VRP
# 数据目录用 QORA_DATA_DIR（默认 ./data），日志写入 $QORA_DATA_DIR/logs/。
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
export QORA_DATA_DIR="${QORA_DATA_DIR:-./data}"
LOG_DIR="${QORA_DATA_DIR}/logs"
mkdir -p "$LOG_DIR"

python3 "$SCRIPT_DIR/merge_iv.py" > "$LOG_DIR/merge.log" 2>&1 && tail -1 "$LOG_DIR/merge.log"
python3 "$SCRIPT_DIR/iv_skew.py"  > "$LOG_DIR/skew.log"  2>&1 && tail -1 "$LOG_DIR/skew.log"
python3 "$SCRIPT_DIR/iv_vrp.py"   > "$LOG_DIR/vrp.log"   2>&1 && echo "VRP 刷新完成"
