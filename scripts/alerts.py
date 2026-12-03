#!/usr/bin/env python3
"""采集侧告警 helper。

send_alert(title, detail)：
- 设置了环境变量 QORA_ALERT_WEBHOOK 时，POST JSON {"title","detail","ts"} 到该地址
  （requests，连接 5s/读取 10s 超时）；发送失败只记日志，绝不抛异常。
- 未设置时仅追加一行到 $QORA_DATA_DIR/logs/alerts.log。

仓库与代码中不出现任何 webhook URL/token/邮箱；地址只从环境变量读取。
"""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger("qora.alerts")

DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))
ALERT_LOG = DATA / "logs" / "alerts.log"


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _append_local(title, detail, ts):
    try:
        ALERT_LOG.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {"ts": ts, "title": title, "detail": detail}, ensure_ascii=False
        )
        with ALERT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:  # 磁盘/权限问题也不能让采集崩掉
        log.warning("alerts.log 写入失败: %s", exc)


def send_alert(title, detail=""):
    """发送告警；永不抛异常。返回 True 表示 webhook 投递成功。"""
    ts = _now()
    webhook = os.environ.get("QORA_ALERT_WEBHOOK", "").strip()
    if not webhook:
        _append_local(title, detail, ts)
        log.warning("ALERT %s: %s", title, detail)
        return False

    payload = {"title": title, "detail": detail, "ts": ts}
    try:
        resp = requests.post(webhook, json=payload, timeout=(5, 10))
        if resp.status_code >= 400:
            log.warning("webhook 返回 HTTP %s，fallback 写本地日志", resp.status_code)
            _append_local(title, detail, ts)
            return False
        return True
    except requests.exceptions.RequestException as exc:
        log.warning("webhook 发送失败(%s)，fallback 写本地日志", type(exc).__name__)
        _append_local(title, detail, ts)
        return False


if __name__ == "__main__":
    import sys

    send_alert(sys.argv[1] if len(sys.argv) > 1 else "test",
               sys.argv[2] if len(sys.argv) > 2 else "")
