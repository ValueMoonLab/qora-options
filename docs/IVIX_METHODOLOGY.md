# SSE 50ETF 期权 iVIX 参数化复现方法

> **文件定位**：本文说明 `scripts/opt_daily_fetch.py`、`scripts/qivix.py`、
> `scripts/ivix_compare.py`、`viz/build_ivix_compare.py` 所实现的数据口径与算法。
> 文中所有数字均可由第 10 节命令在本地快照上复算。
>
> **先读结论**：
> - 本复现采用 CBOE VIX 白皮书的**无模型方差互换**框架，但**不是官方 iVIX**。
> - 官方 iVIX 的合约筛选、报价有效性、到期顺延、极端日处理等细节**未公开**；
>   本复现是参数化近似，**不代表官方口径**，不可与官方数值直接等价。
> - 输入只有日线收盘/结算价，**没有买一卖一报价**，因此官方中间价口径
>   **无法复现**；本文对此作明确声明，不做替代性伪装。
> - 官方序列只使用 `2015-06-26 → 2018-02-14` 的 648 个交易日；窗口外行全部
>   丢弃，尤其 `2018-02-14` 之后的 2113 个非空值属**来源不明第三方续算**。

## 1. 数据来源与窗口

| 项目 | 口径 |
|---|---|
| 数据源 | Tushare `opt_daily`（日线）与 `opt_basic`（合约基础信息） |
| 交易所 / 品种 | SSE，上证 50ETF 期权；`opt_code = OP510050.SH` |
| 合约标识 | Tushare `ts_code`；`opt_basic` 仅保留 `opt_code` 匹配且 `list_date <= 窗口末日` 的合约 |
| 窗口 | `20150626 → 20180214`，共 **648 个交易日**（交易日由 `scripts/trading_calendar.py` 提供） |
| 价格字段 | `close`（日收盘价）为默认；`settle`（结算价）为可切换备选 |
| 数量字段 | `vol`（成交量）、`oi`（持仓量）、`amount`（成交额），仅用于零成交截断代理，不进入定价 |
| token | 运行时从 `~/.tushare.token` 读取；不硬编码、不写入日志或统计文件 |

本地快照核验（采集完成后）：

| 检查项 | 值 | 来源 |
|---|---:|---|
| 请求交易日 | 648 | `opt_daily/fetch_stats.json: requested_days` |
| 成功采集 | 519 | `success`（其余为断点续传跳过） |
| 跳过（已存在） | 129 | `skipped` |
| 采集缺口 | 0 | `gap_dates` |
| 日线总行数 | 68,672 | `total_rows` |
| 合约数 | 1,246 | `basic_contracts` |
| 单日文件数 | 648 | `opt_daily/od_*.parquet` |

**关键局限（必须声明）**：`opt_daily` 只有 OHLC/结算价，**没有买一卖一报价**。
CBOE VIX 白皮书以期权买价/卖价的中间价计算；本数据无法还原中间价，也无法
用报价有效性规则判断“无有效报价”。因此：

- 官方中间价口径在本项目的数据条件下**不可复现**；
- 只能用收盘价或结算价作为价格代理；
- 用 `vol == 0` 作为“无成交/无有效报价”的代理，这一代理并不等价于报价缺失，
  存在把“零成交但仍有有效价格”误截断的风险。

## 2. 官方 iVIX 来源与 provenance

官方段由 akshare 的 `index_option_50etf_qvix` 接口落盘为 parquet，默认路径
`/root/.hermes/data/ivix_official_50etf.parquet`，列为
`date / open / high / low / close`。该文件不属于本仓库数据，运行时由外部提供。

| 区段 | 行数 | 处理 |
|---|---:|---|
| `2015-06-26` 之前 | 91（close 全非空） | **不使用** |
| `2015-06-26 → 2018-02-14` | **648** | **唯一官方段**；只使用这一段 |
| `2018-02-14` 之后 | 2,114 行，其中 **2,113 个非空 close** | **不使用**；来源不明第三方续算 |

窗口末日 `2018-02-14` 的官方 `close = 27.32`，与官方 iVIX 停更值吻合，用作
窗口右端点的交叉核验。窗口内 648 行与 Tushare 交易日数一致。

**provenance 纪律**：

- 官方段按 `provenance=official` 管理（仅限上述窗口）。
- `2018-02-14` 之后的 2,113 个非空值**不得**当作官方 iVIX。任何下游若使用，
  **必须显式标注 `provenance=third_party_continuation`**，并说明其算法、编制
  机构、复算方法均未知。
- `scripts/ivix_compare.py` 与 `viz/build_ivix_compare.py` 在读取官方表后立即
  按窗口过滤，窗口外行不会进入对照、指标或图形。

## 3. 算法：CBOE VIX 白皮书无模型方差互换

### 3.1 单到期方差

对某一个到期月，令：

- `T`：到期剩余时间（自然日 / 365）；
- `F`：该到期月的远期价格；
- `K0`：`F` 下方最近的行权价；
- `Q(K_i)`：行权价 `K_i` 的 OTM 期权价格（`K<K0` 用 put，`K>K0` 用 call，
  `K=K0` 取 call/put 有效价格的均值）；
- `r`：年化无风险利率（小数）。

离散方差公式为：

```text
sigma^2 = (2/T) * sum_i [ dK_i / K_i^2 * exp(r*T) * Q(K_i) ]
          - (1/T) * (F/K0 - 1)^2
```

行权价间距 `dK_i`：

```text
内部点：dK_i = (K_{i+1} - K_{i-1}) / 2
左端点：dK_1 = (K_2 - K_1) / 2
右端点：dK_n = (K_n - K_{n-1}) / 2
```

即端点为**单侧间距的一半**，内部点为两侧邻点差的一半。

### 3.2 30 天插值

在当日仍有效的到期月中寻找跨越 30 天的相邻两个月（`T1 <= 30/365 < T2`）：

```text
w    = (T2 - 30/365) / (T2 - T1)
var  = w * var1 + (1 - w) * var2
qivix = 100 * sqrt(max(var, 0))
```

- 若只有一个有效月份，直接使用该月方差，`w_near = NaN`，**不做跨日或跨月外推**。
- 若因展期规则导致近月被弃、剩余两个月都长于 30 天，上述线性权重可能大于 1，
  形成短端线性外推；这是白皮书 30 天目标在短端数据不足时的已知局限。
- `qivix` 单位为**百分数年化波动率**（`27.32` 表示 27.32%），与仓库其他 IV 表的
  “小数年化”不同。

### 3.3 与官方口径的关系（中英均须保留）

**官方 iVIX 算法细节未公开；本复现是参数化近似，不代表官方口径。** 具体差异
至少包括：官方合约筛选与展期规则、报价有效性/中间价、到期日节假日顺延、极端
行情日处理、是否使用成交量为零过滤等均未知。因此本项目的 `qivix` 只能用于
“同源数据下的参数敏感性对照”，不能替代官方 iVIX 作为权威指标。

## 4. 参数开关与默认值

| 开关 | 默认 | 可选值 | 含义 | 局限 |
|---|---|---|---|---|
| `--price-source` | `close` | `close` / `settle` | 期权价格源 | 均非中间价；无买卖报价 |
| `--roll-days` | `7` | 非负整数（变体用 3/14） | 近月剩余自然日 `<= N` 时弃近月，改用原远月与次远月 | “官方 7 日展期”仅为**传闻，未证实** |
| `--rate-mode` | `fixed` | `fixed` / `implied` | `fixed` 用固定利率；`implied` 由 put-call parity 回归反推 `F` 与 `r` | `implied` 对链质量敏感；`r` 越界即跳过 |
| `--rate` | `0.03` | 任意有限小数 | `fixed` 模式的年化利率 | 3% 是假设值，不是官方参数 |
| `--rate-mode implied` 的 `r` 界 | `[-0.05, 0.20]` | 固定边界 | 回归 `r` 超出即判该到期无效；任一侧越界则该日跳过 | 边界是人为风控，非官方规则 |
| `--strike-truncation` | `two-consecutive` | `two-consecutive` / `zero-volume` | 从 `K0` 向两侧按零成交截断 | `vol==0` 只是“无成交/无有效报价”的代理 |

远期价与利率的实现口径：

- **fixed**：在同一到期月 call/put 配对样本中取 `|C-P|` 最小的行权价，用
  `F = K + exp(r*T) * (C-P)` 反推 `F`；`r` 取 `--rate`。
- **implied**：对 `C-P = exp(-r*T) * (F-K)` 做线性回归
  `y = C-P` 对 `x = K`。斜率 `slope = -exp(-r*T)`，截距
  `intercept = exp(-r*T) * F`，因此
  `r = -ln(-slope)/T`、`F = intercept / exp(-r*T)`。回归有效点少于 2 个、
  斜率非负、`F<=0` 或 `r` 越界均跳过。
- 价格缺失或 `<=0` 的行在构造 OTM 链时剔除；K0 处若 call/put 至少一侧有有效
  正价格，取可用价格均值。

## 5. 到期日规则

- SSE 50ETF 期权到期日为到期月**第 4 个星期三**。
- 仅按日历推算；**交易所节假日顺延规则未建模**。
- `T = (到期日 - 当日).days / 365`，按**自然日**；`T <= 0` 的月份剔除。
- 到期月来自 `opt_basic.s_month`（`YYYYMM`），不使用交易所另行公布的到期日字段。

## 6. K0、OTM 链与 dK

1. 取该到期月全部有限行权价，`K0 = max{ K : K <= F }`（允许 `K == F`）。
   若 `F` 低于当日全部挂牌行权价，则 `K0` 不可选，该到期月无效。
2. OTM 链：
   - `K < K0`：使用 put 价格；
   - `K > K0`：使用 call 价格；
   - `K = K0`：使用 call 与 put 有效正价格的均值；只有一侧有效时用该侧。
3. 价格缺失或 `<=0` 的行剔除；有效链少于 2 个行权价或缺少 `K0` 时该日无效。
4. `dK` 按第 3.1 节：内部点半间距，端点半间距。

## 7. 缺失纪律与已知跳过日

**缺失即跳过：无有效链的交易日不填充、不插值、不外推、不跨日补值。**
日期与官方表对齐时取交集，任一侧缺失的日期不参与统计。

窗口内共 **4 个已知跳过日**，`default` 变体因此为 `648 - 4 = 644` 行：

| 日期 | 选中到期月 | 最小挂牌行权价 vs parity 远期价 | 结果 |
|---|---|---|---|
| `20150626` | 201507 / 201508 | 2.75 / 2.80 vs F=2.7309 / 2.7551 | 全部行权价高于 F，K0 不可选 |
| `20150824` | 201509 / 201512 | 2.15 vs F=1.9729 / 1.9429 | 全部行权价高于 F，K0 不可选 |
| `20150825` | 201509 / 201512 | 1.95 vs F=1.8148 / 1.7596 | 全部行权价高于 F，K0 不可选 |
| `20160107` | 201601 / 201602 | 2.20 vs F=2.1567 / 2.1184 | 全部行权价高于 F，K0 不可选 |

这 4 天均处于极端行情，数据源的挂牌行权价覆盖出现缺口：当日选中月份的全部
挂牌行权价都高于 put-call parity 隐含的远期价，导致既无法选 `K0`，也无法构造
合规 OTM 链。这是**数据源覆盖局限，不是计算异常**。注意 `20160107` 的 201603
月份虽有较低行权价，但按 30 天跨月规则选中的是 201601/201602，故仍跳过。

## 8. 变体清单

`scripts/qivix.py --suite` 输出 `default` 加 5 个单变量变体，共 6 个：

| `variant_id` | 覆盖 | 相对 default 的改动 | 用途 |
|---|---:|---|---|
| `default` | 644 / 648 | 无；`close`、`roll=7`、`fixed r=3%`、`two-consecutive` | 主口径 |
| `settle` | 644 / 648 | `price_source=settle` | 检验收盘价 vs 结算价敏感性 |
| `roll3` | 644 / 648 | `roll_days=3` | 更早展期 |
| `roll14` | 644 / 648 | `roll_days=14` | 更晚展期 |
| `rate_implied` | **488 / 648** | `rate_mode=implied`，`r` 界 `[-0.05, 0.20]` | 检验利率与远期价假设 |
| `trunc_zero` | 644 / 648 | `strike_truncation=zero-volume` | 检验零成交截断规则敏感性 |

`rate_implied` 的 488 行是实际可计算日；其余 **160 日** 缺失由两部分组成：
4 个基础跳过日 + **156 个回归利率越界日**。已逐日核验，156 个缺失日的无效
到期状态均为 `rate_out_of_bounds`，不是静默填充。

## 9. 第三方 HCVIX 线探测结论

曾评估把华创 HCVIX 作为第三条对照线。探测结论：

- 华创波指入口为**机构平台**，未发现公开、可稳定调用的低频取数接口；
- 在没有授权、没有可复现接口的情况下，不应抓取或伪造该序列；
- 因此**放弃第三线**，降级为“官方 iVIX vs 参数化自复现”的多口径对照，
  用 `default / settle / roll3 / roll14 / rate_implied / trunc_zero` 量化参数敏感性。

## 10. 复现命令

前置条件：

1. Tushare token 写入 `~/.tushare.token`（本仓库不含任何 token）；
2. 官方 iVIX parquet 已存在，默认
   `/root/.hermes/data/ivix_official_50etf.parquet`，至少含 `date, close`；
3. 当前目录为仓库根目录。

```bash
# 1) 采集：opt_basic + 648 个交易日的 opt_daily
python3 scripts/opt_daily_fetch.py \
  --start 20150626 --end 20180214 --data-dir data

# 2) 计算：default + 5 个单变量变体
python3 scripts/qivix.py --suite \
  --start 20150626 --end 20180214 \
  --data-dir data --out data/qivix_ts.parquet

# 3) 对照：官方窗口 vs 参数化复现，输出 JSON + Markdown
python3 scripts/ivix_compare.py \
  --data-dir data \
  --official /root/.hermes/data/ivix_official_50etf.parquet \
  --out-dir data/reports

# 4) 可视化：单文件静态 HTML（ECharts 内联，零外链）
python3 viz/build_ivix_compare.py \
  --data-dir data \
  --official /root/.hermes/data/ivix_official_50etf.parquet \
  --out data/dashboard/ivix_compare.html
```

回归测试（本文件写入时）：

```bash
python3 -m pytest tests/ -q
# 130 passed
```

可核对的产出规模：`qivix_ts.parquet` 共 3,708 行；`default` 644 行、
`rate_implied` 488 行、其余四个变体各 644 行。`reports/ivix_compare.json`
的 `overall_default_vs_official` 在 644 个对齐日上给出
`Pearson=0.9893`、`MAE=1.8421`、`RMSE=2.4629`、`mean_diff=-1.6863`（百分点）。
这些指标只描述“差异与参数敏感性”，**不构成对任何一方可靠性的判断**。

---

# Parametric iVIX Reconstruction for SSE 50ETF Options

> **Purpose**: this document specifies the data contract and algorithm implemented
> by `scripts/opt_daily_fetch.py`, `scripts/qivix.py`, `scripts/ivix_compare.py`,
> and `viz/build_ivix_compare.py`. Every number below can be recomputed with the
> commands in Section 10.
>
> **Read this first**:
> - The reconstruction follows the CBOE VIX white-paper model-free variance
>   swap framework, but it is **not the official iVIX**.
> - The official iVIX contract filters, quote-validity rules, holiday rollover,
>   and extreme-day handling are **not public**. This is a parametric
>   approximation and **does not represent the official methodology**; it must
>   not be treated as equivalent to official values.
> - Inputs are daily close/settlement prices only. **No bid/ask quotes exist**,
>   so the official mid-quote convention **cannot be reproduced**. This is an
>   explicit limitation, not something papered over.
> - The official series is used only for `2015-06-26 → 2018-02-14` (648 trading
>   days). All rows outside that window are discarded; in particular, the 2,113
>   non-null values after `2018-02-14` are an **unattributed third-party
>   continuation**.

## 1. Data Source and Window

| Item | Convention |
|---|---|
| Source | Tushare `opt_daily` (daily bars) and `opt_basic` (contract reference) |
| Exchange / product | SSE, 50ETF options; `opt_code = OP510050.SH` |
| Contract key | Tushare `ts_code`; `opt_basic` keeps only `opt_code` matches with `list_date <= window end` |
| Window | `20150626 → 20180214`, **648 trading days** (calendar from `scripts/trading_calendar.py`) |
| Price field | `close` by default; `settle` is a switchable alternative |
| Volume fields | `vol`, `oi`, `amount`; used only as a zero-volume truncation proxy, never in pricing |
| Token | Read at runtime from `~/.tushare.token`; never hard-coded or written to logs/stats |

Local snapshot checks after collection:

| Check | Value | Source |
|---|---:|---|
| Requested trading days | 648 | `opt_daily/fetch_stats.json: requested_days` |
| Successful fetches | 519 | `success` (the rest were resume skips) |
| Skipped (already present) | 129 | `skipped` |
| Gaps | 0 | `gap_dates` |
| Daily rows | 68,672 | `total_rows` |
| Contracts | 1,246 | `basic_contracts` |
| Daily files | 648 | `opt_daily/od_*.parquet` |

**Critical limitation**: `opt_daily` contains OHLC/settlement prices only. It has
**no bid/ask quotes**. The CBOE VIX white paper uses mid-quotes; this dataset
cannot reconstruct mid-quotes and cannot apply quote-validity rules to decide
whether a quote is usable. Consequently:

- The official mid-quote convention is **not reproducible** with this data;
- Only close or settlement prices can be used as proxies;
- `vol == 0` is used as a proxy for “no trade / no valid quote”. This proxy is
  not equivalent to a missing quote and may truncate a wing where volume is zero
  but a valid price still exists.

## 2. Official iVIX Source and Provenance

The official segment is fetched from akshare `index_option_50etf_qvix` and
persisted as parquet at `/root/.hermes/data/ivix_official_50etf.parquet` by
default, with columns `date / open / high / low / close`. It is not part of this
repository and must be supplied externally at runtime.

| Segment | Rows | Treatment |
|---|---:|---|
| Before `2015-06-26` | 91 (all close non-null) | **Not used** |
| `2015-06-26 → 2018-02-14` | **648** | **The only official segment**; used exclusively |
| After `2018-02-14` | 2,114 rows, of which **2,113 close values are non-null** | **Not used**; unattributed third-party continuation |

The last in-window value is `2018-02-14 close = 27.32`, matching the widely cited
official iVIX terminal value and serving as a right-endpoint cross-check. The 648
in-window rows line up with the Tushare trading-day count.

**Provenance discipline**:

- The official segment is managed as `provenance=official` (window only).
- The 2,113 non-null values after `2018-02-14` must **never** be presented as
  official iVIX. Any downstream use **must** carry
  `provenance=third_party_continuation` and state that its algorithm, compiler,
  and reproduction method are unknown.
- `scripts/ivix_compare.py` and `viz/build_ivix_compare.py` filter the official
  table to the window immediately after reading it. Out-of-window rows never
  enter comparisons, metrics, or charts.

## 3. Algorithm: CBOE VIX White-Paper Model-Free Variance Swap

### 3.1 Single-expiry variance

For one expiry, let:

- `T`: time to expiry (calendar days / 365);
- `F`: forward price for that expiry;
- `K0`: nearest strike at or below `F`;
- `Q(K_i)`: OTM option price at strike `K_i` (`K<K0` uses puts, `K>K0` uses
  calls, `K=K0` uses the mean of valid call/put prices);
- `r`: annualized risk-free rate (decimal).

The discrete variance formula is:

```text
sigma^2 = (2/T) * sum_i [ dK_i / K_i^2 * exp(r*T) * Q(K_i) ]
          - (1/T) * (F/K0 - 1)^2
```

Strike spacing `dK_i`:

```text
Interior: dK_i = (K_{i+1} - K_{i-1}) / 2
Left end: dK_1 = (K_2 - K_1) / 2
Right end: dK_n = (K_n - K_{n-1}) / 2
```

That is, endpoints use **half of the one-sided spacing**, and interior points use
half of the two-sided spacing.

### 3.2 30-day interpolation

Among expiries still alive on the valuation day, find the adjacent pair spanning
30 days (`T1 <= 30/365 < T2`):

```text
w     = (T2 - 30/365) / (T2 - T1)
var   = w * var1 + (1 - w) * var2
qivix = 100 * sqrt(max(var, 0))
```

- If only one expiry is valid, use its variance directly with `w_near = NaN`.
  **No cross-day or cross-expiry extrapolation** is performed.
- If the roll rule discards the front month and both remaining expiries are
  longer than 30 days, the linear weight can exceed 1, which is a linear
  short-end extrapolation. This is a known limitation of the 30-day target when
  short-dated data are insufficient.
- `qivix` is in **percent annualized volatility** (`27.32` means 27.32%), unlike
  the decimal annualized IV convention used elsewhere in this repository.

### 3.3 Relationship to the official convention (required in both languages)

**The official iVIX algorithm is not fully public; this reconstruction is a
parametric approximation and does not represent the official methodology.**
Known-unknowns include the official contract filters and roll rule, mid-quote and
quote-validity treatment, holiday expiry rollover, extreme-day handling, and
whether zero-volume strikes are filtered. Therefore `qivix` is suitable only for
parameter-sensitivity comparisons on the same underlying data; it is not a
substitute for official iVIX as an authoritative indicator.

## 4. Switches and Defaults

| Switch | Default | Alternatives | Meaning | Limitation |
|---|---|---|---|---|
| `--price-source` | `close` | `close` / `settle` | Option price source | Neither is a mid-quote; no bid/ask exists |
| `--roll-days` | `7` | Any non-negative integer (variants use 3/14) | Discard the front month when its remaining calendar days `<= N`; use the original far and next-far months | “Official 7-day roll” is a **rumour, unverified** |
| `--rate-mode` | `fixed` | `fixed` / `implied` | `fixed` uses a constant rate; `implied` back-solves `F` and `r` by put-call parity regression | `implied` is sensitive to chain quality; skips when `r` is out of bounds |
| `--rate` | `0.03` | Any finite decimal | Annualized rate for `fixed` mode | 3% is an assumption, not an official parameter |
| Implied `r` bounds | `[-0.05, 0.20]` | Fixed bounds | A regression `r` outside the bounds invalidates that expiry; either side out of bounds skips the day | Bounds are analyst risk controls, not official rules |
| `--strike-truncation` | `two-consecutive` | `two-consecutive` / `zero-volume` | Truncate each wing outward from `K0` by zero-volume runs | `vol==0` is only a proxy for “no trade / no valid quote” |

Forward and rate conventions:

- **fixed**: among paired call/put observations for the expiry, choose the strike
  with the smallest `|C-P|` and back out `F = K + exp(r*T) * (C-P)`; `r` is the
  `--rate` value.
- **implied**: regress `y = C-P` on `x = K` from
  `C-P = exp(-r*T) * (F-K)`. The slope is `-exp(-r*T)` and the intercept is
  `exp(-r*T) * F`, so `r = -ln(-slope)/T` and
  `F = intercept / exp(-r*T)`. Fewer than two valid pairs, a non-positive slope,
  `F<=0`, or an out-of-bounds `r` all cause a skip.
- Rows with missing or `<=0` prices are dropped while building the OTM chain. At
  `K0`, if at least one of call/put has a valid positive price, their available
  mean is used.

## 5. Expiry Rule

- SSE 50ETF options expire on the **fourth Wednesday** of the expiry month.
- Only the calendar rule is modelled; **exchange holiday rollover is not
  modelled**.
- `T = (expiry - valuation day).days / 365`, using **calendar days**; months with
  `T <= 0` are dropped.
- Expiry months come from `opt_basic.s_month` (`YYYYMM`), not from a separate
  exchange-published expiry-date field.

## 6. K0, OTM Chain, and dK

1. Take all finite strikes for the expiry and set `K0 = max{ K : K <= F }`
   (allowing `K == F`). If `F` is below every listed strike, `K0` cannot be
   selected and the expiry is invalid.
2. OTM chain:
   - `K < K0`: use put prices;
   - `K > K0`: use call prices;
   - `K = K0`: use the mean of valid positive call and put prices; if only one
     side is valid, use that side.
3. Drop rows with missing or `<=0` prices. A day is invalid if the chain has fewer
   than two strikes or lacks `K0`.
4. `dK` follows Section 3.1: half-spacing at endpoints and at interior points.

## 7. Missing-Data Discipline and Known Skip Days

**Missing means skip: a day without a valid chain is never filled, interpolated,
extrapolated, or carried forward.** Date alignment with the official series is an
intersection; any day missing on either side is excluded from statistics.

There are **4 known skip days** in the window, so the `default` variant has
`648 - 4 = 644` rows:

| Date | Selected expiries | Min listed strike vs parity forward | Outcome |
|---|---|---|---|
| `20150626` | 201507 / 201508 | 2.75 / 2.80 vs F=2.7309 / 2.7551 | All strikes above F; no K0 |
| `20150824` | 201509 / 201512 | 2.15 vs F=1.9729 / 1.9429 | All strikes above F; no K0 |
| `20150825` | 201509 / 201512 | 1.95 vs F=1.8148 / 1.7596 | All strikes above F; no K0 |
| `20160107` | 201601 / 201602 | 2.20 vs F=2.1567 / 2.1184 | All strikes above F; no K0 |

All four days are extreme-market episodes where the data source's listed-strike
coverage has a gap: every listed strike in the selected month is above the
put-call-parity forward, so neither `K0` nor a compliant OTM chain can be built.
This is a **data-coverage limitation, not a calculation fault**. Note that on
`20160107` the 201603 month does contain lower strikes, but the 30-day bracketing
rule selects 201601/201602, so the day still skips.

## 8. Variant Inventory

`scripts/qivix.py --suite` emits `default` plus five one-factor variants, six in
total:

| `variant_id` | Coverage | Change from default | Purpose |
|---|---:|---|---|
| `default` | 644 / 648 | None; `close`, `roll=7`, `fixed r=3%`, `two-consecutive` | Primary specification |
| `settle` | 644 / 648 | `price_source=settle` | Close vs settlement sensitivity |
| `roll3` | 644 / 648 | `roll_days=3` | Earlier roll |
| `roll14` | 644 / 648 | `roll_days=14` | Later roll |
| `rate_implied` | **488 / 648** | `rate_mode=implied`, `r` bounds `[-0.05, 0.20]` | Rate and forward assumption sensitivity |
| `trunc_zero` | 644 / 648 | `strike_truncation=zero-volume` | Zero-volume truncation sensitivity |

The 488 `rate_implied` rows are the actually computable days. The other **160
days** split into 4 base skip days plus **156 regression days with an
out-of-bounds rate**. Day-by-day verification confirms every one of the 156 is
`rate_out_of_bounds`; none was silently filled.

## 9. Third-Line HCVIX Probe Conclusion

A third comparison line using Huachuang HCVIX was evaluated. Findings:

- The Huachuang volatility-index entry point is an **institutional platform**;
  no public, stable low-frequency data API was found;
- Without authorization and a reproducible interface, the series should not be
  scraped or fabricated;
- The third line was therefore **abandoned**, downgrading the design to an
  “official iVIX vs parametric self-reconstruction” multi-specification
  comparison using `default / settle / roll3 / roll14 / rate_implied /
  trunc_zero` to quantify parameter sensitivity.

## 10. Reproduction Commands

Prerequisites:

1. Write the Tushare token to `~/.tushare.token` (this repository contains no
   token);
2. Make the official iVIX parquet available, by default at
   `/root/.hermes/data/ivix_official_50etf.parquet`, with at least
   `date, close`;
3. Run from the repository root.

```bash
# 1) Collect: opt_basic plus opt_daily for 648 trading days
python3 scripts/opt_daily_fetch.py \
  --start 20150626 --end 20180214 --data-dir data

# 2) Compute: default plus five one-factor variants
python3 scripts/qivix.py --suite \
  --start 20150626 --end 20180214 \
  --data-dir data --out data/qivix_ts.parquet

# 3) Compare: official window vs reconstruction; JSON + Markdown
python3 scripts/ivix_compare.py \
  --data-dir data \
  --official /root/.hermes/data/ivix_official_50etf.parquet \
  --out-dir data/reports

# 4) Visualize: single-file static HTML (inlined ECharts, no external links)
python3 viz/build_ivix_compare.py \
  --data-dir data \
  --official /root/.hermes/data/ivix_official_50etf.parquet \
  --out data/dashboard/ivix_compare.html
```

Regression tests (as of this document's snapshot):

```bash
python3 -m pytest tests/ -q
# 130 passed
```

Checkable output sizes: `qivix_ts.parquet` has 3,708 rows; `default` 644,
`rate_implied` 488, and the other four variants 644 each. On 644 aligned days,
`reports/ivix_compare.json` reports
`Pearson=0.9893`, `MAE=1.8421`, `RMSE=2.4629`, `mean_diff=-1.6863` (percentage
points) for `overall_default_vs_official`. These metrics describe **differences
and parameter sensitivity only**; they are not a reliability judgement about
either series.
