# qora-options

上交所期权隐含波动率数据采集与可视化项目。

## 核心功能

- **数据采集**：每日自动抓取上交所期权链（IV、VRP、skew），支持用户自行定时调度
- **曲面可视化**：60 交易日 IV 曲面动画（ECharts GL + ECharts），移动端友好
- **回测分析**：ETF 覆盖率备兑策略回测（510050/510300），产出年化收益、最大回撤、夏普
- **每日报告**：21:30 / 07:30 两次推送 IV 采集进度

## 快速开始

1. 定时任务（已配置）：
   ```
   30 21 * * * /bin/bash /root/.hermes/scripts/run_gapfill.sh
   30 7 * * * /bin/bash /root/.hermes/scripts/run_gapfill.sh
   ```

2. 手动合并历史数据：
   ```bash
   python3 merge_iv.py
   ```

3. 生成每日看板：
   ```bash
   python3 build_mobile.py
   ```

4. 查看 60 日 IV 曲面动画：
   打开 `surface_anim.html`（本地双击或放在 Web 服务器上）

5. 运行回测（需自行检查依赖）：
   ```bash
   python3 run_backtest.py  # 如存在
   ```

## 文件说明

| 文件 | 说明 |
|---|---|
| `merge_iv.py` | 合并所有日IV parquet，输出 874886 行 × 2870 交易日 |
| `build_mobile.py` | 生成移动端看板 index.html（1 张演示规模） |
| `progress_report.py` | 2小时进度报告脚本 |
| `daily_journal.py` | 每日决策日志记录器 |
| `build_surface_anim.py` | 数据→JSON + HTML 渲染脚本（60日动画生成） |
| `test_surface_anim.py` | Playwright E2E 测试 harness |
| `surface_anim.html` | 60 日 IV 曲面动画页面（155KB，零外链） |
| `surface_mobile.png` | 移动端曲面预览截图 |
| `anim_frame1.png` / `anim_frame2.png` | 努画两帧验证截图 |

## 许可证

MIT License（或根据实际情况自行声明）
