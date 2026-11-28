# 经典波浪 T6 整体验收

范围限于第 12 版经典规则中适用于单一现货股票指数的内容，不包含其他流派、实盘执行或收益证明。理论正确性、日用候选验证和研究结果分别记录。[逐项台账](2026-11-27-wave-theory-assertions.md) · [日用 v2](../protocols/elliott-wave-release-acceptance-v2.md)

## 基线问题逐项复验

保留 [v0.8.0 的原始 B1–B15 判例](2026-11-27-wave-theory-baseline.md)。下面每条都把原缺口绑定到本版规则与正式路径的证据。旧模式保留其历史结果，不用新版回写旧报告。

| 判例 | 本版复验结果 | 证据 |
| --- | --- | --- |
| B1 | 扩散楔形的规范轨宽可通过，两个长度比较或轨线交叉的反例不通过。角色另证。 | [M08 边界、日周发行](../../tests/test_classical_diagonal_boundaries.py) |
| B2 | 收缩终结楔形的短结束可证，但必须有末腿锯齿。收缩引导、扩散终结不借用例外。 | [M11 末腿](../../tests/test_classical_b13_archive.py) · [涨跌触线](../../tests/test_classical_diagonal_boundaries.py) |
| B3 | X 仅回撤 20% 不因旧 50% 门槛被拒。双锯齿仍需各固定组件符合完整分组。 | [C12 端点与报告](../../tests/test_classical_compound_endpoints.py) · [实际组件](../../tests/test_compound_capacity.py) |
| B4 | 旧 10% 与 C 必须靠近 A 的阈值不再否决合法平台。把 B 的位置、C 的位置和真实 3–3–5 分开。 | [C03–C05](../../tests/test_classical_flat_issuance.py) |
| B5 | 同输入的根搜索与区间认证走同一截短路径，有、无末五浪证明分别核对。 | [X01、M06](../../tests/test_classical_root_interval_parity.py) |
| B6 | 三角形方向未证时不假定单向短推。仅在可核父位、正确级别及后续推进条件下给特定投射。 | [G10 自动日周归档](../../tests/test_period_triangle_thrust.py) · [后续越轨](../../tests/test_triangle_thrust_issuance.py) |
| B7 | 日用入口和显式历史配置分开。旧设置不需要改数据源、目录或格式，候选安装保持这种差异。 | [入口与配置](../../tests/test_cli.py) · [候选包验证](2026-11-27-wave-theory-implementation.md#t5-隔离候选的日用入口与迁移) |
| B8 | 真实内部 B 的 152 可由同腿平台解释，父推动正统端点保留 150/137。119 影线仍违反浪 4 与浪 1 的独立边界。 | [F04 原始行情与归档](../../tests/test_orthodox_endpoint_issuance.py) |
| B9 | 楔形重叠和第三腿短于第一腿为有出处的指引，独立的最短浪、轨宽及几何界限仍有效。 | [M08/M09](../../tests/test_classical_diagonal_boundaries.py) |
| B10 | 锯齿 B 恰触允许、越一档拒绝。短 C 与其内部截短分别查证，两者不互推。 | [C01–C02](../../tests/test_classical_zigzag_issuance.py) |
| B11 | 平台 B 九成为硬下限。等于 105% 不贴扩散，越一档且 C 推进才贴。C 临近 A 的边界为分型或指引。 | [C03–C05](../../tests/test_classical_flat_issuance.py) |
| B12 | 扩散 B/C/D 分别检查精确 1–1.5 比率及同向推进。收敛 E 可触 C、不可越，A–C 越轨另记。 | [C06、C08、C15](../../tests/test_classical_triangle_boundaries.py) |
| B13 | 同一段的两个真实 ABC 归属分别证明，不压成一个。跨度同档不等于同相对浪级。 | [X01 多父路径](../../tests/test_classical_b13_archive.py) · [F03 跨时框](../../tests/test_intraday_proof_memo.py) |
| B14 | 细尺度的 150 与粗尺度的 152 均可发现，但后续确认栏不可提前入场。 | [F04 多尺度前缀](../../tests/test_orthodox_endpoint_issuance.py) |
| B15 | 平台不能替代经典三角形的复杂腿。四条单锯齿与唯一复杂腿的真实证据、替换和嵌套反例各自验证。 | [C09 日周发行](../../tests/test_period_triangle_subdivision.py) · [平台反例](../../tests/test_compound_capacity.py) |

## 来源到实现，以及实现到来源

冻结目录有 26 个来源记录、61 组、120 条原子断言和 30 个不同的生产路径。25 个来源有直接断言。序、致谢及后记的第 26 项有出处但只作版本说明。四项版本差异各有归属。全书章节处置包括数学史、独立周期、历史例证和商品特例，不用不适用项冲抵单指数验收。[来源及排除范围](../protocols/elliott-wave-theory-coverage.md) · [机器目录和独立预期](../protocols/elliott-wave-clauses-v1.yaml)

反向按生效的判据归类。`ORDER` 与 `DIRECTION_*` 属端点序、方向和模板语法。`SEGMENT_EXTREMA_*` 的经典路径保留待证明义务，不能把内部真实极值当作硬违规。普通驱动和楔形的 2/3/4 边界、末腿推进与例外、实际影线及百分比长度上限对应 M01–M02、M06、M08–M11。锯齿 B、平台 B、顺势和短 C 的局部结构分别对应 C01–C05。三角形的轨、边界、净回撤、比率及父位对应 C06–C10、C15。整组组件和作用位置来自 C11–C14。锚距、候选留存、容量、证据时钟、报价精度及搜索上限是分别声明的工程适用条件，不是书中的价格规则。[完整规则](../../src/elliottwaver/engine/rules.py) · [根快速拒绝](../../tests/test_root_rule_deferral.py) · [父位语法](../../src/elliottwaver/engine/templates.py) · [容量与待证](../../tests/test_mandatory_span.py)

旧的组级 `X_ORIGIN`、`X_RETRACE`、`Y_BEYOND_W`、平台 `C_NEAR_A`、楔形 `W4_OVERLAP` 硬记录不用于新版经典数浪，历史专用分支保持可复现。质量分、拟合、锚点和 Top-K 控制搜索域或显示排序，不能用来宣布未见数法违反硬规则。[有限域收录与拒绝](../../tests/test_root_frontier.py) · [外观指引与硬规则隔离](../../tests/test_classical_wave_appearance.py)

## 非留出的独立读图与分歧

复核者记录为服务内的 Codex OHLC 独立读图，不代表外部人工评阅。先从匿名 CSV 定位原始栏和手算边界，封存三份数法后才读取对应候选端点。材料不含候选、绝对浪级推断或下一根行情，不作识别率统计。校验得到 `LABELS_RECORDED_NOT_SCORED`，三张图均提交，分歧保留。

| 样本 | 独立读图与候选差别 | 处置 |
| --- | --- | --- |
| 科创 50 急跌日 | 独立关注 710→729 的局部 A–B–C 候选。若把 727 定为普通推动浪 4，其低 1424.841 进入 720 的首浪高 1433.574。发行主选为更早的向下锯齿，向上的备选同样使用 729 高点，但末端仍未确认。 | 局部与较宽区间并列，不能据此证明短窗 C 细分。原报告没有确认被手算拒绝的普通推动。 |
| SPX 横盘日 | 独立关注 234→241→244 的向下锯齿前缀。B 回升约 82.54%，不满足平台的 B 端点条件。发行主选为结束于 234 的较宽收缩楔形轮廓。第 4/2、5/3 点数收缩，第三/第一不是典型的长短关系但不是硬失败。 | 局部回撤与较宽的前序驱动处于不同阶段。原报告把楔形细分保留待证。 |
| SPX 15 分钟 | 手算的局部上涨 0–4 骨架和下行调整备选，与程序较宽的上涨 W5 起点不同。两者都涉及第 629 栏 7754.67。 | 程序较宽的数法仍待证并标搜索受限。局部反弹不证明新高，也不用局部价格否决不同级别的旧端点。 |

数法及验证回执见 `reports/wave-theory-validation/release-audit/independent-ohlc-labels.json`。不能把三格对照外推为准确率、概率或自然前向表现。

## SPX 周线补证

保留原 79 个完整周的 `UNCLEAR` 归档。Yahoo 指数日线原来固定请求两年，忽略历史起始。已改为交易所本地日期的显式起止请求，结束日之后的午夜作为独占上界。盘中来源窗口不变，旧日线源缓存身份与新请求分开。独立测试跨 DST 核对 UTC 请求边界，另验供应商超范围晚栏不入分析。

[补充登记](../protocols/elliott-wave-weekly-supplement-v1.json)固定同一 2026-05-29 校订周截止和 Yahoo 原始响应摘要。实际 1,357 根原始日栏生成 282 个完整周，同一周末原始日栏和派生周栏身份与短窗相同。隔离候选结果为 `OK`、三张卡、无搜索截断，终端、Markdown、HTML 和 JSON 已读回。没有请求边界以后或正式留出的 OHLC，未把下载时刻当作当时的实时发行。[Yahoo 原生 ^GSPC 日线查询](https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?interval=1d&period1=1609736400&period2=1780113600) · [供应商回归](../../tests/test_yahoo_provider.py)

## 最终候选的日用复验

在仓库外构建并安装 `elliottwaver-0.9.0-py3-none-any.whl`，SHA-256 为 `3419e592c67fd9919062437e42ce2dde330aae6c384c249f72259cc3eb05a43f`。逐字节核对 106 个 Python 模块与安装包一致。首轮回归所用包与最终包的 106 个模块及项目元数据源文件一致，zip 内容只差 README 说明所在的 `METADATA` 和其 `RECORD` 校验条目。[候选构建](../../scripts/stage_wave_theory_day_use.py)

8 个模拟时钟场景全部通过，9 份完整回执读取成功，单代码从输入到报告可读为 1.58–2.77 秒。包含盘前、待首栏、盘中、午休、收盘后、休市、盘中源失败和已有配置。正式 v0.8.0 wheel 跨版探针保留了旧触发栏和 2024-09-25 旧期限，等待计划只取消一次，旧盘中回执不能认领新版预案，12 件旧归档未修改。这些是模拟到达时钟，不是自然前向样本。 [日用探针](../../scripts/verify_wave_theory_day_use.py) · [迁移探针](../../scripts/probe_index_plan_migration.py)

| 冻结格 | 周期 | 读回结果 | 卡片 | 完整命令用时 |
| --- | --- | --- | ---: | ---: |
| 科创 50 趋势日 | 日 | `SEARCH_LIMITED` | 3 | 11.86 秒 |
| 科创 50 急跌日 | 日 | `OK` | 3 | 9.14 秒 |
| SPX 横盘日 | 日 | `OK` | 3 | 3.76 秒 |
| 科创 50 完整周 | 周 | `OK` | 3 | 2.48 秒 |
| SPX 原短窗 | 周 | `UNCLEAR` | 0 | 0.89 秒 |
| SPX 同截止长窗补证 | 周 | `OK` | 3 | 2.35 秒 |
| 科创 50 盘中 | 15 分钟 | `SEARCH_LIMITED`，60 分钟背景可用 | 3 | 35.47 秒 |
| SPX 盘中 | 15 分钟 | `SEARCH_LIMITED`，60 分钟背景可用 | 3 | 9.05 秒 |
| NDX 真实缺栏 | 15 分钟 | `INSUFFICIENT_DATA`，明确标缺栏 | 0 | 4.36 秒 |

冻结路径包含本地快照读回和正式发布，不含实时联网取数。全部报表可读，冻结探针无超时，单进程峰值约 375 MiB。最慢的科创 50 盘中格读快照约 0.29 秒，分析约 33.90 秒，发布约 0.45 秒。有三张可核对的卡和明确的截断说明，不算作全搜索完成。九个实测项的注册、分阶段时间、持久化原件及压缩包摘要在 `reports/wave-theory-validation/release-audit/final-runtime-matrix.json` 和同目录的 `release-packets.tar.gz`。[冻结入口探针](../../scripts/verify_wave_theory_frozen_cli.py)

全量离线测试的 1,656 个独立用例全部通过。单进程首轮触及保护时限，按原收集 ID 续跑，改正受实际收件、保留多父位及 wheel 测试环境影响的测试设置后重跑失败项。不放宽任何产品检查。该时限不作为报告性能门槛。两轮大回归和最后实跑均在 2 GiB、零 Swap 作用域内，最大作用域峰值为 1,565,306,880 字节，未发生 OOM。Ruff、格式、依赖和 Git 差异检查通过。分组与原始收据见 `final-regression-ledger.json` 和各 `final-pytest*.log`。[报告目录](../../reports/README.md)

## 三项签收结论

- **理论正确性已通过。** 120/120 条适用断言完成验收。其中硬规则 35，结构与位置 27，可计算指引 34，定性指引 3，工程与因果 21。少见形态通过原始合成 OHLC 走正式服务及归档，不声称在真实代表格均已出现。B1–B15 的复验及已见分歧见上文。[逐条台账](2026-11-27-wave-theory-assertions.md)
- **单指数日用已通过。** 工作树的 0.9.0 在单指数日用 CLI 默认采用 `classical_v1`，106 个 Python 模块、包配置和 README 与最终候选逐字节一致，记录在 `workspace-promotion.json`。显式历史回放、个股及库默认按原配置运作。未提交、推送或公开发布。[使用手册](../USER_GUIDE.md)
- **研究范围不扩大。** 旧相对倍率开发样例未达标，原记录保留，未重跑正式专项。正式留出和固定盲标研究未评分。三格独立读图不证明准确率，自然前向仍未认证，本版不发布未经批准的预测概率。[日用 v2 与研究边界](../protocols/elliott-wave-release-acceptance-v2.md)
