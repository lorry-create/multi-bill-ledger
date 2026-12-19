# 智能生成分类规则建议开发文档 · 后端

面向 12 月 20 日决赛交付，基于发布分支 `release/finals-local-20261219` 的 `4aff3c4da0b272b58341e5900f87854c06673a25`，共享契约版本 `0.2.0`。前端对接见[前端开发文档](dev_smart_rule_suggestions_frontend.md)。接口示例使用合成数据。

## 1. 决赛范围和现状

本轮交付「已入账扫描 → 本地词典建议 → 用户核对 → 批量新增规则」，数据库零迁移。可选公开词表 AI 留待以后评估，在本轮扫描中保留模式字段和明确的禁用回执。

| 实际代码 | 现状及对设计的影响 |
| --- | --- |
| [模型](../backend/app/models.py)、[导入服务](../backend/app/services/imports.py) | `transactions` 按 `user_id` 隔离，有明文 `source`、`status`、`flow_type`、`created_at` 等索引字段或元数据。商户、摘要、金额和源交易号包含在 `encrypted_payload`。确认导入写 `status=confirmed`。待核对草稿在 `import_batches.encrypted_rows`，另有重复状态、过期、处理租约和可编辑内容。 |
| [规则路由](../backend/app/routers/rules.py)、[规则服务](../backend/app/services/rules.py) | 规则内容加密，表内无明文商户唯一索引。现有 `upsert_rule` 锁本人账号行再解密比对。`create_rule` 会更新命中规则，并按请求调整启用状态。批量采纳须复用锁和写入格式，采用只新增语义。 |
| [规则词典](../backend/app/intelligence/rules.py)、[标准化](../backend/app/intelligence/normalize.py)、[类别契约](../contracts/openapi.json) | 已有瑞幸、咖啡、餐饮、地铁等词，匹配遵循最长关键词优先。规则实体使用 `ResolvedCategory`，共九类。导入按本人、平台及标准化商户精确匹配，键不含流向或银行账户。 |
| [银行解析](../backend/app/intelligence/bank_parser.py)、[DeepSeek](../backend/app/intelligence/deepseek.py) | 银行解析可能把摘要或附言当作商户，也会在描述拼入 `余额 1154.86` 一类字样。现有 DeepSeek 仅发送固定公开目录，返回的是导入时的待人工确认建议。公共目录调用可复用，现有逐行 `classify_transactions` 与邮箱掩码、密钥掩码均不能直接作为商户规则扫描或账单脱敏接口。 |

只扫描已入账记录。这样覆盖手动导入、桌面同步等已经确认的数据，并且不会把待修正商户、已判重草稿或过期批次计入建议。后续如接待核对草稿，另行设计批次版本、过期、选中行和跨批次去重口径。当前界面应说明刚上传且待核对的记录需先确认入账。

## 2. 文件职责和扫描算法

- 在 `backend/app/routers/rules.py` 增加两个 POST 操作。在 `contracts/openapi.json` 和 `contracts/examples.json` 定义共享 DTO 及示例，按仓库流程生成 Python 模型、前端 SDK 和接口文档。保留现有 GET、POST 新增以及 PATCH 更新的语义。
- 建议在 `backend/app/services/rule_suggestions.py` 实现本人历史扫描、过滤、投票、短期凭据与批量采纳编排。`services/rules.py` 提取共用账号写锁和加密新建逻辑，供已有单条入口与新服务复用。保留现有规则列表和导入分类行为。
- 分类候选来自纯本地函数。复用现有词典和 `normalize_merchant()`，并给建议模块单独维护渠道别名和保守的通用商户过滤表。

### 2.1 查询与计数

1. 从会话取得 `auth.user.id`。SQL 在解密前以 `user_id` 和 `status='confirmed'` 过滤。按入账行 `created_at DESC, id DESC` 稳定取前 5,001 行，只读取所需投影并只解密前 5,000 行。第 5,001 行仅用于标记 `truncated`。这个上限依据入账时间，因此近期导入的旧账期也能参与。`scanned_count` 是所取范围内的正式交易行数，含排除和无法解密项。
2. 仅对已限定本人的行用现有 `decrypt_json`，留在内存中。缺失或无法解密的交易计入匿名计数后略过。本人规则按 `user_id` 读取，识别包含停用规则的 `(source, merchant_normalized)` 集合。规则密文无法读取时停止扫描或采纳，返回 `RULE_SUGGESTIONS_RULES_UNAVAILABLE`，避免重复建规则。
3. 三平台统一按 `(source, normalize_merchant(merchant))` 聚合。先执行渠道和商户资格过滤，再保留有已入账支出证据的组。退款可与同商户支出共存，退款不提供分类证据，也不计入建议的 `match_count`。同组出现收入、内部转账或还款时整组跳过，因为现有规则无法限定流向。来源异常、空商户、通用占位名、超出 120 字符及明显混入账号、余额、流水号、电话或纯编号的商户，从建议中剔除。当前交易模型缺少可靠的商户来源字段，不能把摘要推断出的新串当做精确匹配键。
4. 已有启用或停用规则的组不提建议。局部证据不一致时宁可跳过。`match_count` 表示扫描范围内该平台同精确商户的已入账支出笔数，`evidence_count` 是实际支持建议分类的笔数。计数按交易行，遵守平台边界，不当作对账后的归并消费数。无需访问对账索引、原始文件或 PDF 服务。
5. 候选按 `match_count DESC, source ASC, merchant_normalized ASC` 排序，最多 100 条。`candidate_limit_reached` 表示至少还有一条符合条件的候选未返回。未采纳候选只在内存和返回结果内存续。

### 2.2 渠道及占位名过滤

过滤使用单独的判断键。对商户串做 NFKC、去两端空白、折叠标点空格和统一括号，用于匹配渠道名字及合法全称变体。规则存储键始终使用原 `normalize_merchant()`，保留精确匹配语义。

| 匹配规则 | 示例和结果 |
| --- | --- |
| 已知渠道名称、全称与清算占位词的整串匹配 | `支付宝（中国）网络技术有限公司`、`支付宝`、`财付通支付科技有限公司`、`财付通`、`微信支付`、`网联清算有限公司`、`网联`、`银联清算`、`网联/银联清算`、`中国银联`、`银联商务`、`快捷支付`。精确别名匹配命中后跳过。可纳入无店铺名的 `淘宝`、`美团` 等通用市场平台名作为歧义占位词。 |
| 银行渠道包裹商户 | 商户串以渠道别名和分隔符或括号起始，例如 `支付宝-瑞幸咖啡`、`财付通：某店`、`支付宝（某店）` 或 `【财付通】某店`。当前导入模型无法验证后缀出处，决赛版保守排除整条，规则键始终使用原始标准化商户。 |
| 真实商户及摘要里的支付方式 | 商户字段为 `瑞幸咖啡` 且摘要写有「支付方式：支付宝」时，允许本地识别。对商户串采用边界白名单，避免用任意子串命中导致误排真实商户。 |

返回渠道排除笔数和平台商户组数。友好提示用公共例子，接口不返回被排除的实际商户名。空商户、敏感或不可靠键、非支出混合等统一计入 `ineligible_transactions`，与渠道排除数分开。

### 2.3 本地证据

- `rule_suggestion_evidence()` 复用通用关键词表，对标准化商户取最长匹配并保留等长冲突供上层判断。仅使用受控词典的命中文字生成理由，例如「商户名命中“瑞幸”」或「商户名命中“地铁”」。收入分支的默认类别、自由文本和既有账单类别均不做投票。
- 摘要仅作本地提取。可读取已知格式里的完整词片段（例如由 ` · ` 分隔的「咖啡」或「地铁」），精确映射到本地词表。含金额、余额、账号、卡号、姓名标记、订单号或未识别结构的片段不参与。自己的类别码、固定关键词和计数是推荐依据的唯一来源。即使摘要未能完全识别，任何文本片段也没有发送到模型的出口。
- 相同组的有效证据若出现不同类别，计入 `ambiguous_merchants` 并省略整组。一笔明确本地证据可以提建议并如实展示覆盖情况。无本地证据的组合计入 `unrecognized_merchants`，用户仍可手动建立规则。

## 3. 本地模式与后续 AI 设计边界

本轮建议接口只执行本地词典。`mode=allow_ai` 仍返回本地结果与 `ai_status=disabled`。以下公开词表和降级约束属于后续设计，当前建议服务无网络客户端或模型执行池。

现有 `DeepSeekIntelligence._request_public_catalog()` 已具备服务端 Key、HTTPS 检查、禁止重定向的传输、大小限制、输出词表校验、错误映射及至多约 4 秒的传输超时参数。后续可将该调用作为无自由文本输入的公共能力复用。外部调用的输入边界为固定词表。

1. 客户选 `allow_ai`、服务端已有 `AI_PRIVATE_CLASSIFICATION_ENABLED` 开关与 `DEEPSEEK_API_KEY`、可信 HTTPS 模型端点均满足，且存在本地未解析组命中公开标签，才考虑调用。建议该新功能只接受核验后的现有官方 `api.deepseek.com` 地址及现有 `/v1` 路径形式，其他端点按 `unsafe_endpoint` 降级。端点校验放在建议调用路径。仅在收到有效 AI 结果且产生至少一项候选时，才返回 `mode=hybrid`。
2. **本地提取公开标签。** 在本地按 `_public_topic` 的精确匹配原则，只接受去掉已知付款方式后完整等于词表标签的说明，或独立的标准格式片段完整相等。任何含私密内容或未知上下文的片段丢弃。同一商户组有多种冲突的公开标签时跳过 AI。剩余标签在内存去重，同组多笔命中同一标签只形成一个候选。每次外发完整的固定公开目录。固定目录排除健康、金融等敏感主题。
3. 整次扫描最多一次模型调用，无在线重试。模型传输沿用现有超时，外层最多等待 4 秒。可用一个最多两个在途任务的模型执行池，获取执行名额时不排队，池满按 `unavailable` 降级。等待超时立即返回本地候选，忽略迟到响应，实际调用结束才释放名额，避免上游挂起后不断排入新任务。无 Key、开关关、无合格标签、端点不符时零请求。断网、超时、HTTP 429、其他非成功状态、非法 JSON 或无可用映射，各按 `ai_status` 降级并返回 `200`。上线前用延迟和持续慢响应验证总等待有上限。
4. 只接受已知公开标签和该标签的类别子集。丢弃外部说明、额外字段和未知值，理由从本地固定模板生成，例如「公开用途“学习用品”的脱敏 AI 推荐」。回查本地分组后才生成含商户的私有候选。固定目录能保护请求内容，外部服务仍可观测到发生调用的时间。

固定 `messages[].content` 的用户部分解码后的 JSON，与现有目录一致。外层由现有客户端添加固定系统提示、模型配置和鉴权头。

```json
{
  "public_topics": {
    "学习用品": ["education", "shopping"],
    "厨具": ["shopping", "other"],
    "织物养护": ["shopping", "other"],
    "家居装饰": ["housing", "shopping"]
  }
}
```

允许的模型结果示例为 `{"suggestions":{"学习用品":"education"}}`。载荷和遥测均不得出现真实商户、余额、金额、卡号、账号、姓名、订单号、完整摘要、原始文件、交易或用户标识、命中数量、候选凭据和实际命中标签集合。日志只记有限状态码及耗时，不记录模型提示、原始返回、会话、候选或凭据。账单摘要先掩码再转发的做法不进入本设计。

## 4. REST 契约

两个操作都使用登录 Cookie、`X-CSRF-Token`、`Content-Type: application/json`，成功响应返回 `Cache-Control: no-store`。请求 DTO 拒绝未知字段。服务端以会话为用户来源。类别统一沿用 `ResolvedCategory` 的 `dining`, `transport`, `shopping`, `salary`, `housing`, `entertainment`, `health`, `education`, `other`。

### `POST /api/classification-rules/suggestions/scan`

操作名 `scanRuleSuggestions`。请求 `{ "mode": "local" }`。`mode` 缺省为 `local`，兼容接收 `allow_ai`。扫描对账本和分类规则均为只读。以下是有一个可用本地候选的 `200` 示例。

```json
{
  "mode": "local",
  "ai_status": "not_requested",
  "scope": { "status": "confirmed", "limit": 5000, "scanned_count": 58, "truncated": false },
  "exclusions": {
    "aggregator_transactions": 22, "aggregator_merchants": 3,
    "ineligible_transactions": 9, "existing_rule_merchants": 2,
    "ambiguous_merchants": 1, "unrecognized_merchants": 4, "unreadable_transactions": 0
  },
  "candidate_limit_reached": false,
  "expires_at": "2026-12-20T02:15:00Z",
  "items": [
    {
      "candidate_token": "v1.<opaque-example>",
      "source": "bank",
      "merchant_normalized": "瑞幸咖啡",
      "suggested_category": "dining",
      "match_count": 5,
      "evidence_count": 5,
      "reason": "商户名命中‘瑞幸’",
      "origin": "local_dictionary"
    }
  ]
}
```

本轮 `origin` 固定为 `local_dictionary`，与既有导入端的 `ClassificationSource` 分开。响应 `mode` 固定为 `local`。请求 `local` 或省略时 `ai_status=not_requested`，请求 `allow_ai` 时 `ai_status=disabled`。空结果返回 `items: []` 与 `expires_at: null`，其余范围和计数照常返回。扫描的截断和候选截断各自独立。

### `POST /api/classification-rules/suggestions/apply`

操作名 `applyRuleSuggestions`。接受 1–100 项，`category` 为用户最终类别。`candidate_token` 最长 2048 字符，原样回传。凭据在扫描完成后统一有效 15 分钟。提交字段仅含候选凭据和用户最终类别。

```json
{"items":[{"candidate_token":"v1.<opaque-example>","category":"dining"}]}
```

以下为 `200` 回执。`index` 是提交数组的零基位置，`rule_id` 是现有或新规则标识。`outcome` 取 `created`、`already_exists` 或 `duplicate_request`。三个计数之和等于提交项数。

```json
{
  "created_count": 1,
  "already_exists_count": 0,
  "duplicate_request_count": 0,
  "items": [{"index":0,"outcome":"created","rule_id":"c7a564fd-3f62-4f97-a3fa-e06431a5238d"}]
}
```

| HTTP 和 `error.code` | 条件与行为 |
| --- | --- |
| `401 AUTH_REQUIRED` / `403 CSRF_INVALID` | 无有效登录或 CSRF。无规则写入。 |
| `404 RULE_SUGGESTION_NOT_FOUND` | 凭据损坏、用途不匹配或属于其他账号，统一提示「规则建议不可用，请重新生成」。 |
| `409 RULE_SUGGESTION_EXPIRED` | 本人凭据过期，提示「规则建议已过期，请重新生成」。 |
| `409 RULE_SUGGESTION_STALE` | 本人对应商户已无可用历史证据或已不满足渠道、流向等安全资格，提示重新生成。同一批次全部回滚。 |
| `422 VALIDATION_ERROR` | 非法类别（含 `pending`）、数组长度、字段类型或冲突的重复项。通过 `details.fields` 指向 `items[i].category` 或相应字段。相同键、相同类别在服务端折叠。 |
| `503 RULE_SUGGESTIONS_RULES_UNAVAILABLE` | 无法可靠读取已有规则或保证去重，提示稍后重试。 |

```json
{"error":{"code":"RULE_SUGGESTION_EXPIRED","message":"规则建议已过期，请重新生成","details":{}}}
```

### 批量采纳事务与幂等

1. 用现有认证加密 JSON 工具生成和验证短期凭据。内部结构仅含固定用途和版本、当前用户 ID、平台、标准化商户及 UTC 过期时间。校验这些字段并严格比较归属，先通过鉴权再处理凭据。凭据不作 URL 参数，不存表，不作为规则唯一键，不作为模型输入。每个候选可选任一合法类别，用户修改类别不需要重新生成凭据。
2. 在写事务前读取当前本人范围进行资格复核。使用与扫描同样的范围、渠道和流向过滤，采纳时直接使用用户修改后的合法类别。相同匹配键用首个请求位置，类别冲突整批返回 `422`。过期、无效或跨账号凭据整批拒绝。
3. 进入写事务后用现有账号行写锁与手工新增、账单纠错的 `upsert_rule` 串行，SQLite 和 PostgreSQL 均按同一顺序先锁再读本人规则。锁内重新检查已有的启用及停用规则，已有则 `already_exists`，保持类别、启用状态和版本原样。已有规则优先返回跳过，未有规则且资格复核失败则取消整批。把本次已新增的键同步放入内存映射，避免 `autoflush=False` 时同一批插重。
4. 用现有加密格式插入 `enabled=true, version=1`，只写规则表并在结束时提交一次。网络断开后用原请求重试时，已创建项返回 `already_exists`，数据库效果幂等，前后回执允许不同。两台客户端并发采纳同一键至多新增一条，期间手动新增的同键规则也按 `already_exists` 跳过。

## 5. 执行验证与放行条件

| 验证类别 | 拟新增或执行的用例 |
| --- | --- |
| 范围、聚合和表现 | 未登录、无 CSRF、无交易、只有待核对批次、旧账新入账、58 笔综合样例、平台隔离、账号隔离、规范化相同键、停用规则排除、退款计数、混合收入或转账跳过、5,001 行上限和稳定排序、100 条候选上限。 |
| 风险样例 | 中文和全角公司名称、清算名单、银行渠道带后缀、合法商户摘要含支付宝、数字及敏感商户串、银行摘要含余额、证据冲突、空商户、损坏交易密文和不可读规则。 |
| 隐私与模式兼容 | 验证建议接口的本地模式及 `allow_ai` 请求均无模型调用，后者返回 `disabled`。检查余额和订单号不进入建议结果，继续执行现有 `test_intelligence_deepseek_ocr.py` 的公开词表与导入回归。模型成功与网络故障的接口测试留给可选 AI 阶段。 |
| 批量写入和恢复 | 类别修改后采纳、未选项无写入、过期与伪造凭据、两个账号互用凭据、重复与类别冲突、停用规则保护、读取后用户手工新增、同账号并发双采纳、跨数据库锁语义、部分失败全回滚和重试版本固定。 |
| 既有业务 | 两账号的规则/账本隔离仍成立。规则新增前后的历史交易、已有待核对草稿、对账关系和报表口径一致。用新合成批次验证 `user_rule` 命中。运行后端 `python -m unittest discover -s tests -v`、契约示例与生成物校验、前端全量及生产构建，并重跑中文 PDF 导出。 |
| 打包与冷启动 | 复用标准库和现有依赖、环境变量、字体及镜像文件，在空 SQLite 和干净 Docker/PostgreSQL 环境验证迁移和 `/ready`。缺模型 Key、无外部网络时也能扫描与采纳。前端生产构建从现有 `npm ci` 和生成物进行。基础镜像、依赖下载、字体检查、PostgreSQL 账号锁和生成物一致性是时间风险，不能用本机热构建代替冷环境验收。 |

本轮以本地扫描、采纳、下一批导入和隔离验证全通过为交付门槛。可选 AI 另验隐私载荷和故障降级。
