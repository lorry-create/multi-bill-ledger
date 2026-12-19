# 归账｜B 单组确认前影响预览：后端开发与验收计划

状态：实施前协作稿。基线为 Windows `feat/auto-sync` @ `386f4af` 加本机既有 M1/M2/A 等未提交改动；保留全部既有改动。本阶段只产出开发文档。开工、实跑和签收是独立门禁，不把本计划当验收结果。

## 1. 目标与范围

- 只预览**本人已存在、仍待确认的一组**，按其真实双侧交易涉及的一个账期、当前拟选择的 R1/R3/R4 类型给出该组确认前后净支出与收入。不做多组求和、手动关联预览、历史重算、预算预览、PDF 预览、自动关联或自动确认。
- 预览是一刻的反事实：不新增交易、不改行/链接/版本、不写审计、不持久化快照或日志、不调用模型和支付平台。不改正式月报 JSON/PDF 形状、确认入口和手动关联入口的既有功能。沿用普通会话验证；与其他 GET 一样，既有认证中间件可能更新会话最后活跃时间，不写任何账本业务数据。
- 不增加数据库表/字段/索引/迁移，不改 `main`、部署、采集器、官方 API、默认账本或核心 v0.2.0 生成物；对账路由是与核心 OpenAPI 独立的既有扩展，前端更新现有手写对账 SDK。候选 SHA 未含本机未提交改动，不能向队友宣称已公开发布。

## 2. 固定 HTTP 契约

`GET /api/reconciliations/{link_id}/impact?month=YYYY-MM&expected_version=1&relation_type=r1_same_expense`

三个查询均必填。账期按 Asia/Shanghai，以实际双侧的 `Transaction.month_index` 和载荷日期一致性校验，必须属于双侧之一。URL 中不放 token。200 响应使用 `Cache-Control: private, no-store`。

```json
{
  "link_id": "example-owned-link",
  "month": "2026-11",
  "relation_type": "r1_same_expense",
  "version": 1,
  "net_expense": {"before_fen": 16700, "delta_fen": -8000, "after_fen": 8700},
  "income": {"before_fen": 15000, "delta_fen": 0, "after_fen": 15000},
  "preview_token": "<opaque signed snapshot>"
}
```

以上为接口形状示意，收入值不主张是 M3 数据。金额皆人民币整数分，可为负数；固定 `before_fen + delta_fen == after_fen`。不返回交易 ID、摘要、原始金额或商户、单号、账户、文件/截图、服务器地址、运行时间戳、密钥或模型状态。

若 UI 已让用户预览再确认，则继续调用原 `POST /api/reconciliations/{link_id}/decision`，仍须会话 Cookie 和 CSRF；本次把预览的类型和版本原样送回：

```json
{
  "action": "confirm",
  "expected_version": 1,
  "relation_type": "r1_same_expense",
  "expected_preview": {"month": "2026-11", "token": "<opaque signed snapshot>"}
}
```

`expected_preview` 是新增的可选嵌套字段；仅 `action=confirm` 可带，带票时必须同时明确 `expected_version` 和 `relation_type`。旧前端不带票及其他命令继续使用既有流程。任何带票预览失败/过期不得由新 UI 自动退化为无票 POST 或自动再次确认。响应沿用 `ReconciliationItem`。版本、预览和类型都不是授权凭据。

| 结果 | 语义 |
| --- | --- |
| 401 / 403 | 既有无会话、写端缺 CSRF 处理 |
| 404 | 链接不存在或不属于当前用户，统一不泄露存在性 |
| 409 `RECONCILIATION_PREVIEW_STALE` | 已不再待确认、版本或输入快照/票据不符；刷新后重新明确选择，不能重投 |
| 409 `RECONCILIATION_CONFLICT` | 双侧已被另一组已确认关联占用；沿用真实确认冲突语义 |
| 422 `VALIDATION_ERROR` | 查询/请求格式非法，或所选月不在当前本人双侧账期。若确认时原先合法的月份被改，视为 409 过时 |
| 503 `MONTHLY_REPORT_INCOMPLETE` | 与本预览相关数据不可验证、坏密文/无效金额/日期等；不显示任何估算，不提交确认；不泄露哪条记录或内部错误 |

## 3. 实现原则与建议文件

1. **同一读取、同一口径。** 在 `backend/app/services/reporting.py` 从现 `_monthly_input`、`build_monthly_report` 提炼内部快照装载、带条件的严格载荷读取和唯一计入集合 helper；现有月报继续使用同组件、保持既有「已排除坏载荷时只降级证据，正式应计坏载荷 503」语义。预览在一条拥有者限定的 SQL 读取候选及两侧、目标月已确认流水、有效已确认边和是否占用的投影；月索引参与服务器过滤，不扫多账期或分页响应。对账两侧另由 owner + confirmed 条件约束，只验证必要输入；对外月交易仅在本组身份/合法性校验中使用，不外送、不计入本月。已存在边的排序/唯一排除复用现 `confirmed_link_edges`、`excluded_txn_ids_for_link`，与现月报一致。待确认/撤销/忽略关系不进入正式基线。
2. **单一不可落库的 overlay。** before 为正式确认关系下的计入 rows；after 在同一内存快照加一条选定类型的有效关联，再跑同一个去重排除 helper 与 `compute_totals`。不凭类型给金额签名、不做备用口径、不过滤或降级坏数据为 0。仅该 preview 采用严格 fail-closed；已有正式统计仍按原不可读证据边界。合成历史重叠的同一交易不可重复扣，新候选与已有已确认边共享任意一侧时拒绝，不展示一个实际不能提交的数字。预算不是预览输入；不声称同步预览预算或保证整份 PDF 可生成。
3. **无状态历史与过时收口。** 在新 `backend/app/services/reconciliation_impact.py` 封装投影和用途独立、以既有应用秘密派生的 HMAC 票据（固定格式，常量时间比较，不输出明文）。绑定本人、链接、链接版本、两侧标识/版本、选定类型/月、按稳定次序排列的本月有效输入与确认边/占用；输入可用版本加加密载荷摘要，不能仅签前后和（同额替换可能掩盖漂移）。不保存票、不写 access detail、不从票取得 owner；票一定要持当前有效会话，不能携票越权。GET 只读；带票 POST 在本次写事务内重读、比较当前快照，确认时校验两侧仍合法且同时通过既有的冲突判断；以本人、待确认和预期版本为写条件，验证失败不插审计。按数据库支持局部锁/原子条件门禁，优先保护当前候选和两侧关联，不引入全账本/全表锁。预览描述是验证当时的数值，不为之后的另一批入账或其他操作冻结整个账本。公开受现有数据库事务能提供的边界约束，不能把现两次普通 SELECT 当锁。
4. **路由与业务边界。** 在 `backend/app/routers/reconciliation.py` 添加该扩展 GET，用 `require_session`，沿用 `require_csrf` 验证现 POST；在 `backend/app/reconciliation_schemas.py` 增金额区块、结果、`expected_preview` 形状和合理长度。由现 `backend/app/services/reconciliation.py` 确认路径接入带票核验/版本条件；不改变旧客户端业务入口、扫描、日志格式和角色。必要时将共享已确认占用判断提为内部 helper；不得把现有普通 GET/旧确认功能另造一套数据库或迁移。
5. **监控与降级。** 无外部调用，无后台持久事件，无新公开日志；返回固定故障信息。只在用户明确展开时发单组 GET，换账期/类型/候选/版本立即作废。超时、服务旧版或 503 时只说暂不能预览，旧客户端确认保持兼容，新客户端本次已开启预览时不绕过票，用户可返回对账、刷新或稍后重试。通过已有请求上下文做匿名运行检查，不记录业务金额、票据和链接 ID。

## 4. 验收矩阵（合成数据，隔离 profile 与端口）

| 路径 | 可复核期望 |
| --- | --- |
| R1 纯重复消费 | M3 类合成场景：before 16,700 分，delta −8,000，after 8,700；未确认时真实正式月报仍为 16,700，带票确认后读正式月报 8,700、对应中文 PDF 为 ¥87.00；撤销后恢复 |
| R4 银行侧实际为收入 | 预览收入减少该笔数额，净支出前后相同；单独核对 M3 示例，不把收入冲销称为产生新的支出 |
| R4 银行侧实际为退款 | 排除本月重复抵扣使净支出 +2,000 分；收入不变；用 M2 类另一个合成夹具，不混 M3 数字 |
| R3／跨月 | 本月只计真实归属一侧；外月不披露字段、不因 `link.month_index` 归错。纯 transfer/repayment 可为 0；入出账仍按真实 flow 处理；非双侧月拒绝 |
| 冲突与历史重叠 | 已排除流水不二扣；同组冲突返回 409。验证相同候选同时确认不能写两个审计（现有已有的审计依单次写）；弱网络重试只查状态 |
| 漂移／授权 | 版本、改交易月份/金额、更换类型/账期/候选、该月并发新增或其他关系已确认、伪造或使用别账户票 → 409/404、无部分写入。验证无 CSRF、A/B 访问隔离、输出不含私密字段。两次 GET 或取消不改变链接/流水/审计 |
| 坏密文 | 本月应计或本组必要输入损坏时 503，确认不改变账本；与 M2 月报/PDF 已有坏密文处理各自保留，官方 API 工作树变动不纳入 |
| 兼容与部署 | 旧 confirm/dismiss/revert/manual、核心契约检查、正式报告/PDF 回归；隔离 Windows SQLite 真实 HTTP，能用隔离 PostgreSQL 再验证并发 SQL；没跑的单独标未验。无真实支付账/原件，不用默认数据库，不合并推送 |

优先补 `backend/tests/test_reconciliation_impact.py` 或 `test_t04_reconciliation.py` 独立专项，再运行 `test_reporting.py`、`test_rules_and_exports.py`、`test_t04_reconciliation.py` 及 `tools/check_implemented_contract.py`（按现有隔离测试入口执行）。以固定用例的请求/响应、正式报告/PDF 对数和实际数据库种类作证；视实际阶段耗时估 1–2 个工作日（不含最终跨机部署），未验证不替用户承诺。任何发布、公开演示、修改默认数据库均不在本次计划。
