# 多指数分析与自包含报告分批记录

依据[实施及验收方案](../MULTI_INDEX_ANALYSIS_IMPLEMENTATION_PLAN.md)，从 v1.2.0 开始。保留已有的两份设计和路线图修改。所有证据根目录为 `reports/audit-evidence/multi-index/20261219`，记为 `$out`。本机无法连接用户级 systemd，重任务一次一个，使用以下前缀。超时后先检查日志再续跑。

```bash
out=reports/audit-evidence/multi-index/20261219
run_multi_check() {
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2 ARROW_DEFAULT_MEMORY_POOL=system timeout -k 5s 1800 prlimit --as=2684354560 -- .venv/bin/python "$@"
}
```

## A　原版与材料登记

- 单个日线归档与输入先行回读成功。两次执行 `run_multi_check -m scripts.verify_multi_index freeze --out "$out"` 的 inputs.json 摘要均为 `b4e0c7001bb9da1e6dd0033f00c58d68a63321a6da89f488261e06c8b38286a3`。脚本使用只读快照接口。
- M1 原件及快照 10/10，独立扫描确认后原始最低价的预期 5/5，其中 3 次越界。M2 日期与原栏 140/140，收盘收益 8/8。M3 读回 3/3 个源并登记精确请求，准备后覆盖待回放。M4 固定用例文本，故障与页面走查待执行。原始发行和模拟回放分列。
- 修改包之前对 tests 下 test_cli、test_history、test_review_followup、test_brief、test_replay_and_reports 执行 `-k 'daily_cli_runs_real or symbol_only or tushare_failure or watchlist or no_candidates or stale_snapshot'`，11/11 通过，83 项未选，非全量。保存 baseline.xml、baseline.log 及原版本源码归档 baseline.tar.gz。
- 追加的原命令记录脚本初次缺少仓库根导入路径，设 PYTHONPATH=. 后重跑上述 11/11 通过，cli-golden.jsonl 有 23 次调用记录。新增 test_multi_index_contract.py 的日期缺失、重复定位及快照缺失 3/3 通过。下一步进入 B。

## B 与 C　清单和调度

- cli/watchlists.py、cli/main.py 及本地忽略项。test_multi_index_cli.py 首轮 3/3，覆盖并发写、配置目录、清单错误原子性、分组及别名。无参数与多代码调用接线随 D 的展示出口一起走查。
- cli/multi_index.py 和原 _automatic 流程共用分时调度。test_multi_index_run.py 与 test_cli.py 中 independent_markets、symbol_mode、daily_commands 匹配项 15/15，含同一 UTC 截止、沪市休市、美国盘中、日线与盘中独立失败。原件等价与真实入口仍待 G 验收。

## D　展示接入中

- schemas/multi_index.py、multi_index.py 与 visualization/multi_index.py 建立模型和展示。首次 PYTHONPATH=. run_multi_check "$out/probe.py" 对 M1 的 10/10 个原件完成模型读回，5/5 日线的越界与价位归属符合预期。原 history_reading 在搜索受限时未显示备选升格，已另取 previous.structure_change，待页面核对。
- 本机可用浏览器 ~/.cache/ms-playwright/chromium_headless_shell-1187/chrome-linux/headless_shell，Node 的 Playwright 模块在 ~/.npm/_npx/fd3bca3c548369c0/node_modules/playwright。后续先接批次存储、CLI 和 M1 样例，再做浏览器与打印走查。

D 接线后首次 test_multi_index*.py 与 test_cli.py 为 41/41 通过，详见 D.log。使用隔离目录和模拟入口。首次 --output-dir 冒烟发现配置不可变，已改用独立设置副本并重跑。M1/multi/runs 下有第一份原件汇编，最终以 G 批重新生成并核对的样例为准。E 按周期比较正在实现，仍需验证缓存和前批。

## E　复用及对照检查点

首次隔离回放 E.py 取 000688.SH 2026-09-03 截止，连续两次为 PUBLISHED、REUSED，收盘均为 1611.165，分析为 SEARCH_LIMITED，归档摘要均为 720cf79baa8e52fcbeed33349f89e47ae6f73551be589ef501388dc3a0e5618a。仅冻结序列启用该捷径，实时请求沿用行情层校验和既有发行登记，避免跳过模型时效和历史核查。test_multi_index*.py 阶段 13/13。下一步接六类比较、扩充断点与缓存反例，再完成 G 集成。

## F 与 G　初步检查

- multi_compare.py 已接入六项描述统计。首次 test_multi_index*.py 14/14，含并列、风格重叠、先后反转和 t−10 缺槽。M2 四组实际数字和更多边界待复验。
- scripts/verify_multi_index.py replay --smoke 先跑 000688.SH 的 09-03，按组跑、物理前缀、单独和倒序逐项检查，读取 smoke.log。检查通过后执行无 --smoke 的 32 格并补 M3、M4。浏览器走查脚本在 $out/browser.cjs。M1 的可移植单文件为 $out/example.html。

- 首轮 09-03 的科创 50 冒烟 4/4 通过。初次四指数回放于 20/32 后停止，原始失败保留在 study.log。09-04 第二天未能读回截断前缀。逐字段复查发现 physical_prefix 沿用未来 basis_date，美股另含未来辅助栏。现以 validated_prefix 同时截断价格及辅助序列，修正尾部基准日期，完整模型验证后再归档。未放宽比较签名。四份 09-03 前缀读回校验 4/4，重跑用 study/validated-prefix 独立目录。原测试临时目录内的错误前缀仅作反例。
- 正常入口模拟、强刷及单项修订后 test_multi_index*.py 为 16/16，见 E-test.log。首轮 Chromium 依赖使用本机缓存的共享库和中文字体，受限环境内禁止启动浏览器，在 systemd 限额下完成本地浏览器测试。1360、1024、390 像素宽及禁脚本共 4/4 通过，首次截图发现观察栏过长，缩短重复的单项摘要，保留详情。
- 当前回放的统一时钟为各信号日最后一项原价的名义可用时点，各指数另设收盘上限。修复后第二天四项完整前缀全部与组合一致。新增 E 的真实模拟提供商路径、单项修订和强刷测试通过。失败的旧 prefix 目录不进入分母。

### G　集成与证据

- 第二次运行 study2.log 已完成 32/32 格，包括 4 个指数 × 2 天 × 4 种顺序与输入。每格额外读取核验缓存，签名含原始行情标识、价格、候选、完整周、两档观察、预案和前次结论。9 月 4 日的 8 个收益率及分市场排名符合方案。M3 三组 15 分钟实际为 1135、649、1261 栏，缺口数 0、0、6。前两项搜索受限，NDX 返还 INSUFFICIENT_DATA，三份都有独立的小时背景。check.log 读回 M1 5/5、M2 32/32、M3 3/3。
- 默认自选支持根参数，加入 rebuild、校验清单数量、目录越界和分组稳定性测试。combined.log 的原 CLI 与新增定向测试 49/49。补充首页重建和路径反例后，多指数测试 target2.log 22/22。全量离线分母由 offline/suite.json 登记，指纹变化需独立目录重建。
- 样例阅读预期为五个下跌锯齿 ABC，科创 50 和科创 100 仅观察，上证、中证 1000 和创业板原阶段需重数。上证 3455.036 归第 3 名，科创 100 盘中备选升格，创业板有 16 栏修订。五个都没有生效预案。NDX 五日相对 SPX 更强、二十日更弱。这里是历史读档与工程走查，不代表当下行情或用户试用意见。

### 全量离线回归与时钟修复

- 第一轮 offline 台账到第八批为 1919/2129 通过、1 项失败、209 项未执行。pass-8.log 记录 US23H 测试把 12-19 的真实发行结束时间与 12-15 的模拟撤销时间混用，触发正确的时序拒绝。仅在 test_us23h_acceptance.py 将发行结束时钟也固定为模拟资格时间后 500 毫秒，另外断言采用时刻，撤销仍在 1 秒后。原验收项独立重跑 1/1 通过。未改动美股准入代码。
- 测试指纹改变，改用 offline-final 全新台账。避免复用旧分母。首轮检查另外发现卡片窄屏保留了表头，已修正卡片排序和样式。价格覆盖与浪型可用性独立判断，可信价格不会仅因缺少浪型而被排除。

## 2026-12-20　最终验收

本节为最终结果。上面的早期检查点、失败记录及修复过程供追溯。复跑用命令如下，历史文件只从原缓存读取。若在另一次开发中执行，请用新的证据目录并先冻结当时的输入。

```bash
run_multi_check -m scripts.verify_multi_index replay --out "$out/final"
run_multi_check -m scripts.verify_multi_index check --out "$out/final"
run_multi_check -m scripts.verify_search_usability_offline --out "$out/offline-final" --batch-size 240
.venv/bin/ruff check src tests scripts
.venv/bin/ruff format --check src tests scripts
git diff --check
```

| 批次 | 最终结果 | 本地证据，路径以 $out 为起点 |
| --- | --- | --- |
| A | 初始封存摘要保留，最后一次回放使用其原样副本。原版命令 11/11，历史原件 10/10，四个指数 140/140 标的日，三组盘中 3/3 | inputs.json、final/inputs.json、baseline.xml、cli-golden.jsonl |
| B | 默认自选、配置目录、命名组、导入、错误回滚、并发锁、CLI 及旧命令兼容通过 | offline-final 下 test_multi_index_cli、test_cli 及 test_history 的记录 |
| C | 真实命令入口使用模拟行情，验证部分失败、截止、历史、强刷和只读查看。额外边界 5/5，包含纽约半日市闭市前后、感恩节和沪市午休及下午。可运行的时段特意注入来源错误，FAILED 表示确实尝试，CLOSED 表示跳过 | final/calendar.log、test_multi_index_run、test_daily_readiness |
| D | 五项、四周期、主选与备选归属通过。损坏收据和截短端点及确认栏均未获准。对全部未变、单行原件变化、单项缺日线、单项缺盘中、全部失败逐一核对，均保留 5 行。相同字段逐项检查终端、HTML、Markdown 和 JSON | final/example.html、final/walk.log、final/oracle.log、final/M1/multi/runs |
| E | 全新目录四条链冷跑 32/32，逐项核验复用 32/32。batch、validated-prefix、single、reverse 四个隔离 history.sqlite3 各有 8 条记录且摘要均唯一。另核对修改一个输入只重算该项、强刷重算、同栏、乱序完成、首页重建、异常写入 | final/study/observations.json、final/replay.log、test_multi_index_changes、test_multi_index_report |
| F | 两市场各自比较。8/8 收益率与登记值一致。NDX 对 SPX 五日约 +0.28747 个百分点，二十日约 −0.09614 个百分点。缺中间日只排除二十日。方向、形态、事件时序、突破与风格另以控制数据验证。历史样本搜索受限，不据此声称方向同步或实际领先 | final/study/batch/reports/multi/runs、final/oracle.log、test_multi_index_comparison |
| G | M1 5/5、M2 32/32、M3 3/3，NDX 六处缺槽降级生效。9 个串行分块、2,129/2,129 全量离线通过，含 22 项新增多指数测试。最终所有 M2 报告清单的包指纹与全量台账相同。Ruff 检查和 354 个文件格式通过，差异空白检查通过 | final/check.log、final/minutes/evidence.json、offline-final/suite.json、offline-final/summary.json、offline-final/attempt-*/events.jsonl |

浏览器使用离线 Chromium，进程组上限 2560 MiB。复验了 1360、1024、390 像素窗口、1 和 20 行夹具及禁脚本模式，6/6 通过。切换视图、键盘展开、筛选、还原、打印全名单和单文件打开可用。独立的最终网页、五页打印件、桌面和手机截图分别为 `final/example.html`、`final/print.pdf`、`final/screen-1360.png` 和 `final/cards-390.png`。最终 M2 第二天组合网页在 `final/study/batch/reports/multi/runs/1c02eccc9a1e4414b36aa9db5709a53a/index.html`。所有大文件保留在本机忽略目录。

性能记录见 final/metrics.log 和 final/walk.log。读取原归档并构建汇总时，1 项首行 1.105 秒、总计 1.207 秒、读回 0.009 秒，峰值 206356 KiB。5 项首行 1.091 秒、总计 4.311 秒、读回 0.043 秒，峰值 216080 KiB。20 行展示夹具单独渲染约 0.015 秒、429546 字节，测量进程峰值 150048 KiB。这里的首行为内存中得到首个可读结果。统计不包含联网行情或从头搜索波浪。未设置速度倍率要求。

仅对明确阶段退出条件和完整见证做轻量核对。冻结输入可复用通过历史登记和快照校验的原件，实时请求保留原行情刷新和发行流程，不承诺跳过新时钟下的计算。M1 各项时间不同，M2 为名义时钟，独立模拟没有真实账户或当下行情验证效力。未启动前向采集、调度和 Modal，未评估交易收益或进行真人可用性试验。提交、推送与发版仍需另行授权。

## 代码审查后复核

- 85/85 项定向离线测试通过，范围为 `test_multi_index*.py`、`test_cli.py`、`test_automatic_recap.py`、`test_us_index_reference.py` 和 `test_index_plans.py::test_unpublished_index_analysis_never_activates_a_plan`。覆盖未发行的预案、首页及目录写入失败回滚和重试、目录结构错误、仅 init 时的批量选项、M3 台账损坏。本次未重跑全量。
- 原始 `final/minutes/evidence.json` 没有路径。保留该记录，将原批量与单项各三份分钟报告复制到 `$out/review-f7wpr35x`，逐项匹配旧记录后补记相对路径和两个截止。执行 `run_multi_check -m scripts.verify_multi_index check --out "$out/review-f7wpr35x"`，M1 5/5、M2 32/32、M3 3/3。核验使用已有快照和报告，未重新采集。新运行的 `minutes` 直接生成含路径记录。
- 临时副本上分别替换报告摘要、缺栏数、信号和背景截止，另移走一份批量报告，5/5 均被拒绝。
