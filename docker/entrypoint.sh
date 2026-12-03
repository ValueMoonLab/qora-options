#!/usr/bin/env bash
# qora 容器入口。
#   docker run ... <image>                            -> 渲染 /etc/cron.d/qora 并前台运行 cron
#   docker run ... <image> bash scripts/run_daily.sh  -> 原样执行传入命令（手动跑一次）
#
# cron 不会继承容器环境变量，因此这里把 QORA_* 以及 PATH/TZ 写进 crontab 文件头部。
# 含换行的变量值会被跳过（cron 的环境行不能跨行）。
set -euo pipefail

APP_DIR="${APP_DIR:-/app}"
DATA_DIR="${QORA_DATA_DIR:-/data}"
CRON_SCHEDULE="${QORA_CRON:-30 16 * * 1-5}"
CRON_FILE="/etc/cron.d/qora"
PATH_VALUE="/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin"
TZ_VALUE="${TZ:-Asia/Shanghai}"

if [ "$#" -gt 0 ]; then
    exec "$@"
fi

mkdir -p "${DATA_DIR}/logs"

env_lines=""
for name in $(env | sed -n 's/^\(QORA_[A-Za-z0-9_]*\)=.*/\1/p'); do
    if [ "${name}" = "QORA_CRON" ]; then
        continue
    fi
    value="${!name:-}"
    case "${value}" in
        *$'\n'*|*$'\r'*) continue ;;
    esac
    env_lines="${env_lines}${name}=${value}"$'\n'
done

{
    printf 'SHELL=/bin/bash\n'
    printf 'PATH=%s\n' "${PATH_VALUE}"
    printf 'TZ=%s\n' "${TZ_VALUE}"
    printf '%s' "${env_lines}"
    printf '%s root bash %s/scripts/run_daily.sh >> %s/logs/cron.log 2>&1\n' \
        "${CRON_SCHEDULE}" "${APP_DIR}" "${DATA_DIR}"
} > "${CRON_FILE}"
chmod 0600 "${CRON_FILE}"

echo "== qora cron: ${CRON_SCHEDULE} (TZ=${TZ_VALUE}, data=${DATA_DIR}) =="
cat "${CRON_FILE}"
exec cron -f
