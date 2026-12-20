# 归账个人财务 AI 助手后端开发文档

初版实现记录。基线为 `release/finals-range-sync-20261219` 的 `b81bf0e`，应用契约 `0.2.0`。初版基于迁移 `014`，当前发布使用迁移 `015` 加密存储对话。权威接口见 [OpenAPI](../contracts/openapi.json) 和 [契约样例](../contracts/examples.json)。当前会话与出站行为以 [对话历史](dev_ai_assistant_history.md) 和 [DeepSeek 方案](dev_ai_assistant_deepseek.md) 为准。下文的初版限制与验收数字为历史记录。

## 1. 接入现有服务

| 现有实现 | 接入方式与需要处理的边界 |
| --- | --- |
| [deps.py](../backend/app/deps.py) | 通过 `require_session` / `require_csrf` 取得 `AuthContext`。业务工具只使用服务端注入的 `auth.user.id`。过期会话和停用账号依现有逻辑拒绝。 |
| [models.py](../backend/app/models.py) | `Transaction` 可按本人、`month_index` 和确认状态等字段过滤，金额、商户、明细时间从 `encrypted_payload` 在本地读取。助手不接受 SQL 字符串，不暴露 ORM 查询工具，不新增明文交易列。 |
| [reporting.py](../backend/app/services/reporting.py) 与 [transactions.py](../backend/app/services/transactions.py) | 助手与月报共用 `load_monthly_ledger` 的本人范围、严格解密、对账排除投影和 `compute_totals` 的金额口径。助手在投影后应用平台或分类筛选，绕过月报专用的预算与对账拆解计算。回复提供固定月报入口，交易列表的逐行下钻留待后续。 |
| [sync router](../backend/app/routers/sync.py)、[sync service](../backend/app/services/sync.py)、[accounts](../backend/app/services/accounts.py) | 服务端预检本人账户、来源和账期，确认后只返回前端动作。设备准备、取件、任务回执和待核对依现有同步链路。 |
| [rules.py](../backend/app/services/rules.py) 与 [rule_suggestions.py](../backend/app/services/rule_suggestions.py) | 复用 `lock_rule_owner`、`insert_rule` 的加密写入及 `normalize_merchant`。现有聚合渠道过滤在建议服务里，编码时提取共享纯函数给建议和助手。直接 `create_rule` 会 upsert，助手的新建操作须在账号锁内核查冲突。 |
| [deepseek.py](../backend/app/intelligence/deepseek.py) 与 [M1 底稿](30_final_milestone1_evidence.md) | 可选分类建议只发整份固定公开目录，默认本地。保持现有分类开关、请求包和测试，助手使用独立的公开意图适配器。 |

`backend/app/routers/assistant.py` 接入六个操作。`backend/app/assistant/{graph,sessions,intent,tools,knowledge}.py` 分别提供审批图、会话、意图、工具和知识检索，纯本地知识条目位于 `kb/catalog.json`。Pydantic HTTP 模型和 TypeScript 生成物遵循同一 OpenAPI 契约。FastAPI 沿用现有错误结构、会话 Cookie、`X-CSRF-Token` 和同源代理。

## 2. 运行状态与 LangGraph

**MVP 零迁移。** 每个 FastAPI 应用实例创建一个编译后的 LangGraph，lifespan 管理定期清理。`InMemorySaver` 保存审批检查点，有界进程内存储保存会话所有权、待确认参数与请求回执。部署使用单 API 进程。进程重启、扩容或请求落到另一副本时旧会话和卡片失效。

- 每次请求从 AuthContext 取 `user_id` 和 `session.id`。收到 `conversation_id` 后查两重归属，再读取服务端生成的 Graph `thread_id`。客户端或模型都无法设置运行身份、thread ID、保存器键或执行权限。`ToolContext` 包含当前授权、DB session 工厂和密钥引用，仅由运行时上下文注入；不把密钥、会话或 ORM 对象序列化。每个业务操作使用短事务，模型网络请求、人工确认和浏览器交接期间不持有 DB 连接或锁。
- 会话空闲 30 分钟、最长 2 小时；卡片 120 秒且不超过会话生命。建议每登录会话最多 2 个对话、单进程最多 200 个，单对话最多 40 次已接受操作或 512 KiB 回执缓存，全局回执预算 32 MiB，以先到为准。只保留正在等待确认的图线程，单轮执行结束即用 `delete_thread` 回收图状态，续聊由会话槽位提供上下文。按访问和定期清理释放回执、锁、动作与短期槽位。退出登录或会话失效后拒绝继续读写。短期过期标记仅同一所有者可见，用于区别 410 和 404。
- 实际图节点为 `plan → await_approval → apply_decision`，只读和澄清从 `plan` 直接结束。检查点只含动作 ID 与确认布尔值。意图分类、查询和预检由 `plan` 内的本地工具分发。输入原文只在当轮处理，结构化参数和完整金额回执仅保存在有界、本人可读的短期会话。图执行显式关闭 tracing。
- 建议应用每用户每分钟最多 20 个新问答、5 个新确认，单对话一次执行；应用拒绝发生在执行前，返回 429、`Retry-After` 与 `Error.details.retry_after_seconds`。外部供应商 429 走本地降级。

```mermaid
flowchart TD
  Start[鉴权、修订和请求重放检查] --> Intent[本地识别意图和提取槽位]
  Intent --> Missing[缺项或冲突，返回选择]
  Intent --> Read[本人账单工具或本地知识检索]
  Intent --> Optional[显式公开问答使用独立模型通道]
  Optional --> Read
  Intent --> Preflight[同步能力或分类规则只读预检]
  Preflight --> Missing
  Preflight --> Freeze[冻结动作和参数]
  Freeze --> Wait[独立节点 interrupt 等待人审]
  Wait -->|取消或失效| End[结束，保留回执]
  Wait -->|已确认| Recheck[复核权限、资源和条件]
  Recheck -->|规则| Rule[账号锁内写入一次]
  Recheck -->|同步| Action[发行一次客户端动作]
  Rule --> End
  Action --> End
  Missing --> End
  Read --> End
```

1. 先区分「怎么同步」「为什么净支出少」等知识问法，再判断明确的同步/规则执行、个人账单查询。否定句、复合写请求、歧义账期或未知类别进入澄清。规范化 Unicode 与标点。用服务端 Asia/Shanghai 解释这个月/上月；仅给月份时按本轮所属年解释并显示完整年月，未来或跨年歧义要求澄清。
2. 多轮只使用上轮可复用的范围、指标、类别或明确平台，支持「那上个月呢」「只看餐饮」。缺项选项为服务端生成的本次对话引用。澄清账户或商户后，写动作仍需确认卡。
3. 冻结动作后调用 `interrupt`。该节点只读取动作 ID 并等待确认；任何写入放在后继节点。只有鉴权后的决定接口允许 `Command(resume=...)` 恢复同一线程，恢复会重跑暂停节点开头。没有模型直连写节点的边。一次只允许一张待确认卡，新消息触发 `ASSISTANT_ACTION_PENDING`；取消/超时清理挂起动作，必要时更换线程并恢复最少槽位。
4. 本地意图路由支持固定自然语言变体、金额/类别、比较/排行/占比/趋势、三个同步平台、创建分类规则和知识检索。无 Key、供应商断网、429、超时、非法响应均走原本地路径，账单、图表与确认不中断。若账本本身不可访问，真实返回业务错误。断网降级假设本地归账仍可用；银行官方登录和下载仍依赖银行侧网络与本人验证。
5. 轻量备选为 `Enum` + 显式状态转移表 + 同一私有会话存储。复用完全相同的工具、权限、确认、契约和回归。如果依赖或冷构建门禁暂未通过，先审批该状态图的 MVP，明确标注运行实现。

[LangGraph Python Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) · [Checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers)

## 3. Tool 合同

HTTP 输入经 Pydantic 封闭 Schema 校验，`extra=forbid`。下表为工具的逻辑输入输出。代码以内部 `Intent` 数据类传递槽位，账本工具直接返回可展示文本及可选 `AssistantChart`。工具身份、密钥和数据库从服务端运行时上下文注入。年月为 `YYYY-MM`，上海自然月。`Source` 为 `bank|wechat|alipay`，账单查询用 `Category`，规则只用 `ResolvedCategory`。金额用整数分。

| Tool | 输入 | 输出及实现 |
| --- | --- | --- |
| `read_monthly_metrics` | `Intent(month, category?, source?, metric, compare, chart?)`，其中 `compare` 为是否比较上月 | `(text, AssistantChart 或 null)`。本地使用 `Totals` 的整数分计算净支出、毛支出、收入、退款及收支差额。对比注明本月至今和上月整月，趋势补齐上海自然日。 |
| `read_top_expenses` | `Intent(month, category?, source?, limit=1..10)` | `(text, AssistantChart 或 null)`。月报应计行中只选 `expense`，按金额、交易时间和内部 ID 降序，展示有限商户名与金额。 |
| `chart` | `kind, metric, title, start, end, points[{key,label,value_fen}]` | `AssistantChart` 或 `null`。金额和图表点由本地服务计算，若超出安全整数仍提供文字。 |
| `Turn._sync` / `validate_sync` | `Intent(source?,month,end_month,account_hint)` 和服务端解析的可选 `account_id` | 缺项给澄清选择，准备就绪生成 `sync_statement` 确认卡。须为本人启用且有尾号的平安借记卡，微信单月、平安和支付宝 1–3 个连续月。确认后重新校验并发行本机 `client_action`。 |
| `Turn._rule` / `rule_name` / `existing_rule` | `Intent(source?,merchant,category?)` | 澄清、拒绝、已存在提示或 `create_rule` 确认卡。复用精确归一化与聚合渠道过滤。 |
| `write_confirmed_rule` | 服务端冻结的 `Intent(source,merchant,category)` | 生成规则已创建或已经存在的回执文字与规则页入口。账号锁内严格读同来源密文，重查同名规则。坏密文拒绝，异类/停用返回 409，首次规则通过 `insert_rule` 加密写入。 |
| `knowledge.search` | 当轮本地问句 | 最多三项审核条目，回复给文本及 `{id,label}` 来源。命中不足提示知识库主题。普通用户问句和知识搜索不触发模型。 |

**金额口径**。只统计已确认且仍应计的流水，复用当前跨源关联排除口径。毛支出减退款得到净支出，收入减净支出得到差额。退款属于发生月。内部转账、还款以及已排除的重复扣款不计。「餐饮花了多少钱」默认展示餐饮毛支出，有退款时同时列退款和净额。类别占比的分母为同范围的全部毛支出，分母为零时省略环图。应计数据损坏返回 `MONTHLY_REPORT_INCOMPLETE`。仅排除数据无法读取时保留可证实的正式金额，并附对账拆解不可用的文字提示。

**知识库**。条目 `id,title,keywords,answer` 随后端镜像打包。标准化后标题精确命中计 8 分，关键词命中每项计 3 分，中文二元组重叠最多加 2 分。按分数降序、ID 升序，返回最多三项，阈值为 3 分。首批覆盖净支出、退款、跨源关联与撤销、同步、分类规则及密文与离线边界。部署只需内置文件和 Python 标准库。参考 [共同契约](02_contract.md)、[验收](08_acceptance.md)、[Windows 导入](29_portable_bill_import_plan.md)、[平安采集](36_pingan_desktop_bill_import_plan.md)、[M1](30_final_milestone1_evidence.md) 和 [M2](31_final_milestone2_evidence.md)。

## 4. 写权限和桌面触发

**采用「确认卡一键触发并跳转执行」。** 直接触发会让误识别、转述、重放或账号切换转化为绑定设备、安装组件或创建导入。先展示平台、脱敏账户、账期、官方验证和待核对，再由当前用户点击确认。后端只发行固定类型的动作；前端通过同一显示参数进入同步页后执行现有启动流程。

- 同步预检复用本人账户服务和 `routers/sync.py` 的本机判断。MVP 只从本机有桌面能力的 Web 页面发动作，远程、演示环境显示使用方式。读取准备状态时不安装、不绑定、不排队。确认后仍须重新验证账户所有权、启用状态、账期、连接器和占用。交给 `DesktopSyncPanel.prepare/acquire` 检查本机助手、浏览器、依赖、心跳和准备流程。跨月需要能认领 `can_collect_month_range` 的助手，旧版助手不能视为已开始采集。
- 平安/支付宝跨月沿用 `POST /api/sync/monthly-runs`，请求为 `request_id:UUID4,source,start_month,end_month,account_id?`，一个请求只创建一个范围任务。丢失回执只查 `GET /api/sync/monthly-runs/{request_id}`。单月 `POST /api/sync/runs` 带 `target_month,require_review:true`，使用精确任务 ID查询 `GET /api/sync/runs/{id}`；回执未收到走既有任务历史核对，不重发无幂等键的写请求。自动化不触碰官方凭据或验证码，不确认入账。任务和批次始终由同步页/真实服务回执判定。
- `client_action` 只随已确认决定响应发布，冻结 60 秒有效，同一登录世代按 `action_id` 只消费一次。请求号固定可核对，重复收到相同回执跳过。禁止由 URL、对话文本或图表内容自行生成启动指令。
- 分类规则把建议服务的 `_is_channel`、`_is_usable_merchant` 提为共用纯策略并保留原测试；已有 `create_rule` 会覆盖同键，助手使用账号锁和受控新建路径。回归「支付宝」「支付宝（中国）」「财付通」「网联清算」「银联清算」及带分隔符的银行支付前缀。预检和确认都检查。规则只影响未来导入。
- 内存会话不承诺跨进程恰好一次，靠规则锁内查重、多月现有请求号，以及单月页面防重/历史核对保底。业务提交后回执不明则明确待核实，查任务/规则再决定后续。不能自动重放写入。

## 5. REST 契约

前缀 `/api/assistant`。所有响应含 `Cache-Control: private, no-store`。所有 `POST/DELETE` 走 Cookie + CSRF，`GET` 走现有会话。身份、对象所有权双层校验。失败沿用 `{error:{code,message,details}}`，状态码区分。下列对外请求、会话、消息、问题及动作 ID 使用 UUID4。

| 接口 | 输入 | 结果 |
| --- | --- | --- |
| `POST /conversations` | `{}` | `201 {conversation_id,revision:0,expires_at}`。 |
| `GET /conversations/{id}` | 无 | `200 {conversation_id,revision,expires_at,pending_action:null\|PendingAction}`，只读当前状态。 |
| `POST /conversations/{id}/messages` | `{request_id,expected_revision:int≥0,input:{kind:"user_text",text:1..500字符}\|{kind:"select_option",question_id,option_id}}` | `200 ReplyEnvelope`。同请求仍进行中可返回 202。 |
| `POST /conversations/{id}/actions/{action_id}/decision` | `{request_id,expected_revision,decision:"confirm"\|"cancel"}` | `200 ReplyEnvelope`。审批参数只从服务端快照读取。 |
| `GET /conversations/{id}/requests/{request_id}` | 无 | 已完成 200 回复或原业务错误，进行中 202 `{status:"processing",request_id,revision}`，未知 404。只核对状态。 |
| `DELETE /conversations/{id}` | 无 | `204` 停止对话和销毁空闲内存。正在确认提交则 409，请先核实此提交。 |

`ReplyEnvelope` 固定 `conversation_id,request_id,revision,mode,degradation,message`。`mode=local|hybrid_public|cloud_public`（`hybrid_public` 为历史兼容，`cloud_public` 仅独立公开主题生成成功时返回）；`degradation=null|{code,message}`。`message` 固定 `id,kind,text,chart,pending_action,client_action,clarification,sources`。`kind=answer|clarification|confirmation|notice`。未用对象字段传 `null`，无来源为 `[]`。一条回复的 `pending_action` 与 `client_action` 互斥。`sources` 含 `{id,label}`，仅支持固定站内映射；`clarification={question_id,options:[{id,label}]}`，选项只在本对话有效。

`ChartSpec` 固定 `{version:1,kind:"bar"|"donut"|"line",title,unit:"fen",metric,period:{start_month,end_month},points:[{key,label,value_fen}]}`。`metric=net_expense|gross_expense|income|refund|balance|expense_amount`，由工具匹配图形。`value_fen` 为 JS 安全整数，环图全非负且分母大于零，排行 ≤10，环图 ≤10，日趋势 ≤31，月比较 ≤2。孵化更多多序列并非首版合同。`PendingAction` 按 `kind=sync_statement|create_rule` 判别，含 `action_id,expires_at,preview`；`ClientAction` 仅允许下方 `start_sync` 结构。

#### 聊天问答和图表

```json
{
  "request_id": "27306f22-9076-4bae-9bc8-d03c7bc8f6d2",
  "expected_revision": 0,
  "input": { "kind": "user_text", "text": "2026年11月净支出多少，和上月对比怎样？" }
}
```

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "request_id": "27306f22-9076-4bae-9bc8-d03c7bc8f6d2",
  "revision": 1,
  "mode": "local",
  "degradation": { "code": "MODEL_NOT_CONFIGURED", "message": "已使用本地账单工具" },
  "message": {
    "id": "a4f91bd4-ed5d-4fd5-abdf-831df7842749",
    "kind": "answer",
    "text": "2026 年 11 月净支出 ¥87.00，较 10 月整月增加 ¥13.00。",
    "chart": {
      "version": 1,
      "kind": "bar",
      "title": "两个月的净支出",
      "unit": "fen",
      "metric": "net_expense",
      "period": { "start_month": "2026-10", "end_month": "2026-11" },
      "points": [
        { "key": "2026-10", "label": "10 月", "value_fen": 7400 },
        { "key": "2026-11", "label": "11 月", "value_fen": 8700 }
      ]
    },
    "pending_action": null,
    "client_action": null,
    "clarification": null,
    "sources": [{ "id": "ledger_report", "label": "本人已确认账单" }]
  }
}
```

#### 同步确认卡与确认成功后的动作

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "request_id": "7c8a0250-f498-45dc-80a2-cff1e1dff980",
  "revision": 2,
  "mode": "local",
  "degradation": null,
  "message": {
    "id": "17d45e95-d77b-43a4-bd42-ad0d75abc47f",
    "kind": "confirmation",
    "text": "请确认从本机打开平安网银，采集下列账期。",
    "chart": null,
    "pending_action": {
      "action_id": "81ebbf41-cdf5-40d8-af66-a79f235f973a",
      "kind": "sync_statement",
      "expires_at": "2026-12-19T16:02:00+08:00",
      "preview": {
        "source": "bank",
        "account_display": "合成工资卡 · 尾号 0001",
        "start_month": "2026-12",
        "end_month": "2026-12",
        "verification": "请本人在平安官方窗口完成登录与身份验证。",
        "review_required": true
      }
    },
    "client_action": null,
    "clarification": null,
    "sources": []
  }
}
```

```json
{
  "request_id": "660bd068-67d7-41ad-9506-bae275ac4794",
  "expected_revision": 2,
  "decision": "confirm"
}
```

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "request_id": "660bd068-67d7-41ad-9506-bae275ac4794",
  "revision": 3,
  "mode": "local",
  "degradation": null,
  "message": {
    "id": "78ff80f8-208f-4ede-a575-21fcf10454ca",
    "kind": "notice",
    "text": "已授权本次采集。将打开自动同步页检查助手并发起任务。",
    "chart": null,
    "pending_action": null,
    "client_action": {
      "action_id": "81ebbf41-cdf5-40d8-af66-a79f235f973a",
      "kind": "start_sync",
      "route": "/auto-sync",
      "expires_at": "2026-12-19T16:01:30+08:00",
      "request_id": "e6888064-9861-4485-92f0-bec15d8269fc",
      "params": {
        "source": "bank",
        "start_month": "2026-12",
        "end_month": "2026-12",
        "account_id": "eedc84fa-106c-45a1-825f-94824b31ad7e",
        "require_review": true
      }
    },
    "clarification": null,
    "sources": []
  }
}
```

非银行 `account_id=null`。同步确认卡只显示账户掩码，路由 ID 留在确认后的对象内。类型由已同意的本地节点填写。

#### 分类规则确认卡

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "request_id": "3756d995-4ed9-46cb-b250-cd8a6c8e4de7",
  "revision": 4,
  "mode": "local",
  "degradation": null,
  "message": {
    "id": "9e18b4f4-73c9-4e36-8b43-c39472084056",
    "kind": "confirmation",
    "text": "请核对要创建的分类规则。",
    "chart": null,
    "pending_action": {
      "action_id": "99db61af-e0ad-46c9-8e6f-10c9e73e32bd",
      "kind": "create_rule",
      "expires_at": "2026-12-19T16:05:00+08:00",
      "preview": {
        "source": "wechat",
        "merchant": "瑞幸咖啡",
        "category": "dining",
        "effect": "仅影响后续导入"
      }
    },
    "client_action": null,
    "clarification": null,
    "sources": []
  }
}
```

确认复用 `decision`，不传规则字段。成功回 `notice`，如「已创建微信瑞幸咖啡的餐饮规则，仅影响后续导入」；同键同类启用回「已有相同规则」。若现有规则与确认快照冲突，返回 409。

```json
{
  "error": {
    "code": "ASSISTANT_RULE_CHANGED",
    "message": "该商户的规则已变化，请在规则页核对后重新发起。",
    "details": {}
  }
}
```

**幂等和错误**。按本人登录会话与对话范围登记 `request_id`、请求类型、输入摘要和回执。同 ID 同请求在修订号检查前重放已知结果；同 ID 不同体 409。一个对话原子取得执行权，每个动作只能从待确认进入执行或取消一次。`revision` 在一次新消息或决定完成时递增。业务提交后结果不明时只核实真实状态。401 登录无效，403 鉴权/CSRF，404 他人或不存在的资源，409 修订/确认/业务冲突，410 本人过期资源（有可验证所有权时），422 字段，429 应用限流，503 业务数据不可用。供应商异常但本地完成的回复是 200。

## 6. 隐私、降级与验证门禁

| 边界 | 约定 |
| --- | --- |
| Vue ↔ 本地 FastAPI | 本人会话可看必要统计、有限明细名称和账户掩码；禁写浏览器永久存储。原文按轮处理，聊天历史只在本标签页内存。 |
| 工具 ↔ 本人账本 | 现有密文、用户隔离、预期版本和账号写锁继续生效。禁止 Text-to-SQL、Shell、通用网络工具和通用写表工具；拒绝模型选择当前用户/密钥。 |
| 可选模型出站 | 后端同时设置 `ASSISTANT_DEEPSEEK_ENABLED=1` 和 `ASSISTANT_DEEPSEEK_API_KEY` 才开启。仅接受用户显式发送的公开主题枚举，由服务端发送相应固定问题。原句、上下文、工具数据、金额、商户、卡尾、余额、姓名、订单号和摘要不出站。官方 HTTPS 端点拒绝跳转，最大 32 KiB，超时 5 秒。只接收符合严格 `answer` 结构的纯文本一般性建议，不构造业务动作。 |
| 日志与遥测 | 禁止 LangSmith/自动 tracing、出站回调和捕捉私有 state 的观测。测试继承环境变量情况下同样禁用。记录请求标识、耗时、工具枚举和错误码。拒绝回显出站正文或敏感错误详情。 |

保留现有 M1/M2 红线测试。使用含身份、卡号/尾号、余额、交易号、摘要和金额的合成 canary 截获全部出站；默认零助手出站，显式开启仅固定公开包，恶意模型输出/知识条目不发出指令。断网、无 Key、429、超时和非法模型输出，用同一问题重放并核对结构化结果，确保分类、当前月与上月金额、排行、图表、确认卡和知识输出不依赖供应商。银行官方网络异常用现有同步端点提示，不将本地意图识别冒充银行采集成功。

## 7. 依赖、工时与测试

当前 Linux 后端 `python:3.13-slim-bookworm`，前端使用 `node:22-alpine`，Pydantic 是 `>=2.9,<3`。PyPI `langgraph 1.3.5` 声明 Python ≥3.11 且列出 3.13，主 wheel 约 280 kB；还引入 core、checkpoint、prebuilt、SDK、`xxhash` 等，最终约束须用运行及 dev 依赖共同检查。测试 CPython 3.13 与目标 Linux 架构的 binary wheels；不安装 Agent Server、持久 saver 适配器、向量容器或模型下载，不加前端依赖。候选版本仅作评估。 [PyPI 发行文件](https://pypi.org/project/langgraph/1.3.5/) · [候选依赖元数据](https://raw.githubusercontent.com/langchain-ai/langgraph/1.3.5/libs/langgraph/pyproject.toml)

实现锁定 `langgraph==1.3.5`。Windows Python 3.13 临时环境使用 binary wheels 安装成功。Linux amd64 Python 3.13 和 Node 22 生产镜像均完成 `docker build --no-cache`。本次 Linux 后端整套 pip 依赖层用时约 54 秒，前端 `npm ci` 层约 4 秒、生产构建层约 8 秒。耗时为本机单次构建，镜像大小增量仍待用同机基线对照测量。

本版交付确定性问答、三类图表、短会话、本机同步授权、单条新建分类规则和公开 KB。跨设备历史、覆盖现有规则和逐条交易下钻留待后续。同步的浏览器验收见前端文档。

实测后端全量 299 项通过，其中助手 9 项也在断网的 Linux 容器内通过。契约 28 个接口与 44 份样例通过校验，生成物一致。隔离 Linux Compose 使用 PostgreSQL 新卷，迁移完成后 `/ready` 为 `ready/db=ok/migration_version=014`，通过前端代理登录并完成无 Key 知识库请求。该 Compose 项目与测试卷已清理。

| 验收组 | 断言 |
| --- | --- |
| 数据一致 | 独立合成账本对照现有月报、交易列表及 PDF。覆盖 R1/R3/R4、跨月退款、仅退款月、上海月界、无流水、同额、大额排序、现有坏密文口径及负净额。 |
| 认证/状态 | 401、403、A/B 交叉访问 404、同用户另一会话隔离、注入 user_id/thread_id 拒绝。覆盖重复请求、改体、版本争用、两标签页一按、过期、重启、退出和审批取消，无写工具处于模型可调用清单。 |
| 规则 | 未确认零写；同键并发一次，已有启用相同规则回同一结果，异类/停用冲突明确。支付通道、特殊空白变体拒绝；只有未来导入行为变化，原交易版本、金额和类别恒定。 |
| 同步 | 微信单月、支付宝/平安三个连续月，当前月、跨年和未来月；卡片缺失/歧义/停用、本机/公网、旧助手、占用、未知提交只查状态、账号切换无触发，拿到的批次仍待核对，未按确认卡时没有拉起或建任务。 |
| 隐私/降级 | 真实业务模块配合模拟外部 HTTP；校验完整进程日志、检查点、回执和请求包，所有合成敏感标记只有允许的本地产物可见。单测禁用、无 Key、429、超时、断网和提示注入。 |
| 既有回归 | 保留 `test_m1_public_security.py`、`test_intelligence_deepseek_ocr.py`、`test_reporting.py`、`test_rules_and_exports.py`、`test_rule_suggestions.py`、`test_sync_api.py`、M2 PDF 与浏览器证据检查。实施后跑后端 unittest、契约/生成物、前端测试和生产构建。Linux 用隔离 Compose 与合成账本，银行真实登录由本人完成并单列验收。 |

前端配套见 [AI 助手前端开发文档](dev_ai_assistant_frontend.md)。
