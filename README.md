# qora-options

> 上交所 ETF 期权隐含波动率（IV）历史数据采集 + 3D 波动率曲面动画可视化。

**仓库只含代码，不含任何数据文件。** 数据完全由使用者自行采集：数据源是 akshare 的
`option_risk_indicator_sse` 接口（上交所公开的期权风险指标日度数据），采集结果写入你自己的
数据目录（默认 `./data`，已被 `.gitignore` 排除）。

## 项目定位

qora-options 只做两件事：

1. 把上交所 5 只 ETF 期权（510050 / 510300 / 510500 / 588000 / 588080）的日度风险指标
   （IV、Delta、Gamma、Vega、Theta）按交易日落成 parquet 日文件，支持断点续采与缺口补全；
2. 把合并后的 IV 数据渲染成 60 个交易日的 3D 波动率曲面动画（ECharts GL），
   本地 vendor、零外链，手机浏览器也能直接看。

在此之上提供可选的指标链（固定 delta skew、30 天恒定到期、VRP）与移动端看板。

## 特性

- **按日采集 / 断点续采**：`scripts/etf_iv_fetch.py` 逐交易日写 `iv_YYYYMMDD.parquet`，
  已存在的日文件自动跳过，可反复运行。
- **缺口补全**：`scripts/gap_fill.py` 按交易日历找出缺失日期，新的日期优先、多轮重试。
- **低内存合并**：`scripts/merge_iv.py` 按年分批读取日文件，流式写入单个 parquet，控制内存峰值。
- **固定 delta skew + 30 天恒定到期**：`scripts/iv_skew.py` 把曲线标准化到 10/25/50Δ，
  并在总方差空间插值出 30 天恒定到期 ATM IV。
- **VRP 计算**：`scripts/iv_vrp.py` 计算 ATM30 IV 减 20 日已实现波动率（已实现波动率取自
  akshare 的 ETF 日线，需联网）。
- **移动端看板**：`scripts/build_mobile.py` 生成单文件 HTML（内联 SVG，无 CDN）。
- **60 交易日 3D IV 曲面动画**：`viz/build_surface_anim.py` 输出 ECharts GL 页面，
  vendor 本地化、零外链，支持 `--inline-vendor` 生成单文件版。
- **同日双标的曲面对比**：`viz/build_compare.py` 输出同日 A/B 两个标的的并排曲面与
  ΔIV 色差曲面，只在双方都有观测的网格点计算差值。
- **截面快照导出**：动画页 `--snapshot YYYYMMDD,标的`、对比页 `--snapshot` 用 Playwright
  把指定帧截成 PNG，写入 `$QORA_DATA_DIR/snapshots/`。
- **E2E 测试**：`viz/test_surface_anim.py` 用 Playwright 打开页面、逐帧截图并校验渲染。

## 使用边界 / Scope of Use

**中文**

1. 本仓库是数据采集与可视化工具，不是投资顾问，也不是数据供应商。
2. 不提供任何交易建议、择时信号、标的推荐、点位预测；此类问题一律不回复。
3. 不接受代客理财、账户托管、收益分成；此类请求直接拒绝。
4. 不托管、不再分发行情数据；仓库不含数据文件，使用者自行采集，并自行承担数据源条款与法规合规责任。
5. 不做付费社群、课程、信号推送。
6. 仅供研究与工程参考；决策及后果由决策者自行承担。

**English**

1. This repository is a data-collection and visualization toolkit. It is not an investment adviser, nor a data vendor.
2. It provides no trading advice, market-timing signals, instrument recommendations, or price targets; such requests are not answered.
3. Discretionary asset management, account custody, and profit-sharing arrangements are not accepted; such requests are declined.
4. Market data is neither hosted nor redistributed here. The repository contains no data files; users collect data themselves and are solely responsible for data-source terms and regulatory compliance.
5. No paid communities, courses, or signal services are offered.
6. Provided for research and engineering reference only; decisions and their consequences rest with the decision-maker.

## 三步跑起来

要求 Python 3.11+（本仓库在 3.11.15 下验证）。以下命令均在仓库根目录执行。

### 1. 安装依赖

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
```

（Windows 激活命令为 `.venv\Scripts\activate`。）

### 2. 采集并合并数据

```bash
# 按日采集；已存在的日文件自动跳过，可反复运行续采
python3 scripts/etf_iv_fetch.py 20250101 20251231

# 合并为单个 parquet（按年分批，低内存）
python3 scripts/merge_iv.py
```

- 日文件默认写到 `./data/etf_option_iv/iv_YYYYMMDD.parquet`，合并结果写到
  `./data/etf_option_iv.parquet`。
- 生成 60 日曲面至少需要合并数据中有 60 个有效交易日；示例区间可按需调整。
- 历史全量补缺可用 `python3 scripts/gap_fill.py`（默认从 20150209 扫到当天，共 4 轮）。
- 采集失败只打印 `FAIL`，不落空文件；直接重跑即可补齐。
- 自定义路径：采集用 `--out-dir DIR`，合并用 `--src-dir DIR --out FILE`，二者保持一致。

### 3. 生成 3D 曲面动画

```bash
python3 viz/build_surface_anim.py
```

输出 `./data/dashboard/surface_anim.html`。页面用相对路径引用 `vendor/` 下的两个 js，
因此需要把 vendor 放到 HTML 同级：

```bash
cp -r viz/vendor "${QORA_DATA_DIR:-./data}/dashboard/vendor"
```

或者生成单文件零依赖版本（vendor 直接内联进 HTML，约 1.7 MB）：

```bash
python3 viz/build_surface_anim.py --inline-vendor
```

可用参数：`--src`（合并后 parquet）、`--out`（输出 HTML）、`--vendor`（vendor 目录）、
`--days N`（回放交易日数，默认 60）、`--inline-vendor`、`--snapshot`。

#### 同日双标的对比 + 截面快照

```bash
# 同一天两个标的的曲面 + ΔIV 色差曲面（默认写 dashboard/compare.html）
python3 viz/build_compare.py --day 20261130 --a 510050 --b 510300
python3 viz/build_compare.py --day 20261130 --a 510050 --b 510300 --inline-vendor
```

`build_compare.py` 与动画页共享 `viz/surface_grid.py` 的网格/插值逻辑。ΔIV = A − B
只在两标的同一 (DTE, Δ) 网格点都有观测时计算，缺失处留空（绝不按 0 处理）。构建时会把
`vendor/` 复制到输出 HTML 同级，保证 `vendor/` 相对路径从 `dashboard/` 可解析。

```bash
# 动画页指定日期/标的截图（Playwright，移动端 390x844 @2x）
python3 viz/build_surface_anim.py --snapshot 20261130,510050
```

截图写入 `$QORA_DATA_DIR/snapshots/snapshot_<day>_<标的>.png`。页面同时支持深链
`surface_anim.html#day=2026-11-30&u=510050`（加载即定位该帧该标的并暂停）。需要 dev 依赖
`pip install -r requirements-dev.txt` 以及 `python3 -m playwright install chromium`；
浏览器缺失时会给出中文提示并以非 0 退出，不会抛裸 traceback。

## 可选进阶

```bash
# 一条命令刷新整条指标链：merge -> skew -> VRP（日志写 $QORA_DATA_DIR/logs/）
bash scripts/refresh_iv.sh

# 或逐个运行
python3 scripts/iv_skew.py      # -> data/etf_iv_skew.parquet + etf_iv_skew_by_expiry.parquet
python3 scripts/iv_vrp.py       # -> data/etf_iv_vrp.parquet（需联网拉 ETF 日线）

# 移动端看板（依赖日文件 + VRP）
python3 scripts/build_mobile.py # -> data/dashboard/index.html

# 每日决策日志（VRP 缺失时只提示并跳过，不生成记录）
python3 scripts/daily_journal.py

# 采集进度
python3 scripts/progress_report.py            # 只显示已采集天数
python3 scripts/progress_report.py --total N  # 设定目标交易日数后显示百分比/ETA

# 数据完整性聚合报告（只含聚合统计，不含任何 IV 数值）-> $QORA_DATA_DIR/reports/（数据目录不入库）
python3 scripts/integrity_report.py --calendar auto
```

### 双曲面对比与快照（可选）

```bash
# 同日 A/B 两个标的的曲面 + ΔIV 色差（默认写 dashboard/compare.html）
python3 viz/build_compare.py --day 20261130 --a 510050 --b 510300

# 生成后截图（需 requirements-dev.txt + python3 -m playwright install chromium）
python3 viz/build_surface_anim.py --snapshot 20261130,510050   # -> snapshots/snapshot_20261130_510050.png
python3 viz/build_compare.py --day 20261130 --a 510050 --b 510300 --snapshot
```

`build_compare.py` 的 `--snapshot` 是不带参数的开关；动画页的 `--snapshot` 需要
`YYYYMMDD,标的`。`qora surface --compare 510050 510300` 与
`qora surface --snapshot 20261130,510050` 分别路由到这两个脚本。

测试：

```bash
pip install -r requirements-dev.txt
playwright install chromium
python3 viz/test_surface_anim.py
```

`test_surface_anim.py` 默认打开仓库内 `examples/surface_anim.html`，截图写到
`./data/test_shots`；可用 `--url` / `--shots-dir` 覆盖。

### 统一 CLI（可选）

不想记一堆脚本参数时，可以用 `scripts/qora.py`（只做路由，逐个调到上面的脚本；
不改变直接调脚本的用法；`--compare` 省略 `--day` 时会惰性用 pandas 读合并 parquet 的最新日期）：

```bash
alias qora='python3 /path/to/qora-options/scripts/qora.py'

qora fetch 20250101 20251231   # 调 scripts/etf_iv_fetch.py（省略日期=今天）
qora merge                     # 调 scripts/merge_iv.py
qora surface --days 60         # 调 viz/build_surface_anim.py
qora surface --compare 510050 510300 --day 20261202  # 调 viz/build_compare.py
qora analyze --days 60         # moneyness -> iv_skew -> skew_metrics -> iv_vrp -> signals
qora status --history 10       # 读 $QORA_DATA_DIR/logs/last_status.json
qora report                    # 调 scripts/integrity_report.py
```

`qora analyze` 单步失败只打印警告并继续，最终有失败则 exit 1；`qora status`
在状态文件不存在时提示先跑 `bash scripts/run_daily.sh` 并 exit 1。

### 每日流水线步骤开关

`scripts/run_daily.sh` 固定执行 fetch -> merge -> check，之后是分析链
（moneyness -> iv_skew -> skew_metrics -> iv_vrp -> signals），最后 integrity。
分析链每步可用环境变量关闭（`0` / `false` / `off`；默认开）：

| 环境变量 | 步骤 |
|---|---|
| `QORA_STEP_MONEYNESS` | `scripts/moneyness.py` |
| `QORA_STEP_SKEW` | `scripts/iv_skew.py` + `scripts/skew_metrics.py` |
| `QORA_STEP_VRP` | `scripts/iv_vrp.py` |
| `QORA_STEP_SIGNALS` | `scripts/signals.py` |
| `QORA_STEP_INTEGRITY` | `scripts/integrity_report.py` |
| `QORA_ANALYZE_DAYS` | 分析链 `--days`（默认 60） |

分析链与 integrity 失败只写 `logs/last_status.json` / `logs/daily_history.jsonl`
和告警，不改变最终 exit code；fetch/merge/check 失败仍 exit 1。

## 配置

所有路径都可通过环境变量 `QORA_DATA_DIR` 重定向（默认 `./data`，相对当前工作目录）。
优先级：**脚本 CLI 参数 > 环境变量 > 默认值**。

| 脚本 | 主要 CLI 参数 | 默认输入 / 输出 |
|---|---|---|
| `scripts/etf_iv_fetch.py` | `start end`、`--out-dir` | 日文件 -> `$QORA_DATA_DIR/etf_option_iv/` |
| `scripts/gap_fill.py` | `--start`、`--out-dir` | 日文件目录 `$QORA_DATA_DIR/etf_option_iv/` |
| `scripts/merge_iv.py` | `--src-dir`、`--out` | 日文件 -> `$QORA_DATA_DIR/etf_option_iv.parquet` |
| `scripts/iv_skew.py` | `--src`、`--out` | `etf_option_iv.parquet` -> `etf_iv_skew.parquet`（+ `_by_expiry`） |
| `scripts/iv_vrp.py` | `--src`、`--out` | `etf_iv_skew.parquet` -> `etf_iv_vrp.parquet` |
| `scripts/etf_daily.py` | `SYMBOL ...`、`--data-dir` | ETF 日线 -> `etf_daily/{symbol}.parquet` 缓存 |
| `scripts/moneyness.py` | `--src-dir`、`--out`、`--days`、`--data-dir` | 日文件 -> `term_structure_by_moneyness.parquet` |
| `scripts/skew_metrics.py` | `--src`、`--out`、`--days` | `etf_option_iv.parquet` -> `skew_metrics.parquet` |
| `scripts/signals.py` | `--data-dir`、`--out`、`--iv-pct-thr`、`--vrp-pct-thr` | `vrp_ts.parquet` + `etf_iv_skew_by_expiry.parquet` -> `signals.csv` |
| `scripts/build_mobile.py` | `--out` | 读日文件 + VRP + 台账，写 `dashboard/index.html` |
| `scripts/daily_journal.py` | `--vrp`、`--journal` | `etf_iv_vrp.parquet` -> `journal.csv` |
| `scripts/progress_report.py` | `--data-dir`、`--total`、`--proc` | 统计日文件数量，状态写 `.progress_state.json` |
| `viz/build_surface_anim.py` | `--src`、`--out`、`--vendor`、`--days`、`--inline-vendor`、`--snapshot` | `etf_option_iv.parquet` -> `dashboard/surface_anim.html` |
| `viz/build_compare.py` | `--day`、`--a`、`--b`、`--src`、`--out`、`--vendor`、`--inline-vendor`、`--snapshot` | 同日双标的曲面 + ΔIV -> `dashboard/compare.html` |
| `viz/surface_grid.py` | —（共享模块） | 17 点 Δ 网格 / DTE / 线性插值纯函数 |
| `viz/test_surface_anim.py` | `--url`、`--shots-dir` | `examples/surface_anim.html` -> `./data/test_shots` |

目录布局（`$QORA_DATA_DIR` 默认 `./data`）：

| 路径 | 说明 |
|---|---|
| `etf_option_iv/iv_YYYYMMDD.parquet` | 每交易日一个日文件 |
| `etf_option_iv.parquet` | 合并后的全量 IV |
| `etf_iv_skew.parquet` | 30 天恒定到期 ATM / RR25 / BF25 / skew10 |
| `etf_iv_skew_by_expiry.parquet` | 逐到期的标准化 10/25/50Δ IV |
| `etf_iv_vrp.parquet` | VRP（ATM30 − RV10/20/60） |
| `vrp_ts.parquet` | VRP 滚动序列（含 250 日分位，供 KPI / 信号） |
| `skew_metrics.parquet` | 30 天恒定到期 skew_25d / risk_reversal / butterfly |
| `term_structure_by_moneyness.parquet` | 按 `ln(K/F)` 网格的期限结构 IV |
| `etf_daily/{symbol}.parquet` | ETF 日线缓存（`date` / `close`） |
| `calendar/trading_days.parquet` | 交易日历缓存（`trade_date`，`YYYYMMDD`） |
| `signals.csv` | `signals.py` 追加的信号日志（非交易指令） |
| `dashboard/index.html` | 移动端看板 |
| `dashboard/surface_anim.html` | 3D 曲面动画 |
| `dashboard/compare.html` | 同日双标的曲面对比 + ΔIV 色差 |
| `dashboard/vendor/` | 动画页面依赖的本地 js（用 `--inline-vendor` 时不需要） |
| `journal.csv` | `daily_journal.py` 追加的决策日志 |
| `ledger.csv` / `trades.csv` | 可选：`build_mobile.py` 读取的台账；缺失则显示“暂无记录” |
| `logs/` | `refresh_iv.sh` 的运行日志 |
| `.progress_state.json` | `progress_report.py` 的进度基线 |

## 数据真实性

- **缺失日期跳过，不填充。** 采集失败或接口返回空时不会写出占位文件；重跑即可续采。
- **同日网格插值只用于可视化/指标重采样**，且只在当日实测 delta 覆盖区间内进行；
  目标点落在观测范围之外时输出空值（`None` / `NaN`），不外推、不跨日填充。
- **30 天恒定到期**仅在 30 天落在当日挂牌期限区间内时插值；区间外回退到最近挂牌期限
  （`iv_skew.py` 与 `build_surface_anim.py` 的 ATM30 均如此），这是最近期限回退，不是编造数据。
- 仓库内**没有任何伪造或随机生成的数据**，也不含任何 `.parquet`。

## 示例

`examples/surface_anim.html` 是已生成的成品示例，可直接双击打开：离线、零外链，
页面通过相对路径引用 `examples/vendor/` 下的 echarts 两个 js。

## Docker 部署 / Docker Deployment

镜像基于 `python:3.11-slim`，内置 `cron`、`curl`、`tzdata`。容器启动时由
`docker/entrypoint.sh` 生成 `/etc/cron.d/qora`，按 `QORA_CRON`（默认 `30 16 * * 1-5`，
北京时间工作日 16:30，A 股收盘后）定时执行 `bash /app/scripts/run_daily.sh`，然后
`exec cron -f` 前台运行。数据统一写入 `/data`。

```bash
docker compose up -d --build                         # 构建并后台启动
docker compose logs -f qora                          # 入口/cron 日志（任务输出在 /data/logs/）
docker compose exec qora bash scripts/run_daily.sh   # 手动跑一次（同容器、同数据卷）
```

首次启动不会立即采集；建议先 `exec` 手动跑一次确认能拿到数据，之后交给 cron。
`docker run` 手动覆盖同样可用，参数会原样传给入口脚本：

```bash
docker run --rm -v qora-data:/data qora-options:latest bash scripts/run_daily.sh 20261127
```

环境变量（compose 中已给出注释模板）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `TZ` | `Asia/Shanghai` | 容器与 cron 时区 |
| `QORA_CRON` | `30 16 * * 1-5` | cron 表达式，仅容器默认入口使用 |
| `QORA_ALERT_WEBHOOK` | 未设置 | 设置后 `run_daily.sh` 用 `curl` POST 失败告警；未设置只写 `logs/alerts.log` |
| `QORA_DATA_DIR` | `/data` | 镜像内固定为 `/data`，与 `VOLUME` 一致 |

数据持久化：`docker-compose.yml` 使用命名卷 `qora-data` 挂到 `/data`。想直接在宿主机看文件，
把 `volumes` 换成绑定挂载 `./data:/data`（compose 文件里有注释行）。备份可用
`docker compose cp qora:/data ./data-backup`，或直接备份该命名卷。

国内网络提示：

- pip 走公共镜像：`docker compose build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`
  （compose 文件里也有注释掉的 `args`）。
- `docker pull` 基础镜像慢时，可给 daemon 配 `registry-mirrors`（如公共加速地址
  `https://docker.m.daocloud.io`），或先拉 `docker.m.daocloud.io/library/python:3.11-slim`
  再 `docker tag`；也可使用 `registry.cn-hangzhou.aliyuncs.com` 提供的公共镜像地址。

**English**

The image is based on `python:3.11-slim` with `cron`, `curl`, and `tzdata`. On start,
`docker/entrypoint.sh` renders `/etc/cron.d/qora`, schedules
`bash /app/scripts/run_daily.sh` at `QORA_CRON` (default `30 16 * * 1-5`, Asia/Shanghai,
after the A-share close), and then runs `exec cron -f`. All data lives under `/data`.

```bash
docker compose up -d --build
docker compose logs -f qora
docker compose exec qora bash scripts/run_daily.sh
```

Override `TZ`, `QORA_CRON`, or `QORA_ALERT_WEBHOOK` via the compose `environment` block.
The first start does not fetch immediately; run the pipeline once with `exec` before
relying on cron. A named volume `qora-data` persists `/data`; switch to `./data:/data`
for a bind mount, or back up with `docker compose cp qora:/data ./data-backup`.
For slow networks, build with
`--build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`, and use a public
registry mirror such as `https://docker.m.daocloud.io` (or a public
`registry.cn-hangzhou.aliyuncs.com` address) for the base image.

## 故障排查 / Troubleshooting

命令均在仓库根目录执行；数据根目录默认 `./data`（容器内为 `/data`），
用 `${QORA_DATA_DIR:-./data}` 同时兼容两者。把示例日期 `20261127` 换成目标交易日。

### 1. akshare 空返回 / 采集失败

- 症状：`etf_iv_fetch.py` 打印 `FAIL` 或 `empty`，当天没有新的日文件。
- 排查：`python3 scripts/etf_iv_fetch.py 20261127 20261127; cat "${QORA_DATA_DIR:-./data}/logs/last_status.json"`
- 修复：等几分钟后单日重试（接口限速常见），成功后重跑 `python3 scripts/merge_iv.py`；
  `last_status.json` 的 `step` / `error` 会指出失败步骤。

### 2. parquet 半截文件 / 合并失败

- 症状：`merge_iv.py` 读取或校验报错，或某个交易日没进合并表。
- 排查：`python3 -c "import pyarrow.parquet as pq; pq.read_metadata('${QORA_DATA_DIR:-./data}/etf_option_iv/iv_20261127.parquet')"; ls "${QORA_DATA_DIR:-./data}/quarantine/"`
- 修复：`read_metadata` 抛异常说明单文件损坏；`merge_iv.py` 会把 md5 不符的整日移到
  `quarantine/iv_YYYYMMDD.checksum.parquet`（原因见同名 `.reason.txt`），脏行隔离到
  `quarantine/iv_YYYYMMDD.dirty.parquet`。删除损坏日文件后单日重采，再跑 `merge_iv.py`。

### 3. vendor 路径错 / 曲面页空白

- 症状：打开 `surface_anim.html` 空白，控制台 404 `vendor/echarts.min.js` 或 `echarts-gl.min.js`。
- 排查：`ls viz/vendor/ && python3 viz/build_surface_anim.py --inline-vendor`
- 修复：`viz/vendor/` 应含 `echarts.min.js` 与 `echarts-gl.min.js`；非内联页需把 vendor
  放到 HTML 同级（`cp -r viz/vendor "${QORA_DATA_DIR:-./data}/dashboard/vendor"`），
  或直接用 `--inline-vendor` 生成单文件零依赖页（对比页同样支持）。

**English**

Run these from the repository root. The data root defaults to `./data` (`/data` in the
container); `${QORA_DATA_DIR:-./data}` works for both. Replace `20261127` with your day.

1. **akshare empty response / fetch failure** — Symptom: `FAIL` or `empty` and no new day
   file. Check: `python3 scripts/etf_iv_fetch.py 20261127 20261127; cat "${QORA_DATA_DIR:-./data}/logs/last_status.json"`.
   Fix: retry that single day after a short wait, then re-run `python3 scripts/merge_iv.py`;
   `step` / `error` in `last_status.json` show where it broke.
2. **Truncated parquet / merge failure** — Symptom: `merge_iv.py` read or checksum error, or
   a day missing from the merged table. Check:
   `python3 -c "import pyarrow.parquet as pq; pq.read_metadata('${QORA_DATA_DIR:-./data}/etf_option_iv/iv_20261127.parquet')"; ls "${QORA_DATA_DIR:-./data}/quarantine/"`.
   Fix: an exception means the file is corrupt; `merge_iv.py` quarantines md5-mismatched days
   as `quarantine/iv_YYYYMMDD.checksum.parquet` (reason in the matching `.reason.txt`) and
   dirty rows as `quarantine/iv_YYYYMMDD.dirty.parquet`. Delete the bad day file, re-fetch
   that day, then merge again.
3. **Wrong vendor path / blank surface page** — Symptom: blank `surface_anim.html` with 404s
   for `vendor/echarts.min.js` or `echarts-gl.min.js`. Check:
   `ls viz/vendor/ && python3 viz/build_surface_anim.py --inline-vendor`. Fix: `viz/vendor/`
   must contain both js files; for a non-inlined page copy the vendor directory beside the
   HTML (`cp -r viz/vendor "${QORA_DATA_DIR:-./data}/dashboard/vendor"`), or build with
   `--inline-vendor` for a single self-contained file (the compare page supports it too).

## English

qora-options collects SSE ETF option implied-volatility history through akshare's public
`option_risk_indicator_sse` endpoint and renders a 60-session 3D IV surface animation with
ECharts GL (fully offline). **This repository ships code only — no data files.**

Quickstart:

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python3 scripts/etf_iv_fetch.py 20250101 20251231 && python3 scripts/merge_iv.py
python3 viz/build_surface_anim.py   # -> ./data/dashboard/surface_anim.html
```

Optional CLI (stdlib only, routes to the scripts above):

```bash
alias qora='python3 /path/to/qora-options/scripts/qora.py'
qora fetch 20250101 20251231 && qora merge
qora analyze --days 60 && qora status --history 10
```

`scripts/run_daily.sh` runs fetch -> merge -> check -> analysis chain
(moneyness -> iv_skew -> skew_metrics -> iv_vrp -> signals) -> integrity.
Analysis steps can be disabled with `QORA_STEP_MONEYNESS`, `QORA_STEP_SKEW`,
`QORA_STEP_VRP`, `QORA_STEP_SIGNALS`, `QORA_STEP_INTEGRITY` (`0`/`false`/`off`);
`QORA_ANALYZE_DAYS` sets `--days` (default 60). Analysis and integrity failures are
recorded in `logs/` but never change the fetch/merge/check exit code.

Data policy: missing trading days are skipped and never filled or synthesized; interpolation
is limited to same-day resampling inside the observed range, with `None` / `NaN` outside.

License: MIT.

## License

MIT License, Copyright (c) 2026 ValueMoonLab. 见 [LICENSE](LICENSE)。
