# qora-options

> 上交所 ETF 期权隐含波动率（IV）历史数据采集 + 60 交易日 3D IV 曲面可视化

**仓库只含代码，不含任何数据文件。** 数据由使用者自行采集到 `QORA_DATA_DIR`（默认 `./data`，已被 `.gitignore` 排除）。数据源是 akshare 封装的上交所期权风险指标接口 `option_risk_indicator_sse`。

## 项目定位

qora-options 聚焦两件事：

1. **历史数据采集**：按交易日抓取上交所 5 只 ETF 期权（510050、510300、510500、588000、588080）的日度风险指标（IV、Delta、Gamma、Vega、Theta），写成 `iv_YYYYMMDD.parquet`，支持断点续采和缺口补全。
2. **3D 曲面可视化**：读取合并后的数据，取最近 60 个交易日，生成可交互的 3D IV 曲面动画（ECharts GL），支持时间轴播放、标的切换和期限切换。

仓库不提供、不托管任何原始或合并后的行情数据；`examples/` 下的 HTML 只是可视化成品示例。

## 快速开始

环境要求：Python 3.11+（已在 3.11.15 验证）。以下命令均在仓库根目录执行。

### 1. 安装依赖

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. 采集并合并数据

```bash
export QORA_DATA_DIR=./data      # Windows PowerShell: $env:QORA_DATA_DIR="./data"
python3 scripts/etf_iv_fetch.py 20250101 20251231
python3 scripts/merge_iv.py
```

- `start`、`end` 为 `YYYYMMDD`，按交易日逐日采集；示例区间可根据需要调整。要生成 60 日曲面，合并数据中至少要有 60 个有效交易日。
- 已存在的 `iv_YYYYMMDD.parquet` 会自动跳过，重复运行即可续采。
- 日文件写入 `$QORA_DATA_DIR/etf_option_iv/iv_YYYYMMDD.parquet`，合并结果写入 `$QORA_DATA_DIR/etf_option_iv.parquet`。
- 如需自定义目录：`etf_iv_fetch.py --out-dir DIR` 采集后，合并时用 `merge_iv.py --src-dir DIR --out FILE` 保持一致。

### 3. 生成 3D IV 曲面 HTML

推荐生成单文件版本，浏览器直接打开即可：

```bash
python3 viz/build_surface_anim.py --inline-vendor
```

输出为 `$QORA_DATA_DIR/dashboard/surface_anim.html`。也可以使用默认模式：

```bash
python3 viz/build_surface_anim.py
cp -r viz/vendor "$QORA_DATA_DIR/dashboard/vendor"
```

默认模式下 HTML 通过相对路径引用 `vendor/` 中的 ECharts，因此必须把 `viz/vendor/` 放到输出目录同级；否则页面无法加载图表。

常用参数（与脚本 CLI 一致）：

| 参数 | 说明 |
|---|---|
| `--src FILE` | 合并后的 parquet，默认 `$QORA_DATA_DIR/etf_option_iv.parquet` |
| `--out HTML` | 输出 HTML，默认 `$QORA_DATA_DIR/dashboard/surface_anim.html` |
| `--days N` | 回放交易日数，默认 `60` |
| `--vendor DIR` | ECharts 本地依赖目录，默认 `viz/vendor` |
| `--inline-vendor` | 把 ECharts 内联进 HTML，生成单文件零依赖版本 |

## 目录结构

```text
qora-options/
├── scripts/
│   ├── etf_iv_fetch.py      # 按日采集，写 iv_YYYYMMDD.parquet
│   ├── gap_fill.py          # 按交易日历补全缺失日期
│   ├── merge_iv.py          # 合并日文件为 etf_option_iv.parquet
│   ├── iv_skew.py           # 固定 delta / 30 天恒定到期（可选）
│   ├── iv_vrp.py            # VRP 计算（可选，需要联网）
│   ├── build_mobile.py      # 移动端看板（可选）
│   ├── daily_journal.py     # 决策日志（可选）
│   ├── progress_report.py   # 采集进度统计（可选）
│   └── refresh_iv.sh        # merge -> skew -> VRP 一键刷新
├── viz/
│   ├── build_surface_anim.py  # 3D IV 曲面 HTML 生成器
│   ├── test_surface_anim.py   # Playwright E2E 测试（可选）
│   └── vendor/                # echarts.min.js / echarts-gl.min.js
├── examples/
│   ├── surface_anim.html      # 可直接离线打开的成品示例
│   └── vendor/                # 示例页依赖的本地 ECharts
├── requirements.txt
├── requirements-dev.txt
├── LICENSE
└── README.md
```

运行时数据目录（默认 `./data`，已被 `.gitignore` 排除）：

```text
$QORA_DATA_DIR/
├── etf_option_iv/
│   └── iv_YYYYMMDD.parquet
├── etf_option_iv.parquet
└── dashboard/
    └── surface_anim.html
```

`examples/surface_anim.html` 是已生成的页面成品，双击即可离线打开，依赖同目录的 `examples/vendor/`，不会访问 CDN。

## 数据真实性原则

- **缺失即跳过，绝不填充。** 采集失败或接口返回空时不会写占位文件；重跑即可续采。
- **不跨日补齐。** 合并只拼接实际存在的日文件；曲面按数据中实际存在的交易日回放，缺失日期不会插入空帧或伪造数据。
- **同日网格只在观测区间内插值。** 曲面按 0.10–0.90 的 Delta 网格重采样；某个到期日实测 Delta 覆盖不到的位置输出 `null`，不外推。
- **可选指标遵循同一原则。** 固定 Delta 与 30 天恒定到期只在同日、已观测区间内插值；30 天落在挂牌期限之外时回退到最近期限，不跨日填充。
- 仓库内没有任何 `.parquet` 数据文件，也没有随机生成或占位行情。

数据来自上交所公开披露信息，经 akshare 访问；IV 为交易所模型值。本项目仅供研究，不构成投资建议，使用时应遵守数据源条款。

## 定时采集

下面示例使用相对路径，数据默认写入仓库下的 `./data`。请把 `/path/to/qora-options` 换成实际仓库路径：

```cron
# 每交易日 21:30 补齐缺失日期并合并；节假日由交易日历自动处理
30 21 * * 1-5 cd /path/to/qora-options && mkdir -p data/logs && python3 scripts/gap_fill.py >> data/logs/gap_fill.log 2>&1 && python3 scripts/merge_iv.py >> data/logs/merge.log 2>&1
```

若使用自定义数据目录，在 crontab 中设置 `QORA_DATA_DIR` 并在命令中引用 `$QORA_DATA_DIR`：

```cron
QORA_DATA_DIR=/absolute/path/to/qora-data
30 21 * * 1-5 cd /path/to/qora-options && mkdir -p "$QORA_DATA_DIR/logs" && python3 scripts/gap_fill.py >> "$QORA_DATA_DIR/logs/gap_fill.log" 2>&1 && python3 scripts/merge_iv.py >> "$QORA_DATA_DIR/logs/merge.log" 2>&1
```

全量补缺可手动运行 `python3 scripts/gap_fill.py`（默认从 20150209 扫到当天，最多 4 轮，新的日期优先）。

## 可选指标与看板

```bash
# 一键刷新：merge -> skew -> VRP，日志写入 $QORA_DATA_DIR/logs/
bash scripts/refresh_iv.sh

# 或逐项运行
python3 scripts/iv_skew.py       # -> $QORA_DATA_DIR/etf_iv_skew.parquet（及 _by_expiry）
python3 scripts/iv_vrp.py        # -> $QORA_DATA_DIR/etf_iv_vrp.parquet
python3 scripts/build_mobile.py  # -> $QORA_DATA_DIR/dashboard/index.html
python3 scripts/daily_journal.py # -> $QORA_DATA_DIR/journal.csv
python3 scripts/progress_report.py
```

`iv_vrp.py` 需要联网获取 ETF 日线；台账类 CSV 缺失时，看板显示“暂无记录”，不会生成虚假记录。

## 测试

```bash
pip install -r requirements-dev.txt
playwright install chromium
python3 viz/test_surface_anim.py
```

默认测试仓库内 `examples/surface_anim.html`，截图写入 `./data/test_shots`；可用 `--url`、`--shots-dir` 覆盖。

## 许可证

MIT License，Copyright (c) 2026 ValueMoonLab。详见 [LICENSE](LICENSE)。

---

# qora-options

> Historical implied-volatility (IV) collection for SSE ETF options, plus a 60-session 3D IV surface visualization.

**Code only — this repository ships no market data.** You collect data yourself into `QORA_DATA_DIR` (default `./data`, ignored by Git). The source is the SSE option risk-indicator endpoint exposed by akshare as `option_risk_indicator_sse`.

## What This Project Does

1. **History collection**: fetch daily risk indicators (IV, Delta, Gamma, Vega, Theta) for five SSE ETF option underlyings (510050, 510300, 510500, 588000, 588080) and store one `iv_YYYYMMDD.parquet` per trading day, with resumable collection and gap filling.
2. **3D surface visualization**: read the merged dataset, take the most recent 60 trading sessions, and render an interactive ECharts GL IV surface with playback, underlying selection, and expiry selection.

The repository does not host raw or merged market data. The HTML under `examples/` is a pre-rendered visualization sample, not a data distribution.

## Quick Start

Requires Python 3.11+ (verified with 3.11.15). Run the commands from the repository root.

### 1. Install dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Collect and merge data

```bash
export QORA_DATA_DIR=./data      # Windows PowerShell: $env:QORA_DATA_DIR="./data"
python3 scripts/etf_iv_fetch.py 20250101 20251231
python3 scripts/merge_iv.py
```

- `start` and `end` use `YYYYMMDD`; adjust the sample range as needed. A 60-session surface needs at least 60 valid trading days in the merged data.
- Existing `iv_YYYYMMDD.parquet` files are skipped automatically, so reruns resume collection.
- Daily files go to `$QORA_DATA_DIR/etf_option_iv/iv_YYYYMMDD.parquet`; the merged result goes to `$QORA_DATA_DIR/etf_option_iv.parquet`.
- To use custom paths: collect with `etf_iv_fetch.py --out-dir DIR`, then merge with `merge_iv.py --src-dir DIR --out FILE`.

### 3. Build the 3D IV surface HTML

The simplest option is a single self-contained file:

```bash
python3 viz/build_surface_anim.py --inline-vendor
```

Output: `$QORA_DATA_DIR/dashboard/surface_anim.html`. The standard mode is also available:

```bash
python3 viz/build_surface_anim.py
cp -r viz/vendor "$QORA_DATA_DIR/dashboard/vendor"
```

In standard mode the page loads ECharts from a sibling `vendor/` directory, so `viz/vendor/` must be copied next to the generated HTML.

Common parameters (matching the actual CLI):

| Option | Description |
|---|---|
| `--src FILE` | Merged parquet; defaults to `$QORA_DATA_DIR/etf_option_iv.parquet` |
| `--out HTML` | Output HTML; defaults to `$QORA_DATA_DIR/dashboard/surface_anim.html` |
| `--days N` | Number of trading sessions to replay; default `60` |
| `--vendor DIR` | Local ECharts directory; default `viz/vendor` |
| `--inline-vendor` | Inline ECharts into the HTML for a zero-dependency single file |

## Repository Layout

```text
qora-options/
├── scripts/
│   ├── etf_iv_fetch.py      # daily collection -> iv_YYYYMMDD.parquet
│   ├── gap_fill.py          # fill missing trading days
│   ├── merge_iv.py          # merge daily files -> etf_option_iv.parquet
│   ├── iv_skew.py           # fixed-delta / 30-day constant maturity (optional)
│   ├── iv_vrp.py            # VRP calculation (optional, network required)
│   ├── build_mobile.py      # mobile dashboard (optional)
│   ├── daily_journal.py     # decision journal (optional)
│   ├── progress_report.py   # collection progress report (optional)
│   └── refresh_iv.sh        # merge -> skew -> VRP pipeline
├── viz/
│   ├── build_surface_anim.py  # 3D surface HTML builder
│   ├── test_surface_anim.py   # Playwright E2E test (optional)
│   └── vendor/                # echarts.min.js / echarts-gl.min.js
├── examples/
│   ├── surface_anim.html      # offline-ready rendered example
│   └── vendor/                # local ECharts used by the example
├── requirements.txt
├── requirements-dev.txt
├── LICENSE
└── README.md
```

Runtime data directory (default `./data`, ignored by Git):

```text
$QORA_DATA_DIR/
├── etf_option_iv/
│   └── iv_YYYYMMDD.parquet
├── etf_option_iv.parquet
└── dashboard/
    └── surface_anim.html
```

`examples/surface_anim.html` is a pre-built page you can open offline by double-clicking; it uses `examples/vendor/` and makes no CDN requests.

## Data Integrity Policy

- **Missing data is skipped, never filled.** Failed or empty fetches do not create placeholder files; rerun to resume.
- **No cross-day completion.** Merging only concatenates files that actually exist. The surface replays trading days present in the data and never inserts empty or synthetic frames.
- **Same-day interpolation is bounded by observations.** The surface resamples onto a 0.10–0.90 Delta grid; grid points outside an expiry's observed Delta range are emitted as `null`, with no extrapolation.
- **Optional metrics follow the same rule.** Fixed-delta and 30-day constant-maturity values are interpolated only within the same day's observed range. When 30 days falls outside the listed expiries, the nearest listed expiry is used as a fallback; there is no cross-day filling.
- The repository contains no `.parquet` files and no random or placeholder market data.

Data comes from public SSE disclosures accessed through akshare; IV is the exchange model value. This project is for research only and is not investment advice. Users must comply with the data source's terms.

## Scheduled Collection

The example below uses relative paths and the default `./data` directory. Replace `/path/to/qora-options` with your repository path:

```cron
# Every trading day at 21:30: fill missing dates and merge; the trading calendar handles holidays
30 21 * * 1-5 cd /path/to/qora-options && mkdir -p data/logs && python3 scripts/gap_fill.py >> data/logs/gap_fill.log 2>&1 && python3 scripts/merge_iv.py >> data/logs/merge.log 2>&1
```

For a custom data directory, set `QORA_DATA_DIR` in crontab and reference it in the command:

```cron
QORA_DATA_DIR=/absolute/path/to/qora-data
30 21 * * 1-5 cd /path/to/qora-options && mkdir -p "$QORA_DATA_DIR/logs" && python3 scripts/gap_fill.py >> "$QORA_DATA_DIR/logs/gap_fill.log" 2>&1 && python3 scripts/merge_iv.py >> "$QORA_DATA_DIR/logs/merge.log" 2>&1
```

For a one-off full-history gap fill, run `python3 scripts/gap_fill.py` (defaults to scanning from 20150209 to today, up to four passes, newest dates first).

## Optional Metrics and Dashboard

```bash
# One-shot refresh: merge -> skew -> VRP; logs go to $QORA_DATA_DIR/logs/
bash scripts/refresh_iv.sh

# Or run individual steps
python3 scripts/iv_skew.py       # -> $QORA_DATA_DIR/etf_iv_skew.parquet (and _by_expiry)
python3 scripts/iv_vrp.py        # -> $QORA_DATA_DIR/etf_iv_vrp.parquet
python3 scripts/build_mobile.py  # -> $QORA_DATA_DIR/dashboard/index.html
python3 scripts/daily_journal.py # -> $QORA_DATA_DIR/journal.csv
python3 scripts/progress_report.py
```

`iv_vrp.py` needs network access for ETF daily bars. When optional ledger CSVs are absent, the dashboard shows “no records” instead of inventing entries.

## Testing

```bash
pip install -r requirements-dev.txt
playwright install chromium
python3 viz/test_surface_anim.py
```

The test opens `examples/surface_anim.html` by default and writes screenshots to `./data/test_shots`; override with `--url` and `--shots-dir`.

## License

MIT License, Copyright (c) 2026 ValueMoonLab. See [LICENSE](LICENSE).
