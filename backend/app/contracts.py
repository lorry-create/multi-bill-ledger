"""共用模型：由 tools/gen_pydantic_models.py 从 contracts/openapi.json 生成。

契约版本：0.2.0
不要手改本文件。改契约后执行：python tools/gen_pydantic_models.py
D 侧（backend/app/intelligence）从这里导入 ParseResult、TransactionDraft 等类型，
不得另定义一套金额单位或类别枚举。
"""

from datetime import date as _date, datetime as _datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt

CONTRACT_VERSION = "0.2.0"

__all__ = [
    "Source",
    "IngestionMethod",
    "Category",
    "FlowType",
    "ClassificationSource",
    "BatchStatus",
    "ResolvedCategory",
    "FieldError",
    "ErrorDetails",
    "ErrorError",
    "Error",
    "User",
    "LoginInput",
    "Session",
    "Issue",
    "TransactionInput",
    "TransactionDraft",
    "ParseResult",
    "ClassificationResult",
    "RememberRuleResult",
    "Transaction",
    "DuplicateBatchMatch",
    "Progress",
    "Batch",
    "DuplicateCheckRowInput",
    "CheckDuplicatesInput",
    "DuplicateRowMatch",
    "DuplicateCheckResult",
    "ConfirmRow",
    "ConfirmInput",
    "ConfirmResult",
    "RetryInput",
    "ResolveMissingInput",
    "TransactionPatchChanges",
    "TransactionPatch",
    "TransactionPage",
    "ClassificationRule",
    "RuleList",
    "RulePatch",
    "RuleInput",
    "BudgetInput",
    "Budget",
    "BudgetStatus",
    "Totals",
    "NetExpenseEvidenceSide",
    "NetExpenseAdjustment",
    "MonthlyReportExpenseByCategoryItem",
    "MonthlyReportDailyTrendItem",
    "MonthlyReportNetExpenseEvidence",
    "MonthlyReport",
    "RuleSuggestionScanInput",
    "RuleSuggestionScope",
    "RuleSuggestionExclusions",
    "RuleSuggestionItem",
    "RuleSuggestionScanResult",
    "RuleSuggestionSelection",
    "RuleSuggestionApplyInput",
    "RuleSuggestionReceipt",
    "RuleSuggestionApplyResult",
    "AssistantOpenInput",
    "AssistantRulePreview",
    "AssistantRulePending",
    "AssistantSyncPreview",
    "AssistantSyncPending",
    "AssistantConversation",
    "AssistantTextInput",
    "AssistantPublicTopicInput",
    "AssistantOptionInput",
    "AssistantMessageInput",
    "AssistantDecisionInput",
    "AssistantProcessing",
    "AssistantSyncParams",
    "AssistantClientAction",
    "AssistantChartPoint",
    "AssistantPeriod",
    "AssistantChart",
    "AssistantOption",
    "AssistantClarification",
    "AssistantSource",
    "AssistantDegradation",
    "AssistantLedgerAnalysis",
    "AssistantMessage",
    "AssistantReply",
    "AssistantHistoryEntry",
    "AssistantHistoryPage",
    "AssistantHistoryResume",
    "AssistantHistoryThread",
    "AssistantHistoryList",
    "TransactionKeywordSearch",
]

class Source(str, Enum):
    """共享模型 Source；HTTP请求与响应均遵守本定义。"""

    alipay = "alipay"
    wechat = "wechat"
    bank = "bank"

class IngestionMethod(str, Enum):
    """共享模型 IngestionMethod；HTTP请求与响应均遵守本定义。"""

    file = "file"
    screenshot = "screenshot"

class Category(str, Enum):
    """共享模型 Category；HTTP请求与响应均遵守本定义。"""

    dining = "dining"
    transport = "transport"
    shopping = "shopping"
    salary = "salary"
    housing = "housing"
    entertainment = "entertainment"
    health = "health"
    education = "education"
    other = "other"
    pending = "pending"

class FlowType(str, Enum):
    """共享模型 FlowType；HTTP请求与响应均遵守本定义。"""

    income = "income"
    expense = "expense"
    refund = "refund"
    transfer = "transfer"
    repayment = "repayment"

class ClassificationSource(str, Enum):
    """共享模型 ClassificationSource；HTTP请求与响应均遵守本定义。"""

    user_rule = "user_rule"
    general_rule = "general_rule"
    deepseek = "deepseek"
    manual = "manual"
    pending = "pending"

class BatchStatus(str, Enum):
    """共享模型 BatchStatus；HTTP请求与响应均遵守本定义。"""

    uploaded = "uploaded"
    processing = "processing"
    pending_review = "pending_review"
    completed = "completed"
    failed = "failed"

class FieldError(BaseModel):
    """共享模型 FieldError；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    field: str = Field(..., description="字段路径，例如rows[0].amount_fen或amount_fen。")
    row_id: Optional[str] = Field(..., description="本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。")
    code: str = Field(..., description="稳定的机器错误代码，前端不能按中文message判断逻辑。")
    message: str = Field(..., description="面向用户的说明文本。")

class ErrorDetails(BaseModel):
    """共享模型 ErrorDetails；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    fields: Optional[list[FieldError]] = Field(default=None, description="逐字段错误列表，row_id为null表示非草稿字段。")
    current_version: Optional[int] = Field(default=None, ge=1, description="发生版本冲突时可返回当前版本；不存在此信息时省略。")
    retry_after_seconds: Optional[int] = Field(default=None, ge=1, description="限流等待秒数；不存在此信息时省略。")

class ErrorError(BaseModel):
    """error字段，类型和必填性如下。"""
    model_config = ConfigDict(extra="forbid")

    code: str = Field(...)
    message: str = Field(...)
    details: ErrorDetails = Field(...)

class Error(BaseModel):
    """共享模型 Error；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    error: ErrorError = Field(..., description="error字段，类型和必填性如下。")

class User(BaseModel):
    """共享模型 User；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., description="服务端资源标识，前端原样使用，不自行拼接。")
    username: str = Field(..., description="登录账号名称；不是GitHub协作者身份。")

class LoginInput(BaseModel):
    """共享模型 LoginInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=1, description="登录账号名称；不是GitHub协作者身份。")
    password: str = Field(..., min_length=1, description="账号密码，只用于登录请求，不回显、不记录。")

class Session(BaseModel):
    """共享模型 Session；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    user: User = Field(..., description="当前登录用户，不包含密码或服务端密钥。")
    csrf_token: str = Field(..., description="前端保存在会话状态，写请求放入X-CSRF-Token，退出后清除。")

class Issue(BaseModel):
    """共享模型 Issue；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    row_id: Optional[str] = Field(..., description="本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。")
    field: Optional[str] = Field(..., description="字段路径，例如rows[0].amount_fen或amount_fen。")
    code: str = Field(..., description="稳定的机器错误代码，前端不能按中文message判断逻辑。")
    message: str = Field(..., description="面向用户的说明文本。")

class TransactionInput(BaseModel):
    """共享模型 TransactionInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    source_transaction_id: Optional[str] = Field(..., description="可靠的源交易或退款事件标识；只有共用订单号且无法区分事件时为null并标疑似，不冒充唯一事件号。")
    occurred_at: _datetime = Field(..., description="带时区的交易时间，按Asia/Shanghai归属日期月份；草稿未知可为null。")
    amount_fen: StrictInt = Field(..., ge=1, description="CNY整数分，不是浮点元；草稿可未知，确认必须为正整数。")
    currency: Literal["CNY"] = Field(..., description="初赛只接受CNY，不自动换汇。")
    flow_type: FlowType = Field(..., description="收入、支出、退款、内部转账、还款；草稿可未知，确认前必须明确。")
    merchant: str = Field(..., max_length=500, description="商户原始展示名称；建立个人规则要求非空。")
    description: str = Field(..., max_length=2000, description="交易说明，空说明用空字符串。")
    category: Category = Field(..., description="固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。")

class TransactionDraft(BaseModel):
    """共享模型 TransactionDraft；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    source_transaction_id: Optional[str] = Field(..., description="可靠的源交易或退款事件标识；只有共用订单号且无法区分事件时为null并标疑似，不冒充唯一事件号。")
    occurred_at: Optional[_datetime] = Field(..., description="带时区的交易时间，按Asia/Shanghai归属日期月份；草稿未知可为null。")
    amount_fen: Optional[StrictInt] = Field(..., ge=1, description="CNY整数分，不是浮点元；草稿可未知，确认必须为正整数。")
    currency: Literal["CNY"] = Field(..., description="初赛只接受CNY，不自动换汇。")
    flow_type: Optional[FlowType] = Field(..., description="收入、支出、退款、内部转账、还款；草稿可未知，确认前必须明确。")
    merchant: str = Field(..., max_length=500, description="商户原始展示名称；建立个人规则要求非空。")
    description: str = Field(..., max_length=2000, description="交易说明，空说明用空字符串。")
    category: Category = Field(..., description="固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。")
    row_id: str = Field(..., description="本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。")
    classification_source: ClassificationSource = Field(..., description="实际分类来源，不得将规则或测试替身标成deepseek。")
    classification_reason: str = Field(..., description="供用户查看的简短分类依据，不是准确率或概率。")
    duplicate_status: Literal["unique", "duplicate", "suspected"] = Field(..., description="unique可正常选中，duplicate明确重复会跳过，suspected需要人工判断。")
    issues: list[Issue] = Field(..., description="解析、识别或分类的字段问题；空数组表示暂无问题。")
    time_precision: Optional[Literal["datetime", "date"]] = Field(default=None, description="可选：原始账单时间精度（datetime 精确到分秒，date 仅有记账日期）。")

class ParseResult(BaseModel):
    """共享模型 ParseResult；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    rows: list[TransactionDraft] = Field(..., description="草稿或本次选中的确认行；处理中的批次可为空数组。")
    issues: list[Issue] = Field(..., description="解析、识别或分类的字段问题；空数组表示暂无问题。")

class ClassificationResult(BaseModel):
    """共享模型 ClassificationResult；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    row_id: str = Field(..., description="本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。")
    category: Category = Field(..., description="固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。")
    classification_source: ClassificationSource = Field(..., description="实际分类来源，不得将规则或测试替身标成deepseek。")
    classification_reason: str = Field(..., description="供用户查看的简短分类依据，不是准确率或概率。")
    issues: list[Issue] = Field(..., description="解析、识别或分类的字段问题；空数组表示暂无问题。")

class RememberRuleResult(BaseModel):
    """纠错请求启用记住商户后返回；不表示后续样本的分类正确率。"""
    model_config = ConfigDict(extra="forbid")

    status: Literal["saved", "skipped"] = Field(...)
    reason: Optional[Literal["merchant_missing", "category_pending", "merchant_unusable"]] = Field(default=None, description="未保存的原因；仅 skipped 时返回。")
    rule_id: Optional[str] = Field(default=None, description="确实已保存的本人平台规则 ID；仅 saved 时返回。")

class Transaction(BaseModel):
    """共享模型 Transaction；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    source_transaction_id: Optional[str] = Field(..., description="可靠的源交易或退款事件标识；只有共用订单号且无法区分事件时为null并标疑似，不冒充唯一事件号。")
    occurred_at: _datetime = Field(..., description="带时区的交易时间，按Asia/Shanghai归属日期月份；草稿未知可为null。")
    amount_fen: StrictInt = Field(..., ge=1, description="CNY整数分，不是浮点元；草稿可未知，确认必须为正整数。")
    currency: Literal["CNY"] = Field(..., description="初赛只接受CNY，不自动换汇。")
    flow_type: FlowType = Field(..., description="收入、支出、退款、内部转账、还款；草稿可未知，确认前必须明确。")
    merchant: str = Field(..., max_length=500, description="商户原始展示名称；建立个人规则要求非空。")
    description: str = Field(..., max_length=2000, description="交易说明，空说明用空字符串。")
    category: Category = Field(..., description="固定类别代码；pending可作为未分类桶，但建立个人规则不接受pending。")
    id: str = Field(..., description="服务端资源标识，前端原样使用，不自行拼接。")
    version: int = Field(..., ge=1, description="资源当前版本。写操作通过 expected_version 防止覆盖新修改。")
    source: Source = Field(..., description="账单所属支付平台，与采集方式分开。")
    ingestion_method: IngestionMethod = Field(..., description="file为导出文件，screenshot为账单截图。")
    import_batch_id: str = Field(..., description="交易来源批次ID。")
    classification_source: ClassificationSource = Field(..., description="实际分类来源，不得将规则或测试替身标成deepseek。")
    classification_reason: str = Field(..., description="供用户查看的简短分类依据，不是准确率或概率。")
    status: Literal["confirmed"] = Field(..., description="BatchStatus为批次状态；交易status为confirmed，草稿不进入报表。")
    account_id: Optional[str] = Field(default=None, description="可选：归属个人银行账户 ID，旧记录与非银行记录为 null。")
    time_precision: Optional[Literal["datetime", "date"]] = Field(default=None, description="可选：原始账单时间精度（datetime 精确到分秒，date 仅有记账日期）。")
    reconciliation_status: Optional[str] = Field(default=None, description="可选：已确认跨来源对账状态码（r1_primary/r1_excluded/r3_excluded/r4_primary/r4_excluded）")
    reconciliation_relation_type: Optional[str] = Field(default=None, description="可选：已确认对账场景（r1_same_expense/r3_internal_transfer/r4_refund_dedupe）")
    reconciliation_link_id: Optional[str] = Field(default=None, description="可选：已确认对账链接 ID")
    excluded_from_stats: Optional[bool] = Field(default=None, description="可选：是否在月报与预算统计中排除")
    remember_rule_result: Optional[RememberRuleResult] = Field(default=None, description="仅 PATCH 且选择记住商户时返回；不写入交易列表或持久化流水。")

class DuplicateBatchMatch(BaseModel):
    """共享模型 DuplicateBatchMatch；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(..., description="匹配到的历史导入批次ID。")
    file_name: str = Field(..., description="历史批次原始文件名。")
    created_at: _datetime = Field(..., description="历史批次上传时间，带时区ISO 8601。")
    status: BatchStatus = Field(..., description="历史批次当前状态。")
    created_count: int = Field(..., ge=0, description="历史批次已确认入账的交易笔数；尚未确认时为0。")
    match_type: Literal["exact_file", "similar_image"] = Field(..., description="exact_file表示文件内容完全一致，similar_image表示截图画面高度相似。")

class Progress(BaseModel):
    """共享模型 Progress；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    current: int = Field(..., ge=0, description="已处理的候选行数。")
    total: Optional[int] = Field(..., ge=0, description="列表中为筛选后的总数；Progress中为候选行总数，可未知。")

class Batch(BaseModel):
    """共享模型 Batch；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., description="服务端资源标识，前端原样使用，不自行拼接。")
    version: int = Field(..., ge=1, description="资源当前版本。写操作通过 expected_version 防止覆盖新修改。")
    source: Source = Field(..., description="账单所属支付平台，与采集方式分开。")
    ingestion_method: IngestionMethod = Field(..., description="file为导出文件，screenshot为账单截图。")
    status: BatchStatus = Field(..., description="BatchStatus为批次状态；交易status为confirmed，草稿不进入报表。")
    rows: list[TransactionDraft] = Field(..., description="草稿或本次选中的确认行；处理中的批次可为空数组。")
    issues: list[Issue] = Field(..., description="解析、识别或分类的字段问题；空数组表示暂无问题。")
    progress: Progress = Field(..., description="处理进度，仅供展示，不决定是否可确认。")
    file_name: str = Field(..., description="经过鉴权后展示的原文件名，不能当作服务器磁盘路径。")
    created_at: _datetime = Field(..., description="资源创建时间，带时区ISO 8601。")
    updated_at: _datetime = Field(..., description="最后状态更新时间，带时区ISO 8601。")
    duplicate_match: Optional[DuplicateBatchMatch] = Field(default=None, description="命中相同文件或高度相似历史截图时返回来源批次摘要，未命中时省略。")
    account_id: Optional[str] = Field(default=None, description="可选：本次导入关联的个人银行账户 ID。")

class DuplicateCheckRowInput(BaseModel):
    """共享模型 DuplicateCheckRowInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    row_id: str = Field(..., description="本批次内稳定的草稿行标识。")
    source_transaction_id: Optional[str] = Field(..., description="可靠的源交易或退款事件标识。")
    occurred_at: Optional[_datetime] = Field(..., description="用户编辑后的交易时间；尚未填写完整时为null。")
    amount_fen: Optional[StrictInt] = Field(..., ge=1, description="CNY整数分；尚未填写完整时为null。")
    flow_type: Optional[FlowType] = Field(..., description="收支方向；尚未选择时为null。")
    merchant: str = Field(..., max_length=500, description="用户编辑后的商户展示名称。")
    description: str = Field(..., max_length=2000, description="用户编辑后的交易摘要/备注。")

class CheckDuplicatesInput(BaseModel):
    """共享模型 CheckDuplicatesInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1, description="提交预检前最后读取的批次版本，冲突返回409。")
    rows: list[DuplicateCheckRowInput] = Field(..., min_length=1, description="待实时判重的草稿行列表。")

class DuplicateRowMatch(BaseModel):
    """共享模型 DuplicateRowMatch；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    row_id: str = Field(..., description="草稿行标识。")
    duplicate_status: Literal["unique", "duplicate", "suspected"] = Field(..., description="实时判重结果：unique未重复，duplicate已明确存在，suspected疑似已录入。")
    reason: str = Field(..., description="判重依据说明，未命中时为空字符串。")
    matched_summary: str = Field(..., description="命中的已入账交易摘要（时间、商户、金额），未命中时为空字符串。")

class DuplicateCheckResult(BaseModel):
    """共享模型 DuplicateCheckResult；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(..., description="被预检的导入批次ID。")
    version: int = Field(..., ge=1, description="当前批次版本号（只读预检，不自增版本）。")
    file_match: Optional[DuplicateBatchMatch] = Field(default=None, description="若当前批次命中相同文件或高度相似历史截图则返回来源摘要，未命中时省略。")
    rows: list[DuplicateRowMatch] = Field(..., description="与输入对应的逐行实时判重结果。")

class ConfirmRow(BaseModel):
    """共享模型 ConfirmRow；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    row_id: str = Field(..., description="本批次内稳定的草稿行标识，确认和分类按它关联，不能依赖数组顺序。")
    transaction: TransactionInput = Field(..., description="该行最终入账字段，后端重新校验。")
    allow_suspected_duplicate: bool = Field(default=False, description="仅用户明确确认疑似重复仍为新交易时设true。")

class ConfirmInput(BaseModel):
    """共享模型 ConfirmInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(..., description="确认操作的UUID。同一次网络重试复用同一ID和请求体。")
    expected_version: int = Field(..., ge=1, description="提交编辑前最后读取的资源版本，冲突返回409和最新版本。")
    rows: list[ConfirmRow] = Field(..., min_length=1, max_length=500, description="草稿或本次选中的确认行；处理中的批次可为空数组。")

class ConfirmResult(BaseModel):
    """共享模型 ConfirmResult；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    batch_id: str = Field(..., description="本次确认对应的批次。")
    created_count: int = Field(..., ge=0, description="本次真正新增的交易数。")
    duplicate_count: int = Field(..., ge=0, description="本次提交选中行里被明确判重而跳过的行数。")
    ignored_count: int = Field(..., ge=0, description="该批次草稿中未在本次确认请求提交的行数。")
    transaction_ids: list[str] = Field(..., description="本次新增交易ID；重放确认返回相同数组。")

class RetryInput(BaseModel):
    """共享模型 RetryInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1, description="提交编辑前最后读取的资源版本，冲突返回409和最新版本。")

class ResolveMissingInput(BaseModel):
    """共享模型 ResolveMissingInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1, description="提交编辑前最后读取的资源版本，冲突返回409和最新版本。")
    default_year: Optional[int] = Field(default=None, ge=2000, le=2100, description="快捷确认的默认年份（如2026）；配合截图月日时间自动补全。")
    instruction: Optional[str] = Field(default=None, max_length=2000, description="用户补充说明，在本地按示例解析并补全；不发送给外部模型。")

class TransactionPatchChanges(BaseModel):
    """需要修改的字段；未提交字段保持原值。显式null只允许在契约可空字段。"""
    model_config = ConfigDict(extra="forbid")

    source_transaction_id: Optional[str] = Field(default=None)
    occurred_at: Optional[_datetime] = Field(default=None)
    amount_fen: Optional[StrictInt] = Field(default=None, ge=1)
    currency: Optional[Literal["CNY"]] = Field(default=None)
    flow_type: Optional[FlowType] = Field(default=None)
    merchant: Optional[str] = Field(default=None, max_length=500)
    description: Optional[str] = Field(default=None, max_length=2000)
    category: Optional[Category] = Field(default=None)

class TransactionPatch(BaseModel):
    """共享模型 TransactionPatch；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1, description="提交编辑前最后读取的资源版本，冲突返回409和最新版本。")
    changes: TransactionPatchChanges = Field(..., description="需要修改的字段；未提交字段保持原值。显式null只允许在契约可空字段。")
    remember_rule: Optional[bool] = Field(default=False, description="true时同时建立或更新个人商户分类规则，默认false。")

class TransactionPage(BaseModel):
    """共享模型 TransactionPage；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    items: list[Transaction] = Field(..., description="当前列表项，空结果用空数组。")
    total: int = Field(..., ge=0, description="列表中为筛选后的总数；Progress中为候选行总数，可未知。")
    page: int = Field(..., ge=1, description="页码从1开始，默认1。")
    page_size: int = Field(..., ge=1, description="每页默认50，范围1至100。")

class ResolvedCategory(str, Enum):
    """用于个人规则和预算的明确类别，不接受pending。"""

    dining = "dining"
    transport = "transport"
    shopping = "shopping"
    salary = "salary"
    housing = "housing"
    entertainment = "entertainment"
    health = "health"
    education = "education"
    other = "other"

class ClassificationRule(BaseModel):
    """共享模型 ClassificationRule；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., description="服务端资源标识，前端原样使用，不自行拼接。")
    version: int = Field(..., ge=1, description="资源当前版本。写操作通过 expected_version 防止覆盖新修改。")
    source: Source = Field(..., description="账单所属支付平台，与采集方式分开。")
    merchant_normalized: str = Field(..., min_length=1, description="按本项目标准化步骤得到的精确匹配键，仅对本人和该平台有效。")
    category: ResolvedCategory = Field(..., description="明确的类别代码，不接受pending。")
    enabled: bool = Field(..., description="个人规则是否启用，停用仅影响后续自动分类。")

class RuleList(BaseModel):
    """共享模型 RuleList；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    items: list[ClassificationRule] = Field(..., description="当前列表项，空结果用空数组。")

class RulePatch(BaseModel):
    """共享模型 RulePatch；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1, description="提交编辑前最后读取的资源版本，冲突返回409和最新版本。")
    enabled: Optional[bool] = Field(default=None, description="个人规则是否启用，停用仅影响后续自动分类。")
    category: Optional[ResolvedCategory] = Field(default=None, description="明确的类别代码，不接受pending。")

class RuleInput(BaseModel):
    """共享模型 RuleInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    source: Source = Field(..., description="账单所属支付平台，与采集方式分开。")
    merchant: str = Field(..., min_length=1, description="商户名称，保存前按本项目规则做标准化归一化匹配。")
    category: ResolvedCategory = Field(..., description="明确的类别代码，不接受pending。")
    enabled: Optional[bool] = Field(default=None, description="个人规则是否启用，不传时默认启用；停用仅影响后续自动分类。")

class BudgetInput(BaseModel):
    """共享模型 BudgetInput；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    month: str = Field(..., pattern="^\\d{4}-(0[1-9]|1[0-2])$", description="YYYY-MM，接口不静默默认当前月份。")
    category: ResolvedCategory = Field(..., description="明确的类别代码，不接受pending。")
    amount_fen: StrictInt = Field(..., ge=0, description="分类月预算，非负整数分；与交易金额的正整数要求不同。")

class Budget(BaseModel):
    """共享模型 Budget；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., description="服务端资源标识，前端原样使用，不自行拼接。")
    month: str = Field(..., pattern="^\\d{4}-(0[1-9]|1[0-2])$", description="YYYY-MM，接口不静默默认当前月份。")
    category: ResolvedCategory = Field(..., description="明确的类别代码，不接受pending。")
    amount_fen: StrictInt = Field(..., ge=0, description="保存后的分类月预算，非负整数分。")

class BudgetStatus(BaseModel):
    """共享模型 BudgetStatus；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    category: ResolvedCategory = Field(..., description="明确的类别代码，不接受pending。")
    budget_fen: StrictInt = Field(..., ge=0, description="该类别当月预算，非负整数分。")
    spent_fen: StrictInt = Field(..., description="类别当月净支出，退款跨月时可以为负。")
    remaining_fen: StrictInt = Field(..., description="预算减当月净支出，可以为负。")
    over_fen: StrictInt = Field(..., ge=0, description="max(0,净支出减预算)。")

class Totals(BaseModel):
    """共享模型 Totals；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    income_fen: StrictInt = Field(..., ge=0, description="当月收入，不含退款和内部转账。")
    gross_expense_fen: StrictInt = Field(..., ge=0, description="当月毛支出，不含内部转账和还款。")
    refund_fen: StrictInt = Field(..., ge=0, description="按退款实际发生月计入的退款。")
    net_expense_fen: StrictInt = Field(..., description="毛支出减退款，可以为负。")
    balance_fen: StrictInt = Field(..., description="本期收支差额=收入减毛支出加退款，不是账户余额。")

class NetExpenseEvidenceSide(BaseModel):
    """已确认对账关系的一侧；不返回交易 ID、商户、账户或原件。"""
    model_config = ConfigDict(extra="forbid")

    disposition: Literal["excluded", "retained", "outside_month", "already_accounted"] = Field(..., description="本月口径；outside_month 不返回该侧日期、金额、来源和流向。")
    delta_fen: StrictInt = Field(..., description="该侧对本月净支出的有符号调整分；未从本月正式口径排除时为 0。")
    source: Optional[Source] = Field(default=None)
    date: Optional[_date] = Field(default=None, description="上海自然日；仅本月侧返回。")
    flow_type: Optional[FlowType] = Field(default=None)
    amount_fen: Optional[StrictInt] = Field(default=None, ge=0, description="账单原金额分，仅本月侧返回。")

class NetExpenseAdjustment(BaseModel):
    """对本月有排除流水的已确认关系；每条被排除流水最多计一次。"""
    model_config = ConfigDict(extra="forbid")

    link_id: str = Field(..., description="当前账号的已确认对账关系 ID，用于查核。")
    relation_type: Literal["r1_same_expense", "r3_internal_transfer", "r4_refund_dedupe"] = Field(...)
    adjustment_fen: StrictInt = Field(..., description="该关联对本月净支出的有符号调整分，等于两侧调整分之和。")
    primary: NetExpenseEvidenceSide = Field(...)
    secondary: NetExpenseEvidenceSide = Field(...)

class MonthlyReportExpenseByCategoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Category = Field(...)
    amount_fen: StrictInt = Field(..., ge=0)

class MonthlyReportDailyTrendItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: _date = Field(...)
    income_fen: StrictInt = Field(..., ge=0)
    gross_expense_fen: StrictInt = Field(..., ge=0)
    refund_fen: StrictInt = Field(..., ge=0)
    net_expense_fen: StrictInt = Field(...)

class MonthlyReportNetExpenseEvidence(BaseModel):
    """月报拆账。已排除数据无法读取时显式为 null；旧服务可能不返回此字段。"""
    model_config = ConfigDict(extra="forbid")

    raw_net_expense_fen: StrictInt = Field(..., description="同月所有已确认流水在对账排除前的毛支出减退款，单位分。")
    adjustment_fen: StrictInt = Field(..., description="已确认对账对本月净支出的有符号调整分。")
    final_net_expense_fen: StrictInt = Field(..., description="原始净支出加对账调整，恒等于 totals.net_expense_fen。")
    adjustments: list[NetExpenseAdjustment] = Field(...)

class MonthlyReport(BaseModel):
    """共享模型 MonthlyReport；HTTP请求与响应均遵守本定义。"""
    model_config = ConfigDict(extra="forbid")

    month: str = Field(..., pattern="^\\d{4}-(0[1-9]|1[0-2])$", description="YYYY-MM，接口不静默默认当前月份。")
    totals: Totals = Field(..., description="统一口径汇总，前端不重新做另一套计算。")
    expense_by_category: list[MonthlyReportExpenseByCategoryItem] = Field(..., description="分类毛支出构成，仅返回毛支出大于0的类别；用于饼图。")
    daily_trend: list[MonthlyReportDailyTrendItem] = Field(..., description="该月每个自然日按日期升序返回，无交易日各项为0。")
    budgets: list[BudgetStatus] = Field(..., description="该月已设置预算的类别，按类别代码稳定排序。")
    net_expense_evidence: Optional[MonthlyReportNetExpenseEvidence] = Field(default=None, description="月报拆账。已排除数据无法读取时显式为 null；旧服务可能不返回此字段。")
    net_expense_evidence_unavailable_reason: Optional[Literal["excluded_data_unreadable"]] = Field(default=None, description="正式净额可用但整份拆账不可核验时返回，不指出具体流水。")

class RuleSuggestionScanInput(BaseModel):
    """生成规则建议的请求。"""
    model_config = ConfigDict(extra="forbid")

    mode: Optional[Literal["local", "allow_ai"]] = Field(default="local", description="缺省为本地。本轮收到 allow_ai 仍只运行本地词典。")

class RuleSuggestionScope(BaseModel):
    """本次入账记录扫描范围。"""
    model_config = ConfigDict(extra="forbid")

    status: Literal["confirmed"] = Field(..., description="只扫描已入账记录。")
    limit: int = Field(..., ge=1, description="本次扫描的记录上限。")
    scanned_count: int = Field(..., ge=0, description="进入扫描窗口的交易笔数。")
    truncated: bool = Field(..., description="是否有扫描上限之外的历史记录。")

class RuleSuggestionExclusions(BaseModel):
    """扫描排除的匿名统计。"""
    model_config = ConfigDict(extra="forbid")

    aggregator_transactions: int = Field(..., ge=0, description="按渠道规则排除的交易笔数。")
    aggregator_merchants: int = Field(..., ge=0, description="按渠道规则排除的平台商户组合数。")
    ineligible_transactions: int = Field(..., ge=0, description="因商户键或流向不适用而排除的交易笔数。")
    existing_rule_merchants: int = Field(..., ge=0, description="已有规则的平台商户组合数，含停用规则。")
    ambiguous_merchants: int = Field(..., ge=0, description="本地证据冲突的平台商户组合数。")
    unrecognized_merchants: int = Field(..., ge=0, description="本地词典无匹配的平台商户组合数。")
    unreadable_transactions: int = Field(..., ge=0, description="无法读取的交易笔数。")

class RuleSuggestionItem(BaseModel):
    """待人工核对的一条分类规则建议。"""
    model_config = ConfigDict(extra="forbid")

    candidate_token: str = Field(..., min_length=1, max_length=2048, description="短期候选凭据，在核对和采纳之间原样传回。")
    source: Source = Field(...)
    merchant_normalized: str = Field(..., min_length=1, max_length=120, description="本人同平台商户的精确匹配键。")
    suggested_category: ResolvedCategory = Field(...)
    match_count: int = Field(..., ge=1, description="同平台同商户的已入账支出笔数。")
    evidence_count: int = Field(..., ge=1, description="支持建议类别的支出笔数。")
    reason: str = Field(..., description="从本地词典生成的建议依据。")
    origin: Literal["local_dictionary"] = Field(..., description="本地词典识别。")

class RuleSuggestionScanResult(BaseModel):
    """本地规则建议及匿名扫描统计。"""
    model_config = ConfigDict(extra="forbid")

    mode: Literal["local"] = Field(..., description="本轮实际使用的本地模式。")
    ai_status: Literal["not_requested", "disabled"] = Field(..., description="未请求 AI，或因本轮未开启而使用本地模式。")
    scope: RuleSuggestionScope = Field(...)
    exclusions: RuleSuggestionExclusions = Field(...)
    candidate_limit_reached: bool = Field(..., description="是否存在返回上限之外的候选。")
    expires_at: Optional[_datetime] = Field(..., description="候选统一失效时间，空结果时为 null。")
    items: list[RuleSuggestionItem] = Field(..., max_length=100, description="待人工核对的候选。")

class RuleSuggestionSelection(BaseModel):
    """用户核对通过的候选和最终类别。"""
    model_config = ConfigDict(extra="forbid")

    candidate_token: str = Field(..., min_length=1, max_length=2048, description="短期候选凭据，在核对和采纳之间原样传回。")
    category: ResolvedCategory = Field(...)

class RuleSuggestionApplyInput(BaseModel):
    """批量采纳用户选中的规则。"""
    model_config = ConfigDict(extra="forbid")

    items: list[RuleSuggestionSelection] = Field(..., min_length=1, max_length=100, description="选中项，最多一百条。")

class RuleSuggestionReceipt(BaseModel):
    """提交项的处理结果。"""
    model_config = ConfigDict(extra="forbid")

    index: int = Field(..., ge=0, description="选中项在提交数组中的零基位置。")
    outcome: Literal["created", "already_exists", "duplicate_request"] = Field(..., description="新增、已有规则或同请求内重复。")
    rule_id: str = Field(..., description="新建或已有的本人规则 ID。")

class RuleSuggestionApplyResult(BaseModel):
    """批量采纳回执。"""
    model_config = ConfigDict(extra="forbid")

    created_count: int = Field(..., ge=0, description="本次新增的规则数。")
    already_exists_count: int = Field(..., ge=0, description="已有规则而跳过的提交项数。")
    duplicate_request_count: int = Field(..., ge=0, description="本次请求内去重的提交项数。")
    items: list[RuleSuggestionReceipt] = Field(..., min_length=1, max_length=100, description="按提交顺序返回逐项回执。")

class AssistantOpenInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

class AssistantRulePreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source = Field(...)
    merchant: str = Field(..., min_length=1, max_length=120)
    category: ResolvedCategory = Field(...)
    effect: str = Field(..., min_length=1, max_length=200)

class AssistantRulePending(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    kind: Literal["create_rule"] = Field(...)
    expires_at: _datetime = Field(...)
    preview: AssistantRulePreview = Field(...)

class AssistantSyncPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source = Field(...)
    account_display: Optional[str] = Field(...)
    start_month: str = Field(..., pattern="^[0-9]{4}-(0[1-9]|1[0-2])$")
    end_month: str = Field(..., pattern="^[0-9]{4}-(0[1-9]|1[0-2])$")
    verification: str = Field(..., min_length=1, max_length=200)
    review_required: Literal[True] = Field(...)

class AssistantSyncPending(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    kind: Literal["sync_statement"] = Field(...)
    expires_at: _datetime = Field(...)
    preview: AssistantSyncPreview = Field(...)

class AssistantConversation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    revision: int = Field(..., ge=0)
    expires_at: _datetime = Field(...)
    pending_action: AssistantSyncPending | AssistantRulePending | None = Field(...)

class AssistantTextInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["user_text"] = Field(...)
    text: str = Field(..., min_length=1, max_length=500)
    allow_cloud: Optional[bool] = Field(default=False, strict=True, description="本轮可用 DeepSeek 判断意图；通用问题可发送原文，私人账单仅发送抽象线索。")
    allow_ledger_analysis: Optional[bool] = Field(default=False, strict=True, description="仅 allow_cloud=true；本轮可发送最少匿名查询结果摘要供 DeepSeek 解读，默认关闭。")

class AssistantPublicTopicInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["public_topic"] = Field(...)
    topic: Literal["budgeting", "spending_habits", "saving", "emergency_fund", "reconciliation", "import_workflow", "categorization"] = Field(..., description="明确选择的公共帮助主题。只发送服务端固定问题，不接受其他文字。")

class AssistantOptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["select_option"] = Field(...)
    question_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    option_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

class AssistantMessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    expected_revision: int = Field(..., ge=0)
    input: AssistantTextInput | AssistantOptionInput | AssistantPublicTopicInput = Field(...)

class AssistantDecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    expected_revision: int = Field(..., ge=0)
    decision: Literal["confirm", "cancel"] = Field(...)

class AssistantProcessing(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["processing"] = Field(...)
    request_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    revision: int = Field(..., ge=0)

class AssistantSyncParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Source = Field(...)
    start_month: str = Field(..., pattern="^[0-9]{4}-(0[1-9]|1[0-2])$")
    end_month: str = Field(..., pattern="^[0-9]{4}-(0[1-9]|1[0-2])$")
    account_id: Optional[str] = Field(...)
    require_review: Literal[True] = Field(...)

class AssistantClientAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    kind: Literal["start_sync"] = Field(...)
    route: Literal["/auto-sync"] = Field(...)
    expires_at: _datetime = Field(...)
    request_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    params: AssistantSyncParams = Field(...)

class AssistantChartPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=120)
    value_fen: StrictInt = Field(..., ge=-9007199254740991, le=9007199254740991)

class AssistantPeriod(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_month: str = Field(..., pattern="^[0-9]{4}-(0[1-9]|1[0-2])$")
    end_month: str = Field(..., pattern="^[0-9]{4}-(0[1-9]|1[0-2])$")

class AssistantChart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = Field(...)
    kind: Literal["bar", "donut", "line"] = Field(...)
    title: str = Field(..., min_length=1, max_length=120)
    unit: Literal["fen"] = Field(...)
    metric: Literal["net_expense", "gross_expense", "income", "refund", "balance", "expense_amount"] = Field(...)
    period: AssistantPeriod = Field(...)
    points: list[AssistantChartPoint] = Field(..., max_length=31)

class AssistantOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    label: str = Field(..., min_length=1, max_length=200)

class AssistantClarification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    options: list[AssistantOption] = Field(..., max_length=12)

class AssistantSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1, max_length=60)
    label: str = Field(..., min_length=1, max_length=120)

class AssistantDegradation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=1, max_length=80)
    message: str = Field(..., min_length=1, max_length=200)

class AssistantLedgerAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["answered", "unavailable"] = Field(...)
    text: Optional[str] = Field(..., min_length=1, max_length=360)
    code: Optional[Literal["MODEL_TIMEOUT", "MODEL_RATE_LIMITED", "MODEL_UNAVAILABLE", "MODEL_INVALID_RESPONSE", "MODEL_AUTH_FAILED", "MODEL_NOT_CONFIGURED", "MODEL_DISABLED"]] = Field(default=None)

class AssistantMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    kind: Literal["answer", "clarification", "confirmation", "notice"] = Field(...)
    text: str = Field(..., min_length=1, max_length=3600)
    chart: Optional[AssistantChart] = Field(...)
    pending_action: AssistantSyncPending | AssistantRulePending | None = Field(...)
    client_action: Optional[AssistantClientAction] = Field(...)
    clarification: Optional[AssistantClarification] = Field(...)
    sources: list[AssistantSource] = Field(..., max_length=3)
    ledger_analysis: Optional[AssistantLedgerAnalysis] = Field(default=None)

class AssistantReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    request_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    revision: int = Field(..., ge=0)
    mode: Literal["local", "hybrid_public", "cloud_public"] = Field(...)
    degradation: Optional[AssistantDegradation] = Field(...)
    message: AssistantMessage = Field(...)

class AssistantHistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1, max_length=80)
    role: Literal["user", "assistant"] = Field(...)
    text: str = Field(..., min_length=1, max_length=3600)
    chart: Optional[AssistantChart] = Field(...)
    mode: Literal["local", "hybrid_public", "cloud_public"] = Field(...)
    degradation: Optional[AssistantDegradation] = Field(...)
    sources: list[AssistantSource] = Field(..., max_length=3)
    created_at: _datetime = Field(...)
    ledger_analysis: Optional[AssistantLedgerAnalysis] = Field(default=None)

class AssistantHistoryPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation: Optional[AssistantConversation] = Field(...)
    entries: list[AssistantHistoryEntry] = Field(..., max_length=120)
    next_before: Optional[int] = Field(...)

class AssistantHistoryResume(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation: Optional[AssistantConversation] = Field(...)

class AssistantHistoryThread(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(..., pattern="^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    created_at: _datetime = Field(...)
    updated_at: _datetime = Field(...)
    closed_at: Optional[_datetime] = Field(...)

class AssistantHistoryList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    threads: list[AssistantHistoryThread] = Field(..., max_length=50)

class TransactionKeywordSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keyword: str = Field(..., min_length=1, max_length=120, description="商户、交易摘要或原平台订单号片段。只接受非空白文本。")

# 兜底：确保跨模型引用在运行时完成解析
_MODELS = (
    FieldError,
    ErrorDetails,
    ErrorError,
    Error,
    User,
    LoginInput,
    Session,
    Issue,
    TransactionInput,
    TransactionDraft,
    ParseResult,
    ClassificationResult,
    RememberRuleResult,
    Transaction,
    DuplicateBatchMatch,
    Progress,
    Batch,
    DuplicateCheckRowInput,
    CheckDuplicatesInput,
    DuplicateRowMatch,
    DuplicateCheckResult,
    ConfirmRow,
    ConfirmInput,
    ConfirmResult,
    RetryInput,
    ResolveMissingInput,
    TransactionPatchChanges,
    TransactionPatch,
    TransactionPage,
    ClassificationRule,
    RuleList,
    RulePatch,
    RuleInput,
    BudgetInput,
    Budget,
    BudgetStatus,
    Totals,
    NetExpenseEvidenceSide,
    NetExpenseAdjustment,
    MonthlyReportExpenseByCategoryItem,
    MonthlyReportDailyTrendItem,
    MonthlyReportNetExpenseEvidence,
    MonthlyReport,
    RuleSuggestionScanInput,
    RuleSuggestionScope,
    RuleSuggestionExclusions,
    RuleSuggestionItem,
    RuleSuggestionScanResult,
    RuleSuggestionSelection,
    RuleSuggestionApplyInput,
    RuleSuggestionReceipt,
    RuleSuggestionApplyResult,
    AssistantOpenInput,
    AssistantRulePreview,
    AssistantRulePending,
    AssistantSyncPreview,
    AssistantSyncPending,
    AssistantConversation,
    AssistantTextInput,
    AssistantPublicTopicInput,
    AssistantOptionInput,
    AssistantMessageInput,
    AssistantDecisionInput,
    AssistantProcessing,
    AssistantSyncParams,
    AssistantClientAction,
    AssistantChartPoint,
    AssistantPeriod,
    AssistantChart,
    AssistantOption,
    AssistantClarification,
    AssistantSource,
    AssistantDegradation,
    AssistantLedgerAnalysis,
    AssistantMessage,
    AssistantReply,
    AssistantHistoryEntry,
    AssistantHistoryPage,
    AssistantHistoryResume,
    AssistantHistoryThread,
    AssistantHistoryList,
    TransactionKeywordSearch,
)
for _model in _MODELS:
    _model.model_rebuild()
