# 经典波浪逐条验收台账

本表复用 [T0 封存条款](../protocols/elliott-wave-clauses-v1.yaml) 的所有原子断言。每条的出处、生产入口、阶段与正反预期以协议为准，基线缺口见[来源与范围](../protocols/elliott-wave-theory-coverage.md)。这里登记当前工作树已经核对的证据及其边界，不更改冻结分母。

- **已验收**代表本条的正例、反例和适用入口在当前工作树得到直接证明。单条通过不代表整个批次可发布。
- **有局部证据**代表已有其中一层或一部分的证据。尚缺内容保留在表中，不计入已验收数。
- **未登记证据**代表尚未逐条在此表审查，不能推断程序未实现，也不计为通过。

日用签收依[验收口径 v2](../protocols/elliott-wave-release-acceptance-v2.md)。`X09.denominators` 仍须签收，v1 条款中固定配对数和计时轮次只适用于旧跑分研究。历史复验、独立读图、候选包和研究证据另记。真实前向成熟样本独立统计。测试通过数量不折算成理论条款通过数量。[本轮实施与验收记录](2026-11-27-wave-theory-implementation.md)

| 性质 | 已验收 | 有局部证据 | 未登记证据 | 全部适用 |
| --- | ---: | ---: | ---: | ---: |
| 硬规则 | 35 | 0 | 0 | 35 |
| 结构与位置 | 27 | 0 | 0 | 27 |
| 可计算指引 | 34 | 0 | 0 | 34 |
| 定性指引 | 3 | 0 | 0 | 3 |
| 工程 | 21 | 0 | 0 | 21 |

## T1　结构、时序和搜索

| 断言 | 性质 | 状态 | 当前证据与尚缺范围 |
| --- | --- | --- | --- |
| `F01.roles` | 结构与位置 | 已验收 | 双向平台 A 和组合的同向作用段都不当作驱动。零细分也按直接父浪方向记录并发行已见的腿，读回后不声称任何内部模式或子树。[平台](../../tests/test_classical_running_flat.py) · [组合](../../tests/test_compound_capacity.py) · [零细分发行](../../tests/test_classical_range_source.py) |
| `F01.mode` | 结构与位置 | 已验收 | 双向锯齿 C 同向且为驱动，三角形 C 同向却为调整。缺乏子证不标模式，错误归档不能读回。[简单循环](../../tests/test_classical_cycle.py) · [三角形](../../tests/test_compound_capacity.py) |
| `F02.cycle` | 结构与位置 | 已验收 | 双向合成 OHLC 经真实拐点、必要细分和正式简报发行，分别证得 5 腿的 21 段与 3 腿的 13 段。21 次真实摆动但第一腿无合法子证仍待证。[测试](../../tests/test_classical_cycle.py) |
| `F02.composition` | 结构与位置 | 已验收 | 子腿两端与父浪共用实际正统栏。已发行推动终点接调整起点，C 又接下一推动。替换子腿原始栏的归档遭拒，早于确认的前缀仍待证。[测试](../../tests/test_classical_cycle.py) |
| `F03.names` | 结构与位置 | 已验收 | 九级名称、顺序和提示边界有独立预期。实际 15 分钟短窗及跨千日周线长窗从原始行情走正式数浪，终端、Markdown、HTML 与归档均区分绝对浪级未证和可核跨度；不以周期或历史长度指认绝对浪级。[测试](../../tests/test_classical_degree.py) |
| `F03.relative` | 结构与位置 | 已验收 | 科创 50 冻结 15 分钟子树与 60 分钟父数法分别跨 14、33 个交易会话，同属 Minor 提示档。独立核对精确父腿的两端价格、原始栏、完整聚合及可核时刻，归档证实相对低一级。日周双父证明仍保留，原始端点错位、仅时间包含、缺栏和错来源的反例不给相对级别。[冻结复验](2026-11-27-wave-theory-implementation.md#f03-和-f07-浪级与周期范围) · [区间](../../tests/test_classical_engine.py) · [盘中](../../tests/test_intraday_proof_memo.py) · [日周](../../tests/test_classical_b13_archive.py) |
| `F04.discovery` | 结构与位置 | 已验收 | 日线和 15 分钟的涨跌镜像都从原始 OHLC 经实际 ATR、ZigZag 和正常入口发现。粗尺度只留 152（镜像 148），细尺度确认后才允许 150 入选正统点。确认栏不可见时不认证，附未来栏和物理前缀在同一截止的结果一致。归档保留精确原始端点，未改主卡排序以强制展示。[正常发行](../../tests/test_orthodox_endpoint_issuance.py) · [区间对照](../../tests/test_classical_engine.py) |
| `F04.extrema` | 结构与位置 | 已验收 | 日线与 15 分钟正式报告分别保存父推动的正统浪 3／4 与子平台 A／B／C。152 为内部 B 而 137 为正统 C，镜像等价。只有本腿证明能解释原始报价，换树、换栏、换价或提前证据时点均拒读。同收盘的真实 119 下影线或镜像 181 上影线使原推动硬失效，不能由平台解释豁免。[正常发行与反例](../../tests/test_orthodox_endpoint_issuance.py) · [未证细分及缺栏](../../tests/test_classical_engine.py) |
| `F05.stages` | 工程 | 已验收 | 原始 OHLC 经实际日线分析、简报和归档区分浪 3 尚在形成与末端未确认、缺行情、已齐外点但必要细分未证、预算耗尽。缺子证的同正统端点不会返回已证树或相对浪级。容量、可选深度及各亚型特有阶段的既有回归保留。[正式发行](../../tests/test_orthodox_endpoint_issuance.py) · [必要深度](../../tests/test_mandatory_span.py) |
| `F05.time` | 工程 | 已验收 | 模拟 LIVE 的日线和 15 分钟均走真实生产分析、发布和回执读回。同一市场截止补入慢到的原始前缀后才取得证明，不换确认栏或信号栏，不读取下一根市场栏。旧报告逐字节未动，伪造较早证据截止、较晚结束的确认栏或未来接收时间均拒读。旧档兼容及 CLI 重试保留。不是自然前向。[日线与盘中成品](../../tests/test_orthodox_endpoint_issuance.py) · [收件及重试](../../tests/test_classical_live_evidence.py) |
| `F05.ambiguity` | 工程 | 已验收 | 双向合成 OHLC 经实际 ZigZag 核对起始方向和延伸/反转双触线，不确认同根先后，能区分开盘已确定一侧的反例。终端、Markdown、HTML 与分析 JSON 保留原始栏、尺度、门槛及可见时刻。晚到与物理截断复验通过，后来报告不改写原发行。日线与盘中预案原有双触线用例仍通过。[时间与发行](../../tests/test_classical_intrabar_ambiguity.py) · [预案](../../tests/test_index_plans.py) · [盘中](../../tests/test_index_context.py) |
| `F07.real_wick` | 结构与位置 | 已验收 | 真实影线 119 否定浪 4 边界 120 并引用原始栏，同一数字若来自成分理论极值则不作硬违规。仅收盘或不可信价格范围经 Parquet 和周线聚合仍不能证明数浪或周期关联。迟于确认的未证栏不影响原区间。[价格源专项](../../tests/test_classical_range_source.py) · [预案核销](../../tests/test_index_plans.py) · [盘中](../../tests/test_index_context.py) |
| `F07.scale` | 可计算指引 | 已验收 | 正式报告按周期区别快市细看、日线摆动和长窗压缩，留各自已完成栏的起止和原始 ID。中美冻结周中样本的周线停在上一个闭合周，只有 45 周时明确缺证。缺日、重复日栏或未最终收完的日栏不能拼出完整周。盘中跨度独立核对午休不计分钟。[测试](../../tests/test_classical_degree.py) · [冻结复验](2026-11-27-wave-theory-implementation.md#f03-和-f07-浪级与周期范围) |
| `X01.parity` | 工程 | 已验收 | 生产 ATR 和 ZigZag 的双向截短末腿使根服务与子区间的端点、原始子证和全部规则记录相等。缺必需层及预算耗尽明确区分。日周和盘中必须核验整条父腿、当前证据身份和跨价制时点，分别用中间栏修订、旧证明、晚到、错源和预算反例验证。[截短测试](../../tests/test_classical_root_interval_parity.py) · [日周](../../tests/test_hierarchical_engine.py) · [盘中](../../tests/test_intraday_proof_memo.py) |
| `X01.parents` | 工程 | 已验收 | 同一段合成日线楔形在正式服务自动发现两个周线数法，分别证明锯齿 A 的引导角色和另一锯齿 C 的终结角色，均为 33333 并使用相同原始端点。展示排名之外的父路径按原坐标归档，不借用端点相同但内部划分不同的子证。Markdown、HTML、JSON 可核对两个角色。[原生发行](../../tests/test_classical_b13_archive.py) · [区间反例](../../tests/test_classical_engine.py) |
| `X02.enumeration` | 工程 | 已验收 | 独立前向图逐路径枚举与生产反向续查得到相同的唯一候选、阶段、尺度及规则记录。涨跌对照覆盖七类根模板、十个具名几何／尾形、复合调整所有阶段与四个长度分支。不同尺度排列和束宽一致。展开或保留额度不足只交付真子集，并保留首个未完成查询的原始栏。[有限域测试](../../tests/test_root_frontier.py) · [区间边验证](../../tests/test_search_facts.py) · [对照记录](2026-11-27-wave-theory-implementation.md#x02-有限域枚举与长窗缓存) |
| `X02.cache` | 工程 | 已验收 | 零额度受限不会污染增额复算。实际嵌套证明可热读，但不复用同语法不同父链的证明树，也不跨实收修订、时钟或价格坐标。科创 50、SPX 的等域长窗有、无区间留存的完整排序和子证一致。SPX 更宽查询触及候选上限的反例单列为受限，不作为穷尽证据。[区间测试](../../tests/test_interval_memo.py) · [对照记录](2026-11-27-wave-theory-implementation.md#x02-有限域枚举与长窗缓存) |
| `X03.prefix` | 工程 | 已验收 | 预登记的两市场日、周及 15 分钟按同截止对比物理截断和附后来非留出栏，分析身份、简报业务字段和旧发行一致。科创 50 连续三栏分别复原。LIVE 实际回执复算恢复原收件截止，确认跨度用原确认栏计算，不能用事后的修订栏代替；模拟证据不作真实前向。[冻结与回执复验](2026-11-27-wave-theory-implementation.md#x03-冻结前缀与信号格证据) · [迟收到件](../../tests/test_intraday.py) |
| `X03.interval` | 工程 | 已验收 | 同一可见时刻的相邻盘中栏保留各自原始身份，已被较新栏超越的旧格不评分；缺计划栏保留为缺档，不改变取样步长。两市场周线核对最后日栏与派生周栏。独立 NDX 的原始 Yahoo 快照出现六个自然缺栏，保留登记信号但输出数据不足。跨源、价格坐标与缺中间栏分别降级。正式留出未跑。[缺栏与周栏证据](2026-11-27-wave-theory-implementation.md#x03-冻结前缀与信号格证据) · [网格](../../tests/test_intraday.py) · [盘中因果测试](../../tests/test_intraday_proof_memo.py) |

## T2　驱动浪

| 断言 | 性质 | 状态 | 当前证据与尚缺范围 |
| --- | --- | --- | --- |
| `M01.wave2` | 硬规则 | 已验收 | 涨跌镜像实际发现完整推动。回撤正好到起点或越一档拒绝，留一档通过并按原始栏归档。封存规则及根快速判定同口径。[生产路径](../../tests/test_classical_motive_boundaries.py) · [独立冻结边界](../../tests/test_wave_theory_frozen_prices.py) |
| `M01.wave3` | 硬规则 | 已验收 | 原始 OHLC 实际形成浪 3 的前缀，触线或差一档先待定，推进一档才确认进展。输入下一根实际确认栏后，完成浪 3 的候选在触线和未推进时淘汰。涨跌分开验算。[逐前缀与规则](../../tests/test_classical_motive_boundaries.py) |
| `M01.wave4` | 硬规则 | 已验收 | 实际根搜索区分楔形浪 4 的浪 2 边界和普通推动的浪 1 边界。涨跌各有合法一档、精确触线和越界一档。单独验收回撤比较符，不冒认为已证楔形父位。[生产路径](../../tests/test_classical_motive_boundaries.py) |
| `M01.cash_overlap` | 硬规则 | 已验收 | 同一测试输入族的普通推动在实际浪 4 触及浪 1 或越一档时不收，离一档时出合法完整形态，归档保留原始证据栏。楔形不能使用这一判据，另有真实影线和价格范围来源对照。[归档与对照](../../tests/test_classical_motive_boundaries.py) · [影线](../../tests/test_classical_range_source.py) |
| `M02.pct` | 硬规则 | 已验收 | 正反实际根搜索与局部证据用各浪起价为分母。百分比相等通过，点差等长但浪 3 严格最短拒绝。很接近但不等的两组分档价格，用独立分数交叉求证并在实际根入口排除犯例。终点离帽价上下各一档及精确触及已复验。默认旧计算身份未改。[百分比与根子一致](../../tests/test_classical_motive_boundaries.py) |
| `M02.cap` | 硬规则 | 已验收 | 实际涨跌简报分别发行 HIGH > 168 和 LOW < 92，升降方向及目标上限一致。触及时根仍收，结算不触发。下一档被根拒绝，正式账本用同一条件和原始栏核销。非报价档的近等长样本保留数学原价。[触线与发行](../../tests/test_classical_motive_boundaries.py) |
| `M03.sequence` | 硬规则 | 已验收 | 双向正常简报读回五条子腿的真实结构，分浪交错为 5–3–5–3–5。另用同一真实 ATR、拐点及五个锯齿的楔形，固定第 1 或 5 腿可证，第 3 腿明确按父位规则拒绝，未拿搜索截断充当拒绝。整形态自动角色与祖先限制仍各自验收。[实际完整推动](../../tests/test_classical_cycle.py) · [同段父位对照](../../tests/test_classical_motive_slots.py) |
| `M04.identity` | 结构与位置 | 已验收 | 真实 ATR、拐点和生产搜索分别从涨跌 OHLC 发行浪 1、3、5 的独立内部五浪，两层深度不抹掉已证直接腿。归档对比原始栏、局部可见时间和幅度栏数比。恰好 1.618 但无内层分浪的涨跌样本无延长标签。[日线入口和归档](../../tests/test_classical_extension_issuance.py) |
| `M05.nesting` | 结构与位置 | 已验收 | 涨跌的九段两套读法、13 段和 17 段嵌套均由正常分析归档并可读回。第 23、21、26 位保留在榜外详情，与候选榜内的其他读法并列可查，不改主备。局部端点、时钟和父子身份一致。更换子树或回写证据截止拒读。[自然分组及简报](../../tests/test_classical_extension_issuance.py) |
| `M05.frequency` | 可计算指引 | 已验收 | 报告按每个已证分组的腿数分离较常见的单腿和可行的双腿。与实际证明数及归档对应，不以常见程度删掉双腿，不计入交易概率或主备排序。[终端和归档示例](../../tests/test_classical_extension_issuance.py) |
| `M06.truncated` | 结构与位置 | 已验收 | 涨跌合成冻结 OHLC 的差一档、触及和推进一档经正常分析发行。前两种须具末腿驱动证明，推进一档不借用截短。末腿未确认、缺细分和影线先越界均不发行同一数法。末腿与其他可选层分开，离线 CLI、终端、原始栏和 JSON 回读一致。真实市场例待 T6 独立记录。[归档及镜像](../../tests/test_classical_root_interval_parity.py) |
| `M06.same_path` | 工程 | 已验收 | 相同已确认的六个原始端点及尺度，实际根和递归区间的截短分类、子证和硬规则一致。有效的推动 1/3 或平台 C 父槽仍可证，推动 2 不接纳推动类型。关闭可选深度仍作必要查证，确认前待证，根/区间的资源耗尽另有独立停止原因。[同段对照](../../tests/test_classical_root_interval_parity.py) |
| `M07.leading` | 硬规则 | 已验收 | 实际 ATR 和同一涨跌楔形可证推动 1、锯齿 A 的引导角色，不能移入推动 2/3/4、锯齿 B、平台 A/B 或三角形。推动 1 和锯齿 A 均有真实拐点经正常日周搜索自动发现、发行并读回，不凭楔形几何推定角色。[实际区间和父位负例](../../tests/test_classical_motive_slots.py) · [自动发行](../../tests/test_classical_b13_archive.py) |
| `M07.ending` | 硬规则 | 已验收 | 同一涨跌楔形可证推动 5、锯齿 C 和平台 C，三个直接位置均有正常日周自动发行及归档。精确父槽独立查证，不能用锯齿 C 的证明替代推动 5 或平台 C。固定双重/三重祖先的真实区间证据中，只有已完成末组件的 C 可证，较早或仍形成的组件拒绝。无父位仍待证。这里签收直接位置和组合祖先语法，不代替 T3 的组合全树验收。[实际区间和祖先负例](../../tests/test_classical_motive_slots.py) · [自动发行](../../tests/test_classical_b13_archive.py) |
| `M07.unknown` | 结构与位置 | 已验收 | 涨跌离线 CLI 从实际合成 OHLC 显示已核对的收缩几何，同时明确父位未证，不能判引导或终结。另一组相同价格区间的已确认子结构经合法固定父槽才能证成角色，未提供父槽为待证。[CLI](../../tests/test_classical_root_interval_parity.py) · [同段真实子证](../../tests/test_classical_motive_slots.py) |
| `M08.contracting` | 硬规则 | 已验收 | 真实 ATR、细分和涨跌原始行情验证 L4/L2、L5/L3 严格比较。分别测相等、相差一档及轨道末宽为零或穿越。正常日周简报自动发行第 4 腿短一档的已证引导/终结关系，对同段等长不出相同证明。区间拒绝证据不靠日线搜索截断。[边界和报告](../../tests/test_classical_diagonal_boundaries.py) |
| `M08.expanding` | 硬规则 | 已验收 | 独立轨宽与长度运算，以及涨跌各自三档对照。正常日周简报自动证成两条角色路径，长一档发出几何及测量，等长不能发相同楔形证明。宽度合法不能替代两组长度都合法。[边界和报告](../../tests/test_classical_diagonal_boundaries.py) |
| `M08.wave3` | 可计算指引 | 已验收 | 报告列出第 3/1 腿点数以及相符或不符通常形态的解释。真正硬性最短判据保持独立。收缩跌向样本 L3=38、L1=32 仍有完整证据，输出不符合常见长短而不淘汰。[几何指引](../../tests/test_classical_diagonal_boundaries.py) |
| `M09.overlap` | 可计算指引 | 已验收 | 涨跌各验终点进入、仅区间极值进入以及不重叠。真实短 C 子结构的终点在界外，较早栏只有影线越界，照样有整套可核对的收缩证明。报告分开显示正统终点、实际高低价及原始栏，缺原始栏证的旧归档不会获得新说明。[重叠证据](../../tests/test_classical_diagonal_boundaries.py) |
| `M10.ending` | 硬规则 | 已验收 | 实际 ATR 和原始价格证成五个锯齿。涨跌各在五个腿位逐一替换成独立获证的扩散平台，保持外端点、原始栏和轨形不变。这十个同段数法不再获得楔形证明，未用预算截断作拒绝。若同段还可独立证成锯齿，按其实际锯齿子树保留备选。正常日周简报读回 33333 的终结关系。[逐腿对照](../../tests/test_classical_diagonal_subdivision.py) · [实际归档](../../tests/test_classical_b13_archive.py) |
| `M10.leading` | 结构与位置 | 已验收 | 正常日周简报自动发行 33333、53535 两种已证引导关系，不把 53535 转作终结。同一涨跌段的第 2、4 腿均不能用仅证平台替代。第 3 腿为独立证成的短 C 锯齿、1/5 只有推动证明时，不把不同整组的局部证据拼在一起。若第 3 腿另有确证推动，允许按实际 53535 子树计数。[涨跌分组证据](../../tests/test_classical_diagonal_subdivision.py) · [实际归档](../../tests/test_classical_b13_archive.py) |
| `M11.rare_ending` | 结构与位置 | 已验收 | 正常日周入口在推动 5 与锯齿 C 自动发行 165.99 或 166 对 166 的短结束，166.01 则正常推进。同一五端点没有可证末腿锯齿时不发行该数法。涨跌区间另验确认前待证及末腿提前影线越界的拒绝。归档、终端和查证树均核对真实末腿锯齿、极值原始栏与证据时刻。[层级及影线](../../tests/test_classical_diagonal_boundaries.py) · [简报与读回](../../tests/test_classical_b13_archive.py) |
| `M11.progress` | 硬规则 | 已验收 | 已确认的五端点涨跌镜像。收缩引导、扩散终结分别拒绝恰到与差一档，第五腿推进一档时单项通过。扩散近界时必要腿长可能另外失败，两个判据分开。正常日周归档有推进后的实际正例。[推进及独立长度](../../tests/test_classical_diagonal_boundaries.py) |
| `M12.limit` | 硬规则 | 已验收 | 涨跌 17 段正式详报从原第 26 位读回同级 3/5 双腿及浪 3 内独立第 5 腿。另用三作用腿各自获证的输入，只归档三个单腿与三个双腿，不合成同级三腿。结构契约拒绝同级三腿分组。[归档](../../tests/test_classical_extension_issuance.py) · [契约反例](../../tests/test_classical_engine.py) |

## T3　调整浪

| 断言 | 性质 | 状态 | 当前证据与尚缺范围 |
| --- | --- | --- | --- |
| `C01.sequence` | 硬规则 | 已验收 | 涨跌实际分析和区间验证 A、C 的驱动子树与 B 的调整子树，原始栏和父腿端点一致。另用正常日周入口读取 A 引导、C 终结的允许楔形角色。只证到 A、C 未确认或 C 没有必需细分均不能发行同一已证短锯齿。[直接形态](../../tests/test_classical_zigzag_issuance.py) · [合法父位](../../tests/test_classical_b13_archive.py) |
| `C02.b_floor` | 硬规则 | 已验收 | 涨跌 OHLC 正常归档可保留 B 触到 A 起点的合法 5–3–5。终点越一档、或终点仍在触线而区间影线越一档，都不发行该精确划分。硬规则同时记录原始栏及报价，端点查询不把无证替代划分作成证明。[真实入口与原始价](../../tests/test_classical_zigzag_issuance.py) |
| `C02.c_progress` | 可计算指引 | 已验收 | 涨跌普通推进、触及及少一档用同一组锯齿骨架。后两者有必要 5–3–5 方可证短 C，尚未确认或缺细分不升格。实际区间、分析归档和终端与原始确认时刻一致。[分类与前缀对照](../../tests/test_classical_zigzag_issuance.py) |
| `C02.distinction` | 结构与位置 | 已验收 | 涨跌短 C 内可见自身第五浪正常推进，也可在另一个实际正常推进 C 内证出自身第五浪截短。后者用完整驱动树解释先前区间极值，原始栏明确；撤去局部细分仍待证。详报分别标两层，不从短 C 自动推断内部截短。[双方对照](../../tests/test_classical_zigzag_issuance.py) |
| `C03.sequence` | 硬规则 | 已验收 | 双向 OHLC 的根与区间验证同一 3–3–5 及原始端点。另用实测三角形核对 B 可接受、A 不可接受该子型，平台 C 的终结楔形另有独立日周发行。[平台](../../tests/test_classical_flat_issuance.py) · [终结楔形](../../tests/test_classical_b13_archive.py) |
| `C03.b_floor` | 硬规则 | 已验收 | 90% 等值和上方一档能发行，下方一档的完整数法拒绝并留 35.99 对 36 的证据。相同轮廓截在 B 尚发展时只是待定，尚不计算完整平台比例。[验收](../../tests/test_classical_flat_issuance.py) |
| `C03.near` | 可计算指引 | 已验收 | 原始端点按精确小数计算 C/A 终点偏离，实发详报及终端与 JSON 一致。C 偏离 32.5% 仍为已证平台。更改存档比率但不改端点会被拒绝。[验收](../../tests/test_classical_flat_issuance.py) |
| `C04.expanded` | 结构与位置 | 已验收 | 涨跌镜像在 105% 下方一档及等值不标扩散。上方一档且 C 推进则标扩散并正式发行。B 超过边界但 C 未推进的反例走已证顺势分支。[验收](../../tests/test_classical_flat_issuance.py) |
| `C04.regular` | 结构与位置 | 已验收 | B 九成、C 到 A 的普通平台可发行。C 距 A 恰 25% 的上下边界按十进制等值比较，带外一档仍可证明平台而不硬贴普通标签。特殊形态分别由自身轮廓与子证成立。[验收](../../tests/test_classical_flat_issuance.py) |
| `C05.running` | 结构与位置 | 已验收 | B 恰 100% 不能标顺势，超越 0.025% 且 C 等于 A 有完整 3–3–5 时可发行。错 B 型、未确认 C、非法父位和迟到证据各有对照。关掉可选深度仍查必要子树。自然历史样本由 T6 单列。[平台边界](../../tests/test_classical_flat_issuance.py) · [必要证明](../../tests/test_classical_running_flat.py) |
| `C05.omission` | 可计算指引 | 已验收 | B 只超越 5%、C 偏离 32.5% 的双向同段根及区间仍确证顺势，未进该格 Top-K 不等于硬淘汰。正式简报另有 B 仅超越 0.025% 的真实搜索样例，注明内部分浪而非交易触发。[验收](../../tests/test_classical_flat_issuance.py) |
| `C06.rails` | 结构与位置 | 已验收 | 涨跌 OHLC 的实际区间证明收敛、扩散、阻挡三种轨形。用同栏直线的独立分数复算宽度，平行与交叉不能证明。三种轨形均有自动日周证明及正式详报读回，扩散父数法不依赖展示排名。[区间](../../tests/test_classical_triangle_boundaries.py) · [实际简报](../../tests/test_period_triangle_thrust.py) |
| `C06.barrier` | 结构与位置 | 已验收 | B–D 水平及向两侧一档可取近水平，向外两档失败。A–C 单独水平例仍为收敛，不能套阻挡名。双向实际日周简报自动查到合法浪 4，读回及详报显示阻挡与正确边。[区间](../../tests/test_classical_triangle_boundaries.py) · [实际简报](../../tests/test_period_triangle_thrust.py) |
| `C07.running` | 结构与位置 | 已验收 | B 恰触起点是普通，越一档的收敛或阻挡走法各有区间证据。扩散 B 越过起点不贴顺势名。原始栏或时点篡改拒绝读回。顺势收敛、普通闭合和扩散均经自然日周搜索正式发行，区间遗漏原始拐点不强证。[区间](../../tests/test_classical_triangle_boundaries.py) · [前缀](../../tests/test_classical_engine.py) · [实际简报](../../tests/test_period_triangle_thrust.py) |
| `C08.leg_c` | 硬规则 | 已验收 | 涨跌真实拐点 C 恰到 A 可留收敛。正统 C 未越但 C 浪内更早的真实影线越一档时，已确认 C 的 D 前缀即拒绝这一划分，原因、原始栏和可见时点均核对。尚可扩散的前缀不套收敛检查。[验收](../../tests/test_classical_triangle_boundaries.py) |
| `C08.leg_d` | 硬规则 | 已验收 | 已确认的 C 排除扩散后，D 形成中按可用形态的最宽容差查影线。潜在阻挡向外一档可留，两档拒绝。A–C 水平时无阻挡容差。一档越界由原始栏举证，精确 B–D 水平在合法父位实际发行。[区间](../../tests/test_classical_triangle_boundaries.py) · [实际简报](../../tests/test_period_triangle_thrust.py) |
| `C08.leg_e` | 硬规则 | 已验收 | E 穿过 A–C 延长线可留，触 C 也可留，越过 C 一档从当时区间影线拒绝。涨跌均用真实 OHLC、确认前后和原始栏比较，实际日周简报含越轨但未越 C 的合法结构。[区间](../../tests/test_classical_triangle_boundaries.py) · [实际简报](../../tests/test_period_triangle_thrust.py) |
| `C08.net` | 硬规则 | 已验收 | 顺势收敛的 E 在起点上下各一档及等价三例按严格净回撤核对，E 未确认一直待定。双向已发行简报按实际起点、E 栏和可见时点保存通过证据。[区间](../../tests/test_classical_triangle_boundaries.py) · [实际简报](../../tests/test_period_triangle_thrust.py) |
| `C09.count` | 硬规则 | 已验收 | 正常日周入口由涨跌原始 OHLC 自动发行四条单锯齿与 C 的双锯齿。真实独立可证的 C/E 双锯齿不能拼成同一已证三角形，合法平台也不能代替复杂腿。两类错误划分在结构验证和归档读回均拒绝。[日周发行](../../tests/test_period_triangle_subdivision.py) · [双锯齿对照](../../tests/test_classical_nested_triangles.py) · [平台反例](../../tests/test_compound_capacity.py) |
| `C09.nested` | 结构与位置 | 已验收 | C/D/E 分别从原始 OHLC 走正常日周入口，自动发行并读回各自九段和原始端点。C/D 与同父位较早的合法划分并列，E 保留原分浪下的同端点备选。跨周期可核时间不早于父位。固定原始区间另有涨跌镜像、非法父型、篡改时钟及零预算反例。[日周发行](../../tests/test_period_triangle_subdivision.py) · [正反用例](../../tests/test_classical_nested_triangles.py) |
| `C10.ordinary` | 硬规则 | 已验收 | 由原始 OHLC 经正常日周入口发行推动 4、锯齿/平台 B、完整组合的最后 X 或横向末 Y，读回精确的父位及原始栏。推动 2 的正式简报也能证明其整个横向组合及末 Y 的三角形，但不把独立三角形直接作为推动 2。涨跌固定区间另拒绝锯齿/平台 A 或推动 2 的独立三角形，移接推动 2 的假归档拒读。[实际 B 简报](../../tests/test_period_triangle_roles.py) · [推动 4](../../tests/test_period_triangle_thrust.py) · [整组日周发行](../../tests/test_period_compound_triangles.py) · [原始父位对照](../../tests/test_classical_triangle_placement.py) |
| `C11.components` | 硬规则 | 已验收 | 正式日周搜索和合成原始栏均能证明双锯齿及三重锯齿，三重样例的三个作用段是单锯齿，X1/X2 分别有平台证明。同一父腿的普通 ABC 数法仍保留，X1/X2 不合并。涨跌固定区间和归档篡改回归排除用平台替换任一作用段后仍冒用定向名称。[正式报告](../../tests/test_classical_compound_endpoints.py) · [换组件](../../tests/test_compound_capacity.py) |
| `C11.stages` | 结构与位置 | 已验收 | 同一合成原始行情的三个截止走正常分析及简报并归档。首个截止同存闭合 WXY 和同四个正统栏的 X2 形成备选，随后才出现 Z 形成；Z 确认前两份都没有该前缀的三重闭合或 Z 端点证据。榜外细节保留各阶段证据及真实查证状态，不把闭合轮廓标成已证亚型。物理截断重跑一致，伪造提前闭合及 LIVE 回执晚到均拒读。完整已证三重仍有普通日周发行原件。[前缀、正式归档及已证完成](../../tests/test_classical_compound_endpoints.py) · [容量回归](../../tests/test_compound_capacity.py) |
| `C12.x_depth` | 可计算指引 | 已验收 | 双向 20% 双锯齿区间有必要细分才确证，且不生成旧 50% 门槛。正常简报发行的三重锯齿另按原始栏复算 X1 的 `5/25`，Markdown、HTML 与 JSON 一致。[端点、投射及正式发行](../../tests/test_classical_compound_endpoints.py) |
| `C12.origin` | 可计算指引 | 已验收 | 涨跌原始端点中 X 恰触或越一档可证明双锯齿，不发组级失效。正式三重简报用同一端点公式显示 X2 的 `3/3` 恰触。另有真实固定区间反例证明越过上级锯齿 B 的边界仍否决父数法。[父规则与正式发行](../../tests/test_classical_compound_endpoints.py) |
| `C12.progress` | 可计算指引 | 已验收 | 涨跌中 Y 未越、恰到、推进分别显示有向差；Z 未固定不回填。日周正式简报自动找到 Y 少推进 2 点的三重锯齿并如实归档，独立投射反例不附加组级失效。[端点、时序、投射及正式发行](../../tests/test_classical_compound_endpoints.py) |
| `C13.double` | 硬规则 | 已验收 | 五组涨跌合法组合由原始栏查证组件并读回。`ZZ` 只属定向组，首腿不能用三角形。同样的子树不能只靠改父亚型在两种数法间互换。正常日周简报从原始合成行情自然发现周线 B 中的已证 `F–F–Z` 双重三浪，Markdown、HTML 简报渲染及 JSON 读回均有对应证据。[五种组合及篡改回归](../../tests/test_compound_capacity.py) · [父位](../../tests/test_classical_triangle_placement.py) · [自动发行](../../tests/test_classical_compound_endpoints.py) |
| `C13.triple` | 硬规则 | 已验收 | 正常日周简报自然发现已证五段 `F–F–F–F–F` 的三重三浪，归档和详报核对两条 X 及原始栏。涨跌区间对照中平台→锯齿→三角形的作用段各自可证，却不能合证为三重三浪。归档不能靠改亚型、跳过 X2 细分或拿发展中段顶替完整证明。[正式发行](../../tests/test_classical_compound_endpoints.py) · [整组正反例](../../tests/test_compound_capacity.py) |
| `C13.rarity` | 结构与位置 | 已验收 | 同一涨跌扩散区间在最后 X 仍可获证，移到横向末 Y 则不能确证。正常日周简报读回末 Y 的六个原始栏、父位与未证状态，W/X 有各自子证，Y 无已证子树或条件。同一父位原已证双锯齿仍保留；收敛 Y 正例仍可正常获证。比例越界、确认未到、零预算以及篡改价位或认证均不会产生已证线索。[正常发行及边界](../../tests/test_period_expanding_action.py) · [合法收敛末 Y](../../tests/test_period_compound_triangles.py) |
| `C14.final_x` | 硬规则 | 已验收 | 正常日周入口自动发行 `Z–T–Z` 的双重 X、`Z–F–Z–T–Z` 的三重 X2，整组登记已证细分、各自身份和原始确认栏。三重同父位原普通 X2 数法仍可独立查阅。涨跌固定区间核对未完成组合的合法最后 X 只待证，三重 X1 无论完成或 Z 仍在形成都无三角形资格。晚于截点的外端点和零预算不会提前获证。[正式归档及边界](../../tests/test_period_compound_triangles.py) · [原始父位](../../tests/test_classical_triangle_placement.py) |
| `C14.final_c` | 硬规则 | 已验收 | 正常日周简报由原始 OHLC 自动归档双锯齿 Y.C、三重锯齿 Z.C 与双重三浪末平台 Y.C 的完整终结楔形。读回核对五条锯齿、六个原始栏、父链和观察时刻。三重同父位的普通已证分浪仍保留。涨跌区间将同段改为 W.C、三重 Y.C、Z 仍发展或更外层非末组件均由父位拒绝，晚于截止或零预算也不提前确证。[正式归档和反例](../../tests/test_period_compound_endings.py) · [逐腿对照](../../tests/test_classical_diagonal_subdivision.py) |
| `C15.b_ratio` | 硬规则 | 已验收 | 双向完整区间在 1、1.5 合法，越一档拒绝。D 前缀已确认 C 选择扩散时提前检查 B，证据可见点不早于 C 的确认，原始栏可核。实际父腿归档保留比例。[区间](../../tests/test_classical_triangle_boundaries.py) · [简报](../../tests/test_period_triangle_thrust.py) |
| `C15.c_ratio` | 硬规则 | 已验收 | 36/24 合法，C 越一档则只有对应硬比例失败。真 OHLC 两向的相同端点不会取得区间证明。实际已证扩散归档比率和原始栏一致。[区间](../../tests/test_classical_triangle_boundaries.py) · [简报](../../tests/test_period_triangle_thrust.py) |
| `C15.d_ratio` | 硬规则 | 已验收 | 45/30 合法，D 向外一档拒绝精确划分。D 未确认不先结算其比例。原始报价分数及自动日周归档独立复核。[区间](../../tests/test_classical_triangle_boundaries.py) · [简报](../../tests/test_period_triangle_thrust.py) |
| `C15.c_progress` | 硬规则 | 已验收 | C 相对 A 的严格越过与前腿比率分开。C 与 A 的等价例虽为 1 仍不能成为该扩散，合法实发报告有两端点及确认时刻。[验收](../../tests/test_classical_triangle_boundaries.py) · [简报](../../tests/test_period_triangle_thrust.py) |
| `C15.d_progress` | 硬规则 | 已验收 | D 相对 B 的严格越过独立存证，价位相等的双向真拐点使该扩散不成立。实际父腿证据逐点读回。[验收](../../tests/test_classical_triangle_boundaries.py) · [简报](../../tests/test_period_triangle_thrust.py) |
| `C15.e_progress` | 硬规则 | 已验收 | E 恰到 C 的双向真实区间均不确证扩散，严格越过且完成的实发数法绑定 C/E 原始栏。E 尚在形成时保持待判。[验收](../../tests/test_classical_triangle_boundaries.py) · [简报](../../tests/test_period_triangle_thrust.py) |
| `C15.typical` | 可计算指引 | 已验收 | 已证扩散的 B/C/D 在正式简报显示常见带内外。涨跌原始前缀显示 C 未确认不提示，D 形成显示已确认 B/C，E 形成显示已确认 B/C/D。B=1.20、D=1.40 可以是同一合法数法，确有硬违规时不展示典型性提示。[验收](../../tests/test_classical_triangle_boundaries.py) · [简报](../../tests/test_period_triangle_thrust.py) |

## T4　解释和目标

| 断言 | 性质 | 状态 | 当前证据与尚缺范围 |
| --- | --- | --- | --- |
| `G01.alternation` | 可计算指引 | 已验收 | 涨跌原始行情的正式分析同时核对锯齿浪 2 与横向浪 4、或两腿皆锯齿。独立计算回撤比例、交易栏耗时及实际影线相对前一正统点的差，记录单一/复合及晚到或不匹配的子证。关闭只去掉该指引与评分，经典楔形不计该项，旧引擎评分保持。[双向正式报告与边界](../../tests/test_classical_alternation.py) |
| `G02.internals` | 可计算指引 | 已验收 | 正常日线 ABC 归档列出 A 驱动、B 尖锐和 C 的独立驱动子证。同一段 B 的横向平台另由实际区间证成，替换经核对的同端点子树后改为横向，不更改 C。只有端点时 A/B 未证，C 保留条件说明。[正式报告及原区间另一证明](../../tests/test_classical_alternation.py) |
| `G03.length` | 可计算指引 | 已验收 | 涨跌正常日线分析和归档各核对两轴的 1、0.618 倍。上涨从 150 得点数 170 和百分比 180，引用同一浪 1 的原始正统栏。已完成样本复算浪 5/1 的 31/20 点和 3/2 栏，有缺口只保留可证价幅，不把缺栏当时间证据。[价幅、时间与正式归档](../../tests/test_classical_ratio_guidance.py) |
| `G04.anchors` | 可计算指引 | 已验收 | 实际涨跌报告以已确认浪 4 为起算点，浪 1 的内部栏不作替代。下行在 250 对 20 点按 0.618 投射到 237.64，另核对黄金分段的 0/4 锚。未确认时不出目标，归档错栏或越过证据截止拒读。[链路测试](../../tests/test_classical_ratio_guidance.py) |
| `G04.independence` | 工程 | 已验收 | 正式推动报告四个倍率或坐标组合归为同一段浪 1 丈量。扩展平台的 C 幅度和 A 末端偏移虽有不同起点，仍只算同一 A 腿。真实日线中推动与 ABC 同得 164.9，各保留本数法来源，不合并。归档来源计数篡改拒绝读回。[独立来源](../../tests/test_classical_ratio_guidance.py) |
| `G05.fourth` | 可计算指引 | 已验收 | 正常涨跌报告给完整推动中自己的较小一级浪 4 范围与终点，外层浪 4 形成时另给浪 3 内的子浪 4。越出不自动失效。未完、无子证、另一树节点或修订的原始栏都不能借用。[正式报告、边界及读回](../../tests/test_classical_retracement_guidance.py) |
| `G06.previous2` | 可计算指引 | 已验收 | 正常上涨推动发行已证延长第五浪内部的第 2 腿低位 148.6，读回带实际父子路径与原始栏。删去延长证据不出参考，并说明只结束 A 不等同整体调整结束；不产生交易条件或替代目标。[自动报告和反例](../../tests/test_classical_retracement_guidance.py) |
| `G06.diagonals` | 可计算指引 | 已验收 | 正常日周简报从涨跌镜像原始行情查到同一段楔形的两条可证父腿。各自归档引导 78.6% 回撤与终结起点参考，两个样本的后续价格均未触及参考位。不合并为全局目标，父位不明时不猜。拒绝换父腿、错误原始栏或早于证实时间的证据，关闭 G06 不再生成参考。[实际发行、显示和读回](../../tests/test_classical_b13_archive.py) |
| `G07.early` | 可计算指引 | 已验收 | 独立手算栏 4 的平行轨价 125。实际推动浪的正常早期简报核对 1–3 与经 2 的平行线、原始栏和可见时间。浪 3 确认前无轨，早期存档读回有初始线而没有重绘。[手算与发行](../../tests/test_classical_guidance.py) |
| `G07.redraw` | 可计算指引 | 已验收 | 正常后续简报的 2–4 经 3/1 分别手算到 154/150，逐锚、收齐时刻、两轴及旧存档不回写均核对。关闭 G07 同时去掉初始与重绘，不改目标价。[阶段归档与独立计算](../../tests/test_classical_guidance.py) |
| `G08.zigzag` | 可计算指引 | 已验收 | 涨跌原始 OHLC 经实际搜索及正式分析归档提供 0–B 和经 A 的平行，按栏号分别手算两轴。B 确认前不出轨，只存一边时无法取平行值。关闭 G08 不改同一已证数法的规则、条件或目标。[双向自动归档](../../tests/test_classical_zigzag_issuance.py) |
| `G08.semilog` | 可计算指引 | 已验收 | 推动和锯齿的日线归档以端点几何均值复算中点，以指数比例复算平行价，图表明确标半对数且不提前画。关闭后保留其他条款线性轨，同周期及日周独立子树的线性越轨、短推仍一致。[推动](../../tests/test_classical_guidance.py) · [锯齿](../../tests/test_classical_zigzag_issuance.py) · [跨周期](../../tests/test_period_triangle_thrust.py) |
| `G09.sequence` | 可计算指引 | 已验收 | 接近、收盘越轨、首次收回和后续确认分别存档，影线只标先后不明。缺栏、迟收、触线和不可信影线均有反例。推动浪及 B13 的终结楔形均通过实际拐点、手算、正式发行和读回验证。B13 同段的 A 浪引导父位不借用 C 浪终结的轨道。另核对同周期独立父树的日线与 15 分钟证据、父位篡改和原始栏修订。使用合成行情和模拟迟收，不是自然前向证据。[阶段与时序](../../tests/test_classical_guidance.py) · [B13 自动发行](../../tests/test_classical_b13_archive.py) · [同周期独立父树](../../tests/test_proof_owned_channel.py) |
| `G10.thrust` | 可计算指引 | 已验收 | 双向手算同级正统幅度，无匹配已证父位不出单向假设。真实日周合成链独立查出同一推动浪 4 下面的锯齿和三角形，只有匹配的三角形关联保留父向短推。正式发行读回与原始价、迟证、跨父位移植反例一致。该关联不改主卡或预案，不声称单时框搜索完全穷尽。[涨跌镜像](../../tests/test_classical_guidance.py) · [自动日周发行](../../tests/test_period_triangle_thrust.py) |
| `G10.beyond` | 可计算指引 | 已验收 | 越过当栏 B–D 轨才承认推进，后续轨移不会抹掉旧证据。触及、越过参考及 E 点退出分开，目标不会重新挂起或被解释成反转。合成双向逐栏前缀、延迟与缺栏、同根目标和退出、到期及展望期限边界均有对照，正式发布与 JSON 回读保留延长情景。[短推和条件](../../tests/test_classical_guidance.py) · [发行](../../tests/test_triangle_thrust_issuance.py) |
| `G11.counting` | 可计算指引 | 已验收 | 普通日线简报从仍有效的正统锚发布。中美真实休市日、15 分钟午休、周线原始极值缺失或冲突、迟收与缺周均有独立预期。交易栏与交易会话、日历日不换算，不把已过窗继续当作未来。[日历与逐前缀](../../tests/test_wave_timing.py) · [普通发行路径](../../tests/test_classical_guidance.py) |
| `G11.timing` | 可计算指引 | 已验收 | 同级腿保留价格、锚、量纲及可核时刻，双向手算交点、线性和对数分别核算，迟收或已过窗不回填。正常分析和单指数简报均自动找到 E 形成中的同一候选，详报及归档 JSON 核对线性第 113 栏和 114.5 点及独立半对数结果。未进主备卡也保留时间证据，关闭 G11 不改主备或条件。[自动详报与正式简报](../../tests/test_wave_timing.py) · [短推同时存在的边界](../../tests/test_triangle_thrust_issuance.py) |
| `G12.evidence` | 定性指引 | 已验收 | 各浪型按已确认腿记录价格、栏数、动量和可核原生量。实际 OHLC 的涨跌锯齿与 E 形成三角形正常发行，不替尚未确认的 E 补值。推动浪与 ABC 的成分广度按各自涨跌及原始端点核对，日线、15 分钟发行保持原数浪和条件。浪 3 加速、浪 5 背离和情绪人工核对互不替代。[波浪特征](../../tests/test_wave_character.py) · [锯齿](../../tests/test_classical_zigzag_issuance.py) · [三角形](../../tests/test_wave_timing.py) · [成分证据](../../tests/test_wave_constituents.py) |
| `G13.observed` | 可计算指引 | 已验收 | 新浪科创 50 日线中七组等窗量比和 24 个浪腿中段独立复算。腾讯科创 50 盘中及 Yahoo SPX 日线、盘中的非零字段在口径未证时不出数值，价格简报仍正常发行。合成对照覆盖早收市、未知单位、迟收、原始量与分析量不同、窗位篡改和浪级分组。不能把这些冻结结果当成自然前向或对所有来源的背书。[真实冻结格](2026-11-27-wave-theory-implementation.md#g12g13-浪位量价证据与-t4-收尾) · [等窗量能](../../tests/test_wave_character.py) · [代理量](../../tests/test_wave_constituents.py) |
| `G13.proxy` | 工程 | 已验收 | 日线与 15 分钟正常简报经实际数浪、成分文件读取、归档和读回。手算 .7×1.3+.3×.5=1.06，后续只更新权重不会重设前窗基准。晚到版本、换仓、短窗、重复修订、未收完、不同周期与混源对照均不回填。数据为合成，不作自然前向。[时点成分证据](../../tests/test_wave_constituents.py) |
| `G14.proportionality` | 定性指引 | 已验收 | 涨跌镜像由正常入口在同一数法对照浪 2、4 的 11/24 点、3/3 根及原始栏。有缺栏只保留价幅，较小一级需已证才提示对照。权重 0/5 交换推动与楔形的主备，两个分支、基础质量、硬规则及条件均不变，排序加分不能让基础质量未达标的候选入选。终端、Markdown、HTML 和 JSON 已核对。[真实拐点与发行](../../tests/test_classical_wave_appearance.py) · [邻级可见性](../../tests/test_classical_alternation.py) |
| `G15.slopes` | 可计算指引 | 已验收 | 手算同向浪 1 启动与浪 3 中段的两个等长三栏。两种快慢方向有独立正例，样本短、晚到及实际窗口时长不等时不出结论。正常简报存档可读，关闭不改硬规则和交易条件。[速度出处与反例](../../tests/test_wave_character.py) |
| `G16.diagonal` | 可计算指引 | 已验收 | 正常日周简报归档楔形内部浪 2/4 的 66%–81% 参考及带外的合法比率。涨跌正常简报中，同一推动的引导浪 1 备选和锯齿浪 2 用各自真实子证，手算 `62.88/80=78.6%`。原浪 1 普通推动分浪、评分和条件保持，说明明确标为备选参考。未证、晚到或篡改回撤值拒绝；关闭只移除指引。[楔形内部](../../tests/test_classical_b13_archive.py) · [原始行情与正式简报](../../tests/test_classical_correction_ratios.py) |
| `G16.zigzag_b` | 可计算指引 | 已验收 | 同周期正常发行锯齿 B 的 25/40 和 50%–79% 参考，迟证退回通用带。真实日周入口自动发行普通与顺势收敛三角形 B，按实际父数法独立核得 17/44 与 14/44，使用 38%–50% 或 10%–40% 的正确带。证据未齐、价格坐标不同或平台 B 不套用。核对原始栏、日期和归档伪造，均不调整交易条件。[日周发行](../../tests/test_period_triangle_roles.py) · [同周期与迟到](../../tests/test_classical_correction_ratios.py) |
| `G17.multiples` | 可计算指引 | 已验收 | 涨跌推动区分本腿点数与原起价百分比，普通、延长浪 1/5 和净程各用自己的原始栏。平台 B/C 及扩散 C 偏移不混作幅度，基于同一 A 的多个取法只计同组。正式日周归档分开同向三角形腿和横向、定向复合腿。迟证或伪换参考比率不会读入。[推动与平台](../../tests/test_classical_ratio_guidance.py) · [三角形](../../tests/test_period_triangle_thrust.py) · [组合](../../tests/test_classical_compound_endpoints.py) |
| `G17.golden` | 可计算指引 | 已验收 | 涨跌正式归档核对普通、延长浪 1、延长浪 5 三分支。第 192 位的顺势平台四浪在同一次正式发行保留浪 4 起点 140、正统终点 130 与逆向极值 127，同属一组。已触及或越硬界不显示，截短按浪 3 边界，完成只列对照。伪换子证、价位越界和提前读入均拒绝。[端点、上限和发行用例](../../tests/test_classical_golden_sections.py) |
| `G17.compatible` | 可计算指引 | 已验收 | 双向原始 OHLC 经日周搜索和实际简报发行，在同一已证父推动的浪 4 三角形内归档两个独立来源。用浪 1 的点数或百分比均只有一个丈量，共用 E/浪 4 起算点不加计。父链移植、复用三角形原始栏、错误价位、实时迟收和已触及反例不会生成双来源参考。未登记的配对不跨数法合并，不生成交易条件。[涨跌与归档](../../tests/test_period_target_confluence.py) |

## T5　日用、历史和迁移

| 断言 | 性质 | 状态 | 当前证据与尚缺范围 |
| --- | --- | --- | --- |
| `F06.alternatives` | 结构与位置 | 已验收 | B8 冻结 OHLC 通过实际服务并列推动浪 3 的延长读法及 `150/140/152` 平台读法，后者不依赖 Top 20。B 未确认时不显示这组解释。154 只触发平台支的失效，本支同根歧义和迟到缺口也不会核销另一支。终端、Markdown、HTML、归档及历史命令已核对。[回归](../../tests/test_brief_grouping.py) |
| `F06.change` | 工程 | 已验收 | 日线和 15 分钟分开核对了补证、末端移动、阶段推进、原分组或父位替换及备选接任。排行卡之外并列展示的读法必须自身条件未失效、且续接发行时已知结构才可接任。同槽原始端点被修订不判为普通阶段推进，迟收的盘中栏不提前宣告硬失效。实际 15 分钟归档及评估复核一致。[历史](../../tests/test_decision_comparison.py) · [盘中入口](../../tests/test_classical_intraday_history.py) |
| `F08.optional_terms` | 定性指引 | 已验收 | 详细终端、Markdown 和 HTML 解释数字与字母。已证父位只说明局部用途。缺失、迟到、暂定和互相冲突的父位不能证明长期牛熊。[术语与发行测试](../../tests/test_classical_terminology.py) |
| `F08.discarded` | 结构与位置 | 已验收 | 详报说明旧称及书中重新划分方案。用真实 ZigZag 的涨跌镜像确认相似外形仍不能跳过平台与短 C 的核验。报告读回的业务字段不变。[术语与真实拐点测试](../../tests/test_classical_terminology.py) |
| `X04.identity` | 工程 | 已验收 | 原始端点、结构和发行分别保留身份。实际新旧 wheel 的同范围历史比较标为 `CONFIG_CHANGED`，验证原发行、报告哈希和旧核销不变。15 分钟阶段推进与真换浪分开计数。[历史测试](../../tests/test_decision_comparison.py) · [候选与旧回执](2026-11-27-wave-theory-implementation.md#t5-隔离候选的日用入口与迁移) |
| `X05.daily` | 工程 | 已验收 | 在仓库外装入拟发布默认规则的 wheel，单代码入口覆盖盘前、待首栏、盘中、午休、收盘后、休市、有无历史和盘中源断开。旧配置保留源、缓存、输出并提示。同候选的中美真实冻结盘中都有 60 分钟背景。候选路径已验证，未切工作树默认；SPX 短周线样本无卡仍是 T6 未决证据。[候选验证](2026-11-27-wave-theory-implementation.md#t5-隔离候选的日用入口与迁移) |
| `X05.outputs` | 工程 | 已验收 | 实际隔离候选的终端、Markdown、HTML、JSON 与 Plotly 图比较证据方向、结构、行情栏和值。失效价以归档值核对图线和可见文字，主备子证及请求/已证层数可回查。真实冻结格对照共同展示的状态和主选，缺栏不产生卡片。[候选验证](2026-11-27-wave-theory-implementation.md#t5-隔离候选的日用入口与迁移) |
| `X06.hashes` | 工程 | 已验收 | 实际候选与旧 wheel 区分规则、计算和归档的身份，已核对版本化回执读回。v6 特征顺序与旧版相互隔离，注册和回放拒绝错版本；逐指数未通过分箱时不给概率。当前真实冻结报告仍有波浪输出且无批准概率。[特征回归](../../tests/test_classical_forecast_features.py) · [候选与旧回执](2026-11-27-wave-theory-implementation.md#t5-隔离候选的日用入口与迁移) |
| `X08.continuity` | 工程 | 已验收 | 用正式 v0.8.0 wheel 发出带模拟实收时钟的旧回执，再由本轮候选 wheel 从仓库外核对。已触发及升级时按旧条件触发的预案保留原栏并按旧期限核销。等待计划仅取消一次。同号同修订但条款不同者不能共享取消或盘中触发。正式发版仍需用最终交付包重复核验。[迁移探针](../../scripts/probe_index_plan_migration.py) · [独立反例](../../tests/test_index_plans.py) |
| `X09.typed_conditions` | 工程 | 已验收 | 四类条件依各自定义、原始栏及截止分别核销。改换解释文字不会改变语义。同根两种退出并触不排先后，封存实际条件。正式简报、结算和回放对同一合成价格路径读回相同证据；迟收反例不提前给标签。[回归](../../tests/test_outlook_condition_audit.py) |
| `X09.denominators` | 工程 | 已验收 | 候选八个模拟场景、八个冻结格全数登记，保留盘中源失败、无卡、真实缺栏和搜索截断。冻结数据逐格记录快照读回、分析、发布及内存，单列实际慢路径与未完成研究，不以旧跑分充抵。旧性能专项仍保留各自计数规则。[回放测试](../../tests/test_wave_theory_replay.py) · [日用分母](2026-11-27-wave-theory-implementation.md#t5-隔离候选的日用入口与迁移) |

## T6　发布验收

| 断言 | 性质 | 状态 | 当前证据与尚缺范围 |
| --- | --- | --- | --- |
| `X07.coverage` | 工程 | 已验收 | B1–B15、来源与实现的双向盘点、三格独立原始行情核对及 SPX 同截止周线补证已完成。最终候选的 1,656 个离线测试、8 个模拟日用场景、9 个真实冻结格、跨版本归档与核销证据全部复核。待试验的预测证据不计入理论签收。[协议测试](../../tests/test_wave_theory_protocol.py) · [发布总验收](2026-11-28-wave-theory-release-audit.md) |
