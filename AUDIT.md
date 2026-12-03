# qora-options 开源化改造审计（终稿）

> 审计时间：2026-12-03。环境：Linux x86_64，Python 3.11.15，全程未联网、未运行采集脚本。
> 基线：HEAD `674ab60`（上一任务的结构重组/路径/依赖/许可证提交）。
> 审计期间外部流程又自动提交了 `cec3ff4`（详见第 8、9 节）。
> 本任务只改 `README.md`、`AUDIT.md`；代码与依赖清单未改动。

## 0 结论摘要

| 检查项 | 结果 |
|---|---|
| 语法 | 10 个 `.py` 全部 `py_compile` 通过；`refresh_iv.sh` `bash -n` 通过 |
| 路径 | `scripts/`、`viz/`、`README.md`、`examples/` 中无硬编码私有目录 |
| 依赖 | `requirements*.txt` 覆盖全部第三方 import，版本区间匹配本机实测 |
| 数据真实性 | 无随机/伪造数据；缺失日期跳过；插值仅在当日观测范围内，边界外为空 |
| 敏感信息 | 仓库内无 token/口令/内网地址；唯一命中是本文档记录的命令文本自身 |
| 仓库卫生 | 索引无 parquet/png/log/csv；`.gitignore` 覆盖 data/、缓存与产物 |
| 提交 | 本会话 `.git` 为只读挂载，未能 commit（详见第 9 节） |

## 1 语法检查

命令（对每个 `.py` 逐个编译；无输出即通过）：

```bash
for f in $(find . -path ./.git -prune -o -name '*.py' -print | sort); do
  python3 -m py_compile "$f" || echo "FAIL $f"
done
bash -n scripts/refresh_iv.sh
```

实际输出：**无任何输出**（`py_compile` 与 `bash -n` 均 exit 0）。覆盖文件：

```
scripts/build_mobile.py      scripts/daily_journal.py   scripts/etf_iv_fetch.py
scripts/gap_fill.py          scripts/iv_skew.py         scripts/iv_vrp.py
scripts/merge_iv.py          scripts/progress_report.py
viz/build_surface_anim.py    viz/test_surface_anim.py
```

## 2 路径可配置化

### 2.1 硬编码私有目录检查

```bash
$ grep -rn '/root/\.hermes' --include='*.py' --include='*.sh' scripts viz
（无输出，exit 1）

$ grep -rn '/root/\.hermes' README.md examples
（无输出，exit 1）
```

说明：旧版 `gap_fill.py` 的 `sys.path.insert(...)` 与旧 README 的定时任务路径均已移除；
`gap_fill.py` 改为同目录 import，必要时回退到 `Path(__file__).resolve().parent`。

### 2.2 统一约定

- 数据根：`DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))`。
- 优先级：**CLI 参数 > 环境变量 > 默认值**；输出目录统一 `mkdir(parents=True, exist_ok=True)`。

### 2.3 脚本 CLI 与默认路径（已用 `--help` 逐个核对）

| 脚本 | CLI（实测 `--help`） | 默认输入 / 输出 |
|---|---|---|
| `scripts/etf_iv_fetch.py` | `start end [--out-dir]` | `$DATA/etf_option_iv/iv_YYYYMMDD.parquet` |
| `scripts/gap_fill.py` | `[--start] [--out-dir]` | `$DATA/etf_option_iv/` |
| `scripts/merge_iv.py` | `[--src-dir] [--out]` | `$DATA/etf_option_iv` → `$DATA/etf_option_iv.parquet` |
| `scripts/iv_skew.py` | `[--src] [--out]` | `etf_option_iv.parquet` → `etf_iv_skew.parquet`（+ `_by_expiry`） |
| `scripts/iv_vrp.py` | `[--src] [--out]` | `etf_iv_skew.parquet` → `etf_iv_vrp.parquet` |
| `scripts/build_mobile.py` | `[--out]` | 读日文件/VRP/台账 → `dashboard/index.html` |
| `scripts/daily_journal.py` | `[--vrp] [--journal]` | `etf_iv_vrp.parquet` → `journal.csv` |
| `scripts/progress_report.py` | `[--data-dir] [--total] [--proc]` | 统计日文件，状态写 `.progress_state.json` |
| `viz/build_surface_anim.py` | `[--src] [--out] [--vendor] [--days] [--inline-vendor]` | `etf_option_iv.parquet` → `dashboard/surface_anim.html` |
| `viz/test_surface_anim.py` | `[--url] [--shots-dir]` | `examples/surface_anim.html` → `./data/test_shots` |

`progress_report.py` 的 `TOTAL=2868` 魔法数已改为 `--total`（默认 0，只报已采集天数）；
进程名默认 `gap_fill.py`，可用 `--proc` 覆盖。`refresh_iv.sh` 用 `dirname "$0"` 定位自身，
日志写 `${QORA_DATA_DIR:-./data}/logs/`，保留 `set -eu`，已无 `iv_obsidian` 引用。

## 3 依赖清点

### 3.1 代码内真实 import → 依赖映射

| 第三方包 | 代码中的 import | 使用脚本 | 用途 |
|---|---|---|---|
| `akshare` | `import akshare as ak` | `etf_iv_fetch`、`gap_fill`、`iv_vrp` | 采集期权指标 / 交易日历 / ETF 日线 |
| `pandas` | `import pandas as pd` | 除测试外全部 8 个脚本 | 表格、parquet IO、rolling |
| `numpy` | `import numpy as np` | `iv_skew`、`iv_vrp`、`build_surface_anim`、`test_surface_anim` | 插值、对数收益、标准差 |
| `pyarrow` | `import pyarrow as pa` / `pyarrow.parquet as pq` | `merge_iv`（直接）；其余 parquet 读写经 pandas 引擎 | parquet 写出/合并 |
| `requests` | `import requests` | `etf_iv_fetch` | 给 akshare 会话加 `(10, 40)` 超时 |
| `Pillow` | `from PIL import Image` | `test_surface_anim` | 截图像素统计 |
| `playwright` | `from playwright.sync_api import sync_playwright` | `test_surface_anim` | E2E 浏览器驱动 |

标准库使用：`argparse / os / sys / time / json / glob / calendar / datetime / pathlib / subprocess`，
无需写入 requirements。`progress_report.py` 额外调用系统命令 `pgrep`（procps），属运行环境依赖。

### 3.2 依赖文件与本机实测版本

```text
requirements.txt:      akshare>=1.14,<2  pandas>=2.2,<4  numpy>=1.26,<3
                       pyarrow>=14,<25  requests>=2.28,<3
requirements-dev.txt:  -r requirements.txt  playwright>=1.40,<2  Pillow>=10,<13
```

| 包 | 本机版本 | 是否在区间内 |
|---|---|---|
| akshare | 1.18.60 | 是 |
| pandas | 3.0.3 | 是 |
| numpy | 2.4.3 | 是 |
| pyarrow | 24.0.0 | 是 |
| requests | 2.33.0 | 是 |
| Pillow | 12.3.0 | 是 |
| playwright | 1.59.0 | 是（仅 dev） |

结论：无缺失依赖，无多余运行依赖；测试依赖已隔离到 `requirements-dev.txt`。

## 4 数据真实性

### 4.1 全局检索

```bash
$ grep -rniE 'np\.random|random\.' --include='*.py' scripts viz
（无输出，exit 1）

$ grep -rniE 'ffill|bfill|fillna|interpolate' --include='*.py' scripts viz
scripts/build_mobile.py:147:        j = _j.fillna("")
viz/build_surface_anim.py:95:        # ATM30: |delta|=0.50 column, interpolate across expiries to 30 DTE
```

`fillna("")` 只作用于 journal 文本列（空单元格展示），不参与任何数值；第二处是注释。

### 4.2 逐脚本结论

| 脚本 | 跳过 vs 填充 / 插值 |
|---|---|
| `etf_iv_fetch.py` | 已存在日文件直接 `continue`；失败重试 3 次后只打印 `FAIL`，**不落空文件**；无填充 |
| `gap_fill.py` | 只写接口成功且非空的真实数据；失败不落文件；多轮重试；无填充 |
| `merge_iv.py` | 纯 `concat` + 类型转换，按年分批写 parquet；无填充 |
| `iv_skew.py` | 仅做同日、同标的、同期限的 delta/期限插值（见 4.3）；区间外 NaN |
| `iv_vrp.py` | RV 由真实 ETF 日线计算；`merge(how="left")` 后缺失保持 NaN；无填充 |
| `build_mobile.py` | 缺 spot 时显示“缺 spot，成本未计”，不再硬编码 2.971；台账缺失显示“暂无记录”；`dropna(how="all")` 仅跳过全空序列作图 |
| `build_surface_anim.py` | delta 网格与 ATM30 插值（见 4.3）；范围外 `None`；无随机/填充 |
| `daily_journal.py` | VRP 不存在或为空时提示并 `return`，**不写记录** |
| `progress_report.py` | 只数日文件与进程状态，不触碰数值 |
| `test_surface_anim.py` | 只打开页面、截图、统计像素，不生成数据 |

### 4.3 保留的插值及其条件（全部为当日、同标的）

1. `iv_skew.interp_side`：同日/同标的/同到期/同 side，在实测 `min(|Δ|), max(|Δ|)` 区间内插值到
   10/25/50Δ；**区间外返回 NaN**，不外推。
2. `iv_skew` 30 天恒定到期：ATM 在总方差空间（`IV²·T`）对 `T` 线性插值，仅当
   `dte_min ≤ 30 ≤ dte_max`；**否则回退到 |dte−30| 最近的挂牌期限**。
3. `iv_skew` 的 RR25/BF25/skew10：有符号差值，在同一有效 dte 区间内对 dte 线性插值；
   区间外同样回退最近期限。
4. `iv_skew` 的 ATM：同日同期限 call/put 50Δ 的 `nanmean`（单边缺失用另一边，两边都缺为 NaN）。
5. `build_surface_anim` delta 网格：同日/同到期，按 delta 排序后 `np.interp` 到
   0.10–0.90（步长 0.05）；**仅当目标 Δ 落在当日该期限 `[xs.min, xs.max]` 内**，否则 `None`。
6. `build_surface_anim` ATM30：同日跨期限 `np.interp(30, dte, iv)`；30 天在挂牌区间外时
   numpy 端点 clamp（最近期限回退），不是跨日填充。

另有同日聚合与范围筛选：同 `(date, underlying, expiry, delta)` 的 IV 取均值；
`iv>0.002`、`0.02<delta<0.99`、`20≤dte≤240` 仅用于可视化范围筛选，均不产生新数据。

## 5 敏感信息扫描

指定命令与结果：

```bash
$ grep -rniE 'ghp_|github_pat_|smtp|授权码|password|passwd|api[_-]?key|100\.[0-9]+\.[0-9]+\.[0-9]+|192\.168\.|43\.153\.|@qq\.com|@163\.com' --exclude-dir=.git --exclude-dir=vendor .
./AUDIT.md:<行号>:  grep -rniE 'ghp_|github_pat_|smtp|授权码|password|passwd|api[_-]?key|...' ...
```

共命中 3 行，**全部是本文档第 5 节中记录的命令文本自身**（两条命令 + 一行示例输出，模式自匹配），
不是真实凭据。排除审计文档后：

```bash
$ grep -rniE 'ghp_|github_pat_|smtp|授权码|password|passwd|api[_-]?key|100\.[0-9]+\.[0-9]+\.[0-9]+|192\.168\.|43\.153\.|@qq\.com|@163\.com' --exclude-dir=.git --exclude-dir=vendor --exclude=AUDIT.md .
（无输出，exit 1）
```

`vendor` 单说明：`grep -c token viz/vendor/*.js examples/vendor/*.js` 结果为
`echarts.min.js:1`、`echarts-gl.min.js:0`（两处目录相同）。`token` 是压缩库代码里的普通英文标识符，
不含凭据；按约定 vendor 库代码不参与自有代码扫描。

`examples/surface_anim.html` 无任何 `http(s)://` 外链，仅相对引用 `vendor/`。

## 6 仓库卫生

```bash
$ git ls-files | grep -iE '\.(parquet|png|log|pyc)$|(^|/)data/|(^|/)__pycache__/|(^|/)\.venv/'
（无输出，exit 1）

$ find . -path ./.git -prune -o \( -name '*.parquet' -o -name '*.png' -o -name '*.log' \
    -o -name 'journal.csv' -o -name 'ledger.csv' -o -name 'trades.csv' \) -print
（无输出）
```

`.gitignore` 覆盖并已用 `git check-ignore -v` 验证：`data/`、`*.parquet`、`__pycache__/`、
`.venv/`、`*.png`、`*.log`、`.progress_state.json`、`journal.csv`、`ledger.csv`、`trades.csv`、
`codex_*.log`。索引内共 22 个文件，全部为源码/文档/vendor js，无可执行数据产物。

## 7 最终结构

```text
.
├── .gitignore
├── AUDIT.md
├── LICENSE
├── README.md
├── requirements.txt
├── requirements-dev.txt
├── examples/
│   ├── surface_anim.html
│   └── vendor/{echarts.min.js, echarts-gl.min.js}
├── scripts/
│   ├── build_mobile.py      ├── daily_journal.py    ├── etf_iv_fetch.py
│   ├── gap_fill.py          ├── iv_skew.py          ├── iv_vrp.py
│   ├── merge_iv.py          ├── progress_report.py  └── refresh_iv.sh
└── viz/
    ├── build_surface_anim.py
    ├── test_surface_anim.py
    └── vendor/{echarts.min.js, echarts-gl.min.js}
```

根目录无散落 `.py`；`examples/vendor` 与 `viz/vendor` 内容一致（各约 1.6 MB），
前者用于示例双击打开，后者是生成器的默认 vendor 源。

## 8 遗留问题

1. **本会话未能提交**：`.git` 以 `ro` 挂载（见第 9 节）。代码与文档已就绪，需在可写 `.git` 的环境执行一次 `git add -A && git commit`。
2. `iv_vrp.py` 依赖 akshare 拉 ETF 日线（需联网），本会话按“禁止联网”仅做编译/静态检查，未实跑。
3. `viz/test_surface_anim.py` 需 Playwright Chromium；本会话未下载浏览器，未实跑 E2E。
4. `progress_report.py` 依赖 `pgrep`；仓库不内置调度器，README 不提供 cron。
5. 30 天恒定到期在挂牌区间外采用“最近期限回退”，属近似口径，已在 README 数据声明中明示。
6. `--inline-vendor` 单文件体积未在本会话实测（无数据无法构建动画）；按 vendor 体积约 1.7 MB。
7. 审计期间检测到外部进程在 14:51、15:04 两次覆盖 `README.md`（写入含 cron 章节、英文全文镜像的
   旧方案），并于 15:07 自动提交 `cec3ff4`。已两次恢复为符合本次要求的版本（无 cron、英文为摘要）；
   若该仓库还有其他会话并行编辑，提交前请再确认一次工作区内容。

## 9 提交状态

工作区已完成 README/AUDIT 修改，但当前会话无法写 Git 索引：

```bash
$ git add -A
fatal: Unable to create '/root/qora-options/.git/index.lock': Read-only file system

$ findmnt -T .git -o TARGET,OPTIONS
/root/qora-options/.git ro,nosuid,nodev,relatime
```

`HEAD` 为 `cec3ff4`（审计期间由外部流程自动创建，内容是当时的 README 与 AUDIT）。当前工作区
`README.md` 为本次符合规格的终稿，`AUDIT.md` 为本文终稿，二者均尚未提交。
在可写 `.git` 的会话中执行以下命令即可完成，无需再改文件：

```bash
git add -A
git commit -m "audit: open-source readiness — configurable paths, deps, bilingual README, AUDIT.md, MIT license, offline example"
git status --porcelain   # 预期为空
git log --oneline -1
```
