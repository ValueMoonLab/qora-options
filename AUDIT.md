# qora-options 开源化改造审计

> 本次任务范围：结构重组 + 路径可配置化 + 依赖清点 + 数据真实性审计 + 敏感信息清理。
> README 终稿与 commit 由后续任务完成。本文为边做边追加的草稿。

## 0 环境与约定
- 数据目录统一由环境变量 `QORA_DATA_DIR` 控制，默认 `./data`（相对当前工作目录）。
- 目录布局：`$QORA_DATA_DIR/etf_option_iv/iv_YYYYMMDD.parquet`、`$QORA_DATA_DIR/etf_option_iv.parquet`、
  `$QORA_DATA_DIR/etf_iv_skew.parquet`（及 `_by_expiry`）、`$QORA_DATA_DIR/etf_iv_vrp.parquet`、
  `$QORA_DATA_DIR/dashboard/`、`$QORA_DATA_DIR/journal.csv`。
- 优先级：CLI 参数 > 环境变量 > 默认值。

## 1 语法检查
- 命令：
  ```
  for f in $(find . -path ./.git -prune -o -name '*.py' -print | sort); do python3 -m py_compile "$f" && echo "OK  $f"; done
  bash -n scripts/refresh_iv.sh
  ```
- 结果：10 个 .py 全部 `OK`；`scripts/refresh_iv.sh` 语法 `OK`。
  - scripts/build_mobile.py / daily_journal.py / etf_iv_fetch.py / gap_fill.py / iv_skew.py / iv_vrp.py / merge_iv.py / progress_report.py
  - viz/build_surface_anim.py / test_surface_anim.py

## 2 路径可配置化
- 统一约定：`DATA = Path(os.environ.get("QORA_DATA_DIR", "./data"))`；优先级 CLI > 环境变量 > 默认。
- 各脚本改造：
  | 脚本 | CLI | 默认输入/输出 |
  |---|---|---|
  | scripts/etf_iv_fetch.py | `start end`、`--out-dir` | `$DATA/etf_option_iv/iv_YYYYMMDD.parquet` |
  | scripts/merge_iv.py | `--src-dir --out` | `$DATA/etf_option_iv` → `$DATA/etf_option_iv.parquet` |
  | scripts/gap_fill.py | `--start`(20150209) `--out-dir` | `$DATA/etf_option_iv` |
  | scripts/iv_skew.py | `--src --out` | `$DATA/etf_option_iv.parquet` → `$DATA/etf_iv_skew.parquet`(+`_by_expiry`) |
  | scripts/iv_vrp.py | `--src --out` | `$DATA/etf_iv_skew.parquet` → `$DATA/etf_iv_vrp.parquet` |
  | scripts/build_mobile.py | `--out` | `$DATA/dashboard/index.html`；读 `$DATA/{ledger,journal,trades}.csv` |
  | scripts/progress_report.py | `--data-dir --total --proc` | `$DATA/etf_option_iv`、`$DATA/.progress_state.json` |
  | scripts/daily_journal.py | `--vrp --journal` | `$DATA/etf_iv_vrp.parquet` → `$DATA/journal.csv` |
  | viz/build_surface_anim.py | `--src --out --vendor --days --inline-vendor` | `$DATA/etf_option_iv.parquet` → `$DATA/dashboard/surface_anim.html` |
  | viz/test_surface_anim.py | `--url --shots-dir` | 默认 `examples/surface_anim.html` → `./data/test_shots` |
- `gap_fill.py`：去掉 `sys.path.insert("/root/.hermes/scripts")`，改为同目录 import（`from etf_iv_fetch import parse, trade_days`；被别处 import 时回退到 `Path(__file__).resolve().parent`）。
- `progress_report.py`：`TOTAL=2868` 魔法数改为 `--total`（默认 0 → 只显示已采集天数，不算百分比/ETA）；`pgrep` 进程名 `gap_fill.py` 保留并可用 `--proc` 覆盖；状态文件落 `$QORA_DATA_DIR/.progress_state.json`。
- `build_mobile.py`：`ledger.csv/journal.csv/trades.csv` 改到 `$QORA_DATA_DIR`，缺失时分别显示“暂无持仓/暂无记录”，不报错、不编造。
- `daily_journal.py`：VRP 不存在或为空时打印提示并 `exit 0`。
- `scripts/refresh_iv.sh`：`SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"` 定位自身，依次 `python3 "$SCRIPT_DIR/{merge_iv,iv_skew,iv_vrp}.py"`；日志写 `${QORA_DATA_DIR:-./data}/logs/`；删除 `iv_obsidian.py`；保留 `set -eu`。
- `viz/build_surface_anim.py`：生成的 HTML 保留相对 `<script src="vendor/...">`；`--inline-vendor` 可把两个 js 内联为单文件零依赖（实测 5 帧内联版 1.7MB，外部版 32KB）。
- 输出目录统一 `mkdir(parents=True, exist_ok=True)`。

## 3 依赖清点
- 真实第三方 import：`akshare`、`numpy`、`pandas`、`pyarrow`、`requests`、`PIL(Pillow)`、`playwright`（后两者仅测试用）。
- 运行依赖 `requirements.txt`：
  ```
  akshare>=1.14,<2
  pandas>=2.2,<4
  numpy>=1.26,<3
  pyarrow>=14,<25
  requests>=2.28,<3
  ```
- 开发/测试依赖 `requirements-dev.txt`：`-r requirements.txt` + `playwright>=1.40,<2` + `Pillow>=10,<13`。
- 上界对照本机实测版本：akshare 1.18.60 / pandas 3.0.3 / numpy 2.4.3 / pyarrow 24.0.0 / requests 2.33.0 / Pillow 12.3.0，均落在区间内。

## 4 数据真实性
- 全局检索 `ffill|bfill|fillna|interpolate|np.random|random.*|2.971|2868`：
  - 无跨日期前向/后向填充，无随机生成，无硬编码假数据。
  - 唯一 `fillna`：`build_mobile.py` 对 journal 文本列 `fillna("")`，仅为展示空单元格，不参与数值，保留。
- `iv_skew.py`（保留，属合法指标计算，记录边界）：
  - `interp_side`：只在**当日实测 |Δ| 覆盖区间 [x0, xn] 内**按 delta 插值 10/25/50Δ，**区间外置 NaN**，不外推。
  - `atm30` 在**总方差空间**对期限线性插值；仅当 `30 ∈ [dte_min, dte_max]` 时插值，否则**回退到最近期限**（`(dte-30).abs().idxmin()`）。
  - `rr25_30/bf25_30/skew10_30` 为有符号差值，在有效 dte 区间内对 dte 线性插值，区间外同样回退最近期限；全部在**同一交易日、同一标的**内完成。
- `viz/build_surface_anim.py`（保留，属合法可视化重采样，记录边界）：
  - 每交易日/每到期按 delta 排序后 `np.interp` 到固定网格 0.10–0.90（步长 0.05）；**仅当目标 Δ 落在当日该期限观测 [xs.min, xs.max] 内**才插值，否则填 `None`。
  - `ATM30`：取 |Δ|=0.50 列，跨**当日不同期限** `np.interp(30, dte, iv)`；当 30 天不在挂牌 [dte_min, dte_max] 内时，numpy 默认 **clamp 到最近端点期限**（即最近到期回退）。均为日内、跨期限插值，不跨日填充。
- `build_mobile.py`：
  - **移除** `spot = ... else 2.971` 的硬编码现货价：缺失 spot 时改显示“缺 spot，成本未计”，相关成本/净占比显示 `—`，不再编造。
  - **移除** 文案 `<div class="act2">备兑策略回测证伪，暂停开新仓</div>` 这类无数据支撑的硬编码结论；改为仅在 `trades.csv` 存在时展示真实已实现盈亏，否则“暂无记录”。
  - `svg_lines` 的 `h.dropna(how="all")` 只是跳过空序列作图，不填充。
- `etf_iv_fetch / gap_fill / merge_iv / iv_vrp / progress_report / daily_journal / test_surface_anim`：未发现任何填充/编造逻辑。

## 5 敏感信息扫描
- 命令（排除 `.git` 与两个 vendor js）：
  ```
  grep -rniE 'ghp_|github_pat_|smtp|授权码|password|passwd|secret|token|api[_-]?key|100\.[0-9]+\.|192\.168\.|43\.153\.|@qq\.com|@163\.com|/root/\.hermes|ssh ' \
    --exclude-dir=.git --exclude=echarts.min.js --exclude=echarts-gl.min.js .
  ```
- 结果：
  - `scripts/viz/examples/LICENSE/requirements*`、`examples/surface_anim.html`：**无真实敏感值**，无 `/root/.hermes` 残留。
  - 唯一命中 `README.md:16-17` 的 `/root/.hermes/scripts/run_gapfill.sh`（cron 示例）。README 本任务不动、由下一任务重写，**遗留**。
  - `token` 命中：vendor `echarts*.js` 中 12 处（库代码英文单词，如 `token` 变量/参数），按约定不算敏感；已排除。
- `examples/surface_anim.html` 无任何 `http(s)://` 外链，只引用相对 `vendor/...`。
- 已从 `progress_report.py` docstring 去掉“零 token”字样以消除误报。

## 6 结构与示例
- 目标结构已达成：
  ```
  README.md  LICENSE  requirements.txt  requirements-dev.txt  .gitignore  AUDIT.md
  scripts/{etf_iv_fetch,gap_fill,iv_skew,iv_vrp,merge_iv,build_mobile,progress_report,daily_journal}.py + refresh_iv.sh
  viz/{build_surface_anim,test_surface_anim}.py + vendor/{echarts.min.js,echarts-gl.min.js}
  examples/surface_anim.html + examples/vendor/{echarts.min.js,echarts-gl.min.js}
  ```
- `examples/vendor` 两个 js 存在；`examples/surface_anim.html` 引用 `<script src="vendor/echarts.min.js">`、`vendor/echarts-gl.min.js` 相对路径 → 双击离线可渲染、零外链。
- 根目录已无散落 `.py`（`find . -maxdepth 1 -name '*.py'` 为空）。
- `.gitignore` 覆盖：`data/ *.parquet __pycache__/ .venv/ *.png *.log .progress_state.json journal.csv ledger.csv trades.csv codex_*.log`。
- 说明：本次 `.git` 挂载为**只读**，`git mv` / `git add` 无法写索引；改用普通 `mv` 完成文件搬移，`git status` 会显示“删除旧路径 + 新目录未跟踪”，下次 commit 时 Git 自动识别为 rename。**未 commit / 未 push**。

### 自查清单
- [x] 根目录无散落 `.py`
- [x] `grep -rn '/root/.hermes' scripts viz examples/surface_anim.html` 为零（仅 README 遗留，下一任务处理）
- [x] `examples/vendor` 两个 js 存在，示例 HTML 用相对路径引用
- [x] `git status` 显示重组变更、未 commit（README 未改动）
- [x] 10 个 .py `py_compile` 全过、`refresh_iv.sh` `bash -n` 通过
- [x] `refresh_iv.sh` 无 `/tmp`、无 `iv_obsidian`

### 遗留问题
1. `README.md` 仍含旧 `/root/.hermes` cron 路径与旧文件名，待下一任务重写。
2. `.git` 只读：本任务无法真正 `git mv`/暂存；搬移用 `mv` 完成，提交时自动识别 rename。
3. `iv_vrp.py` 依赖 akshare 拉 ETF 日线（需联网），按“禁止联网”要求仅做 import/编译验证，未实跑。
4. `viz/test_surface_anim.py` 需 Playwright 浏览器，未实跑（仅编译）；`--shots-dir` 默认 `./data/test_shots`。
5. `build_surface_anim.py` 默认输出在 `$DATA/dashboard/`，默认 vendor 在 `viz/vendor/`，二者不同级会打印“放 vendor 或 --inline-vendor”提示（符合约定）。
