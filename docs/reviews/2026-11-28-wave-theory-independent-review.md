# 经典波浪规则独立代码审查

审查对象为本地 0.9.0 的 `classical_v1`，基线提交 `6d66dd3`，对照已经验收的候选包与[本轮约定](../protocols/elliott-wave-engine-contract.md)。沿根枚举、区间细分、日周与盘中关联、简报和归档读回，重点查合法数法被漏掉，以及所需证据未齐却标为确认。用有界资源串行跑离线反例，不运行正式留出。未修改生产代码或原验收记录。

复现 4 项 P2。三项以实际分析服务或正式报告复现，一项以合成原始 OHLC、真实交易日历和生产局部查证结果在日周接口上复现，尚未确认默认 CLI 会自动选中其周线父候选。现有相关回归 15 项全过，不能覆盖这些反例。在修复并复验之前不建议公开发布。

## EW09-R01 · P2 · 区间方向错误会漏掉根搜索已证的双锯齿

- **定位** `match_interval` 在 `hierarchical.py:461` 只比较首尾报价决定方向，`IntervalMatch.candidate()` 也以相同方式重算。根搜索在 `matcher.py:544` 取已确认起点的高低类型作为首个作用腿方向。[区间](../../src/elliottwaver/engine/hierarchical.py) · [根搜索](../../src/elliottwaver/engine/matcher.py)
- **复现** 原始日线产生 `低 100 → 高 150 → 低 65 → 高 99`，每段均有自己的锯齿细分。根搜索确证 `DOUBLE_ZIGZAG / UP`，组合细分规则为 `PASS`。将最后一价分别放在 99、100、101，根搜索三者均已证且未截断。用相同原始栏、拐点及截止做区间查询，99 和 100 都是 `PENDING / WXY_SUBDIVISION_UNVERIFIED`，并且搜索展开数为 0。101 则正常验证。项目 C12 已撤销组合层 X 不得触及 W 起点的旧门槛，不能用净方向重新引入这个限制。[约定](../protocols/elliott-wave-engine-contract.md#t2-与-t3-的规则级约定)
- **影响与验收** 根上可以正确展示，但作为子结构或跨周期补证时可能漏掉。区间与根应共用方向口径，并保留被证明的方向贯穿递归和归档。在相同输入、合法位置和充分预算下，根与区间对起点下方、恰等、高一档及下跌镜像均一致。父腿自身方向或结构仍不相容时继续拒绝，不加放行特例。

## EW09-R02 · P2 · `--allow-gaps` 对跨缺栏的硬规则出具 `PASS`

- **定位** `service.py:419` 已发现未知缺口，但 `service.py:505` 的根搜索没有接收缺口范围。子浪查证接收了缺口，根的实际区间高低价仍由现存栏计算，`rules.py:499` 照常为该结果附证据时刻。[分析服务](../../src/elliottwaver/service.py) · [规则](../../src/elliottwaver/engine/rules.py)
- **复现** 一组真实交易日历上的合成普通推动端点是 `100 → 125 → 112 → 169 → 143 → 188`。只改变浪 4 内一根日栏。该栏无越界时 `W4_NO_OVERLAP=PASS`。把其低价改为 124 后，同一数法被拒。再将整根日栏删除，严格模式正确返回 `INSUFFICIENT_DATA`。允许缺栏后，状态变回 `OK`，带 `ALLOWED_GAPS`，正式归档读回该数法的 `W4_NO_OVERLAP=PASS`、实测 143、边界 125，并有可核时刻。搜索未截断。结构树仍为 `PENDING`，不能据此认为市场预案已经放行。
- **影响与验收** 缺栏警告没有抵消独立硬规则被标作通过。对缺栏所在的腿，已经观察到的违规仍可判失败，但缺失区间可能藏有违规时不得出具 `PASS`。若允许继续展示轮廓，应把相关规则和依赖它的结论明确标为待证，并保留不跨缺栏的独立证据。用无缺口、缺口、后来补回界内和界外四个前缀核对终端、JSON 和简报。

## EW09-R03 · P2 · 缺少必要短 C 细分的候选仍显示「结构已完成」

- **定位** `brief_text.py:200` 将 `COMPLETE` 一概翻译为「结构已完成」。`candidate_title` 在 `brief_text.py:253` 只为未证组合改写成「轮廓已闭合」，没有对短 C 等必要细分使用同样区分。终端、Markdown、HTML 共用标题。[标题生成](../../src/elliottwaver/visualization/brief_text.py) · [终端调用](../../src/elliottwaver/cli/console_render.py) · [简报调用](../../src/elliottwaver/visualization/brief_formatter.py)
- **复现** 用确认了 A、B、C 端点但 C 单调无驱动子浪的原始日线。上涨镜像 A 为 140、C 为 139.99，下跌镜像 A 为 210、C 为 210.01。两例都正常进入简报卡，结构为 `PENDING`，`C_PROGRESS` 和 `ZIGZAG_SHORT_C_SUBDIVISION` 均是 `PENDING`，程序也没有发出短 C 已验证的亚型标签。但正式终端、Markdown 和 HTML 的这张卡仍写「锯齿形 ABC · 结构已完成」。发布后读回仍显示同一矛盾。这是输出语义错误，不是引擎把该子树内部标作 `VERIFIED`。
- **影响与验收** 人工只读首屏时会把已确认端点当作已确认浪型。固定终点、外形闭合、必要子结构未证与已证应分开表达。缺 C 子证、确证短 C、必要证据仍迟到以及普通推进 C 各跑一遍，断言终端、Markdown、HTML 采用与 JSON 规则状态一致的措辞。

## EW09-R04 · P2 · 日周历史查证绕过已证复合父结构门槛

- **定位** `timeframe_link.py:417` 的专项入口确认父复合调整的 `COMPOUND_COMPONENT_SUBDIVISION=PASS`，但 `timeframe_link.py:717` 的嵌套入口及随后的通用 `_HistoricalLeg` 调度只用父模板、阶段和固定端点。嵌套搜得局部树后，`timeframe_link.py:1305` 直接发布 `VERIFIED/EXACT_LEG` 和相对低一级。归档对有 `parent_evidence` 的关系额外查父腿，通用路径零散证明可不带该字段。[日周关联](../../src/elliottwaver/engine/timeframe_link.py) · [关系契约](../../src/elliottwaver/schemas/wave.py)
- **复现** 从原始日线及真实会话生成周线，并指定由生产拐点与结构构造器产出的 WXY 周线轮廓 `95 → 160 → 141.1 → 181.1`。上层阶段是 `COMPLETE`，但组合证明为 `PENDING`、亚型未确认。调用真实日周关联，`depth=1`。原始日线确实可在同一区间证出内嵌三角形，但程序额外把它归成这个未证周线组合的最后 X，并发出 `VERIFIED` 和 `relative_degree.levels=1`。该关系可通过 JSON 读回。这个受控接缝用例没有替换局部树或原始栏。尚未证明单代码默认配置会自动选中这个周线轮廓，也未将同批其他搜索受限项计作本问题。
- **影响与验收** 「这段日线可证三角形」不等于「它已证属于这份周线组合的最后 X」。为直接匹配、通用历史与嵌套补查统一父证明门槛。未证父位可以保留子形态线索，但关系保持 `PROVISIONAL`，不发布已证相对浪级。需要分别验证已证最后 X、父轮廓待证、三重组合非最后 X1 和父证实际迟到。

## 复现材料

本机 `reports/wave-theory-validation/independent-review/2026-11-28/` 保存四个离线探针、各自的原始日志和 `artifacts.sha256`。这些脚本故意断言能复现当前错误，修复后应改写为验证预期行为的独立回归。复跑时从仓库根目录执行，例如：

```bash
export PYTHONPATH="$PWD/tests:$PWD/src" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
pack=reports/wave-theory-validation/independent-review/2026-11-28
for case in compound-direction gapped-impulse short-c-label unproved-parent; do
  timeout -k 3s 80s prlimit --as=1300000000 -- .venv/bin/python "$pack/$case.py" || break
done
```

`regressions.log` 另保留原 15 项定向回归，覆盖条款目录、区间截短一致性、缺短 C 查证、价格来源、日周与盘中时钟。没有重跑完整 1,656 项，不把这轮抽查外推为其他断言已经独立穷尽。

## 修复复验

原始反例和日志保留不变。修复的经典规则使用新的引擎证据版本，旧归档不重写，也不作为新规则的验证结果。

| 问题 | 修复及定向证据 |
| --- | --- |
| EW09-R01 | 经典根搜索和区间细分使用同一首腿方向，匹配结果将方向传入子树。比较最后一价落在起点两侧或与起点相同的六个涨跌镜像，根和区间均识别同一双锯齿，组合证明均通过。 |
| EW09-R02 | 根规则收到缺栏范围，受影响的影线通过项与区间包络降为待证。用完整界内报价、完整越界报价、缺栏以及缺栏但已观察到越界作对照。严格模式仍返回数据不足，不跨缺栏的浪 2 规则仍可通过。归档读回不为未知区间记录实测价或已知时刻。 |
| EW09-R03 | 端点闭合但必要细分待证时，标题写「轮廓已闭合 · 必要结构待证」。用多头和空头短 C 轮廓、已证短 C、正常推进 C 核对终端、Markdown、HTML 及 JSON 读回。正常推进不因更深的可选细分尚缺而改写标题。 |
| EW09-R04 | 日周直接匹配、通用历史、嵌套及盘中共用整组父证明门槛。合成原始 OHLC 上的日线三角形保留独立查证，未证周线父级的 X 关系为 `PROVISIONAL`，无相对浪级。另用实际交易日历聚合出已证周线 WXY。最后 X 在完整父证明可见前仍待核，父证到齐后可确认，关系时刻没有回填到较早的 X。一并检查三重复合的非最后 X1 和盘中查证门槛。 |

46 个不同的定向用例分批通过，含新反例和既有的价格来源、截短第五浪、三角形位置与短 C 回归。Ruff、依赖和差异检查通过。测试串行执行，单进程峰值不到 500 MiB，原始审查材料通过 SHA256 完整性校验。[独立审查回归](../../tests/test_classical_review_regressions.py) · [盘中父腿回归](../../tests/test_intraday_proof_memo.py)

这些是本地离线定向复验，不替代修复后的完整发布验收或自然前向样本。
