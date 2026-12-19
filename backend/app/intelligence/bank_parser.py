"""多银行借记卡流水自适应解析器（CSV / XLSX / 加密 PDF）。

内置 5 套模板识别与解析：
1. 平安银行（pingan）：单列正负金额（交易金额）、交易日期/时间、账户余额、摘要/附言/交易地点
2. 建设银行（ccb）：双列借贷（支取金额 / 存入金额）、交易日期/时间、对方户名、摘要
3. 招商银行（cmb）：记账日期/交易日期、支出/收入双列或单列交易金额、交易摘要、对手信息
4. 工商银行（icbc）：交易日期/时间、借方/贷方发生额或发生额、对方户名、摘要
5. 通用银行模板（generic_bank）：兜底任意含「日期 + 金额 + 摘要/对手」的标准表格

PDF 安全纪律：
- 加密 PDF 仅在上传请求的内存中一次性解密为明文 PDF 字节（再由平台 AES-GCM 加密存入 encrypted_original）；
- 用户的 PDF 打开密码（通常为身份证后 6 位）绝不写日志、绝不落盘、绝不入库。
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from ..contracts import (
    Category,
    ClassificationSource,
    ErrorDetails,
    FieldError,
    FlowType,
    Issue,
    ParseResult,
    TransactionDraft,
)
from ..errors import ApiError
from .base import (
    INVALID_FILE,
    ISSUE_AMOUNT_MISSING,
    ISSUE_DUPLICATE_SUSPECTED,
    ISSUE_FLOW_TYPE_UNKNOWN,
    ISSUE_INVALID_TIME,
    ISSUE_ROWS_SKIPPED,
    ISSUE_TIME_MISSING,
    UNSUPPORTED_TEMPLATE,
    IntelligenceFailure,
)
from .tables import Table, index_of

logger = logging.getLogger("app.intelligence.bank_parser")

CST = timezone(timedelta(hours=8))

_MAX_HEADER_SCAN = 45

# 各银行表头候选列定义（支持单列正负金额 + 双列借贷金额）
_BANK_TEMPLATES: tuple[dict[str, object], ...] = (
    {
        "code": "pingan",
        "label": "平安银行",
        "banner_hints": ("平安银行", "平安口袋", "PING AN BANK"),
        "date_cols": ("交易时间", "交易日期", "记账日期", "日期"),
        "time_cols": ("交易时间", "时间"),
        "signed_amount_cols": ("交易金额", "交易金额(元)", "发生额", "金额", "金额(元)"),
        "debit_cols": ("支出金额", "支取金额", "借方发生额", "支出"),
        "credit_cols": ("收入金额", "存入金额", "贷方发生额", "收入"),
        "flow_cols": ("收/支", "借贷标志", "收支方向", "收支", "转入/转出", "交易类型"),
        "merchant_cols": ("对方户名", "交易对方", "对手户名", "收款方", "付款方"),
        "summary_cols": ("摘要", "交易说明", "交易摘要", "业务摘要"),
        "note_cols": ("备注", "附言", "交易地点", "交易网点", "交易渠道"),
        "order_cols": ("交易流水号", "流水号", "凭证号", "交易序号", "订单号"),
        "balance_cols": ("账户余额", "余额", "活期余额"),
    },
    {
        "code": "ccb",
        "label": "建设银行",
        "banner_hints": ("建设银行", "中国建设银行", "CCB"),
        "date_cols": ("交易日期", "记账日期", "日期"),
        "time_cols": ("交易时间", "时间"),
        "signed_amount_cols": ("交易金额", "发生额", "金额", "金额(元)"),
        "debit_cols": ("支取金额", "支出金额", "支出", "借方发生额"),
        "credit_cols": ("存入金额", "收入金额", "收入", "贷方发生额"),
        "flow_cols": ("收/支", "借贷标志", "收支"),
        "merchant_cols": ("对方户名", "交易对方", "对方账户名称"),
        "summary_cols": ("摘要", "交易类型", "交易摘要"),
        "note_cols": ("备注", "附言", "交易地点", "网点名称", "交易渠道"),
        "order_cols": ("交易流水号", "流水号", "记账流水号"),
        "balance_cols": ("账户余额", "余额"),
    },
    {
        "code": "cmb",
        "label": "招商银行",
        "banner_hints": ("招商银行", "CMB", "一卡通"),
        "date_cols": ("记账日期", "交易日期", "日期"),
        "time_cols": ("交易时间", "时间"),
        "signed_amount_cols": ("交易金额", "交易金额(元)", "金额", "金额(元)"),
        "debit_cols": ("支出金额", "支出金额(借)", "支出", "借方金额"),
        "credit_cols": ("收入金额", "收入金额(贷)", "收入", "贷方金额"),
        "flow_cols": ("收/支", "借贷", "收支"),
        "merchant_cols": ("对手信息", "对方户名", "交易对方", "交易对手"),
        "summary_cols": ("交易摘要", "摘要", "用途"),
        "note_cols": ("附言", "备注", "交易备注", "交易地点", "联机余额"),
        "order_cols": ("交易流水号", "流水号", "参考号"),
        "balance_cols": ("联机余额", "账户余额", "余额"),
    },
    {
        "code": "icbc",
        "label": "工商银行",
        "banner_hints": ("工商银行", "中国工商银行", "ICBC"),
        "date_cols": ("交易日期", "记账日期", "日期"),
        "time_cols": ("交易时间", "时间"),
        "signed_amount_cols": ("发生额", "交易金额", "记账金额", "金额", "金额(元)"),
        "debit_cols": ("支出金额", "记账金额(支出)", "借方发生额", "支出"),
        "credit_cols": ("收入金额", "记账金额(收入)", "贷方发生额", "收入"),
        "flow_cols": ("收/支", "借贷标志", "收支"),
        "merchant_cols": ("对方户名", "交易对方", "对方单位"),
        "summary_cols": ("摘要", "交易摘要", "交易场所"),
        "note_cols": ("附言", "备注", "交易渠道", "网点名称"),
        "order_cols": ("交易流水号", "流水号", "凭证号"),
        "balance_cols": ("余额", "账户余额"),
    },
    {
        "code": "credit_card",
        "label": "信用卡账单模板",
        "banner_hints": ("信用卡", "信用卡账单", "本期账单", "消费明细", "CREDIT CARD"),
        "invert_signed_amount": True,
        "date_cols": ("交易日", "交易日期", "记账日", "记账日期", "日期"),
        "time_cols": ("交易时间", "时间"),
        "signed_amount_cols": (
            "人民币金额",
            "记账金额",
            "入账金额",
            "交易金额",
            "交易金额(元)",
            "金额",
            "金额(元)",
        ),
        "debit_cols": ("消费金额", "支出金额", "借方金额"),
        "credit_cols": ("还款金额", "退款金额", "贷方金额"),
        "flow_cols": ("收/支", "借贷标志", "交易类型"),
        "merchant_cols": ("交易摘要", "商户名称", "交易商户", "交易描述", "对方户名"),
        "summary_cols": ("交易摘要", "摘要", "消费地点", "交易地点", "交易描述"),
        "note_cols": ("卡号末四位", "卡末四位", "交易地", "备注", "币种"),
        "order_cols": ("交易流水号", "流水号", "参考号"),
        "balance_cols": ("可用额度", "余额"),
    },
    {
        "code": "generic_bank",
        "label": "通用银行模板",
        "banner_hints": (),
        "date_cols": ("交易日期", "交易时间", "记账日期", "日期"),
        "time_cols": ("交易时间", "时间"),
        "signed_amount_cols": ("交易金额", "交易金额(元)", "发生额", "金额", "金额(元)"),
        "debit_cols": ("支出金额", "支取金额", "支出", "借方发生额", "借方金额"),
        "credit_cols": ("收入金额", "存入金额", "收入", "贷方发生额", "贷方金额"),
        "flow_cols": ("收/支", "收支", "收支方向", "借贷标志", "方向"),
        "merchant_cols": ("对方户名", "交易对方", "商户", "商户名称", "对手信息"),
        "summary_cols": ("摘要", "交易摘要", "交易说明", "商品说明", "用途"),
        "note_cols": ("备注", "附言", "交易地点", "渠道"),
        "order_cols": ("交易流水号", "流水号", "交易号", "订单号"),
        "balance_cols": ("账户余额", "余额"),
    },
)

_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y.%m.%d %H:%M:%S",
    "%Y.%m.%d %H:%M",
    "%Y%m%d %H:%M:%S",
    "%Y%m%d %H:%M",
    "%Y%m%d%H%M%S",
)

_DATE_ONLY_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y%m%d",
)

_SKIP_ROW_MARKERS = (
    "合计",
    "总计",
    "小计",
    "本页小计",
    "以上记录",
    "交易明细清单",
    "打印日期",
    "第 ",
)

_REPAYMENT_HINTS = ("信用卡还款", "自动还款", "还信用卡", "花呗还款", "白条还款")
_TRANSFER_HINTS = ("本人互转", "零钱通", "余额宝", "朝朝宝", "活期互转", "转入理财", "理财赎回")
_REFUND_HINTS = ("退款", "退回", "冲正", "退货")

_TEXT_ROW_DATE_RE = re.compile(
    r"^\s*(20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?|20\d{6})\s+(.+)$"
)
_TEXT_AMOUNT_RE = re.compile(r"([+-]?[0-9][0-9,]*\.[0-9]{2})")


# ---------------------------------------------------------------- PDF 内存解密与表格提取


def _pdf_error(code: str, message: str) -> ApiError:
    return ApiError(
        code,
        422,
        message,
        ErrorDetails(
            fields=[FieldError(field="file_password", row_id=None, code=code, message=message)]
        ),
    )


def decrypt_pdf_in_memory(data: bytes, password: str | None = None) -> bytes:
    """校验 PDF 并对加密 PDF 在内存中一次性解密，返回明文 PDF 字节。

    不记录、不持久化 password。
    """
    if not data.startswith(b"%PDF-"):
        raise ApiError(
            "UNSUPPORTED_MEDIA_TYPE",
            415,
            "文件内容不是有效的 PDF 文档，请上传银行原样导出的 PDF 流水",
        )

    cleaned_pwd = (password or "").strip()

    # 优先尝试 pypdf（纯 Python 且支持写出解密后标准 PDF）
    try:
        from pypdf import PdfReader, PdfWriter  # noqa: PLC0415

        reader = PdfReader(io.BytesIO(data))
        if not reader.is_encrypted:
            return data
        if not cleaned_pwd:
            raise _pdf_error(
                "PDF_PASSWORD_REQUIRED",
                "该 PDF 银行流水已加密，请输入打开密码（通常为身份证后 6 位）",
            )
        status = reader.decrypt(cleaned_pwd)
        if not status:
            raise _pdf_error(
                "PDF_PASSWORD_INVALID",
                "PDF 打开密码不正确，请核对后重试",
            )
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except ApiError:
        raise
    except Exception as pypdf_exc:
        # 兜底尝试 PyMuPDF (fitz)，处理部分银行特殊加密字典
        try:
            import fitz  # noqa: PLC0415

            doc = fitz.open(stream=data, filetype="pdf")
            try:
                if doc.needs_pass:
                    if not cleaned_pwd:
                        raise _pdf_error(
                            "PDF_PASSWORD_REQUIRED",
                            "该 PDF 银行流水已加密，请输入打开密码（通常为身份证后 6 位）",
                        )
                    if not doc.authenticate(cleaned_pwd):
                        raise _pdf_error(
                            "PDF_PASSWORD_INVALID",
                            "PDF 打开密码不正确，请核对后重试",
                        )
                return doc.tobytes(deflate=True)
            finally:
                doc.close()
        except ApiError:
            raise
        except Exception as fitz_exc:
            logger.warning("PDF 解析/解密失败: pypdf=%s fitz=%s", pypdf_exc, fitz_exc)
            raise ApiError(
                "INVALID_FILE",
                422,
                "PDF 文件无法打开或已损坏，请重新导出后上传",
            ) from fitz_exc


def _clean_cell(val: object) -> str:
    if val is None:
        return ""
    return " ".join(str(val).replace("\r", " ").replace("\n", " ").split()).strip()


def extract_pdf_table_rows(data: bytes) -> list[list[str]]:
    """从已解密 PDF 中提取二维表格行（优先 pdfplumber，其次 fitz 表格与行文本兜底）。"""
    rows: list[list[str]] = []
    banner_lines: list[str] = []

    try:
        import pdfplumber  # noqa: PLC0415

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page_idx, page in enumerate(pdf.pages):
                if page_idx == 0:
                    top_text = page.extract_text() or ""
                    for ln in top_text.splitlines()[:12]:
                        cleaned_ln = ln.strip()
                        if cleaned_ln:
                            banner_lines.append(cleaned_ln)

                tables = page.extract_tables() or []
                if not tables:
                    # 尝试按文本对齐方式提取无边框表格（常见于平安/招行 PDF）
                    tables = (
                        page.extract_tables(
                            {
                                "vertical_strategy": "text",
                                "horizontal_strategy": "text",
                            }
                        )
                        or []
                    )
                for table in tables:
                    for raw_row in table:
                        if not raw_row:
                            continue
                        cleaned_row = [_clean_cell(c) for c in raw_row]
                        if any(cleaned_row):
                            rows.append(cleaned_row)
    except Exception as exc:
        logger.warning("pdfplumber 提取 PDF 表格异常，尝试 PyMuPDF 兜底: %s", exc)

    if len(rows) < 2:
        try:
            import fitz  # noqa: PLC0415

            doc = fitz.open(stream=data, filetype="pdf")
            try:
                text_lines: list[str] = []
                for page_idx, page in enumerate(doc):
                    if page_idx == 0 and not banner_lines:
                        for ln in (page.get_text("text") or "").splitlines()[:12]:
                            if ln.strip():
                                banner_lines.append(ln.strip())
                    finder = getattr(page, "find_tables", None)
                    if callable(finder):
                        found = finder()
                        for tbl in getattr(found, "tables", []):
                            for raw_row in tbl.extract() or []:
                                cleaned_row = [_clean_cell(c) for c in raw_row]
                                if any(cleaned_row):
                                    rows.append(cleaned_row)
                    text_lines.extend((page.get_text("text") or "").splitlines())

                if len(rows) < 2:
                    rows.extend(_parse_borderless_pdf_lines(text_lines))
            finally:
                doc.close()
        except Exception as exc:
            logger.warning("PyMuPDF 提取 PDF 失败: %s", exc)

    if not rows:
        raise IntelligenceFailure(
            UNSUPPORTED_TEMPLATE,
            "未能从该 PDF 中识别出结构化交易明细表，请确认是文字版银行电子流水（非扫描图片版）或改用 CSV/XLSX 导入",
        )

    # 将首页顶部银行标题信息前置为元信息行，便于自动识别所属银行
    meta_rows = [[ln] for ln in banner_lines[:6]]
    return meta_rows + rows


def _parse_borderless_pdf_lines(lines: list[str]) -> list[list[str]]:
    """无边框纯文本银行流水 PDF 的正则行提取兜底（日期 + 摘要/对手 + 金额 + 余额）。"""
    extracted: list[list[str]] = []
    for line in lines:
        m = _TEXT_ROW_DATE_RE.match(line)
        if not m:
            continue
        date_part, rest = m.group(1), m.group(2)
        amounts = _TEXT_AMOUNT_RE.findall(rest)
        if not amounts:
            continue
        amount_str = amounts[0]
        balance_str = amounts[1] if len(amounts) >= 2 else ""
        desc = _TEXT_AMOUNT_RE.sub("", rest).strip()
        desc = " ".join(desc.split())
        if not extracted:
            extracted.append(["交易日期", "交易金额", "摘要", "账户余额"])
        extracted.append([date_part, amount_str, desc or "银行交易", balance_str])
    return extracted


# ---------------------------------------------------------------- 金额 / 时间 / 表头解析


def _parse_signed_fen(raw: str) -> int | None:
    text = (raw or "").strip()
    if not text or text in {"-", "--", "/"}:
        return None
    for noise in ("¥", "￥", ",", " ", "元", "CNY", "RMB", "人民币"):
        text = text.replace(noise, "")
    if not text:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    return int((dec * 100).to_integral_value(rounding="ROUND_HALF_UP"))


def parse_bank_datetime(
    date_raw: str, time_raw: str = ""
) -> tuple[datetime | None, str]:
    """解析银行交易日期/时间，同时返回时间精度：'datetime' 或 'date'。"""
    d_text = (date_raw or "").strip()
    t_text = (time_raw or "").strip()
    if not d_text:
        return None, "date"

    # 若日期与时间分在两列，先尝试合并
    candidates: list[tuple[str, str]] = []
    if t_text and t_text != d_text and ":" in t_text and ":" not in d_text:
        candidates.append((f"{d_text} {t_text}", "datetime"))
    candidates.append((d_text, "datetime" if ":" in d_text or len(d_text) == 14 else "date"))

    for text, kind in candidates:
        fmts = _DATETIME_FORMATS if kind == "datetime" else _DATE_ONLY_FORMATS
        for fmt in fmts:
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=CST), kind
            except ValueError:
                continue
        if kind == "datetime":
            # 合并失败时退回仅日期
            for fmt in _DATE_ONLY_FORMATS:
                try:
                    return datetime.strptime(d_text, fmt).replace(tzinfo=CST), "date"
                except ValueError:
                    continue
    return None, "date"


@dataclass(frozen=True)
class _BankMatch:
    template: dict[str, object]
    table: Table


def _score_header_row(row: list[str], template: dict[str, object]) -> bool:
    date_idx = index_of(row, *template["date_cols"])  # type: ignore[arg-type]
    if date_idx is None:
        return False
    signed_idx = index_of(row, *template["signed_amount_cols"])  # type: ignore[arg-type]
    debit_idx = index_of(row, *template["debit_cols"])  # type: ignore[arg-type]
    credit_idx = index_of(row, *template["credit_cols"])  # type: ignore[arg-type]
    return signed_idx is not None or (debit_idx is not None and credit_idx is not None)


def _locate_bank_table(rows: list[list[str]]) -> _BankMatch:
    banner_text = "\n".join(" ".join(r) for r in rows[:12]).upper()

    # 按横幅提示排优先级（命中平安/建行/招行/工行优先，未命中仍逐套扫描直至通用模板）
    ordered = sorted(
        _BANK_TEMPLATES,
        key=lambda tpl: 0
        if any(hint.upper() in banner_text for hint in tpl["banner_hints"])  # type: ignore[attr-defined]
        else 1,
    )

    for tpl in ordered:
        for idx, row in enumerate(rows[:_MAX_HEADER_SCAN]):
            if sum(1 for c in row if c.strip()) < 3:
                continue
            if _score_header_row(row, tpl):
                body = [
                    r
                    for r in rows[idx + 1 :]
                    if sum(1 for c in r if c.strip()) >= 2
                ]
                return _BankMatch(
                    template=tpl,
                    table=Table(header=row, rows=body, header_line=idx + 1),
                )

    raise IntelligenceFailure(
        UNSUPPORTED_TEMPLATE,
        "无法识别该银行卡账单模板，请上传平安/建行/招行/工行原样导出的明细，或使用「归账通用银行卡模板」",
    )


def _cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def _clean_order_id(raw: str) -> str:
    val = (raw or "").strip()
    if val.endswith(".0") and val[:-2].isdigit():
        return val[:-2]
    return val


def _is_repeated_header_or_footer(row: list[str], header: list[str]) -> bool:
    joined = "".join(row)
    if any(marker in joined for marker in _SKIP_ROW_MARKERS):
        return True
    # PDF 跨页重复表头
    if len(row) >= 3 and row[:3] == header[:3]:
        return True
    return False


def _infer_bank_flow_and_amount(
    row: list[str],
    *,
    signed_idx: int | None,
    debit_idx: int | None,
    credit_idx: int | None,
    flow_idx: int | None,
    invert_signed_amount: bool = False,
) -> tuple[int | None, FlowType | None]:
    # 1) 优先双列借贷（建行/招行/工行）
    if debit_idx is not None and credit_idx is not None:
        debit_fen = _parse_signed_fen(_cell(row, debit_idx))
        credit_fen = _parse_signed_fen(_cell(row, credit_idx))
        if debit_fen is not None and abs(debit_fen) > 0:
            return abs(debit_fen), FlowType.expense
        if credit_fen is not None and abs(credit_fen) > 0:
            return abs(credit_fen), FlowType.income
        if (debit_fen == 0 or credit_fen == 0) and signed_idx is None:
            return 0, None

    # 2) 单列正负金额（平安银行/通用模板/部分网银）
    if signed_idx is not None:
        raw_val = _cell(row, signed_idx)
        signed_fen = _parse_signed_fen(raw_val)
        if signed_fen is None:
            return None, None
        if signed_fen == 0:
            return 0, None

        flow_text = _cell(row, flow_idx)
        if flow_text in ("支出", "支", "借", "借方", "转出", "扣款"):
            return abs(signed_fen), FlowType.expense
        if flow_text in ("收入", "收", "贷", "贷方", "转入", "入账"):
            return abs(signed_fen), FlowType.income
        if flow_text in ("不计收支", "转账", "互转", "中性交易"):
            return abs(signed_fen), FlowType.transfer
        if flow_text in ("还款", "信用卡还款"):
            return abs(signed_fen), FlowType.repayment
        if flow_text in ("退款",):
            return abs(signed_fen), FlowType.refund

        if signed_fen < 0:
            if invert_signed_amount:
                return abs(signed_fen), FlowType.income
            return abs(signed_fen), FlowType.expense
        if signed_fen > 0:
            if invert_signed_amount:
                return signed_fen, FlowType.expense
            # 明确带 "+" 或无收支列时，正数记为收入
            return signed_fen, FlowType.income

    return None, None


def _refine_flow_type(flow_type: FlowType | None, text: str) -> FlowType | None:
    if flow_type is None:
        return None
    if flow_type == FlowType.income and any(kw in text for kw in _REFUND_HINTS):
        return FlowType.refund
    if any(kw in text for kw in _REPAYMENT_HINTS):
        return FlowType.repayment
    if any(kw in text for kw in _TRANSFER_HINTS):
        return FlowType.transfer
    return flow_type


def parse_bank_rows(rows: list[list[str]]) -> ParseResult:
    """将二维表（来自 CSV/XLSX/PDF）按多银行适配器转为标准 ParseResult。"""
    match = _locate_bank_table(rows)
    tpl = match.template
    table = match.table
    header = table.header

    date_idx = index_of(header, *tpl["date_cols"])  # type: ignore[arg-type]
    time_idx = index_of(header, *tpl["time_cols"])  # type: ignore[arg-type]
    if time_idx == date_idx:
        time_idx = None
    signed_idx = index_of(header, *tpl["signed_amount_cols"])  # type: ignore[arg-type]
    debit_idx = index_of(header, *tpl["debit_cols"])  # type: ignore[arg-type]
    credit_idx = index_of(header, *tpl["credit_cols"])  # type: ignore[arg-type]
    flow_idx = index_of(header, *tpl["flow_cols"])  # type: ignore[arg-type]
    merchant_idx = index_of(header, *tpl["merchant_cols"])  # type: ignore[arg-type]
    payer_idx = index_of(header, "付款方姓名") if tpl["code"] == "pingan" else None
    payee_idx = index_of(header, "收款方姓名") if tpl["code"] == "pingan" else None
    summary_idx = index_of(header, *tpl["summary_cols"])  # type: ignore[arg-type]
    note_idx = index_of(header, *tpl["note_cols"])  # type: ignore[arg-type]
    order_idx = index_of(header, *tpl["order_cols"])  # type: ignore[arg-type]
    balance_idx = index_of(header, *tpl["balance_cols"])  # type: ignore[arg-type]

    drafts: list[TransactionDraft] = []
    issues: list[Issue] = []
    seen_orders: set[str] = set()
    skipped_count = 0

    for offset, row in enumerate(table.rows):
        line_no = table.header_line + offset + 1
        if _is_repeated_header_or_footer(row, header):
            skipped_count += 1
            continue

        amount_fen, flow_type = _infer_bank_flow_and_amount(
            row,
            signed_idx=signed_idx,
            debit_idx=debit_idx,
            credit_idx=credit_idx,
            flow_idx=flow_idx,
            invert_signed_amount=bool(tpl.get("invert_signed_amount")),
        )
        if amount_fen == 0:
            skipped_count += 1
            continue
        if amount_fen is None:
            issues.append(
                Issue(
                    row_id=None,
                    field="amount_fen",
                    code=ISSUE_AMOUNT_MISSING,
                    message=f"第 {line_no} 行金额为空或无法解析，未生成草稿",
                )
            )
            continue

        order_id = _clean_order_id(_cell(row, order_idx))
        if order_id:
            digest = hashlib.sha1(f"bank:{tpl['code']}:{order_id}".encode("utf-8")).hexdigest()
            row_id = f"row_{digest[:12]}"
        else:
            row_id = f"row_line{line_no:04d}"

        date_raw = _cell(row, date_idx)
        time_raw = _cell(row, time_idx)
        occurred_at, time_precision = parse_bank_datetime(date_raw, time_raw)

        row_issues: list[Issue] = []
        if occurred_at is None:
            code = ISSUE_TIME_MISSING if not date_raw else ISSUE_INVALID_TIME
            row_issues.append(
                Issue(
                    row_id=row_id,
                    field="occurred_at",
                    code=code,
                    message=f"交易日期无法解析：{date_raw or '空'}",
                )
            )

        merchant_raw = _cell(row, merchant_idx)
        if not merchant_raw:
            if flow_type == FlowType.income:
                merchant_raw = _cell(row, payer_idx)
            elif flow_type == FlowType.expense:
                merchant_raw = _cell(row, payee_idx)
        summary_raw = _cell(row, summary_idx)
        note_raw = _cell(row, note_idx)
        balance_raw = _cell(row, balance_idx)

        merchant = merchant_raw or summary_raw or note_raw or f"{tpl['label']}交易"
        desc_parts = [p for p in (summary_raw, note_raw) if p and p != merchant]
        if balance_raw:
            desc_parts.append(f"余额 {balance_raw}")
        description = " · ".join(desc_parts) or summary_raw or str(tpl["label"])

        flow_type = _refine_flow_type(flow_type, f"{merchant} {description}")
        if flow_type is None:
            row_issues.append(
                Issue(
                    row_id=row_id,
                    field="flow_type",
                    code=ISSUE_FLOW_TYPE_UNKNOWN,
                    message="无法判断银行流水借贷方向，请手工核对",
                )
            )

        duplicate_status = "unique"
        if order_id:
            sig = f"{order_id}:{flow_type.value if flow_type else ''}"
            if sig in seen_orders:
                duplicate_status = "suspected"
                row_issues.append(
                    Issue(
                        row_id=row_id,
                        field="source_transaction_id",
                        code=ISSUE_DUPLICATE_SUSPECTED,
                        message="同一份账单中出现相同银行流水号，请核对是否重复",
                    )
                )
            else:
                seen_orders.add(sig)

        drafts.append(
            TransactionDraft(
                row_id=row_id,
                source_transaction_id=order_id or None,
                occurred_at=occurred_at,
                amount_fen=amount_fen,
                currency="CNY",
                flow_type=flow_type,
                merchant=merchant[:500],
                description=description[:2000],
                category=Category.pending,
                classification_source=ClassificationSource.pending,
                classification_reason="",
                duplicate_status=duplicate_status,  # type: ignore[arg-type]
                issues=row_issues,
                time_precision=time_precision,  # type: ignore[arg-type]
            )
        )
        issues.extend(row_issues)

    if skipped_count:
        issues.append(
            Issue(
                row_id=None,
                field=None,
                code=ISSUE_ROWS_SKIPPED,
                message=f"已跳过 {skipped_count} 条汇总/表头/零金额行",
            )
        )

    return ParseResult(rows=drafts, issues=issues)
