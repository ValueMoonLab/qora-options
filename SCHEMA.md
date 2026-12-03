# 数据契约 SCHEMA

> **铁律：缺失即 `null`。** 缺失、样本不足、观测区间外一律写 `null`/`NaN`，**不填充、不外推、不跨日补值**。
> **合成数据仅限 `tests/`**：任何测试数据只写入 pytest `tmp_path`，绝不写入 `data/`，也不进入仓库。
> 所有表均为「逐日真实快照」，列名/顺序以此文件为准；新增列需同步更新本文件。

## 通用约定

- **交易日**：`date` 为交易日；日文件与衍生表均以该字段区分快照。
- **标的白名单**：`underlying ∈ {510050, 510300, 510500, 588000, 588080}`（6 位字符串）。
- **波动率单位**：所有 IV / RV / VRP 数值均为**小数年化**，如 `0.20` 表示 20%。
- **百分点差**：skew / RR / BF / 期限陡度等「差」在源表中仍是小数（如 `0.04` 表示 4 个百分点）。
- **时间口径**：`dte` 为自然日；`t_years = dte / 365`。

## 1. 日文件 `etf_option_iv/iv_YYYYMMDD.parquet`

每个交易日一个文件，`scripts/etf_iv_fetch.py` 产出，上游为交易所期权风险指标。

| 列 | 类型 | 单位 | 口径 / 取值 | NaN 语义 |
|---|---|---|---|---|
| `date` | date32（交易日；存量 parquet 可能为 `datetime.date` 对象，合并时统一为 `timestamp[ms]`） | — | 快照交易日 | 不允许空 |
| `security_id` | string | — | 交易所证券 ID | 不允许空 |
| `contract` | string | — | SSE 合约编码 `{6位标的}{C\|P}{YYMM}{M\|A}{行权价×1000:05d}`；`A`=标准、`M`=调整（如 `510050C2612M02650`） | 不允许空 |
| `underlying` | string | — | 标的 6 位代码 | 不允许空 |
| `cp` | string | — | `call` / `put` | 不允许空 |
| `expiry` | string | `YYMM` | 合约月；到期日 = 该月**第 4 个周三** | 不允许空 |
| `strike` | float64 | 元 | 行权价（由合约编码末 4 位 ÷1000） | 允许 NaN（采集 coerce 可能产生） |
| `delta` | float64 | 无量纲 | `call ∈ [0,1]`，`put ∈ [-1,0]`（**put 取负号约定**） | 允许 NaN |
| `gamma` | float64 | 交易所原值 | 风险指标原始值，不做二次换算 | 允许 NaN |
| `vega` | float64 | 交易所原值 | 风险指标原始值，不做二次换算 | 允许 NaN |
| `theta` | float64 | 交易所原值 | 风险指标原始值，不做二次换算 | 允许 NaN |
| `iv` | float64 | 小数年化 | 交易所隐含波动率，`0.20 = 20%` | 不允许空（空行进隔离） |

## 2. 合并表 `etf_option_iv.parquet`

`scripts/merge_iv.py` 产出：12 列同第 1 节（`date` 统一为 `timestamp[ms]`），另加两列：

| 列 | 类型 | 单位 | 口径 / 取值 | NaN 语义 |
|---|---|---|---|---|
| `partial` | bool | — | 采集时该交易日**未收盘 / 不完整快照**（来自 `_meta/YYYYMMDD.json`，历史日默认 `False`） | 不允许空 |
| `qc_flag` | string | — | 质检标记，多条以 `;` 连接；**只打标、不删行**：`iv_nonpositive`（`iv<=0`）、`iv_gt_300pct`（`iv>3`）、`delta_out_of_range`（`delta<0` 或 `delta>1`；因 put delta 为负，put 行常带此标）、`iv_jump`（相邻交易日 `\|iv_t/iv_{t-1}-1\|>0.5` 且两日均 >0） | 无标记为空串 |

> 说明：`delta_out_of_range` 按当前 `delta∉[0,1]` 判定，负 delta 的认沽行会命中，属**已知口径**，不是缺失。

## 3. 衍生表

### 3.1 `etf_iv_skew.parquet`（30 天恒定到期）

`scripts/iv_skew.py` 产出，每个 `(date, underlying)` 一行。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `date` | timestamp | — | 交易日 | — |
| `underlying` | string | — | 标的代码 | — |
| `atm30` | float64 | 小数年化 | 30 天恒定到期 ATM，**总方差插值**；30 天落在挂牌区间外时回退最近期限 | 无法计算时 NaN |
| `rr25_30` | float64 | 小数 | `IV25c − IV25p`（线性插值到 30 天） | 单边缺失 NaN |
| `bf25_30` | float64 | 小数 | `(IV25c + IV25p)/2 − ATM` | 分量缺失 NaN |
| `skew10_30` | float64 | 小数 | `IV10c − IV10p` | 单边缺失 NaN |

### 3.2 `etf_iv_skew_by_expiry.parquet`（逐到期标准化）

`scripts/iv_skew.py` 产出；先过滤 `iv∈(0,3)`、`dte>=3`，再把当日实测 delta 曲线插值到 10/25/50Δ。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `date` | timestamp | — | 交易日 | — |
| `underlying` | string | — | 标的代码 | — |
| `expiry` | string | `YYMM` | 到期月 | — |
| `dte` | int64 | 自然日 | 距到期天数（≥3） | — |
| `t_years` | float64 | 年 | `dte / 365` | — |
| `atm_iv` | float64 | 小数年化 | 0.50Δ call 与 put IV 均值（单项缺失取另一项） | 无有效点 NaN |
| `iv_25c` / `iv_25p` | float64 | 小数年化 | 25Δ call / put IV | 只在实测 \|Δ\| 覆盖区间内插值，区间外 NaN |
| `iv_10c` / `iv_10p` | float64 | 小数年化 | 10Δ call / put IV | 同上 |
| `rr_25` | float64 | 小数 | `IV25c − IV25p` | 单边缺失 NaN |
| `bf_25` | float64 | 小数 | `(IV25c + IV25p)/2 − ATM` | 分量缺失 NaN |
| `skew_10` | float64 | 小数 | `IV10c − IV10p` | 单边缺失 NaN |

### 3.3 `etf_iv_vrp.parquet`（VRP 报表）

`scripts/iv_vrp.py` 产出；`iv30` 续用 `etf_iv_skew.atm30`，RV 来自 `etf_daily`。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `date` | timestamp | — | 交易日 | — |
| `underlying` | string | — | 标的代码 | — |
| `atm30` | float64 | 小数年化 | 同 3.1 `atm30` | 无值 NaN |
| `rr25_30` / `bf25_30` / `skew10_30` | float64 | 小数 | 同 3.1 | 分量缺失 NaN |
| `rv5` / `rv10` / `rv20` / `rv60` | float64 | 小数年化 | 对数收益滚动 N 日样本标准差（`ddof=1`）× √252 | 收盘价不足 N+1 个 NaN |
| `vrp5` / `vrp10` / `vrp20` | float64 | 小数 | `atm30 − rvN` | 任一端 NaN 则 NaN |
| `vrp_ratio` | float64 | 倍数 | `atm30 / rv20` | `rv20` 为 0/NaN 时 NaN |

### 3.4 `vrp_ts.parquet`（VRP 滚动序列）

`scripts/iv_vrp.py` 产出，供看板 KPI 与信号使用。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `date` | timestamp | — | 交易日 | — |
| `underlying` | string | — | 标的代码 | — |
| `iv30` | float64 | 小数年化 | `= atm30` | 无值 NaN |
| `rv5` / `rv10` / `rv20` | float64 | 小数年化 | 同 3.3 | 样本不足 NaN |
| `vrp5` / `vrp10` / `vrp20` | float64 | 小数 | `iv30 − rvN` | 任一端 NaN 则 NaN |
| `vrp20_p25` / `vrp20_p50` / `vrp20_p75` | float64 | 小数 | `vrp20` 的 **250 日滚动窗口** 25/50/75 分位（线性插值） | 窗口内有效样本 <60 时 NaN |
| `vrp20_pct` | float64 | `0~1` | 当日 `vrp20` 在滚动窗口内 `<= 当日值` 的样本占比（250 日、`min_periods=60`） | 有效样本 <60 时 NaN |

### 3.5 `skew_metrics.parquet`（30 天恒定到期偏斜三件套）

`scripts/skew_metrics.py` 产出；复用 `iv_skew` 的 Δ 插值与 30 天恒定到期逻辑。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `date` | timestamp | — | 交易日 | — |
| `underlying` | string | — | 标的代码 | — |
| `skew_25d` | float64 | 小数 | `IV25Δput − IV25Δcall`；**正 = 认沽更贵（下行偏斜）** | 分量缺失 NaN |
| `risk_reversal` | float64 | 小数 | `IV25Δcall − IV25Δput = −skew_25d` | 分量缺失 NaN |
| `butterfly` | float64 | 小数 | `(IV25Δcall + IV25Δput)/2 − ATM` | 分量缺失 NaN |

### 3.6 `term_structure_by_moneyness.parquet`（按 moneyness 的期限结构）

`scripts/moneyness.py` 产出，逐日文件处理；固定网格 `-0.15 → +0.15`、步长 `0.025`（13 点）。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `date` | timestamp | — | 交易日 | — |
| `underlying` | string | — | 标的代码 | — |
| `expiry` | string | `YYMM` | 到期月 | — |
| `dte` | int64 | 自然日 | 距到期天数 | — |
| `moneyness` | float64 | 对数 | `ln(K/F)`，`F` = 当日该标的 ETF 收盘价（`etf_daily`，em 主源→sina 备源→缓存） | — |
| `iv` | float64 | 小数年化 | 组内观测 moneyness 覆盖区间内 `np.interp` 插值 | 网格点落在观测区间外、或组内有效点 <2 → **null（不外推）** |

### 3.7 `etf_daily/{symbol}.parquet`（ETF 日线缓存）

`scripts/etf_daily.py` 维护；`symbol` 如 `510050`。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `date` | datetime64[ns]（归一到日） | — | 交易日 | 不允许空 |
| `close` | float64 | 元 | 当日收盘价 | 不允许空；源均不可用且无缓存时为空表 |

### 3.8 `calendar/trading_days.parquet`（交易日历缓存）

`scripts/trading_calendar.py` 维护。

| 列 | 类型 | 单位 | 口径 | NaN 语义 |
|---|---|---|---|---|
| `trade_date` | string（`StringDtype`） | — | 交易日 `YYYYMMDD`，如 `20261127` | 不允许空 |

### 3.9 `signals.csv`（信号台账）

`scripts/signals.py` 追加写（**只记日志，不含任何下单/仓位指令**）；按 `date+underlying+signal` 去重。

| 列 | 类型 | 单位 | 口径 | 空值语义 |
|---|---|---|---|---|
| `date` | string/date | — | 信号交易日 | — |
| `underlying` | string | — | 标的代码 | — |
| `signal` | string | — | `卖波拥挤` 或 `事件冲击` | — |
| `iv30` | float64 | 小数年化 | 当日 IV30 | 非本信号证据时留空 |
| `iv30_pct` | float64 | `0~1` | `iv30` 的历史 expanding 分位（`min_periods=60`） | 同上 |
| `vrp20` | float64 | 小数 | 当日 VRP20 | 同上 |
| `vrp20_pct` | float64 | `0~1` | `vrp20` 的滚动分位 | 同上 |
| `slope_prev` | float64 | 小数 | 前一交易日期限陡度 `atm_iv(远) − atm_iv(近)` | 同上 |
| `slope_today` | float64 | 小数 | 当日期限陡度 | 同上 |

## 4. 关键口径与公式

- **`atm30`**：30 天恒定到期 ATM。把各到期 ATM 方差 `iv²·t` 对 `t` 线性插值到 `30/365`，再取 `sqrt(方差/T30)`；仅当 30 天落在当日挂牌期限内时插值，区间外回退**最近期限**（不跨日填充、不编造）。
- **`rvN`**：对 ETF 收盘价取对数收益 `r_t = ln(close_t / close_{t-1})`，滚动 N 日样本标准差（`ddof=1`）× `√252`；需要 N+1 个收盘价，样本不足为 `NaN`。
- **`vrpN`**：`iv30 − rvN`。`vrp20` 是主口径，`vrp20_pct` 为 250 日滚动窗口分位（`min_periods=60`）。
- **`moneyness`**：`ln(K/F)`，`K` 为原始行权价，`F` 为当日 ETF 收盘价；只在观测区间内插值，**网格外 / 区间外 = null**。
- **`skew_25d / risk_reversal / butterfly`**（均 30 天恒定到期）：`skew_25d = IV25Δput − IV25Δcall`（正=认沽贵）；`risk_reversal = −skew_25d`；`butterfly = (IV25Δcall + IV25Δput)/2 − ATM`。
- **期限陡度 `slope`**：在 `atm_iv` 非 NaN 的到期中取 `dte` 最小（近月）与最大（远月），`slope = atm_iv(远) − atm_iv(近)`；不足 2 个期限无法计算。
- **信号阈值（默认）**：
  - `卖波拥挤`：`iv30_pct > 0.8` **且** `vrp20_pct < 0.2`（严格不等，等于阈值不触发；任一分位为 NaN 不触发）。
  - `事件冲击`：前一交易日 Contango（`slope > 0`）且当日 Backwardation（`slope < 0`）的单日翻转。
