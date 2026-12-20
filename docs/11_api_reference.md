# 前后端接口开发手册

契约版本 0.2.0。本文由 contracts/openapi.json 和 contracts/examples.json 自动生成；修改源契约后重新生成，避免手写两份字段。

这里的HTTP示例为独立合成快照；不是一段连续的真实数据库记录。multipart文件和二进制内容为占位说明，业务应用尚待实现。

## 公共调用规则

- 开发后端 http://127.0.0.1:8000，前端 http://127.0.0.1:5173；Vite代理 /api 和 /health。Compose对外默认8080。浏览器SDK默认同源相对地址；Postman的baseUrl按实际环境调整。
- 登录后浏览器自动保存HttpOnly Cookie bill_session。登录和me的JSON提供csrf_token；除登录外的写请求设置X-CSRF-Token。不要在JavaScript读取Set-Cookie，也不要把Cookie当请求JSON字段。
- 普通请求application/json；文件上传使用FormData，浏览器自动生成multipart boundary，不手动设置Content-Type。文件下载读Blob，204不调用response.json()。
- 所有成功和失败响应带X-Contract-Version。金额使用整数分，日期时间带时区，统一枚举，错误读error.code。具体语义见02。
- 缺省查询参数与显式null不同。JSON可空字段在模型中标null，未提供PATCH字段保持旧值；未知请求字段应拒绝。列表空结果为items:[]，报表空月返回全月0值。

## 接口总表

| 编号 | 方法和路径 | SDK函数 | 页面动作 | 任务 |
| --- | --- | --- | --- | --- |
| API01 | `GET /health` | `health` | 公共：启动检查 | T00 |
| API02 | `POST /api/auth/login` | `login` | 登录页：点击登录 | T00 |
| API03 | `GET /api/auth/me` | `getSession` | 所有受保护页面：首次加载或刷新 | T00 |
| API04 | `POST /api/auth/logout` | `logout` | 导航栏：点击退出 | T00 |
| API05 | `POST /api/imports` | `createImport` | 导入中心：上传文件或截图 | T02/T03/T06 |
| API06 | `GET /api/imports/{id}` | `getImport` | 导入确认页：读取批次或轮询 | T02/T03/T07 |
| API07 | `GET /api/imports/{id}/original` | `getImportOriginal` | 导入确认页：查看原图或原文件 | T02/T07 |
| API08 | `POST /api/imports/{id}/retry` | `retryImport` | 导入失败页：点击重试 | T02/T07 |
| API09 | `POST /api/imports/{id}/confirm` | `confirmImport` | 导入确认页：点击确认入账 | T02/T03/T07 |
| API10 | `POST /api/imports/{id}/resolve-missing` | `resolveImportMissing` | 导入确认页：通过弹窗补充缺失年份或自然语言说明 | T02/T05/T07 |
| API11 | `POST /api/imports/{id}/check-duplicates` | `checkImportDuplicates` | 导入确认页：编辑草稿后实时预检或点击确认入账前二次判重 | T02/T03 |
| API12 | `GET /api/transactions` | `listTransactions` | 账单页：列表初始化和筛选翻页 | T02/T03 |
| API13 | `PATCH /api/transactions/{id}` | `patchTransaction` | 账单编辑弹窗：保存修改或记住分类 | T05/T07 |
| API14 | `GET /api/classification-rules` | `listRules` | 个人规则页：读取本人规则 | T05/T07 |
| API15 | `POST /api/classification-rules` | `createRule` | 个人规则页：新增或更新规则 | T05/T07 |
| API16 | `PATCH /api/classification-rules/{id}` | `patchRule` | 个人规则页：修改类别或停用 | T05/T07 |
| API17 | `DELETE /api/classification-rules/{id}` | `deleteRule` | 个人规则页：删除单条规则 | T05/T07 |
| API18 | `GET /api/reports/monthly` | `getMonthlyReport` | 月报页：选月份、修改后刷新 | T08/T09 |
| API19 | `PUT /api/budgets` | `putBudget` | 预算弹窗：保存分类月预算 | T08/T09 |
| API20 | `GET /api/exports/transactions.csv` | `exportTransactions` | 账单页：导出当前筛选结果 | T08/T09 |
| API21 | `POST /api/exports/transactions.csv` | `exportSearchedTransactions` | 账单页：导出关键词搜索结果 CSV | T08/T09 |
| API22 | `GET /api/exports/monthly.pdf` | `exportMonthlyPdf` | 月报页：导出当前月报 | T08/T09 |
| API23 | `POST /api/classification-rules/suggestions/scan` | `scanRuleSuggestions` | 个人规则页：生成分类规则建议 | T05 |
| API24 | `POST /api/classification-rules/suggestions/apply` | `applyRuleSuggestions` | 个人规则页：批量采纳分类规则建议 | T05 |
| API25 | `POST /api/assistant/conversations` | `openAssistantConversation` | 助手抽屉：创建助手会话 | AI-01 |
| API26 | `GET /api/assistant/conversations/{conversation_id}` | `getAssistantConversation` | 助手抽屉：查询助手会话 | AI-01 |
| API27 | `DELETE /api/assistant/conversations/{conversation_id}` | `closeAssistantConversation` | 助手抽屉：清除助手会话 | AI-01 |
| API28 | `POST /api/assistant/conversations/{conversation_id}/messages` | `sendAssistantMessage` | 助手抽屉：发送助手消息 | AI-01 |
| API29 | `POST /api/assistant/conversations/{conversation_id}/actions/{action_id}/decision` | `decideAssistantAction` | 助手抽屉：审阅助手动作 | AI-01 |
| API30 | `GET /api/assistant/conversations/{conversation_id}/requests/{request_id}` | `getAssistantReceipt` | 助手抽屉：查询助手回执 | AI-01 |
| API31 | `GET /api/assistant/conversations/active/history` | `getAssistantActiveHistory` | 助手抽屉：读取当前助手历史 | AI-01 |
| API32 | `POST /api/assistant/conversations/active/resume` | `resumeAssistantConversation` | 助手抽屉：恢复当前助手会话 | AI-01 |
| API33 | `GET /api/assistant/conversations/history` | `listAssistantHistory` | 助手抽屉：列出本人助手会话 | AI-01 |
| API34 | `GET /api/assistant/conversations/{conversation_id}/history` | `getAssistantHistory` | 助手抽屉：读取指定历史会话 | AI-01 |
| API35 | `POST /api/assistant/conversations/{conversation_id}/context/clear` | `clearAssistantCloudContext` | 助手抽屉：撤回历史模型上下文 | AI-01 |
| API36 | `POST /api/transactions/search` | `searchTransactions` | 账单页：按关键词搜索已确认账单 | T02/T03 |

## API01 必要依赖健康检查

`GET /health`

GET /health 检查应用和数据库，200表示必要依赖就绪；不返回密钥或账单。

前端导出函数：`health`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T00。

认证：无需会话。

请求体：无。

### 请求示例

```http
GET /health HTTP/1.1
Host: 127.0.0.1:8000
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "status": "ok"
}
```

响应模型：`object`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 503 | SERVICE_UNAVAILABLE | 保留用户输入并提示稍后手动重试。 |

## API02 登录并设置HttpOnly会话Cookie

`POST /api/auth/login`

校验账号密码与同源Origin，成功设置HttpOnly会话Cookie并返回CSRF token。401表示账号或密码错误。

前端导出函数：`login`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T00。

认证：无需会话。

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `username` | `string` | 是 | minLength=1。登录账号名称；不是GitHub协作者身份。 |
| `password` | `string` | 是 | minLength=1。账号密码，只用于登录请求，不回显、不记录。 |

### 请求示例

```http
POST /api/auth/login HTTP/1.1
Host: 127.0.0.1:8000
Content-Type: application/json
```

JSON请求正文：

```json
{
  "username": "demo_a",
  "password": "<本机演示账号密码>"
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
Set-Cookie: bill_session=synthetic-cookie; HttpOnly; SameSite=Lax
```

```json
{
  "user": {
    "id": "user_demo_a",
    "username": "demo_a"
  },
  "csrf_token": "synthetic-csrf-token"
}
```

响应模型：`Session`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_INVALID | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 429 | RATE_LIMITED | 按Retry-After或details重试等待，限制次数。 |

错误示例：HTTP 401

```json
{
  "error": {
    "code": "AUTH_INVALID",
    "message": "账号或密码错误",
    "details": {}
  }
}
```

错误示例：HTTP 429

```json
{
  "error": {
    "code": "RATE_LIMITED",
    "message": "登录请求过于频繁",
    "details": {
      "retry_after_seconds": 30
    }
  }
}
```

## API03 获取当前用户及CSRF token

`GET /api/auth/me`

读取当前用户及CSRF token。浏览器保存Cookie，JavaScript不读取Set-Cookie。

前端导出函数：`getSession`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T00。

认证：本人会话Cookie。

请求体：无。

### 请求示例

```http
GET /api/auth/me HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "user": {
    "id": "user_demo_a",
    "username": "demo_a"
  },
  "csrf_token": "synthetic-csrf-token"
}
```

响应模型：`Session`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |

错误示例：HTTP 401

```json
{
  "error": {
    "code": "AUTH_REQUIRED",
    "message": "请先登录",
    "details": {}
  }
}
```

## API04 退出并清除会话

`POST /api/auth/logout`

校验CSRF后清除会话Cookie；204没有JSON正文，前端清空用户和CSRF状态。

前端导出函数：`logout`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T00。

认证：本人会话Cookie。写请求必须CSRF。

请求体：无。

### 请求示例

```http
POST /api/auth/logout HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
```

### 成功响应

HTTP状态：`204`。

```http
X-Contract-Version: 0.2.0
Set-Cookie: bill_session=; Max-Age=0; HttpOnly; SameSite=Lax
```

响应无正文；SDK返回undefined。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |

## API05 上传文件或截图，异步解析分类为待确认草稿

`POST /api/imports`

multipart上传source、ingestion_method、file，返回202和批次。请求仅创建批次，不自动确认入账。文件10MiB、图片5MiB，PNG/JPEG/CSV/XLSX。

前端导出函数：`createImport`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T03/T06。

认证：本人会话Cookie。写请求必须CSRF。

### 请求体

媒体类型：`multipart/form-data`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source` | `Source` | 是 | 见共享模型定义。 |
| `ingestion_method` | `IngestionMethod` | 是 | 见共享模型定义。 |
| `file` | `string` | 是 | format=binary。见共享模型定义。 |
| `account_id` | `string` | 否 | 可选：归属银行账户 ID（仅银行卡账单关联账户时传入）。 |
| `file_password` | `string` | 否 | 可选：加密 PDF 银行流水打开密码，仅在服务端内存解密，不落库。 |

### 请求示例

```http
POST /api/imports HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: multipart/form-data
```

字段值示例（上传接口表示FormData字段，不是JSON上传）：

```json
{
  "source": "wechat",
  "ingestion_method": "file",
  "file": "<用户选择的本机CSV文件>"
}
```

### 成功响应

HTTP状态：`202`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
Location: /api/imports/batch_demo_01
Retry-After: 2
```

```json
{
  "id": "batch_demo_01",
  "version": 1,
  "source": "wechat",
  "ingestion_method": "file",
  "status": "processing",
  "rows": [],
  "issues": [],
  "progress": {
    "current": 0,
    "total": null
  },
  "file_name": "synthetic_bill.csv",
  "created_at": "2026-11-08T12:00:00+08:00",
  "updated_at": "2026-11-08T12:00:00+08:00"
}
```

响应模型：`Batch`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 413 | UPLOAD_TOO_LARGE | 提示缩小文件，不原样重试。 |
| 415 | UNSUPPORTED_MEDIA_TYPE | 提示支持的文件类型。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

错误示例：HTTP 413

```json
{
  "error": {
    "code": "UPLOAD_TOO_LARGE",
    "message": "文件超过10MiB",
    "details": {}
  }
}
```

错误示例：HTTP 415

```json
{
  "error": {
    "code": "UNSUPPORTED_MEDIA_TYPE",
    "message": "不支持该文件类型",
    "details": {}
  }
}
```

## API06 读取本人批次状态、草稿和问题

`GET /api/imports/{id}`

读取本人批次。首次1秒后轮询，之后每2秒；pending_review、completed或failed停止。120秒仍处理中暂停自动轮询并允许手动刷新；不能由前端自行判失败。

前端导出函数：`getImport`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T03/T07。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

请求体：无。

### 请求示例

```http
GET /api/imports/batch_demo_01 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "id": "batch_demo_01",
  "version": 2,
  "source": "wechat",
  "ingestion_method": "file",
  "status": "pending_review",
  "rows": [
    {
      "source_transaction_id": "SYN-HTTP-001",
      "occurred_at": "2026-11-08T12:00:00+08:00",
      "amount_fen": 2300,
      "currency": "CNY",
      "flow_type": "expense",
      "merchant": "示例餐馆",
      "description": "合成午餐账单",
      "category": "dining",
      "row_id": "row_demo_01",
      "classification_source": "general_rule",
      "classification_reason": "商户命中餐饮规则",
      "duplicate_status": "unique",
      "issues": []
    }
  ],
  "issues": [],
  "progress": {
    "current": 1,
    "total": 1
  },
  "file_name": "synthetic_bill.csv",
  "created_at": "2026-11-08T12:00:00+08:00",
  "updated_at": "2026-11-08T12:00:00+08:00"
}
```

响应模型：`Batch`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |

错误示例：HTTP 404

```json
{
  "error": {
    "code": "RESOURCE_NOT_FOUND",
    "message": "资源不存在",
    "details": {}
  }
}
```

## API07 鉴权读取原文件或原图供对照

`GET /api/imports/{id}/original`

鉴权流式返回原文件。前端以Blob预览图片，不能将其当JSON或可公开访问的静态URL。

前端导出函数：`getImportOriginal`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T07。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

请求体：无。

### 请求示例

```http
GET /api/imports/batch_demo_01/original HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/octet-stream
Content-Disposition: attachment; filename="synthetic_bill.csv"
```

```text
<原图或文件的二进制内容>
```
以上仅说明文件载荷，不能据此声称文件已生成。

响应模型：`string`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 503 | SERVICE_UNAVAILABLE | 保留用户输入并提示稍后手动重试。 |

## API08 仅对失败批次进行可追踪重试

`POST /api/imports/{id}/retry`

仅failed且版本相符才能重试；返回202、新版本与processing。该接口不重新确认已完成批次，旧版本或其他状态返回409。

前端导出函数：`retryImport`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T07。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |

### 请求示例

```http
POST /api/imports/batch_demo_01/retry HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "expected_version": 3
}
```

### 成功响应

HTTP状态：`202`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
Location: /api/imports/batch_demo_01
Retry-After: 2
```

```json
{
  "id": "batch_demo_01",
  "version": 4,
  "source": "wechat",
  "ingestion_method": "file",
  "status": "processing",
  "rows": [],
  "issues": [],
  "progress": {
    "current": 0,
    "total": null
  },
  "file_name": "synthetic_bill.csv",
  "created_at": "2026-11-08T12:00:00+08:00",
  "updated_at": "2026-11-08T12:00:00+08:00"
}
```

响应模型：`Batch`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | VERSION_CONFLICT, BATCH_STATE_CONFLICT | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

错误示例：HTTP 409

```json
{
  "error": {
    "code": "BATCH_STATE_CONFLICT",
    "message": "只有失败批次能够重试",
    "details": {}
  }
}
```

错误示例：HTTP 422

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "请求内容不合法",
    "details": {
      "fields": [
        {
          "field": "expected_version",
          "row_id": null,
          "code": "missing",
          "message": "Field required"
        }
      ]
    }
  }
}
```

## API09 重新校验后在事务中幂等确认入账

`POST /api/imports/{id}/confirm`

pending_review批次才能确认。同request_id同请求体返回原200结果，先检查幂等记录再检查旧版本；同ID异体或已完成批次新ID返回409。全部选中行同事务，不部分入账。

前端导出函数：`confirmImport`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T03/T07。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `request_id` | `string` | 是 | format=uuid。确认操作的UUID。同一次网络重试复用同一ID和请求体。 |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `rows` | `array[ConfirmRow]` | 是 | minItems=1; maxItems=500。草稿或本次选中的确认行；处理中的批次可为空数组。 |

### 请求示例

```http
POST /api/imports/batch_demo_01/confirm HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "request_id": "30fd9d73-08f4-4947-911c-64d32ce24d00",
  "expected_version": 2,
  "rows": [
    {
      "row_id": "row_demo_01",
      "transaction": {
        "source_transaction_id": "SYN-HTTP-001",
        "occurred_at": "2026-11-08T12:00:00+08:00",
        "amount_fen": 2300,
        "currency": "CNY",
        "flow_type": "expense",
        "merchant": "示例餐馆",
        "description": "合成午餐账单",
        "category": "dining"
      },
      "allow_suspected_duplicate": false
    }
  ]
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "batch_id": "batch_demo_01",
  "created_count": 1,
  "duplicate_count": 0,
  "ignored_count": 0,
  "transaction_ids": [
    "txn_demo_01"
  ]
}
```

响应模型：`ConfirmResult`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | VERSION_CONFLICT, IDEMPOTENCY_CONFLICT, BATCH_STATE_CONFLICT | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

错误示例：HTTP 403

```json
{
  "error": {
    "code": "CSRF_INVALID",
    "message": "会话校验失败，请刷新后重试",
    "details": {}
  }
}
```

错误示例：HTTP 409

```json
{
  "error": {
    "code": "IDEMPOTENCY_CONFLICT",
    "message": "同一request_id不能提交不同内容",
    "details": {}
  }
}
```

错误示例：HTTP 422

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "请修正金额字段",
    "details": {
      "fields": [
        {
          "field": "rows[0].transaction.amount_fen",
          "row_id": "row_demo_01",
          "code": "INVALID_AMOUNT",
          "message": "金额必须为正整数分"
        }
      ]
    }
  }
}
```

## API10 根据用户确认的年份或自然语言补充说明，由智能体批量补全缺失字段并重跑判重

`POST /api/imports/{id}/resolve-missing`

仅pending_review且未过期、版本相符的批次可用。接收default_year或自然语言instruction交由智能体补全缺失时间、类别或流向，并重跑确定性判重返回最新Batch；绝不擅自猜测未确认日期。

前端导出函数：`resolveImportMissing`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T05/T07。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `default_year` | `integer / null` | 否 | minimum=2000; maximum=2100。快捷确认的默认年份（如2026）；配合截图月日时间自动补全。 |
| `instruction` | `string / null` | 否 | maxLength=2000。用户补充说明，在本地按示例解析并补全；不发送给外部模型。 |

### 请求示例

```http
POST /api/imports/batch_demo_01/resolve-missing HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "expected_version": 2,
  "default_year": 2026,
  "instruction": "前7笔是2026年，第8笔是2026年11月1日 12:00"
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "id": "batch_demo_01",
  "version": 3,
  "source": "wechat",
  "ingestion_method": "screenshot",
  "status": "pending_review",
  "rows": [
    {
      "source_transaction_id": null,
      "occurred_at": "2026-11-06T16:53:00+08:00",
      "amount_fen": 98057,
      "currency": "CNY",
      "flow_type": "expense",
      "merchant": "示例医院",
      "description": "合成截图补充年份示例",
      "category": "health",
      "row_id": "row_demo_01",
      "classification_source": "deepseek",
      "classification_reason": "医院医疗消费分类",
      "duplicate_status": "unique",
      "issues": []
    }
  ],
  "issues": [],
  "progress": {
    "current": 1,
    "total": 1
  },
  "file_name": "synthetic_bill.png",
  "created_at": "2026-11-08T12:00:00+08:00",
  "updated_at": "2026-11-08T12:05:00+08:00"
}
```

响应模型：`Batch`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | VERSION_CONFLICT, BATCH_STATE_CONFLICT | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE | 保留用户输入并提示稍后手动重试。 |

## API11 对用户编辑中的草稿行执行只读实时判重预检

`POST /api/imports/{id}/check-duplicates`

仅pending_review且未过期、版本相符的批次可用。按用户当前在确认页编辑后的交易字段执行只读判重（精确指纹 + 跨形式容错匹配），不修改批次版本号或草稿持久化内容，供确认入账前向用户弹窗预警。

前端导出函数：`checkImportDuplicates`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T03。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交预检前最后读取的批次版本，冲突返回409。 |
| `rows` | `array[DuplicateCheckRowInput]` | 是 | minItems=1。待实时判重的草稿行列表。 |

### 请求示例

```http
POST /api/imports/batch_demo_01/check-duplicates HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "expected_version": 2,
  "rows": [
    {
      "row_id": "row_demo_01",
      "source_transaction_id": "SYN-HTTP-001",
      "occurred_at": "2026-11-08T12:00:00+08:00",
      "amount_fen": 2300,
      "flow_type": "expense",
      "merchant": "示例餐馆",
      "description": "合成午餐账单"
    }
  ]
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "batch_id": "batch_demo_01",
  "version": 2,
  "file_match": {
    "batch_id": "batch_prev_01",
    "file_name": "wechat_nov.png",
    "created_at": "2026-11-08T10:00:00+08:00",
    "status": "completed",
    "created_count": 2,
    "match_type": "exact_file"
  },
  "rows": [
    {
      "row_id": "row_demo_01",
      "duplicate_status": "duplicate",
      "reason": "与已入账记录精确匹配（同平台同日期同金额同交易单号）",
      "matched_summary": "2026-11-08 12:00 示例餐馆 ¥23.00"
    }
  ]
}
```

响应模型：`DuplicateCheckResult`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | VERSION_CONFLICT, BATCH_STATE_CONFLICT | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

## API12 筛选并分页读取本人已确认交易

`GET /api/transactions`

只返回本人已确认交易。默认page=1、page_size=50；按occurred_at倒序再id倒序。日期两端均为上海自然日包含边界；不传日期则查本人全部记录。

前端导出函数：`listTransactions`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T03。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `date_from` | query | `string` | 否 | 包含该上海自然日，需与date_to保持先后顺序。 |
| `date_to` | query | `string` | 否 | 包含该上海自然日，服务端按下一日零点开区间计算。 |
| `category` | query | `Category` | 否 | 可选类别代码。 |
| `source` | query | `Source` | 否 | 可选平台代码。 |
| `account_id` | query | `string` | 否 | 可选：按个人银行账户 ID 筛选。 |
| `flow_type` | query | `FlowType` | 否 | 可选资金事件性质。 |
| `page` | query | `integer` | 否 | 默认1。 |
| `page_size` | query | `integer` | 否 | 默认50，最大100。 |
| `exclude_reconciled` | query | `boolean` | 否 | 可选：是否按统计口径剔除已确认对账中的重复扣款或内部转账记录 |

请求体：无。

### 请求示例

```http
GET /api/transactions?date_from=2026-11-01&date_to=2026-11-30&source=wechat&page=1&page_size=50 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "items": [
    {
      "source_transaction_id": "SYN-HTTP-001",
      "occurred_at": "2026-11-08T12:00:00+08:00",
      "amount_fen": 2300,
      "currency": "CNY",
      "flow_type": "expense",
      "merchant": "示例餐馆",
      "description": "合成午餐账单",
      "category": "dining",
      "id": "txn_demo_01",
      "version": 1,
      "source": "wechat",
      "ingestion_method": "file",
      "import_batch_id": "batch_demo_01",
      "classification_source": "general_rule",
      "classification_reason": "商户命中餐饮规则",
      "status": "confirmed"
    }
  ],
  "total": 1,
  "page": 1,
  "page_size": 50
}
```

响应模型：`TransactionPage`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

## API13 修改交易并可选择建立个人商户规则

`PATCH /api/transactions/{id}`

expected_version必填；未提交字段不变。显式更改类别标manual，未提交category则保留原类别及来源。remember_rule只在非空商户和非pending类别时生效。账单、规则、日志及索引原子更新。

前端导出函数：`patchTransaction`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T05/T07。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `changes` | `object` | 是 | 需要修改的字段；未提交字段保持原值。显式null只允许在契约可空字段。 |
| `remember_rule` | `boolean` | 否 | default=False。true时同时建立或更新个人商户分类规则，默认false。 |

### 请求示例

```http
PATCH /api/transactions/txn_demo_01 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "expected_version": 1,
  "changes": {
    "category": "shopping"
  },
  "remember_rule": true
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "source_transaction_id": "SYN-HTTP-001",
  "occurred_at": "2026-11-08T12:00:00+08:00",
  "amount_fen": 2300,
  "currency": "CNY",
  "flow_type": "expense",
  "merchant": "示例餐馆",
  "description": "合成午餐账单",
  "category": "shopping",
  "id": "txn_demo_01",
  "version": 2,
  "source": "wechat",
  "ingestion_method": "file",
  "import_batch_id": "batch_demo_01",
  "classification_source": "manual",
  "classification_reason": "用户手动修正分类",
  "status": "confirmed",
  "remember_rule_result": {
    "status": "saved",
    "rule_id": "rule-a01"
  }
}
```

响应模型：`Transaction`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | VERSION_CONFLICT | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

错误示例：HTTP 409

```json
{
  "error": {
    "code": "VERSION_CONFLICT",
    "message": "记录已被其他操作修改",
    "details": {
      "current_version": 2
    }
  }
}
```

## API14 读取本人规则

`GET /api/classification-rules`

返回本人全部规则，包括已停用项，按source再merchant_normalized升序。

前端导出函数：`listRules`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T05/T07。

认证：本人会话Cookie。

请求体：无。

### 请求示例

```http
GET /api/classification-rules HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "items": [
    {
      "id": "rule_demo_01",
      "version": 1,
      "source": "wechat",
      "merchant_normalized": "示例餐馆",
      "category": "shopping",
      "enabled": true
    }
  ]
}
```

响应模型：`RuleList`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |

## API15 新增或更新个人分类规则

`POST /api/classification-rules`

按平台与标准化商户新增或更新个人分类规则；同平台同标准化商户已存在时更新类别与启停状态并递增版本。不影响历史已入账交易。

前端导出函数：`createRule`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T05/T07。

认证：本人会话Cookie。写请求必须CSRF。

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source` | `Source` | 是 | 账单所属支付平台，与采集方式分开。 |
| `merchant` | `string` | 是 | minLength=1。商户名称，保存前按本项目规则做标准化归一化匹配。 |
| `category` | `ResolvedCategory` | 是 | 明确的类别代码，不接受pending。 |
| `enabled` | `boolean` | 否 | 个人规则是否启用，不传时默认启用；停用仅影响后续自动分类。 |

### 请求示例

```http
POST /api/classification-rules HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "source": "wechat",
  "merchant": "示例餐馆",
  "category": "dining",
  "enabled": true
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "id": "rule_demo_01",
  "version": 1,
  "source": "wechat",
  "merchant_normalized": "示例餐馆",
  "category": "dining",
  "enabled": true
}
```

响应模型：`ClassificationRule`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

## API16 修改或停用规则，不改写历史账单

`PATCH /api/classification-rules/{id}`

至少提供enabled或category，携带expected_version；已停用规则可重新启用。停用不重写历史交易。

前端导出函数：`patchRule`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T05/T07。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `enabled` | `boolean` | 否 | 个人规则是否启用，停用仅影响后续自动分类。 |
| `category` | `ResolvedCategory` | 否 | 明确的类别代码，不接受pending。 |

### 请求示例

```http
PATCH /api/classification-rules/rule_demo_01 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "expected_version": 1,
  "enabled": false
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "id": "rule_demo_01",
  "version": 2,
  "source": "wechat",
  "merchant_normalized": "示例餐馆",
  "category": "shopping",
  "enabled": false
}
```

响应模型：`ClassificationRule`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | VERSION_CONFLICT | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

## API17 删除本人分类规则

`DELETE /api/classification-rules/{id}`

按当前规则版本删除本人分类规则。

前端导出函数：`deleteRule`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T05/T07。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `id` | path | `string` | 是 | 从列表或创建结果取得的资源ID。 |
| `expected_version` | query | `integer` | 是 | 确认删除时看到的规则版本。 |

请求体：无。

### 请求示例

```http
DELETE /api/classification-rules/rule_demo_01?expected_version=1 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
```

### 成功响应

HTTP状态：`204`。

```http
X-Contract-Version: 0.2.0
```

响应无正文；SDK返回undefined。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | VERSION_CONFLICT | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

## API18 按上海时区汇总月份并返回预算情况

`GET /api/reports/monthly`

month必填。返回统一汇总、分类毛支出、全月日趋势和预算。列表/图表/导出共用相同口径，空月返回0与完整日期序列。

前端导出函数：`getMonthlyReport`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T08/T09。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `month` | query | `string` | 是 | 指定月份YYYY-MM；必填。 |

请求体：无。

### 请求示例

```http
GET /api/reports/monthly?month=2026-11 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "month": "2026-11",
  "totals": {
    "income_fen": 10000,
    "gross_expense_fen": 4200,
    "refund_fen": 500,
    "net_expense_fen": 3700,
    "balance_fen": 6300
  },
  "expense_by_category": [
    {
      "category": "dining",
      "amount_fen": 3000
    },
    {
      "category": "shopping",
      "amount_fen": 1200
    }
  ],
  "daily_trend": [
    {
      "date": "2026-11-01",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-02",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-03",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-04",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-05",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-06",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-07",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-08",
      "income_fen": 10000,
      "gross_expense_fen": 4200,
      "refund_fen": 500,
      "net_expense_fen": 3700
    },
    {
      "date": "2026-11-09",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-10",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-11",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-12",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-13",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-14",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-15",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-16",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-17",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-18",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-19",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-20",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-21",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-22",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-23",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-24",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-25",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-26",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-27",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-28",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-29",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    },
    {
      "date": "2026-11-30",
      "income_fen": 0,
      "gross_expense_fen": 0,
      "refund_fen": 0,
      "net_expense_fen": 0
    }
  ],
  "budgets": [
    {
      "category": "dining",
      "budget_fen": 2000,
      "spent_fen": 2500,
      "remaining_fen": -500,
      "over_fen": 500
    },
    {
      "category": "shopping",
      "budget_fen": 1500,
      "spent_fen": 1200,
      "remaining_fen": 300,
      "over_fen": 0
    }
  ],
  "net_expense_evidence": {
    "raw_net_expense_fen": 3700,
    "adjustment_fen": 0,
    "final_net_expense_fen": 3700,
    "adjustments": []
  }
}
```

响应模型：`MonthlyReport`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

错误示例：HTTP 503

```json
{
  "error": {
    "code": "MONTHLY_REPORT_INCOMPLETE",
    "message": "本月部分账单或预算无法读取，暂不能生成月报或导出 PDF。请联系管理员检查存储密钥和备份。",
    "details": {}
  }
}
```

## API19 按本人月份类别设置或更新预算

`PUT /api/budgets`

按当前用户、month、category唯一键创建或覆盖预算，始终200。category不接受pending；金额为0时前端不计算百分比除法。

前端导出函数：`putBudget`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T08/T09。

认证：本人会话Cookie。写请求必须CSRF。

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `month` | `string` | 是 | pattern=^\d{4}-(0[1-9]|1[0-2])$。YYYY-MM，接口不静默默认当前月份。 |
| `category` | `ResolvedCategory` | 是 | 明确的类别代码，不接受pending。 |
| `amount_fen` | `integer` | 是 | minimum=0。分类月预算，非负整数分；与交易金额的正整数要求不同。 |

### 请求示例

```http
PUT /api/budgets HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: synthetic-csrf-token
Content-Type: application/json
```

JSON请求正文：

```json
{
  "month": "2026-11",
  "category": "dining",
  "amount_fen": 2000
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "id": "budget_demo_01",
  "month": "2026-11",
  "category": "dining",
  "amount_fen": 2000
}
```

响应模型：`Budget`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |

## API20 导出与筛选范围一致的本人账单CSV

`GET /api/exports/transactions.csv`

导出所有筛选结果，不限当前分页，不接受page/page_size。UTF-8 CSV，文本单元格防公式注入，金额字段明确amount_fen。

前端导出函数：`exportTransactions`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T08/T09。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `date_from` | query | `string` | 否 | 包含该上海自然日，需与date_to保持先后顺序。 |
| `date_to` | query | `string` | 否 | 包含该上海自然日，服务端按下一日零点开区间计算。 |
| `category` | query | `Category` | 否 | 可选类别代码。 |
| `source` | query | `Source` | 否 | 可选平台代码。 |
| `account_id` | query | `string` | 否 | 可选：按个人银行账户 ID 筛选。 |
| `flow_type` | query | `FlowType` | 否 | 可选资金事件性质。 |
| `exclude_reconciled` | query | `boolean` | 否 | 可选：是否按统计口径剔除已确认对账中的重复扣款或内部转账记录 |

请求体：无。

### 请求示例

```http
GET /api/exports/transactions.csv?date_from=2026-11-01&date_to=2026-11-30&source=wechat HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: text/csv
Content-Disposition: attachment; filename="ledger.csv"
```

```text
source,amount_fen,flow_type,category
wechat,2300,expense,dining

```
以上仅说明文件载荷，不能据此声称文件已生成。

响应模型：`string`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE | 保留用户输入并提示稍后手动重试。 |

## API21 导出关键词搜索结果 CSV

`POST /api/exports/transactions.csv`

导出关键词搜索结果 CSV

前端导出函数：`exportSearchedTransactions`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T08/T09。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `date_from` | query | `string` | 否 | 包含该上海自然日，需与date_to保持先后顺序。 |
| `date_to` | query | `string` | 否 | 包含该上海自然日，服务端按下一日零点开区间计算。 |
| `category` | query | `Category` | 否 | 可选类别代码。 |
| `source` | query | `Source` | 否 | 可选平台代码。 |
| `account_id` | query | `string` | 否 | 可选：按个人银行账户 ID 筛选。 |
| `flow_type` | query | `FlowType` | 否 | 可选资金事件性质。 |
| `exclude_reconciled` | query | `boolean` | 否 | 可选：是否按统计口径剔除已确认对账中的重复扣款或内部转账记录 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `keyword` | `string` | 是 | minLength=1; maxLength=120。商户、交易摘要或原平台订单号片段。只接受非空白文本。 |

### 请求示例

```http
POST /api/exports/transactions.csv?date_from=2026-11-01&date_to=2026-11-30&source=wechat HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
Content-Type: application/json
X-CSRF-Token: synthetic-csrf-token
```

JSON请求正文：

```json
{
  "keyword": "合成"
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: text/csv
Content-Disposition: attachment; filename="ledger.csv"
```

```text
source,amount_fen,flow_type,category
wechat,2300,expense,dining

```
以上仅说明文件载荷，不能据此声称文件已生成。

响应模型：`string`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE | 保留用户输入并提示稍后手动重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |

## API22 导出与月报同口径的中文PDF

`GET /api/exports/monthly.pdf`

month必填，返回中文PDF二进制，与同月份月报数字相同。字体和渲染依赖随部署包提供。

前端导出函数：`exportMonthlyPdf`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T08/T09。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `month` | query | `string` | 是 | 指定月份YYYY-MM；必填。 |

请求体：无。

### 请求示例

```http
GET /api/exports/monthly.pdf?month=2026-11 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/pdf
Content-Disposition: attachment; filename="ledger-2026-11.pdf"
```

```text
<PDF二进制内容，不是JSON>
```
以上仅说明文件载荷，不能据此声称文件已生成。

响应模型：`string`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | EXPORT_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

错误示例：HTTP 503

```json
{
  "error": {
    "code": "EXPORT_UNAVAILABLE",
    "message": "报表导出暂不可用，请稍后重试",
    "details": {}
  }
}
```

错误示例：HTTP 503

```json
{
  "error": {
    "code": "MONTHLY_REPORT_INCOMPLETE",
    "message": "本月部分账单或预算无法读取，暂不能生成月报或导出 PDF。请联系管理员检查存储密钥和备份。",
    "details": {}
  }
}
```

## API23 生成分类规则建议

`POST /api/classification-rules/suggestions/scan`

仅扫描本人最近入账的账单，排除支付渠道与已有规则。本轮仅本地词典识别。

前端导出函数：`scanRuleSuggestions`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T05。

认证：本人会话Cookie。写请求必须CSRF。

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `mode` | `local / allow_ai` | 否 | default=local。缺省为本地。本轮收到 allow_ai 仍只运行本地词典。 |

### 请求示例

```http
POST /api/classification-rules/suggestions/scan HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
Content-Type: application/json
X-CSRF-Token: synthetic-csrf-token
```

JSON请求正文：

```json
{
  "mode": "local"
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
Cache-Control: no-store
```

```json
{
  "mode": "local",
  "ai_status": "not_requested",
  "scope": {
    "status": "confirmed",
    "limit": 5000,
    "scanned_count": 58,
    "truncated": false
  },
  "exclusions": {
    "aggregator_transactions": 22,
    "aggregator_merchants": 3,
    "ineligible_transactions": 9,
    "existing_rule_merchants": 2,
    "ambiguous_merchants": 1,
    "unrecognized_merchants": 4,
    "unreadable_transactions": 0
  },
  "candidate_limit_reached": false,
  "expires_at": "2026-12-20T02:15:00Z",
  "items": [
    {
      "candidate_token": "v1.synthetic-rule-suggestion",
      "source": "bank",
      "merchant_normalized": "瑞幸咖啡",
      "suggested_category": "dining",
      "match_count": 5,
      "evidence_count": 5,
      "reason": "商户名命中「瑞幸」",
      "origin": "local_dictionary"
    }
  ]
}
```

响应模型：`RuleSuggestionScanResult`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | RULE_SUGGESTIONS_RULES_UNAVAILABLE | 保留用户输入并提示稍后手动重试。 |

## API24 批量采纳分类规则建议

`POST /api/classification-rules/suggestions/apply`

采纳经人工核对的候选。已有规则保持原样，新规则只用于后续导入。

前端导出函数：`applyRuleSuggestions`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T05。

认证：本人会话Cookie。写请求必须CSRF。

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `items` | `array[RuleSuggestionSelection]` | 是 | minItems=1; maxItems=100。选中项，最多一百条。 |

### 请求示例

```http
POST /api/classification-rules/suggestions/apply HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
Content-Type: application/json
X-CSRF-Token: synthetic-csrf-token
```

JSON请求正文：

```json
{
  "items": [
    {
      "candidate_token": "v1.synthetic-rule-suggestion",
      "category": "dining"
    }
  ]
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
Cache-Control: no-store
```

```json
{
  "created_count": 1,
  "already_exists_count": 0,
  "duplicate_request_count": 0,
  "items": [
    {
      "index": 0,
      "outcome": "created",
      "rule_id": "rule_demo_smart_1"
    }
  ]
}
```

响应模型：`RuleSuggestionApplyResult`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RULE_SUGGESTION_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | RULE_SUGGESTION_EXPIRED, RULE_SUGGESTION_STALE | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | RULE_SUGGESTIONS_RULES_UNAVAILABLE | 保留用户输入并提示稍后手动重试。 |

错误示例：HTTP 409

```json
{
  "error": {
    "code": "RULE_SUGGESTION_EXPIRED",
    "message": "规则建议已过期，请重新生成",
    "details": {}
  }
}
```

## API25 创建助手会话

`POST /api/assistant/conversations`

创建助手会话

前端导出函数：`openAssistantConversation`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。写请求必须CSRF。

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |

### 请求示例

```http
POST /api/assistant/conversations HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: csrf_synthetic
Content-Type: application/json
```

JSON请求正文：

```json
{}
```

### 成功响应

HTTP状态：`201`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "revision": 0,
  "expires_at": "2026-12-19T16:30:00+08:00",
  "pending_action": null
}
```

响应模型：`AssistantConversation`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | ASSISTANT_REVISION_CONFLICT, ASSISTANT_ACTION_PENDING, ASSISTANT_RULE_CHANGED | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 429 | ASSISTANT_RATE_LIMITED | 按Retry-After或details重试等待，限制次数。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API26 查询助手会话

`GET /api/assistant/conversations/{conversation_id}`

查询助手会话

前端导出函数：`getAssistantConversation`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `conversation_id` | path | `string` | 是 |  |

请求体：无。

### 请求示例

```http
GET /api/assistant/conversations/3ca0ca27-1d04-420d-9ae6-81a4dd1e904a HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "revision": 0,
  "expires_at": "2026-12-19T16:30:00+08:00",
  "pending_action": null
}
```

响应模型：`AssistantConversation`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API27 清除助手会话

`DELETE /api/assistant/conversations/{conversation_id}`

清除助手会话

前端导出函数：`closeAssistantConversation`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `conversation_id` | path | `string` | 是 |  |

请求体：无。

### 请求示例

```http
DELETE /api/assistant/conversations/3ca0ca27-1d04-420d-9ae6-81a4dd1e904a HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: csrf_synthetic
```

### 成功响应

HTTP状态：`204`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
```

响应无正文；SDK返回undefined。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | ASSISTANT_REVISION_CONFLICT, ASSISTANT_ACTION_PENDING, ASSISTANT_RULE_CHANGED | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 429 | ASSISTANT_RATE_LIMITED | 按Retry-After或details重试等待，限制次数。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API28 发送助手消息

`POST /api/assistant/conversations/{conversation_id}/messages`

发送助手消息

前端导出函数：`sendAssistantMessage`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `conversation_id` | path | `string` | 是 |  |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `request_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `expected_revision` | `integer` | 是 | minimum=0。见共享模型定义。 |
| `input` | `AssistantTextInput / AssistantOptionInput / AssistantPublicTopicInput` | 是 | 见共享模型定义。 |

### 请求示例

```http
POST /api/assistant/conversations/3ca0ca27-1d04-420d-9ae6-81a4dd1e904a/messages HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: csrf_synthetic
Content-Type: application/json
```

JSON请求正文：

```json
{
  "request_id": "27306f22-9076-4bae-9bc8-d03c7bc8f6d2",
  "expected_revision": 0,
  "input": {
    "kind": "user_text",
    "text": "日常消费怎么控制？",
    "allow_cloud": true
  }
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "request_id": "27306f22-9076-4bae-9bc8-d03c7bc8f6d2",
  "revision": 1,
  "mode": "cloud_public",
  "degradation": null,
  "message": {
    "id": "a4f91bd4-ed5d-4fd5-abdf-831df7842749",
    "kind": "answer",
    "text": "给弹性消费设周限额，非急需物品隔一天再决定。",
    "chart": null,
    "pending_action": null,
    "client_action": null,
    "clarification": null,
    "sources": []
  }
}
```

响应模型：`AssistantReply`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | ASSISTANT_REVISION_CONFLICT, ASSISTANT_ACTION_PENDING, ASSISTANT_RULE_CHANGED | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 429 | ASSISTANT_RATE_LIMITED | 按Retry-After或details重试等待，限制次数。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API29 审阅助手动作

`POST /api/assistant/conversations/{conversation_id}/actions/{action_id}/decision`

审阅助手动作

前端导出函数：`decideAssistantAction`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `conversation_id` | path | `string` | 是 |  |
| `action_id` | path | `string` | 是 |  |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `request_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `expected_revision` | `integer` | 是 | minimum=0。见共享模型定义。 |
| `decision` | `confirm / cancel` | 是 | 见共享模型定义。 |

### 请求示例

```http
POST /api/assistant/conversations/3ca0ca27-1d04-420d-9ae6-81a4dd1e904a/actions/81ebbf41-cdf5-40d8-af66-a79f235f973a/decision HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: csrf_synthetic
Content-Type: application/json
```

JSON请求正文：

```json
{
  "request_id": "660bd068-67d7-41ad-9506-bae275ac4794",
  "expected_revision": 2,
  "decision": "confirm"
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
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

响应模型：`AssistantReply`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | ASSISTANT_REVISION_CONFLICT, ASSISTANT_ACTION_PENDING, ASSISTANT_RULE_CHANGED | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 429 | ASSISTANT_RATE_LIMITED | 按Retry-After或details重试等待，限制次数。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API30 查询助手回执

`GET /api/assistant/conversations/{conversation_id}/requests/{request_id}`

查询助手回执

前端导出函数：`getAssistantReceipt`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `conversation_id` | path | `string` | 是 |  |
| `request_id` | path | `string` | 是 |  |

请求体：无。

### 请求示例

```http
GET /api/assistant/conversations/3ca0ca27-1d04-420d-9ae6-81a4dd1e904a/requests/27306f22-9076-4bae-9bc8-d03c7bc8f6d2 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "conversation_id": "3ca0ca27-1d04-420d-9ae6-81a4dd1e904a",
  "request_id": "27306f22-9076-4bae-9bc8-d03c7bc8f6d2",
  "revision": 1,
  "mode": "local",
  "degradation": null,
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
      "period": {
        "start_month": "2026-10",
        "end_month": "2026-11"
      },
      "points": [
        {
          "key": "2026-10",
          "label": "10 月",
          "value_fen": 7400
        },
        {
          "key": "2026-11",
          "label": "11 月",
          "value_fen": 8700
        }
      ]
    },
    "pending_action": null,
    "client_action": null,
    "clarification": null,
    "sources": [
      {
        "id": "ledger_report",
        "label": "本人已确认账单"
      }
    ]
  }
}
```

响应模型：`AssistantReply`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API31 读取当前助手历史

`GET /api/assistant/conversations/active/history`

读取当前助手历史

前端导出函数：`getAssistantActiveHistory`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `limit` | query | `integer` | 否 |  |
| `before` | query | `integer` | 否 |  |

请求体：无。

### 请求示例

```http
GET /api/assistant/conversations/active/history HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "conversation": null,
  "entries": [],
  "next_before": null
}
```

响应模型：`AssistantHistoryPage`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API32 恢复当前助手会话

`POST /api/assistant/conversations/active/resume`

恢复当前助手会话

前端导出函数：`resumeAssistantConversation`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。写请求必须CSRF。

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |

### 请求示例

```http
POST /api/assistant/conversations/active/resume HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: csrf_synthetic
Content-Type: application/json
```

JSON请求正文：

```json
{}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "conversation": null
}
```

响应模型：`AssistantHistoryResume`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | ASSISTANT_BUSY | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 429 | ASSISTANT_RATE_LIMITED | 按Retry-After或details重试等待，限制次数。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API33 列出本人助手会话

`GET /api/assistant/conversations/history`

列出本人助手会话

前端导出函数：`listAssistantHistory`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `limit` | query | `integer` | 否 |  |

请求体：无。

### 请求示例

```http
GET /api/assistant/conversations/history HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "threads": []
}
```

响应模型：`AssistantHistoryList`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API34 读取指定历史会话

`GET /api/assistant/conversations/{conversation_id}/history`

读取指定历史会话

前端导出函数：`getAssistantHistory`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `conversation_id` | path | `string` | 是 |  |
| `limit` | query | `integer` | 否 |  |
| `before` | query | `integer` | 否 |  |

请求体：无。

### 请求示例

```http
GET /api/assistant/conversations/3ca0ca27-1d04-420d-9ae6-81a4dd1e904a/history HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
Content-Type: application/json
```

```json
{
  "conversation": null,
  "entries": [],
  "next_before": null
}
```

响应模型：`AssistantHistoryPage`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API35 撤回历史模型上下文

`POST /api/assistant/conversations/{conversation_id}/context/clear`

撤回历史模型上下文

前端导出函数：`clearAssistantCloudContext`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：AI-01。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `conversation_id` | path | `string` | 是 |  |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |

### 请求示例

```http
POST /api/assistant/conversations/3ca0ca27-1d04-420d-9ae6-81a4dd1e904a/context/clear HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
X-CSRF-Token: csrf_synthetic
Content-Type: application/json
```

JSON请求正文：

```json
{}
```

### 成功响应

HTTP状态：`204`。

```http
X-Contract-Version: 0.2.0
Cache-Control: private, no-store
```

响应无正文；SDK返回undefined。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |
| 404 | RESOURCE_NOT_FOUND | 提示资源不可用，不泄露别的用户资源。 |
| 409 | ASSISTANT_BUSY | 按error.code区分版本、幂等或状态冲突；重新读取后由用户确认。 |
| 410 | ASSISTANT_EXPIRED | 展示错误。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 429 | ASSISTANT_RATE_LIMITED | 按Retry-After或details重试等待，限制次数。 |
| 503 | SERVICE_UNAVAILABLE, MONTHLY_REPORT_INCOMPLETE | 保留用户输入并提示稍后手动重试。 |

## API36 按关键词搜索已确认账单

`POST /api/transactions/search`

按关键词搜索已确认账单

前端导出函数：`searchTransactions`。后端负责人H；智能处理由D模块提供，前端负责人F。对应任务：T02/T03。

认证：本人会话Cookie。写请求必须CSRF。

### 路径和查询参数

| 参数 | 位置 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- | --- |
| `date_from` | query | `string` | 否 | 包含该上海自然日，需与date_to保持先后顺序。 |
| `date_to` | query | `string` | 否 | 包含该上海自然日，服务端按下一日零点开区间计算。 |
| `category` | query | `Category` | 否 | 可选类别代码。 |
| `source` | query | `Source` | 否 | 可选平台代码。 |
| `account_id` | query | `string` | 否 | 可选：按个人银行账户 ID 筛选。 |
| `flow_type` | query | `FlowType` | 否 | 可选资金事件性质。 |
| `page` | query | `integer` | 否 | 默认1。 |
| `page_size` | query | `integer` | 否 | 默认50，最大100。 |
| `exclude_reconciled` | query | `boolean` | 否 | 可选：是否按统计口径剔除已确认对账中的重复扣款或内部转账记录 |

### 请求体

媒体类型：`application/json`。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `keyword` | `string` | 是 | minLength=1; maxLength=120。商户、交易摘要或原平台订单号片段。只接受非空白文本。 |

### 请求示例

```http
POST /api/transactions/search?date_from=2026-11-01&date_to=2026-11-30&source=wechat&page=1&page_size=50 HTTP/1.1
Host: 127.0.0.1:8000
Cookie: bill_session=<浏览器自动携带的会话>
Content-Type: application/json
X-CSRF-Token: synthetic-csrf-token
```

JSON请求正文：

```json
{
  "keyword": "合成"
}
```

### 成功响应

HTTP状态：`200`。

```http
X-Contract-Version: 0.2.0
Content-Type: application/json
```

```json
{
  "items": [
    {
      "source_transaction_id": "SYN-HTTP-001",
      "occurred_at": "2026-11-08T12:00:00+08:00",
      "amount_fen": 2300,
      "currency": "CNY",
      "flow_type": "expense",
      "merchant": "示例餐馆",
      "description": "合成午餐账单",
      "category": "dining",
      "id": "txn_demo_01",
      "version": 1,
      "source": "wechat",
      "ingestion_method": "file",
      "import_batch_id": "batch_demo_01",
      "classification_source": "general_rule",
      "classification_reason": "商户命中餐饮规则",
      "status": "confirmed"
    }
  ],
  "total": 1,
  "page": 1,
  "page_size": 50
}
```

响应模型：`TransactionPage`。逐字段见文末共享模型。

### 失败和前端处理

| HTTP | 错误代码或含义 | 前端动作 |
| --- | --- | --- |
| 401 | AUTH_REQUIRED | 回登录或展示登录失败，不循环重试。 |
| 422 | VALIDATION_ERROR | 映射details.fields至对应字段，修正后提交。 |
| 403 | CSRF_INVALID | 刷新会话/CSRF或提示拒绝，不自动重放修改。 |

## 共享数据模型

下列定义由接口契约生成。表中的必填表示字段必须出现；允许null时仍可能是必填。日期、金额、版本和规则的跨字段限制还须执行02的业务约定。

### Source

共享模型 Source；HTTP请求与响应均遵守本定义。

类型：`alipay / wechat / bank`。


### IngestionMethod

共享模型 IngestionMethod；HTTP请求与响应均遵守本定义。

类型：`file / screenshot`。


### Category

共享模型 Category；HTTP请求与响应均遵守本定义。

类型：`dining / transport / shopping / salary / housing / entertainment / health / education / other / pending`。


### FlowType

共享模型 FlowType；HTTP请求与响应均遵守本定义。

类型：`income / expense / refund / transfer / repayment`。


### ClassificationSource

共享模型 ClassificationSource；HTTP请求与响应均遵守本定义。

类型：`user_rule / general_rule / deepseek / manual / pending`。


### BatchStatus

共享模型 BatchStatus；HTTP请求与响应均遵守本定义。

类型：`uploaded / processing / pending_review / completed / failed`。


### Error

共享模型 Error；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `error` | `object` | 是 | error字段，类型和必填性如下。 |


### User

共享模型 User；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | 服务端资源标识，前端原样使用，不自行拼接。 |
| `username` | `string` | 是 | 登录账号名称；不是GitHub协作者身份。 |


### LoginInput

共享模型 LoginInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `username` | `string` | 是 | minLength=1。登录账号名称；不是GitHub协作者身份。 |
| `password` | `string` | 是 | minLength=1。账号密码，只用于登录请求，不回显、不记录。 |


### Session

共享模型 Session；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `user` | `User` | 是 | 当前登录用户，不包含密码或服务端密钥。 |
| `csrf_token` | `string` | 是 | 前端保存在会话状态，写请求放入X-CSRF-Token，退出后清除。 |


### Issue

共享模型 Issue；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `row_id` | `string / null` | 是 | 本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。 |
| `field` | `string / null` | 是 | 字段路径，例如rows[0].amount_fen或amount_fen。 |
| `code` | `string` | 是 | 稳定的机器错误代码，前端不能按中文message判断逻辑。 |
| `message` | `string` | 是 | 面向用户的说明文本。 |


### TransactionInput

共享模型 TransactionInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source_transaction_id` | `string / null` | 是 | 可靠的源交易或退款事件标识；只有共用订单号且无法区分事件时为null并标疑似，不冒充唯一事件号。 |
| `occurred_at` | `string` | 是 | format=date-time。带时区的交易时间，按Asia/Shanghai归属日期月份；草稿未知可为null。 |
| `amount_fen` | `integer` | 是 | minimum=1。CNY整数分，不是浮点元；草稿可未知，确认必须为正整数。 |
| `currency` | `"CNY"` | 是 | 初赛只接受CNY，不自动换汇。 |
| `flow_type` | `FlowType` | 是 | 收入、支出、退款、内部转账、还款；草稿可未知，确认前必须明确。 |
| `merchant` | `string` | 是 | maxLength=500。商户原始展示名称；建立个人规则要求非空。 |
| `description` | `string` | 是 | maxLength=2000。交易说明，空说明用空字符串。 |
| `category` | `Category` | 是 | 固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。 |


### TransactionDraft

共享模型 TransactionDraft；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source_transaction_id` | `string / null` | 是 | 可靠的源交易或退款事件标识；只有共用订单号且无法区分事件时为null并标疑似，不冒充唯一事件号。 |
| `occurred_at` | `string / null` | 是 | format=date-time。带时区的交易时间，按Asia/Shanghai归属日期月份；草稿未知可为null。 |
| `amount_fen` | `integer / null` | 是 | minimum=1。CNY整数分，不是浮点元；草稿可未知，确认必须为正整数。 |
| `currency` | `"CNY"` | 是 | 初赛只接受CNY，不自动换汇。 |
| `flow_type` | `income / expense / refund / transfer / repayment / None` | 是 | 收入、支出、退款、内部转账、还款；草稿可未知，确认前必须明确。 |
| `merchant` | `string` | 是 | maxLength=500。商户原始展示名称；建立个人规则要求非空。 |
| `description` | `string` | 是 | maxLength=2000。交易说明，空说明用空字符串。 |
| `category` | `Category` | 是 | 固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。 |
| `row_id` | `string` | 是 | 本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。 |
| `classification_source` | `ClassificationSource` | 是 | 实际分类来源，不得将规则或测试替身标成deepseek。 |
| `classification_reason` | `string` | 是 | 供用户查看的简短分类依据，不是准确率或概率。 |
| `duplicate_status` | `unique / duplicate / suspected` | 是 | unique可正常选中，duplicate明确重复会跳过，suspected需要人工判断。 |
| `issues` | `array[Issue]` | 是 | 解析、识别或分类的字段问题；空数组表示暂无问题。 |
| `time_precision` | `datetime / date / None` | 否 | 可选：原始账单时间精度（datetime 精确到分秒，date 仅有记账日期）。 |


### ParseResult

共享模型 ParseResult；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `rows` | `array[TransactionDraft]` | 是 | 草稿或本次选中的确认行；处理中的批次可为空数组。 |
| `issues` | `array[Issue]` | 是 | 解析、识别或分类的字段问题；空数组表示暂无问题。 |


### ClassificationResult

共享模型 ClassificationResult；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `row_id` | `string` | 是 | 本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。 |
| `category` | `Category` | 是 | 固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。 |
| `classification_source` | `ClassificationSource` | 是 | 实际分类来源，不得将规则或测试替身标成deepseek。 |
| `classification_reason` | `string` | 是 | 供用户查看的简短分类依据，不是准确率或概率。 |
| `issues` | `array[Issue]` | 是 | 解析、识别或分类的字段问题；空数组表示暂无问题。 |


### Transaction

共享模型 Transaction；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source_transaction_id` | `string / null` | 是 | 可靠的源交易或退款事件标识；只有共用订单号且无法区分事件时为null并标疑似，不冒充唯一事件号。 |
| `occurred_at` | `string` | 是 | format=date-time。带时区的交易时间，按Asia/Shanghai归属日期月份；草稿未知可为null。 |
| `amount_fen` | `integer` | 是 | minimum=1。CNY整数分，不是浮点元；草稿可未知，确认必须为正整数。 |
| `currency` | `"CNY"` | 是 | 初赛只接受CNY，不自动换汇。 |
| `flow_type` | `FlowType` | 是 | 收入、支出、退款、内部转账、还款；草稿可未知，确认前必须明确。 |
| `merchant` | `string` | 是 | maxLength=500。商户原始展示名称；建立个人规则要求非空。 |
| `description` | `string` | 是 | maxLength=2000。交易说明，空说明用空字符串。 |
| `category` | `Category` | 是 | 固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。 |
| `id` | `string` | 是 | 服务端资源标识，前端原样使用，不自行拼接。 |
| `version` | `integer` | 是 | minimum=1。资源当前版本。写操作通过 expected_version 防止覆盖新修改。 |
| `source` | `Source` | 是 | 账单所属支付平台，与采集方式分开。 |
| `ingestion_method` | `IngestionMethod` | 是 | file为导出文件，screenshot为账单截图。 |
| `import_batch_id` | `string` | 是 | 交易来源批次ID。 |
| `classification_source` | `ClassificationSource` | 是 | 实际分类来源，不得将规则或测试替身标成deepseek。 |
| `classification_reason` | `string` | 是 | 供用户查看的简短分类依据，不是准确率或概率。 |
| `status` | `"confirmed"` | 是 | BatchStatus为批次状态；交易status为confirmed，草稿不进入报表。 |
| `account_id` | `string / null` | 否 | 可选：归属个人银行账户 ID，旧记录与非银行记录为 null。 |
| `time_precision` | `datetime / date / None` | 否 | 可选：原始账单时间精度（datetime 精确到分秒，date 仅有记账日期）。 |
| `reconciliation_status` | `string / null` | 否 | 可选：已确认跨来源对账状态码（r1_primary/r1_excluded/r3_excluded/r4_primary/r4_excluded） |
| `reconciliation_relation_type` | `string / null` | 否 | 可选：已确认对账场景（r1_same_expense/r3_internal_transfer/r4_refund_dedupe） |
| `reconciliation_link_id` | `string / null` | 否 | 可选：已确认对账链接 ID |
| `excluded_from_stats` | `boolean / null` | 否 | 可选：是否在月报与预算统计中排除 |
| `remember_rule_result` | `RememberRuleResult` | 否 | 仅 PATCH 且选择记住商户时返回；不写入交易列表或持久化流水。 |


### Batch

共享模型 Batch；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | 服务端资源标识，前端原样使用，不自行拼接。 |
| `version` | `integer` | 是 | minimum=1。资源当前版本。写操作通过 expected_version 防止覆盖新修改。 |
| `source` | `Source` | 是 | 账单所属支付平台，与采集方式分开。 |
| `ingestion_method` | `IngestionMethod` | 是 | file为导出文件，screenshot为账单截图。 |
| `status` | `BatchStatus` | 是 | BatchStatus为批次状态；交易status为confirmed，草稿不进入报表。 |
| `rows` | `array[TransactionDraft]` | 是 | 草稿或本次选中的确认行；处理中的批次可为空数组。 |
| `issues` | `array[Issue]` | 是 | 解析、识别或分类的字段问题；空数组表示暂无问题。 |
| `progress` | `Progress` | 是 | 处理进度，仅供展示，不决定是否可确认。 |
| `file_name` | `string` | 是 | 经过鉴权后展示的原文件名，不能当作服务器磁盘路径。 |
| `created_at` | `string` | 是 | format=date-time。资源创建时间，带时区ISO 8601。 |
| `updated_at` | `string` | 是 | format=date-time。最后状态更新时间，带时区ISO 8601。 |
| `duplicate_match` | `DuplicateBatchMatch` | 否 | 命中相同文件或高度相似历史截图时返回来源批次摘要，未命中时省略。 |
| `account_id` | `string / null` | 否 | 可选：本次导入关联的个人银行账户 ID。 |


### DuplicateBatchMatch

共享模型 DuplicateBatchMatch；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `batch_id` | `string` | 是 | 匹配到的历史导入批次ID。 |
| `file_name` | `string` | 是 | 历史批次原始文件名。 |
| `created_at` | `string` | 是 | format=date-time。历史批次上传时间，带时区ISO 8601。 |
| `status` | `BatchStatus` | 是 | 历史批次当前状态。 |
| `created_count` | `integer` | 是 | minimum=0。历史批次已确认入账的交易笔数；尚未确认时为0。 |
| `match_type` | `exact_file / similar_image` | 是 | exact_file表示文件内容完全一致，similar_image表示截图画面高度相似。 |


### DuplicateCheckRowInput

共享模型 DuplicateCheckRowInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `row_id` | `string` | 是 | 本批次内稳定的草稿行标识。 |
| `source_transaction_id` | `string / null` | 是 | 可靠的源交易或退款事件标识。 |
| `occurred_at` | `string / null` | 是 | format=date-time。用户编辑后的交易时间；尚未填写完整时为null。 |
| `amount_fen` | `integer / null` | 是 | minimum=1。CNY整数分；尚未填写完整时为null。 |
| `flow_type` | `income / expense / refund / transfer / repayment / None` | 是 | 收支方向；尚未选择时为null。 |
| `merchant` | `string` | 是 | maxLength=500。用户编辑后的商户展示名称。 |
| `description` | `string` | 是 | maxLength=2000。用户编辑后的交易摘要/备注。 |


### CheckDuplicatesInput

共享模型 CheckDuplicatesInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交预检前最后读取的批次版本，冲突返回409。 |
| `rows` | `array[DuplicateCheckRowInput]` | 是 | minItems=1。待实时判重的草稿行列表。 |


### DuplicateRowMatch

共享模型 DuplicateRowMatch；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `row_id` | `string` | 是 | 草稿行标识。 |
| `duplicate_status` | `unique / duplicate / suspected` | 是 | 实时判重结果：unique未重复，duplicate已明确存在，suspected疑似已录入。 |
| `reason` | `string` | 是 | 判重依据说明，未命中时为空字符串。 |
| `matched_summary` | `string` | 是 | 命中的已入账交易摘要（时间、商户、金额），未命中时为空字符串。 |


### DuplicateCheckResult

共享模型 DuplicateCheckResult；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `batch_id` | `string` | 是 | 被预检的导入批次ID。 |
| `version` | `integer` | 是 | minimum=1。当前批次版本号（只读预检，不自增版本）。 |
| `file_match` | `DuplicateBatchMatch` | 否 | 若当前批次命中相同文件或高度相似历史截图则返回来源摘要，未命中时省略。 |
| `rows` | `array[DuplicateRowMatch]` | 是 | 与输入对应的逐行实时判重结果。 |


### ConfirmRow

共享模型 ConfirmRow；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `row_id` | `string` | 是 | 本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。 |
| `transaction` | `TransactionInput` | 是 | 该行最终入账字段，后端重新校验。 |
| `allow_suspected_duplicate` | `boolean` | 是 | default=False。仅用户明确确认疑似重复仍为新交易时设true。 |


### ConfirmInput

共享模型 ConfirmInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `request_id` | `string` | 是 | format=uuid。确认操作的UUID。同一次网络重试复用同一ID和请求体。 |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `rows` | `array[ConfirmRow]` | 是 | minItems=1; maxItems=500。草稿或本次选中的确认行；处理中的批次可为空数组。 |


### ConfirmResult

共享模型 ConfirmResult；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `batch_id` | `string` | 是 | 本次确认对应的批次。 |
| `created_count` | `integer` | 是 | minimum=0。本次真正新增的交易数。 |
| `duplicate_count` | `integer` | 是 | minimum=0。本次提交选中行里被明确判重而跳过的行数。 |
| `ignored_count` | `integer` | 是 | minimum=0。该批次草稿中未在本次确认请求提交的行数。 |
| `transaction_ids` | `array[string]` | 是 | 本次新增交易ID；重放确认返回相同数组。 |


### RetryInput

共享模型 RetryInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |


### ResolveMissingInput

共享模型 ResolveMissingInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `default_year` | `integer / null` | 否 | minimum=2000; maximum=2100。快捷确认的默认年份（如2026）；配合截图月日时间自动补全。 |
| `instruction` | `string / null` | 否 | maxLength=2000。用户补充说明，在本地按示例解析并补全；不发送给外部模型。 |


### TransactionPatch

共享模型 TransactionPatch；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `changes` | `object` | 是 | 需要修改的字段；未提交字段保持原值。显式null只允许在契约可空字段。 |
| `remember_rule` | `boolean` | 否 | default=False。true时同时建立或更新个人商户分类规则，默认false。 |


### TransactionPage

共享模型 TransactionPage；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `items` | `array[Transaction]` | 是 | 当前列表项，空结果用空数组。 |
| `total` | `integer` | 是 | minimum=0。列表中为筛选后的总数；Progress中为候选行总数，可未知。 |
| `page` | `integer` | 是 | minimum=1。页码从1开始，默认1。 |
| `page_size` | `integer` | 是 | minimum=1。每页默认50，范围1至100。 |


### ClassificationRule

共享模型 ClassificationRule；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | 服务端资源标识，前端原样使用，不自行拼接。 |
| `version` | `integer` | 是 | minimum=1。资源当前版本。写操作通过 expected_version 防止覆盖新修改。 |
| `source` | `Source` | 是 | 账单所属支付平台，与采集方式分开。 |
| `merchant_normalized` | `string` | 是 | minLength=1。按本项目标准化步骤得到的精确匹配键，仅对本人和该平台有效。 |
| `category` | `ResolvedCategory` | 是 | 明确的类别代码，不接受pending。 |
| `enabled` | `boolean` | 是 | 个人规则是否启用，停用仅影响后续自动分类。 |


### RuleList

共享模型 RuleList；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `items` | `array[ClassificationRule]` | 是 | 当前列表项，空结果用空数组。 |


### RulePatch

共享模型 RulePatch；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `expected_version` | `integer` | 是 | minimum=1。提交编辑前最后读取的资源版本，冲突返回409和最新版本。 |
| `enabled` | `boolean` | 否 | 个人规则是否启用，停用仅影响后续自动分类。 |
| `category` | `ResolvedCategory` | 否 | 明确的类别代码，不接受pending。 |


### RuleInput

共享模型 RuleInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source` | `Source` | 是 | 账单所属支付平台，与采集方式分开。 |
| `merchant` | `string` | 是 | minLength=1。商户名称，保存前按本项目规则做标准化归一化匹配。 |
| `category` | `ResolvedCategory` | 是 | 明确的类别代码，不接受pending。 |
| `enabled` | `boolean` | 否 | 个人规则是否启用，不传时默认启用；停用仅影响后续自动分类。 |


### BudgetInput

共享模型 BudgetInput；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `month` | `string` | 是 | pattern=^\d{4}-(0[1-9]|1[0-2])$。YYYY-MM，接口不静默默认当前月份。 |
| `category` | `ResolvedCategory` | 是 | 明确的类别代码，不接受pending。 |
| `amount_fen` | `integer` | 是 | minimum=0。分类月预算，非负整数分；与交易金额的正整数要求不同。 |


### Budget

共享模型 Budget；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | 服务端资源标识，前端原样使用，不自行拼接。 |
| `month` | `string` | 是 | pattern=^\d{4}-(0[1-9]|1[0-2])$。YYYY-MM，接口不静默默认当前月份。 |
| `category` | `ResolvedCategory` | 是 | 明确的类别代码，不接受pending。 |
| `amount_fen` | `integer` | 是 | minimum=0。保存后的分类月预算，非负整数分。 |


### BudgetStatus

共享模型 BudgetStatus；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `category` | `ResolvedCategory` | 是 | 明确的类别代码，不接受pending。 |
| `budget_fen` | `integer` | 是 | minimum=0。该类别当月预算，非负整数分。 |
| `spent_fen` | `integer` | 是 | 类别当月净支出，退款跨月时可以为负。 |
| `remaining_fen` | `integer` | 是 | 预算减当月净支出，可以为负。 |
| `over_fen` | `integer` | 是 | minimum=0。max(0,净支出减预算)。 |


### Totals

共享模型 Totals；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `income_fen` | `integer` | 是 | minimum=0。当月收入，不含退款和内部转账。 |
| `gross_expense_fen` | `integer` | 是 | minimum=0。当月毛支出，不含内部转账和还款。 |
| `refund_fen` | `integer` | 是 | minimum=0。按退款实际发生月计入的退款。 |
| `net_expense_fen` | `integer` | 是 | 毛支出减退款，可以为负。 |
| `balance_fen` | `integer` | 是 | 本期收支差额=收入减毛支出加退款，不是账户余额。 |


### MonthlyReport

共享模型 MonthlyReport；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `month` | `string` | 是 | pattern=^\d{4}-(0[1-9]|1[0-2])$。YYYY-MM，接口不静默默认当前月份。 |
| `totals` | `Totals` | 是 | 统一口径汇总，前端不重新做另一套计算。 |
| `expense_by_category` | `array[object]` | 是 | 分类毛支出构成，仅返回毛支出大于0的类别；用于饼图。 |
| `daily_trend` | `array[object]` | 是 | 该月每个自然日按日期升序返回，无交易日各项为0。 |
| `budgets` | `array[BudgetStatus]` | 是 | 该月已设置预算的类别，按类别代码稳定排序。 |
| `net_expense_evidence` | `object / null` | 否 | 月报拆账。已排除数据无法读取时显式为 null；旧服务可能不返回此字段。 |
| `net_expense_evidence_unavailable_reason` | `excluded_data_unreadable` | 否 | 正式净额可用但整份拆账不可核验时返回，不指出具体流水。 |


### FieldError

共享模型 FieldError；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `field` | `string` | 是 | 字段路径，例如rows[0].amount_fen或amount_fen。 |
| `row_id` | `string / null` | 是 | 本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。 |
| `code` | `string` | 是 | 稳定的机器错误代码，前端不能按中文message判断逻辑。 |
| `message` | `string` | 是 | 面向用户的说明文本。 |


### ErrorDetails

共享模型 ErrorDetails；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `fields` | `array[FieldError]` | 否 | 逐字段错误列表，row_id为null表示非草稿字段。 |
| `current_version` | `integer` | 否 | minimum=1。发生版本冲突时可返回当前版本；不存在此信息时省略。 |
| `retry_after_seconds` | `integer` | 否 | minimum=1。限流等待秒数；不存在此信息时省略。 |


### Progress

共享模型 Progress；HTTP请求与响应均遵守本定义。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `current` | `integer` | 是 | minimum=0。已处理的候选行数。 |
| `total` | `integer / null` | 是 | minimum=0。列表中为筛选后的总数；Progress中为候选行总数，可未知。 |


### ResolvedCategory

用于个人规则和预算的明确类别，不接受pending。

类型：`dining / transport / shopping / salary / housing / entertainment / health / education / other`。


### NetExpenseEvidenceSide

已确认对账关系的一侧；不返回交易 ID、商户、账户或原件。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `disposition` | `excluded / retained / outside_month / already_accounted` | 是 | 本月口径；outside_month 不返回该侧日期、金额、来源和流向。 |
| `delta_fen` | `integer` | 是 | 该侧对本月净支出的有符号调整分；未从本月正式口径排除时为 0。 |
| `source` | `Source` | 否 | 见共享模型定义。 |
| `date` | `string` | 否 | format=date。上海自然日；仅本月侧返回。 |
| `flow_type` | `FlowType` | 否 | 见共享模型定义。 |
| `amount_fen` | `integer` | 否 | minimum=0。账单原金额分，仅本月侧返回。 |


### NetExpenseAdjustment

对本月有排除流水的已确认关系；每条被排除流水最多计一次。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `link_id` | `string` | 是 | 当前账号的已确认对账关系 ID，用于查核。 |
| `relation_type` | `r1_same_expense / r3_internal_transfer / r4_refund_dedupe` | 是 | 见共享模型定义。 |
| `adjustment_fen` | `integer` | 是 | 该关联对本月净支出的有符号调整分，等于两侧调整分之和。 |
| `primary` | `NetExpenseEvidenceSide` | 是 | 见共享模型定义。 |
| `secondary` | `NetExpenseEvidenceSide` | 是 | 见共享模型定义。 |


### RememberRuleResult

纠错请求启用记住商户后返回；不表示后续样本的分类正确率。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `status` | `saved / skipped` | 是 | 见共享模型定义。 |
| `reason` | `merchant_missing / category_pending / merchant_unusable` | 否 | 未保存的原因；仅 skipped 时返回。 |
| `rule_id` | `string` | 否 | 确实已保存的本人平台规则 ID；仅 saved 时返回。 |


### RuleSuggestionScanInput

生成规则建议的请求。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `mode` | `local / allow_ai` | 否 | default=local。缺省为本地。本轮收到 allow_ai 仍只运行本地词典。 |


### RuleSuggestionScope

本次入账记录扫描范围。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `status` | `"confirmed"` | 是 | 只扫描已入账记录。 |
| `limit` | `integer` | 是 | minimum=1。本次扫描的记录上限。 |
| `scanned_count` | `integer` | 是 | minimum=0。进入扫描窗口的交易笔数。 |
| `truncated` | `boolean` | 是 | 是否有扫描上限之外的历史记录。 |


### RuleSuggestionExclusions

扫描排除的匿名统计。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `aggregator_transactions` | `integer` | 是 | minimum=0。按渠道规则排除的交易笔数。 |
| `aggregator_merchants` | `integer` | 是 | minimum=0。按渠道规则排除的平台商户组合数。 |
| `ineligible_transactions` | `integer` | 是 | minimum=0。因商户键或流向不适用而排除的交易笔数。 |
| `existing_rule_merchants` | `integer` | 是 | minimum=0。已有规则的平台商户组合数，含停用规则。 |
| `ambiguous_merchants` | `integer` | 是 | minimum=0。本地证据冲突的平台商户组合数。 |
| `unrecognized_merchants` | `integer` | 是 | minimum=0。本地词典无匹配的平台商户组合数。 |
| `unreadable_transactions` | `integer` | 是 | minimum=0。无法读取的交易笔数。 |


### RuleSuggestionItem

待人工核对的一条分类规则建议。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `candidate_token` | `string` | 是 | minLength=1; maxLength=2048。短期候选凭据，在核对和采纳之间原样传回。 |
| `source` | `Source` | 是 | 见共享模型定义。 |
| `merchant_normalized` | `string` | 是 | minLength=1; maxLength=120。本人同平台商户的精确匹配键。 |
| `suggested_category` | `ResolvedCategory` | 是 | 见共享模型定义。 |
| `match_count` | `integer` | 是 | minimum=1。同平台同商户的已入账支出笔数。 |
| `evidence_count` | `integer` | 是 | minimum=1。支持建议类别的支出笔数。 |
| `reason` | `string` | 是 | 从本地词典生成的建议依据。 |
| `origin` | `"local_dictionary"` | 是 | 本地词典识别。 |


### RuleSuggestionScanResult

本地规则建议及匿名扫描统计。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `mode` | `"local"` | 是 | 本轮实际使用的本地模式。 |
| `ai_status` | `not_requested / disabled` | 是 | 未请求 AI，或因本轮未开启而使用本地模式。 |
| `scope` | `RuleSuggestionScope` | 是 | 见共享模型定义。 |
| `exclusions` | `RuleSuggestionExclusions` | 是 | 见共享模型定义。 |
| `candidate_limit_reached` | `boolean` | 是 | 是否存在返回上限之外的候选。 |
| `expires_at` | `string / null` | 是 | format=date-time。候选统一失效时间，空结果时为 null。 |
| `items` | `array[RuleSuggestionItem]` | 是 | maxItems=100。待人工核对的候选。 |


### RuleSuggestionSelection

用户核对通过的候选和最终类别。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `candidate_token` | `string` | 是 | minLength=1; maxLength=2048。短期候选凭据，在核对和采纳之间原样传回。 |
| `category` | `ResolvedCategory` | 是 | 见共享模型定义。 |


### RuleSuggestionApplyInput

批量采纳用户选中的规则。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `items` | `array[RuleSuggestionSelection]` | 是 | minItems=1; maxItems=100。选中项，最多一百条。 |


### RuleSuggestionReceipt

提交项的处理结果。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `index` | `integer` | 是 | minimum=0。选中项在提交数组中的零基位置。 |
| `outcome` | `created / already_exists / duplicate_request` | 是 | 新增、已有规则或同请求内重复。 |
| `rule_id` | `string` | 是 | 新建或已有的本人规则 ID。 |


### RuleSuggestionApplyResult

批量采纳回执。

| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `created_count` | `integer` | 是 | minimum=0。本次新增的规则数。 |
| `already_exists_count` | `integer` | 是 | minimum=0。已有规则而跳过的提交项数。 |
| `duplicate_request_count` | `integer` | 是 | minimum=0。本次请求内去重的提交项数。 |
| `items` | `array[RuleSuggestionReceipt]` | 是 | minItems=1; maxItems=100。按提交顺序返回逐项回执。 |


### AssistantOpenInput



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |


### AssistantConversation



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `conversation_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `revision` | `integer` | 是 | minimum=0。见共享模型定义。 |
| `expires_at` | `string` | 是 | format=date-time。见共享模型定义。 |
| `pending_action` | `AssistantSyncPending / AssistantRulePending / null` | 是 | 见共享模型定义。 |


### AssistantTextInput



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `kind` | `"user_text"` | 是 | 见共享模型定义。 |
| `text` | `string` | 是 | minLength=1; maxLength=500。见共享模型定义。 |
| `allow_cloud` | `boolean` | 否 | default=False。本轮可用 DeepSeek 判断意图；通用问题可发送原文，私人账单仅发送抽象线索。 |
| `allow_ledger_analysis` | `boolean` | 否 | default=False。仅 allow_cloud=true；本轮可发送最少匿名查询结果摘要供 DeepSeek 解读，默认关闭。 |


### AssistantPublicTopicInput



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `kind` | `"public_topic"` | 是 | 见共享模型定义。 |
| `topic` | `budgeting / spending_habits / saving / emergency_fund / reconciliation / import_workflow / categorization` | 是 | 明确选择的公共帮助主题。只发送服务端固定问题，不接受其他文字。 |


### AssistantOptionInput



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `kind` | `"select_option"` | 是 | 见共享模型定义。 |
| `question_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `option_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |


### AssistantMessageInput



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `request_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `expected_revision` | `integer` | 是 | minimum=0。见共享模型定义。 |
| `input` | `AssistantTextInput / AssistantOptionInput / AssistantPublicTopicInput` | 是 | 见共享模型定义。 |


### AssistantDecisionInput



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `request_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `expected_revision` | `integer` | 是 | minimum=0。见共享模型定义。 |
| `decision` | `confirm / cancel` | 是 | 见共享模型定义。 |


### AssistantProcessing



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `status` | `"processing"` | 是 | 见共享模型定义。 |
| `request_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `revision` | `integer` | 是 | minimum=0。见共享模型定义。 |


### AssistantSyncPreview



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source` | `Source` | 是 | 见共享模型定义。 |
| `account_display` | `string / null` | 是 | 见共享模型定义。 |
| `start_month` | `string` | 是 | pattern=^[0-9]{4}-(0[1-9]|1[0-2])$。见共享模型定义。 |
| `end_month` | `string` | 是 | pattern=^[0-9]{4}-(0[1-9]|1[0-2])$。见共享模型定义。 |
| `verification` | `string` | 是 | minLength=1; maxLength=200。见共享模型定义。 |
| `review_required` | `true` | 是 | 见共享模型定义。 |


### AssistantRulePreview



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source` | `Source` | 是 | 见共享模型定义。 |
| `merchant` | `string` | 是 | minLength=1; maxLength=120。见共享模型定义。 |
| `category` | `ResolvedCategory` | 是 | 见共享模型定义。 |
| `effect` | `string` | 是 | minLength=1; maxLength=200。见共享模型定义。 |


### AssistantSyncPending



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `action_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `kind` | `"sync_statement"` | 是 | 见共享模型定义。 |
| `expires_at` | `string` | 是 | format=date-time。见共享模型定义。 |
| `preview` | `AssistantSyncPreview` | 是 | 见共享模型定义。 |


### AssistantRulePending



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `action_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `kind` | `"create_rule"` | 是 | 见共享模型定义。 |
| `expires_at` | `string` | 是 | format=date-time。见共享模型定义。 |
| `preview` | `AssistantRulePreview` | 是 | 见共享模型定义。 |


### AssistantSyncParams



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `source` | `Source` | 是 | 见共享模型定义。 |
| `start_month` | `string` | 是 | pattern=^[0-9]{4}-(0[1-9]|1[0-2])$。见共享模型定义。 |
| `end_month` | `string` | 是 | pattern=^[0-9]{4}-(0[1-9]|1[0-2])$。见共享模型定义。 |
| `account_id` | `string / null` | 是 | 见共享模型定义。 |
| `require_review` | `true` | 是 | 见共享模型定义。 |


### AssistantClientAction



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `action_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `kind` | `"start_sync"` | 是 | 见共享模型定义。 |
| `route` | `"/auto-sync"` | 是 | 见共享模型定义。 |
| `expires_at` | `string` | 是 | format=date-time。见共享模型定义。 |
| `request_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `params` | `AssistantSyncParams` | 是 | 见共享模型定义。 |


### AssistantChartPoint



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `key` | `string` | 是 | minLength=1; maxLength=64。见共享模型定义。 |
| `label` | `string` | 是 | minLength=1; maxLength=120。见共享模型定义。 |
| `value_fen` | `integer` | 是 | minimum=-9007199254740991; maximum=9007199254740991。见共享模型定义。 |


### AssistantPeriod



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `start_month` | `string` | 是 | pattern=^[0-9]{4}-(0[1-9]|1[0-2])$。见共享模型定义。 |
| `end_month` | `string` | 是 | pattern=^[0-9]{4}-(0[1-9]|1[0-2])$。见共享模型定义。 |


### AssistantChart



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `version` | `1` | 是 | 见共享模型定义。 |
| `kind` | `bar / donut / line` | 是 | 见共享模型定义。 |
| `title` | `string` | 是 | minLength=1; maxLength=120。见共享模型定义。 |
| `unit` | `"fen"` | 是 | 见共享模型定义。 |
| `metric` | `net_expense / gross_expense / income / refund / balance / expense_amount` | 是 | 见共享模型定义。 |
| `period` | `AssistantPeriod` | 是 | 见共享模型定义。 |
| `points` | `array[AssistantChartPoint]` | 是 | maxItems=31。见共享模型定义。 |


### AssistantOption



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `label` | `string` | 是 | minLength=1; maxLength=200。见共享模型定义。 |


### AssistantClarification



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `question_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `options` | `array[AssistantOption]` | 是 | maxItems=12。见共享模型定义。 |


### AssistantSource



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | minLength=1; maxLength=60。见共享模型定义。 |
| `label` | `string` | 是 | minLength=1; maxLength=120。见共享模型定义。 |


### AssistantDegradation



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `code` | `string` | 是 | minLength=1; maxLength=80。见共享模型定义。 |
| `message` | `string` | 是 | minLength=1; maxLength=200。见共享模型定义。 |


### AssistantMessage



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `kind` | `answer / clarification / confirmation / notice` | 是 | 见共享模型定义。 |
| `text` | `string` | 是 | minLength=1; maxLength=3600。见共享模型定义。 |
| `chart` | `AssistantChart / null` | 是 | 见共享模型定义。 |
| `pending_action` | `AssistantSyncPending / AssistantRulePending / null` | 是 | 见共享模型定义。 |
| `client_action` | `AssistantClientAction / null` | 是 | 见共享模型定义。 |
| `clarification` | `AssistantClarification / null` | 是 | 见共享模型定义。 |
| `sources` | `array[AssistantSource]` | 是 | maxItems=3。见共享模型定义。 |
| `ledger_analysis` | `AssistantLedgerAnalysis / null` | 否 | 见共享模型定义。 |


### AssistantReply



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `conversation_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `request_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `revision` | `integer` | 是 | minimum=0。见共享模型定义。 |
| `mode` | `local / hybrid_public / cloud_public` | 是 | 见共享模型定义。 |
| `degradation` | `AssistantDegradation / null` | 是 | 见共享模型定义。 |
| `message` | `AssistantMessage` | 是 | 见共享模型定义。 |


### AssistantHistoryEntry



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | minLength=1; maxLength=80。见共享模型定义。 |
| `role` | `user / assistant` | 是 | 见共享模型定义。 |
| `text` | `string` | 是 | minLength=1; maxLength=3600。见共享模型定义。 |
| `chart` | `AssistantChart / null` | 是 | 见共享模型定义。 |
| `mode` | `local / hybrid_public / cloud_public` | 是 | 见共享模型定义。 |
| `degradation` | `AssistantDegradation / null` | 是 | 见共享模型定义。 |
| `sources` | `array[AssistantSource]` | 是 | maxItems=3。见共享模型定义。 |
| `created_at` | `string` | 是 | format=date-time。见共享模型定义。 |
| `ledger_analysis` | `AssistantLedgerAnalysis / null` | 否 | 见共享模型定义。 |


### AssistantHistoryPage



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `conversation` | `AssistantConversation / null` | 是 | 见共享模型定义。 |
| `entries` | `array[AssistantHistoryEntry]` | 是 | maxItems=120。见共享模型定义。 |
| `next_before` | `integer / null` | 是 | 见共享模型定义。 |


### AssistantHistoryResume



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `conversation` | `AssistantConversation / null` | 是 | 见共享模型定义。 |


### AssistantHistoryThread



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `conversation_id` | `string` | 是 | pattern=^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$; format=uuid。见共享模型定义。 |
| `created_at` | `string` | 是 | format=date-time。见共享模型定义。 |
| `updated_at` | `string` | 是 | format=date-time。见共享模型定义。 |
| `closed_at` | `string / null` | 是 | 见共享模型定义。 |


### AssistantHistoryList



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `threads` | `array[AssistantHistoryThread]` | 是 | maxItems=50。见共享模型定义。 |


### AssistantLedgerAnalysis



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `status` | `answered / unavailable` | 是 | 见共享模型定义。 |
| `text` | `string / null` | 是 | minLength=1; maxLength=360。见共享模型定义。 |
| `code` | `MODEL_TIMEOUT / MODEL_RATE_LIMITED / MODEL_UNAVAILABLE / MODEL_INVALID_RESPONSE / MODEL_AUTH_FAILED / MODEL_NOT_CONFIGURED / MODEL_DISABLED / None` | 否 | 见共享模型定义。 |


### TransactionKeywordSearch



| 字段 | 类型 | 必填 | 约束和含义 |
| --- | --- | --- | --- |
| `keyword` | `string` | 是 | minLength=1; maxLength=120。商户、交易摘要或原平台订单号片段。只接受非空白文本。 |


## 维护步骤

1. 先修改OpenAPI和合成请求响应示例，再运行生成器。
2. 两端用生成类型和调用入口，CI验证示例与生成文件没有漂移。
3. 后端实现后还要执行真实HTTP和业务验收；静态契约通过不保证功能已实现。

