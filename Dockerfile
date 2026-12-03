# qora-options 运行镜像：数据采集 + 分析链 + 每日 cron。
# 构建：docker build -t qora-options .
# 运行：docker run -d --name qora -v qora-data:/data qora-options
FROM python:3.11-slim

LABEL org.opencontainers.image.title="qora-options" \
      org.opencontainers.image.description="SSE ETF option IV collector and 3D surface" \
      org.opencontainers.image.licenses="MIT"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai \
    QORA_DATA_DIR=/data

# cron：容器内定时；curl：run_daily.sh 的告警 webhook；tzdata：让 cron 按北京时间触发
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates cron curl tzdata \
 && ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime \
 && printf '%s\n' "${TZ}" > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先只拷 requirements，改代码时可复用依赖层缓存。
# 国内构建可加：--build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PIP_INDEX_URL=
COPY requirements.txt ./
RUN if [ -n "${PIP_INDEX_URL}" ]; then \
        pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt; \
    else \
        pip install --no-cache-dir -r requirements.txt; \
    fi

# 仓库代码（.dockerignore 已排除 data/、tests/、__pycache__、.git 等）
COPY scripts ./scripts
COPY viz ./viz
COPY examples ./examples
COPY docker ./docker
COPY README.md LICENSE ./

RUN chmod +x docker/entrypoint.sh scripts/run_daily.sh scripts/refresh_iv.sh

VOLUME ["/data"]

ENTRYPOINT ["/app/docker/entrypoint.sh"]
