# 美股全时段前向验收登记

本协议核对安装包实际收到的行情、当时可读的报告、完整日周及 5／20 个交易日的成熟结果。生成的审计和支持矩阵**不会**改变默认行情、下单或批准模型。开发夹具、封存前的账号联调和事后回补各保留原身份，不计入准时实收。

**本协议不是 1.1.0 的发布步骤。** 1.1.0 按离线验收发布，原定 2026-12-14 开始的采集任务已在启动前取消。下方日期仅作登记格式示例。以后若另行开展研究，须选一个尚未开市的正常整周，并用届时的账户、配置和安装包签发新封存。旧封存和空网格不能用作实收或资格证明。 [1.1.0 发布验收](../reviews/v1.1.0-release-validation.md)

## 先登记时间和口径

在纽约周日 21:00 之前选择接下来的一个正常交易周。`week_start` 必须是周一，`week_end` 是周五，五天都须有完整的夜盘、盘前、常规及盘后。节假日和提前收市由另行登记的日历反例验证。不要把某一只股票、ETF 或行情券商的覆盖扩展到别的证券或原生指数。

登记文件示例如下。占位文本须换成实际候选的标的 ID 和指定整周的日历摘要，不要使用密钥、账号号码或会话令牌作为 `account_scope`。

```json
{
  "schema_version": "us23h-forward-v1",
  "account_scope": "local-sip-study",
  "week_start": "2026-12-14",
  "week_end": "2026-12-18",
  "bar_receipt_grace_minutes": 5,
  "issue_grace_minutes": 8,
  "minimum_maturity_receipts": 1,
  "subjects": [
    {
      "symbol": "SPY",
      "instrument_id": "REPLACE_WITH_VERIFIED_ASSET_ID",
      "profile": "nyse-arca-23h-v1",
      "feed": "sip",
      "adjustment": "provider_all",
      "access": "DELAYED_SIP",
      "calendar_version": "nyse-arca-23h-v1/REPLACE_WITH_REGISTERED_WINDOW_DIGEST",
      "nominal_delay_minutes": 20
    }
  ],
  "research_seal_ids": []
}
```

从 `elliottwaver data inspect SNAPSHOT_ID` 取已核标的的 `instrument_id`。用候选程序执行 `load_calendar(instrument, week_start, week_end).version` 取得登记范围的版本，`instrument` 必须带 `us_equity_calendar="nyse-arca-23h-v1"`。这不是更长历史快照的日历摘要。`nominal_delay_minutes` 对应候选配置的延迟缓冲。登记的 `access` 是要核验的访问层级，不代替实际数据回执。独立的影子执行或预测研究，可在封存时登记其已生成的 `seal_id`。登记一个哈希不表示该研究通过。

```bash
elliottwaver us23h seal --protocol forward.json --wheel "$CANDIDATE_WHEEL" \
  --config "$SEALED_CONFIG" --output evidence/forward-seal.json
elliottwaver us23h audit --seal evidence/forward-seal.json --reports reports \
  --config "$SEALED_CONFIG" --output evidence/forward-initial-grid.json
```

封存校验 wheel 的文件清单、包源码、规则版本、运算配置、预案策略、依赖和应有网格，并以不可逆的凭证指纹绑定当前 Alpaca 帐户。不会打印或归档密钥。更换密钥或访问口径后，不借用原账号的分钟缓存、停复牌或正式收盘证据。离线工程预演可使用 `--unbound`，其结果不能登记自动资格。不能覆盖原封存。初次审计不需要价格或报告，可以先查看 `minute_grid`、`issuance_grid`、`closure_grid` 和两档 `maturity_grid`，不要把未到时的行记成漏发。

## 在对应时钟执行

- 价格按登记时间采集。正常一周每个标的 6,900 个分钟预期区间。固定保存实际分钟快照的 ID。原始／复权同栏、原始实收、无合格成交及缺失分别入账。历史补齐可辅助解释，但超过登记宽限的格仍是迟到。
- 对每阶段在首栏和末栏的名义可用时刻运行 `elliottwaver brief SYMBOL --session exchange-23h --timeframe 15m --config "$SEALED_CONFIG"`。周一交易日额外保留纽约午夜后的一个检查。周末前还须保存本周五日的全时段日栏和完整周栏。可通过 `data fetch` 保存实际日周行情，即使当前历史不足以签发日周简报。不要用 `--as-of` 重算冒充当时发行。报告须保留原始输入、准备快照与 `issuance.json`。
- 每日维护、周五收市后及周六分别在 `closure_grid` 登记的区间执行 `elliottwaver us23h clock SYMBOL --seal evidence/forward-seal.json --config "$SEALED_CONFIG" --output-dir evidence/closure`。这只验证安装程序当时的开市判断，不代替原始成交覆盖或行情权限。
- 正式收盘用 `data fetch-us-close` 单独取证。原始日栏、周栏分别与原始分钟及实际成员日栏对账，不能用全时段末价覆盖正式收盘。单市场范围不足以满足预案历史长度时，报告分母仍保留，闭合行情可以独立核验。

把实际保存的快照 ID 写入一个 JSON 字符串数组，作为 `--captures`。没有采集结果时省略该参数。保留第一批证据目录和每次审计文件，等待下一时段观察时写新文件。

```bash
elliottwaver us23h audit --seal evidence/forward-seal.json --reports reports \
  --captures evidence/snapshot-ids.json --closure-receipts evidence/closure \
  --config "$SEALED_CONFIG" --output evidence/forward-audit.json
elliottwaver support-matrix --us23h-seal evidence/forward-seal.json \
  --us23h-audit evidence/forward-audit.json --json --output evidence/support-matrix.json
```

`maturity_grid` 仍绑定原发行和首次可读时的冻结交易日。只有自然到期、存在同口径价格证据、两份快照的价格基准可对齐，才登记 `MATURE_WITH_VERIFIED_OUTCOME`。它是成熟证据，不代表模型得分通过，也不等于预案已触发或可模拟成交。影子执行用独立的 SIP 盘口原文和自己的封存协议。模型审批与独立人工判读用各自的留出及门槛。

从 1.1.2 起，`support-matrix` 读取这类文件时标为 `AUDIT_SUMMARY_ONLY`。它检查封存槽、成功行所需的见证 ID、发行与到期时钟，但不重新加载原始行情和报告。需重新核验时，以原来的封存、快照、报告和时钟回执重跑 `us23h audit`；行情自动资格仍由 `us23h qualify` 单独验收。

## 资格登记与撤回

当同一标的至少有一个完整正常交易日通过四段原始／复权同栏实收和日栏对账时，用 `qualify` 重算原快照和回执。每段都要有实际价格栏，整段不得以没有合格成交的证明代替。重算结果单独输出，只有绑定账户、资产 ID、来源、版本和时钟一致的结果能登记。资格针对行情选择，不依赖 5／20 日的模型或交易研究是否成熟，不表示交易所、期货工具或别的标的也获证。

首次登记实时 SIP 时，在绑定账户的新封存中登记 `REALTIME_SIP`，延迟值须与同一份配置的 `data.us_realtime_sip_delay_minutes` 一致。分钟取证在已登记的分钟收讫窗口执行。完整日栏与周栏分别在自己的收讫窗口取证。以下文件名应按每次采集的标的和时点区分，便于汇总。

```bash
elliottwaver us23h capture SPY --seal evidence/forward-seal.json \
  --config "$SEALED_CONFIG" --timeframe 1m > evidence/spy-minute-example.json
elliottwaver us23h capture SPY --seal evidence/forward-seal.json \
  --config "$SEALED_CONFIG" --timeframe 1d > evidence/spy-daily-example.json
```

每次输出一个包含快照 ID 的 JSON 数组。把成功采集的数组合成一个字符串数组，保存为下面的 `evidence/snapshot-ids.json`，也可以交给 `audit --captures` 对账。`qualify` 核准后，账户才获得该封存标的的实时档位发行资格。

```bash
elliottwaver us23h qualify SPY --seal evidence/forward-seal.json --reports reports \
  --captures evidence/snapshot-ids.json --config "$SEALED_CONFIG" \
  --output evidence/qualification-audit.json
elliottwaver us23h status SPY --config "$SEALED_CONFIG"
elliottwaver us23h adopt SPY --config "$SEALED_CONFIG"
# 在确认有问题时执行，既有归档不会改写
elliottwaver us23h withdraw SPY --reason "供应商证据待复核" --config "$SEALED_CONFIG"
```

新工作区在 `auto` 下可使用已登记的资格。已有常规归档的工作区保持原口径，直到明确采用。`adopt` 不改配置文件，若配成 `regular`，需把所需调用明确设为 `auto`。采用后失去资格或暂停来源时停止新发行，不换成常规盘来解读原预案。明确请求 `data fetch --session exchange-23h` 仍可取数以便核销或重新取证。恢复新发行要使用撤回后另行封存的凭证，原历史和未到期条款不改写。

## 离线分母与候选包回执

`support-matrix --us23h-offline-ledger PATH` 核对离线运行器保存的用例清单和逐项回执。安装包中没有测试树时，增加指向原工作树的 `--us23h-test-root`。`--us23h-wheel` 与 `--us23h-install-receipt` 必须同时提供。安装回执登记独立环境中的版本、依赖检查、诊断和离线演示，并核对实际 wheel 文件摘要。矩阵分开列出对接的两份回执。它们不替代 T13 的旧版结果对照，也不替代 T12 的账户与市场回执。

运行器正在写入一批测试时，支持矩阵显示进行中，不把尚未对账的逐项回执和上一批的汇总拼成结果。持有完整台账后再进行最终签收。

复核旧台账时，使用它所对应的候选安装包及原测试输入树。源码、项目版本或纳入摘要的协议文档变更后，不把旧台账当作当前版本的全量回执。比如 1.1.0 的 2,063 项全量测试属于 rc3，正式 wheel 有自己独立的定向验收。

## 研究回执与支持矩阵

使用 `--us23h-shadow-result PATH` 关联影子执行结果目录。封存前向结果还须提供评估时的 `--us23h-shadow-seal PATH`。矩阵检查原封存、发行分母和产物清单，并保留研究输出的未通过原因。只有研究封存已列入对应账户前向封存、运行身份一致、采集和所用发行均未早于前向封存，才列为已登记前向研究结果。关联研究结果不等于行情资格、批准模型或获准交易。

使用 `--us23h-recognition-result PATH` 关联经盲标导入生成的私有数据目录。矩阵核对案例、标签和分组分母，只输出各标的、周期、阶段与分组的数量，不输出个人身份、分析答案或市场概率。附上数据时仍显示未评分；独立人员和模型的有效性需分别核验。
