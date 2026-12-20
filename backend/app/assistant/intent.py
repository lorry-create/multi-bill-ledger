"""Conservative, local interpretation of the MVP's supported questions."""

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone

from ..contracts import Category, Source

CATEGORY_NAMES = dict(dining="餐饮", transport="交通", shopping="购物", salary="工资", housing="居住",
                      entertainment="娱乐", health="医疗", education="教育", other="其他", pending="待分类")
SOURCES = dict(wechat="微信", alipay="支付宝", bank="平安银行")
_MONTH = re.compile(r"(?:(?<!\d)(?P<iso_y>\d{4})\s*[-/]\s*(?P<iso_m>\d{1,2})(?![\d-])\s*月?|"
                    r"(?<!\d)(?:(?P<y>\d{4})\s*年\s*)?(?P<m>\d{1,2})(?!\d)\s*月份?)")
_REL_MONTHS = re.compile(r"(?P<before>过去|最近|前|近|上)\s*(?P<n>[0-9一二两三四五六七八九十]+)\s*"
                         r"(?:个\s*)?(?P<complete>完整(?:的)?\s*|自然\s*)?月份?")
_RANGE = re.compile(r"\s*(?:到|至|[-~～—–])\s*")
_SPEND_ADVICE = re.compile(r"怎么(?:样)?(?:控制|减少|降低|管理).{0,8}(?:消费|开支|支出)|"
                           r"(?:消费|开支|支出).{0,8}(?:怎么(?:样)?(?:控制|减少|降低|管理)|控制不住)|"
                           r"如何(?:控制|减少|降低|管理).{0,8}(?:消费|开支|支出)|"
                           r"(?:花钱|开销|花得).{0,6}(?:太多|有点多|太快|有点快)|"
                           r"花钱(?:大手大脚|没有节制)|总是超支|(?:控制|降低|减少)日常.{0,6}(?:消费|开支)|"
                           r"(?:日常)?(?:消费|控支).{0,6}(?:建议|方法)")
_PUBLIC_ADVICE = (
    ("emergency_fund", re.compile(r"应急金|应急储蓄|应急资金|备用金")),
    ("budgeting", re.compile(r"(?:做|制定|设置?|规划|安排|分配|设定).{0,8}预算|预算.{0,8}(?:怎么|如何|建议|方法)|"
                             r"怎么.{0,7}(?:安排|分配).{0,4}(?:生活费|开支)")),
    ("saving", re.compile(r"(?:怎么|如何|想|开始|学会|教我).{0,8}(?:省钱|攒钱|存钱|储蓄)|"
                          r"(?:省钱|攒钱|存钱|储蓄).{0,8}(?:建议|办法|技巧|方法|怎么)|月光")),
    ("spending_habits", _SPEND_ADVICE),
)
_BILL_FLOW = re.compile(r"^(?:请|帮我|我想|我该|能不能|麻烦|想请你|我可以|请你|先|那个|嗯|[，,\s])*"
                        r"(?:(?P<organize>处理|整理|管理|弄(?:一)?下|管(?:一)?下|搞(?:一)?下)(?:一?下)?"
                        r"(?:我(?:的)?|这些|一下|一下我的|\s)*账单|(?:我的|个人)?账单(?:.{0,2}(?:怎么办|怎么弄|怎么处理))?)$")
_PRIVATE_DELIMITER = re.compile(r"\d|[¥￥]|本月|上月|这个月|上个月|近[一二两三]个月|卡号|尾号|支付宝|微信|平安银行|"
                                r"流水|订单|明细|商户|余额|月薪|工资|收入|(?:花了|赚了|还剩|欠了)")
_CAPABILITIES = re.compile(r"你(?:都)?能(?:为我)?做什么|你有哪些功能|怎么使用助手", re.I)
_METRICS = (("净支出", "net_expense"), ("退款", "refund"), ("差额", "balance"),
            ("原始支出", "gross_expense"), ("毛支出", "gross_expense"),
            ("收入", "income"), ("进账", "income"), ("入账金额", "income"), ("收款", "income"))
_RULE = re.compile(r"(?:把|将|以后(?:把)?|从今以后(?:把)?)\s*(?P<merchant>.+?)\s*(?:设成|设置为|设为|归入|都归为|归为|记在|记作)\s*(?P<category>.+)")
_HELP = re.compile(r"为什么|什么意思|怎么算|如何|怎么(?:同步|导入|设置|对账)|使用方法|隐私|脱敏|离线")
_SYNC = re.compile(r"同步|导入|采集|导进来|(?:获取|拉取|拉一下|下载).{0,12}(?:流水|账单)|(?:流水|账单).{0,8}(?:拉取|拉一下|下载)")
_RANK_EXPLICIT = re.compile(r"(?:前|最(?:大|高|贵|多|小|低|少|便宜)(?:的)?)\s*([0-9一二两三四五六七八九十]+)\s*(?:笔|个|项|条)")
_RANK_PRE = re.compile(r"([0-9一二两三四五六七八九十]+)\s*(?:笔|个|项|条)\s*最(?:[大高贵多小低少]|便宜)")
_RANK = re.compile(r"最[大高贵多小低少]|最便宜|排行")
_LOW_RANK = re.compile(r"最[小低少]|最便宜|从小到大")
_HIGH_RANK = re.compile(r"最[大高贵多]|从大到小")
_IN_SCOPE_TERMS = re.compile(r"账单|账本|入账|待核对|交易流水|银行流水|支付流水|资金流水|流水明细|核账|"
                             r"净支出|毛支出|收支差额|对账|分类规则|未分类流水|(?:余额|卡号|账号)(?:多少|查询)|"
                             r"(?:信用卡|借记卡|银行卡|平安银行|微信支付|支付宝).{0,10}(?:消费|支出|流水|账|收支|退款|收入|账期)|"
                             r"(?:最大|最高|最多|最小|最低|最少|最便宜|排行|前.{0,4}[笔个项条]).{0,9}(?:消费|花销|花费|支出|付款|订单|收入|进账|退款|收款)|"
                             r"(?:消费|花销|花费|支出|付款|订单|收入|进账|退款|收款).{0,12}(?:最大|最高|最多|最小|最低|最少|最便宜|排行|前.{0,4}[笔个项条])|"
                             r"(?:本月|[上下][个]?月|这个月|过去|最近|第.{0,3}季|[0-9一二两三四五六七八九十]+\s*(?:个\s*)?月份?).{0,12}"
                             r"(?:消费|花销|开销|花费|花了|花多少|支出|付款|退款|交易|收入|收支|亏了|赚了)|"
                             r"(?:我(?:本人|的)?|咱(?:们|的)?|(?:这|那)(?:一)?笔).{0,9}"
                             r"(?:消费|花销|花费|花了|刷了|扣了|付了|转了|买了|支出|付款|退款|交易|订单|收入|账|税单)|"
                             r"(?:(?:看|查|找|给我|列出|说明).{0,10}(?:这笔|那笔|订单|交易记录|付款记录|明细))|"
                             r"(?:导入|拉取|同步|采集).{0,18}(?:微信|支付宝|平安|银行卡|账单|流水)|"
                             r"(?:微信|支付宝|平安|银行卡).{0,18}(?:导入|拉取|同步|采集)|"
                             r"(?:导入|同步|拉取|采集).{0,12}(?:本月|上月|当前月|今年|过去|最近|[0-9一二两三四五六七八九十]+个?月)|"
                             r"(?:餐饮|交通|购物|工资|娱乐|住房|医疗|教育).{0,7}(?:花了|花多少|账本|净支出|花销|支出是多少)|"
                             r"(?:本月|上月|这个月|上个月|[0-9一二两三四五六七八九十]+\s*(?:个\s*)?月).{0,8}"
                             r"(?:餐饮|交通|购物|工资|娱乐|住房|医疗|教育).{0,7}(?:占比|趋势|排行|比较|多少)")
# Clear directional language is necessary: "我给某人转" is outgoing, never this query.
_PARTY_INCOME = re.compile(
    r"^(?:(?:我想要|我想|我想请你|我要|我需要|麻烦|可以|请|帮我|能不能|查询一下|查询|查一下|查查|查|统计一下|统计|"
    r"看看|看一下|看|[\s，,:：]))*\s*(?P<party>[^\r\n，,。!?？；;:：]{2,80}?)\s*"
    r"(?:给|向|往)\s*(?:我的账户|我的银行卡|本人|我)\s*"
    r"(?P<verb>退款|打款|转账|汇款|转|打|汇|退|付|了)(?:过|入|了|给)?\s*"
    r"(?:一共|累计|共|总共)?\s*(?:多少(?:钱|元|金额)?|(?:的)?金额(?:是多少)?|合计多少)(?P<tail>[\s\S]{0,75})$"
)
_PARTY_PROVIDER = re.compile(r"(?:在|从)\s*(?P<platform>微信(?:支付)?|支付宝|平安银行)(?:的|里|上|账单中)?\s*")
_PARTY_ALL_TIME = re.compile(r"截至(?:今天|今日|现在|目前)|截至|到(?:现在|目前|今天|今日)(?:为止)?|目前为止|"
                             r"截至目前为止|至今|迄今|一直以来|全部(?:已导入)?账单|历史累计|累计|总共|一共")
_PARTY_PREFIX_PERIOD = re.compile(r"^(?P<period>(?:本月|上月|上个月|这个月|当前月|(?:[0-9]{4}年)?[0-9]{1,2}月份?))\s*")

_OUTGOING = re.compile(
    r"(?:给|向|往)(?P<dest>[^，,。!?？；;:\n]{1,85}?)\s*"
    r"(?:的)?(?:转过[账帐]|汇过款|打过款|转出过|付过款|转[账帐]过|转[账帐]|汇款|打款|(?:转|汇|打)(?:了)?(?=多少))"
    r"(?P<tail>[\s\S]{0,150})"
)
_OUT_GENERIC = re.compile(r"(?:有没有|是否|查|看看|核对).{0,32}(?:转过[账帐]|转[账帐]|汇过款|转出|打过款)")
_IN_GENERIC = re.compile(r"(?:查|看看|核对).{0,30}(?:转入|汇入|给我的转[账帐])")
_OUT_PERSONAL = re.compile(r"我|本人|这(?:个|位|家)|那(?:个|位|家)|(?:私|账)户|账单|账本|有没有|转过")
_PERSONAL_TRANSFER = re.compile(
    r"(?:我|本人).{0,48}(?:转[账帐]|汇款|打款|转入|转出)|"
    r"(?:转[账帐]|汇款|打款|转入|转出).{0,10}(?:给|到|向|自)(?:我|本人)|"
    r"(?:所有|历史|累计).{0,8}(?:转[账帐]|汇款|打款|转入|转出)"
)
_OUT_REFERENCE = re.compile(r"^(?:这|那)(?:个|位|家|笔)?(?:对方|账户|帐户|人|单位|公司|学校|商户)$|^对方$")
_OUT_RECIPIENT = re.compile(r"^(?:那|那么)?\s*(?:收款方|收款人|收款单位|收款商户|收款账户)(?:名称)?\s*(?:就是|是|为|[:：])\s*(?P<name>.+)$")
_OUT_SWAP = re.compile(r"^(?:那(?:么)?\s*)?(?:我)?(?:给|向|往)\s*(?P<name>[^，,。!?？；;:\n]+?)\s*(?:的)?(?:呢|怎么样)$")
_IN_PAYER = re.compile(r"^(?:那|那么)?\s*(?:付款方|付款人|汇款方|转入方)(?:名称)?\s*(?:就是|是|为|[:：])\s*(?P<name>.+)$")
_IN_RELATIVE = re.compile(r"^(?:那(?:么)?\s*)?(?:它|他|她|对方)?给我(?:转(?:账|了)?|打款|汇款|了)?(?:的)?(?:呢|有多少|是多少|多少(?:钱)?)$")
_PARTY_SWITCH = re.compile(r"^(?:那(?:么)?|改查|换成|只看)?\s*(?P<flow>收入|进账|转入|收款|转出|汇出)(?:的)?(?:呢|是多少)?$")
_PARTY_KINDS = {"counterparty_income", "outgoing_to_party"}
_OUT_NAME = re.compile(r"[\w\u3400-\u9fff()（）· .&-]{1,70}")
_OUT_NOT_NAME = re.compile(r"^(?:什么|谁|哪个|哪些|能不能|我想|帮我|请解释)|为什么|是什么|如何|怎么|多少|可以|请问|有没有|转[账帐]|汇款|查[询看]|"
                           r"(?:不查|不用查|算了|好的?|你好|谢谢|继续|取消|换一个)$")
_OUT_REANALYZE = re.compile(r"^(?:请|帮我|再|那|继续|详细|能不能|请你|\s)*(?:解读|分析|解释)"
                           r"(?:一下)?(?:刚才|刚刚|上面|之前|上一条|这笔|这次|这条|这个|该|上述)"
                           r"(?:查到的|查询的|的)?(?:查账结果|查询结果|账单(?:查询)?结果|转账(?:记录)?|账单|流水|收款|交易|结果)?(?:吧|呢)?$")
_PARTY_DETAILS = re.compile(r"^(?:那|再|请|帮我|具体|详细|分别|逐笔|\s)*(?:列(?:出)?(?:每笔|明细|一下)?|是哪几笔|有哪几笔|是多少|各是多少钱|每笔多少钱|看一下明细)(?:呢|吧)?$")
_DAY = re.compile(r"(?<!\d)(?:(?P<iso>\d{4}[-/]\d{1,2}[-/]\d{1,2})|"
                  r"(?:(?P<year>\d{4})年)?(?P<month>\d{1,2})月(?P<day>\d{1,2})[日号]|"
                  r"(?P<relative>昨天|昨日|今天|今日|前天))(?!\d)")
_DAY_LEDGER = re.compile(r"消费|开销|花费|花了|花多少钱|花多少|支出|退款|收入|进账|收款|流水|账单|交易|明细|付款")

_PRIVATE_MARKERS = re.compile(r"身份证|护照号|手机号|联系电话|收货地址|详细地址|姓名为|我叫|住址|(?:银行卡|借记卡|信用卡)余额|"
                              r"密码|验证码|口令|密钥|卡号|尾号|账号|会话令牌|支付密码|账户余额|个人流水|"
                              r"订单号|交易号|付款单号|账单号|(?:\b(?:ord(?:er)?|txn|trx)[-_][a-z0-9_-]{3,}\b)|"
                              r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|"
                              r"(?:我|本人).{0,7}(?:月薪|底薪|工资条|客户姓名|家庭住址|收入是)|"
                              r"\b(?:my (?:account|order|receipt|bank|credit card|password|address)|I (?:paid|spent))\b|"
                              r"api[\s_-]*key|secret[_ -]?key|bearer\s+|token\s*[:=]|"
                              r"\bsk-[a-z0-9_-]{8,}|[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
                              r"(?<!\d)(?:\d[ -]?){7,}\d(?!\d)|"
                              r"(?:¥|￥|\$)\s*\d+|(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千万亿]+(?:点[零一二三四五六七八九]+)?)"
                              r"\s*(?:万元|千元|百元|元钱|元|块钱|块|美元|人民币)|"
                              r"(?:我|刚刚|刚才|昨天|前天|上周|最近).{0,16}(?:刷了|付了|扣了|赚了|转了|收了|付款了)",re.I)
_RECENT_DETAILS = re.compile(r"(?:昨天|昨日|今天|今日|前天|那天|上周|这笔|那笔|某笔|订单号|第\s*\d+\s*笔).{0,16}"
                              r"(?:花了|花多少|花费|开销|订单|交易|付款|消费|支出|退款|收入|哪笔)|"
                              r"(?:花了|花多少|花费|消费|交易|付款|退款).{0,10}(?:昨天|前天|昨日|那笔)|"
                              r"(?:查|查看|查询|找).{0,6}(?:这笔订单|那笔订单|订单号)")
_EXPLICIT_ACTION = re.compile(r"^(?:(?:请|帮我|我要|我想|帮忙|自动|先)\s*)*(?:导入|同步|拉取|采集)(?:一?下)?[。，,\s]*$")
_FOLLOW_ON = re.compile(r"^(?:(?:那|请|帮我|我想|继续|再|请你)\s*)*(?:帮忙)?(?:查|查询|查查|看|看看)(?:一?下)?$")
_APP_KNOWLEDGE = re.compile(r"归账|账单|账本|账户|账期|收支差额|净支出|毛支出|原始支出|退款|商户|分类规则|"
                            r"对账|记录(?:账目|流水)|(?:怎么|如何)(?:开|启|关|设)隐私")
_NEGATED = re.compile(r"不要|不用|取消|停止|别(?:同步|导入|设|帮)|不想")
_NUMBER = dict(zip("一二三四五六七八九十", range(1, 11))) | {"两": 2}


@dataclass(frozen=True)
class Intent:
    kind: str
    month: str = ""
    end_month: str = ""
    metric: str = "summary"
    category: str | None = None
    source: str | None = None
    compare: bool = False
    chart: str | None = None
    limit: int = 5
    merchant: str | None = None
    account_hint: str = ""
    invalid: bool = False
    alternative_period: tuple[str, str] | None = None
    public_hint: str | None = None
    ascending: bool = False
    counterparty: str | None = None
    counterparty_exact: bool = False
    cumulative: bool = False
    day: str | None = None


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).strip().rstrip("。！!?？")


def month_number(value: str) -> int:
    year, month = map(int, value.split("-"))
    return year * 12 + month - 1


def offset_month(value: str, offset: int) -> str:
    year, month = divmod(month_number(value) + offset, 12)
    return f"{year:04d}-{month + 1:02d}"


def previous_month(value: str) -> str:
    return offset_month(value, -1)


def valid_month(value: str, current: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value)) and "1000-01" <= value <= current


def span_months(start: str, end: str) -> list[str]:
    return [offset_month(start, i) for i in range(month_number(end) - month_number(start) + 1)]


def period(text: str, current: str, fallback: str) -> tuple[str, str, tuple[str, str] | None, bool]:
    relatives = list(_REL_MONTHS.finditer(text))
    dates = list(_MONTH.finditer(text))
    current_terms = ("本月", "这个月", "当前月")
    last_terms = ("上月", "上个月")
    if relatives:
        match = relatives[0]
        digits = match["n"]
        n = _NUMBER.get(digits, int(digits) if digits.isascii() and digits.isdecimal() else 0)
        if len(relatives) > 1 or dates or not 1 <= n <= 3:
            return fallback, fallback, None, True
        qualifier = text[:match.start()] + text[match.end():]
        # Evaluate exclusions before the inclusion substring “含本月”.
        disallow_current = re.search(r"(?:不含|不包括|不算|除去)\s*(?:本月|这个月|当前月)", qualifier)
        allow_current = not disallow_current and re.search(r"(?:含|包括|算上)\s*(?:本月|这个月|当前月)", qualifier)
        if (match["before"] in ("前", "上") or match["complete"] or disallow_current) and allow_current:
            return fallback, fallback, None, True
        exclusive = (offset_month(current, -n), previous_month(current))
        inclusive = (offset_month(current, 1-n), current)
        if allow_current:
            return *inclusive, None, not valid_month(inclusive[0], current)
        alternate = None if disallow_current or match["complete"] or match["before"] in ("前", "上") else inclusive
        return *exclusive, alternate, not valid_month(exclusive[0], current)
    if dates:
        if any(term in text for term in current_terms + last_terms):
            return fallback, fallback, None, True
        if len(dates) > 2 or (len(dates) == 2 and not _RANGE.fullmatch(text[dates[0].end():dates[1].start()])):
            return fallback, fallback, None, True
        values = []
        chosen_year = current[:4]
        for match in dates:
            chosen_year = match["iso_y"] or match["y"] or chosen_year
            values.append(f"{chosen_year}-{int(match['iso_m'] or match['m']):02}")
        first, last = values[0], values[-1]
        invalid = (not all(valid_month(value, current) for value in values) or
                   not 0 <= month_number(last) - month_number(first) <= 2)
        return first, last, None, invalid
    if any(term in text for term in current_terms) and any(term in text for term in last_terms):
        return fallback, fallback, None, True
    if any(term in text for term in current_terms):
        return current, current, None, False
    if any(term in text for term in last_terms):
        prev = previous_month(current)
        return prev, prev, None, not valid_month(prev, current)
    if re.search(r"年|月|周|季度|(?:近|前|过去)\s*\d+[天日]|[0-9]{4}[-/][0-9]+", text):
        return fallback, fallback, None, True
    return fallback, fallback, None, False


def _sources(text: str) -> list[str]:
    return [code for code, terms in (
        (Source.wechat.value, ("微信",)), (Source.alipay.value, ("支付宝",)),
        (Source.bank.value, ("平安", "银行卡", "借记卡")),
    ) if any(term in text for term in terms)]


def _category(text: str, exact: bool = False) -> str | None:
    aliases = CATEGORY_NAMES | {"dining": "餐饮"}
    cleaned = re.sub(r"^(?:类别|分类)\s*|\s*(?:分类规则|规则|类别|分类)$", "", text.strip(' 「」"“”'))
    if cleaned in Category._value2member_map_:
        return cleaned
    return next((key for key, label in aliases.items() if (label == cleaned if exact else label in cleaned)), None)


def uses_ledger(text: str) -> bool:
    return bool(_PERSONAL_TRANSFER.search(text) or _OUTGOING.search(text) or _OUT_RECIPIENT.fullmatch(text) or _OUT_SWAP.fullmatch(text) or
                _IN_PAYER.fullmatch(text) or _IN_RELATIVE.fullmatch(text) or _IN_GENERIC.search(text) or
                (_OUT_GENERIC.search(text) and _OUT_PERSONAL.search(text)) or
                (_DAY.search(text) and _DAY_LEDGER.search(text)) or _IN_SCOPE_TERMS.search(text) or _RECENT_DETAILS.search(text) or
                _EXPLICIT_ACTION.fullmatch(text) or _PARTY_INCOME.fullmatch(text))


def safe_general_question(text: str) -> bool:
    # Defence in depth at the provider boundary; nothing derived from previous messages is added.
    candidate = normalize(text)
    if not candidate or len(candidate) > 500:
        return False
    if _PRIVATE_MARKERS.search(candidate) or uses_ledger(candidate):
        return False
    if re.search(r"^\s*(?:用户|助手|system|assistant|user)\s*[:：]", candidate, re.M | re.I):
        return False
    rule = _RULE.search(candidate)
    return not (rule and (_category(rule["category"]) is not None or _sources(candidate)))


# Bare references are eligible for local handling only when the immediate lane was a ledger turn.
_LEDGER_ANAPHORA = re.compile(
    r"^(?:(?:那|那么|刚才|还是|然后|再)\s*)?(?:"
    r"(?:上月|上个月|本月|这个月|当前月)(?:呢|的数据)?|"
    r"(?:(?:最[大高贵多小低少]|最便宜)(?:的|那)?(?:[0-9一二两三四五六七八九十]+笔)?(?:呢|消费|支出)?|"
    r"从小到大(?:呢|排序)?|从大到小(?:呢|排序)?)|"
    r"(?:只看|仅看|只算|只查)(?:我(?:的)?|\s)*"
    r"(?:微信(?:支付)?|支付宝|平安(?:银行)?|银行卡|餐饮|交通|购物|工资|居住|娱乐|医疗|教育|其他)(?:的|呢|账单|流水|消费)?|"
    r"(?:刚才|之前|上面)(?:的)?(?:那|这)(?:(?:一)?条|个查询)(?:呢)?|"
    r"(?:它|这笔|那笔)(?:呢|多少钱|花了多少)?|多少钱|多少(?:钱)?|这条呢|那条呢)$"
)
_SYNC_ACTION_HINT = re.compile(r"同步|导入|开通|创建|确认|重跑|取消|重复执行|删|清除")


def ledger_reference(text: str) -> bool:
    v = normalize(text)
    return bool((_LEDGER_ANAPHORA.fullmatch(v) or _FOLLOW_ON.fullmatch(v)) and not _SYNC_ACTION_HINT.search(v))


_CORRECT_FLOW = re.compile(
    r"^(?:(?:不对|不是这个)[，,\s]*)?(?:我(?:刚才|之前)?(?:说|问|指|要看)的(?:是)?|"
    r"我(?:现在想|要|想)看|(?:改|换|只|仅)看|改成)\s*"
    r"(?P<flow>收入|进账|收款|退款|退回|支出|消费|花销)"
    r"(?:\s*(?:[，,]?(?:是不?是|不是|而非|不看|不是要看)[^。!?？]*|[，,\s]*(?:呢|的)?))?$"
)


def _correct_flow(text: str) -> str | None:
    if match := _CORRECT_FLOW.fullmatch(text):
        term = match["flow"]
        return ("income" if term in ("收入", "进账", "收款") else
                "refund" if term in ("退款", "退回") else "gross_expense")
    return None


def _query_followup(text: str, current: str, last: Intent) -> Intent:
    if re.search(r"它|这笔|那笔|^(?:多少|这条呢|那条呢)|多少钱|花了多少", text):
        return Intent("protected_detail")
    if _LOW_RANK.search(text) or _HIGH_RANK.search(text):
        if last.kind != "top":
            return Intent("clarify")
        rank = _RANK_EXPLICIT.search(text) or _RANK_PRE.search(text)
        n = rank[1] if rank else None
        limit = (_NUMBER.get(n) or (int(n) if n and n.isdecimal() else last.limit))
        return replace(last, ascending=bool(_LOW_RANK.search(text)), limit=max(1,min(10,limit)))
    source = _sources(text)
    category = _category(text)
    if any(word in text for word in ("上月", "上个月", "本月", "这个月", "当前月")):
        month = previous_month(current) if re.search(r"上月|上个月", text) else current
        if not valid_month(month, current):
            return Intent("clarify", invalid=True)
        return replace(last, month=month, end_month=month, cumulative=False, day=None)
    if source or category:
        return replace(last, source=source[0] if source else last.source, category=category or last.category)
    return last


def router_preview(text: str, *, has_local_context: bool = False, prior_read: str | None = None) -> tuple[str, bool]:
    """Minimise what leaves the host. This does not invoke the ledger parser or tools."""
    value = normalize(text)
    continues = has_local_context and (bool(_OUT_REANALYZE.fullmatch(value)) or bool(_correct_flow(value)) or ledger_reference(value) or bool(
        re.search(r"^(?:那|刚才|只看|继续|还是)?(?:刚才的?|上面(?:的)?|上一条)?\s*"
                  r"(?:这笔|那笔|这条|那条|这笔账|原账单|账本|金额|上个月|本月)(?:[，, ]*(?:呢|多少钱|来源|同样的))?$", value)))
    if safe_general_question(text) and not continues:
        return text.strip(), False
    # Construct the whole outbound message from constants. Never interpolate any matched raw slot.
    hints = []
    if _SYNC.search(value) or re.search(r"(?:导入|同步|上传).{0,9}(?:账单|流水)", value):
        hints.append("账单导入或同步")
    if _RULE.search(value) or "分类规则" in value:
        hints.append("设置账单分类规则")
    if uses_ledger(value) or continues or re.search(r"这笔|那笔|订单|我的消费|交易明细", value):
        if not hints or re.search(r"查|看|消费|花了|排行|支出|收入|最近|占比|趋势|订单", value):
            hints.append("查看本人账本或交易")
    query_hints = []
    # Enum-only semantic clues; no matched text, exact date, party, account or filter values.
    if _OUT_REANALYZE.fullmatch(value):
        if prior_read in {"aggregate", "rank", "counterparty_income", "outgoing_to_party", "daily_detail"}:
            query_hints.append(prior_read)
    elif _PARTY_INCOME.fullmatch(value) or _IN_GENERIC.search(value):
        query_hints.append("counterparty_income")
    elif _OUTGOING.search(value) or _OUT_GENERIC.search(value):
        query_hints.append("outgoing_to_party")
    elif _DAY.search(value) and _DAY_LEDGER.search(value):
        query_hints.append("daily_detail")
    elif _RANK.search(value) or _RANK_EXPLICIT.search(value):
        query_hints.append("rank")
    elif "查看本人账本或交易" in hints:
        query_hints.extend(["aggregate", "daily_detail"])
    payload = {"kind": "privacy_abstraction", "hints": hints or ["原文可能含敏感内容，留在本地"],
               "query_hints": query_hints,
               "instruction": "只能判断是否交给归账处理，不能还原隐私或提供个人结果。"}
    return json.dumps(payload, ensure_ascii=False), True


def _counterparty_request(text: str, current: str, last: Intent | None = None) -> Intent | None:
    match = _PARTY_INCOME.fullmatch(text)
    if match is None:
        return None
    name = match["party"].strip(' 「」“”"：:')
    tail = match["tail"].strip(' ,，。')
    merged = name + " " + tail
    # Do not treat fixed platform qualifiers as part of a payer name.
    provider = _PARTY_PROVIDER.search(merged)
    source = _sources(provider["platform"])[0] if provider else None
    name = _PARTY_PROVIDER.sub("", name, count=1)
    tail = _PARTY_PROVIDER.sub("", tail, count=1)
    name = _PARTY_ALL_TIME.sub("", name).strip()
    # Space/punctuation after the requested amount is allowed, but unsupported time qualifiers
    # go through the same period validation instead of quietly taking the current month.
    tail = _PARTY_ALL_TIME.sub("", tail).strip(" ，,。！!")
    prefix = _PARTY_PREFIX_PERIOD.match(name)
    if prefix:
        name = name[prefix.end():].strip()
        tail = prefix["period"] + " " + tail
    explicit_date = bool(tail and tail not in {"的", "呢", "吗", "呀", "，", ","})
    start, end, alternate, invalid = period(tail, current, current)
    cumulative = bool(_PARTY_ALL_TIME.search(text) and not explicit_date)
    if last and not explicit_date and not cumulative:
        start, end, cumulative = last.month, last.end_month, last.cumulative
        inherited_day = last.day
        source = source or last.source
    else:
        inherited_day = None
    if not name or len(name) > 70 or _PRIVATE_MARKERS.search(name) or _SYNC_ACTION_HINT.search(name):
        invalid = True
    if tail and explicit_date and not (_MONTH.search(tail) or _REL_MONTHS.search(tail) or
                                      re.search(r"本月|上月|上个月|这个月|当前月", tail)):
        invalid = True
    if cumulative and inherited_day is None:
        start = end = current
    return Intent("counterparty_income", month=start, end_month=end, source=source,
                  metric="refund" if match["verb"].startswith("退") else "income",
                  counterparty=name, cumulative=cumulative, invalid=invalid, alternative_period=alternate,
                  day=inherited_day)




def _calendar_date(match: re.Match, current: str, today: date | None = None) -> date:
    today = today or datetime.now(timezone(timedelta(hours=8))).date()
    if match["relative"]:
        return today - timedelta(days={"昨天":1,"昨日":1,"今天":0,"今日":0,"前天":2}[match["relative"]])
    if match["iso"]:
        year, month, day = map(int, re.split(r"[-/]", match["iso"]))
        return date(year, month, day)
    return date(int(match["year"] or current[:4]), int(match["month"]), int(match["day"]))


def _counterparty_name(value: str) -> str | None:
    name = value.strip(' 「」“”"：: ')
    name = re.sub(r"(?:这|那)(?:个|位|家)?(?:账户|帐户|对方|人|单位|商户)$", "", name).strip()
    if (not _OUT_NAME.fullmatch(name) or not re.search(r"[A-Za-z\u3400-\u9fff]", name) or
            _PRIVATE_MARKERS.search(name) or _OUT_NOT_NAME.search(name) or _SYNC_ACTION_HINT.search(name) or
            name in {"我", "本人", "我的账户", "我的银行卡"} or _OUT_REFERENCE.fullmatch(name)):
        return None
    return name


def counterparty_followup(text: str, current: str, last: Intent | None, *, awaiting_name: bool = False) -> Intent | None:
    """Resolve a read-only counterparty slot before classifying public questions."""
    text = normalize(text)
    payer = _IN_PAYER.fullmatch(text)
    relative_in = _IN_RELATIVE.fullmatch(text)
    recipient = _OUT_RECIPIENT.fullmatch(text) or _OUT_SWAP.fullmatch(text)
    phrased = payer or recipient
    if last is None or last.kind not in _PARTY_KINDS:
        return Intent("counterparty_context_needed") if phrased or relative_in else None
    switch = _PARTY_SWITCH.fullmatch(text)
    if not relative_in and not recipient and not payer:
        if incoming := _counterparty_request(text, current, last):
            return incoming
    if last.counterparty and _PARTY_DETAILS.fullmatch(text):
        return last
    if not (phrased or relative_in or switch or awaiting_name):
        return None
    if switch:
        kind = "outgoing_to_party" if switch["flow"] in ("转出", "汇出") else "counterparty_income"
    else:
        kind = "counterparty_income" if payer or relative_in else "outgoing_to_party" if recipient else last.kind
    metric = ("gross_expense" if kind == "outgoing_to_party" else
              last.metric if kind == last.kind and not (relative_in or switch) else "income")
    scope = replace(last, kind=kind, metric=metric)
    raw = phrased["name"] if phrased else text
    reference = relative_in or switch or _OUT_REFERENCE.fullmatch(raw) or raw in {"它", "他", "她"}
    name = last.counterparty if reference else _counterparty_name(raw)
    if name is None:
        if phrased or reference or (awaiting_name and (_PRIVATE_MARKERS.search(text) or re.fullmatch(r"[\d -]+", text))):
            kind = "outgoing_clarify" if kind == "outgoing_to_party" else "incoming_clarify"
            return replace(scope, kind=kind, counterparty=None, counterparty_exact=False)
        return None
    if not phrased and not reference and (uses_ledger(text) or _DAY.search(text) or _MONTH.search(text) or
                                          _HELP.search(text) or ledger_reference(text) or _OUT_REANALYZE.fullmatch(text)):
        return None
    return replace(scope, counterparty=name, counterparty_exact=bool(reference and last.counterparty_exact))


def _party_scope(scope: str, current: str, today: date | None, last: Intent | None = None) -> Intent:
    sources = _sources(scope)
    has_date = bool(_MONTH.search(scope) or _REL_MONTHS.search(scope) or re.search(
        r"本月|上月|上个月|这个月|当前月", scope))
    if len(sources) > 1 or re.search(r"去年|今年|前年|上周|本周|这个季度|上一季度|下月", scope):
        return Intent("detail_clarify")
    days = list(_DAY.finditer(scope))
    if days:
        remaining = scope[:days[0].start()] + scope[days[0].end():]
        if len(days) != 1 or _PARTY_ALL_TIME.search(remaining) or _MONTH.search(remaining) or _REL_MONTHS.search(remaining):
            return Intent("detail_clarify")
        try:
            chosen = _calendar_date(days[0], current, today)
            if chosen > (today or datetime.now(timezone(timedelta(hours=8))).date()) or chosen.year < 1000:
                raise ValueError()
        except ValueError:
            return Intent("detail_clarify")
        return Intent("outgoing_to_party", month=chosen.isoformat()[:7], end_month=chosen.isoformat()[:7],
                      day=chosen.isoformat(), metric="gross_expense",
                      source=sources[0] if sources else None)
    start, end, alternative, invalid = period(scope, current, current)
    if last is not None and not has_date and not _PARTY_ALL_TIME.search(scope) and not invalid:
        return replace(last, source=sources[0] if sources else last.source)
    return Intent("outgoing_to_party", month=start, end_month=end, metric="gross_expense",
                  source=sources[0] if sources else None, cumulative=not has_date,
                  alternative_period=alternative, invalid=invalid)


def _outgoing_request(text: str, current: str, last: Intent | None, today: date | None) -> Intent | None:
    found = _OUTGOING.search(text)
    if not found:
        if _OUT_GENERIC.search(text) and ("账单" in text or "账本" in text or "转出" in text):
            scope = _party_scope(text, current, today)
            return replace(scope, kind="outgoing_clarify") if scope.kind == "outgoing_to_party" else scope
        return None
    short_question = bool(re.fullmatch(r"(?:(?:那(?:么)?|查一下|帮我查)\s*)*", text[:found.start()]) and
                          re.search(r"多少|有没有|吗|呢|分别", found["tail"]))
    if not (_OUT_PERSONAL.search(text) or short_question):
        return None
    if (_RULE.search(text) or _SYNC.search(text) or _OUTGOING.search(found["tail"]) or
            re.search(r"不要|不想|别查|先别|并(?:修改|删除|导入)|或", text)):
        return Intent("counterparty_context_needed")
    raw = found["dest"].strip(' 「」“”":： ')
    if _OUT_REFERENCE.fullmatch(raw):
        name = last.counterparty if last and last.kind in ("counterparty_income", "outgoing_to_party") else None
    else:
        name = _counterparty_name(raw)
    prior = last if last and last.kind == "outgoing_to_party" and text.startswith("那") else None
    scope = _party_scope(text[:found.start("dest")] + " " + found["tail"], current, today, prior)
    if scope.kind != "outgoing_to_party":
        return scope
    return replace(scope, kind="outgoing_to_party" if name else "outgoing_clarify", counterparty=name,
                   counterparty_exact=False)


def _dated_request(text: str, current: str, today: date | None) -> Intent | None:
    days = list(_DAY.finditer(text))
    if not days or not _DAY_LEDGER.search(text):
        return None
    if re.search(r"订单号|交易号|完整订单|订单详情", text):
        return Intent("protected_detail")
    if len(days) != 1 or _SYNC.search(text) or _RULE.search(text) or re.search(
        r"到哪天|这段|之间|前后|之后|以前|之后|以来|至今", text):
        return Intent("detail_clarify")
    match = days[0]
    today = today or datetime.now(timezone(timedelta(hours=8))).date()
    try:
        chosen = _calendar_date(match, current, today)
    except ValueError:
        return Intent("detail_clarify")
    sources = _sources(text)
    if chosen > today or chosen.year < 1000 or len(sources) > 1 or "转账" in text or "转帐" in text:
        return Intent("detail_clarify")
    metric = next((key for word, key in _METRICS if word in text), "summary")
    if metric == "summary" and re.search(r"消费|开销|花费|花了|花多少|花多少钱|支出|付款",text):
        metric = "gross_expense"
    if re.search(r"哪一笔|哪笔|这笔|那笔|某笔", text) and not _RANK.search(text):
        return Intent("protected_detail")
    slash_day = chosen.isoformat()
    return Intent("daily_detail", month=slash_day[:7], end_month=slash_day[:7],
                  day=slash_day, source=sources[0] if sources else None, metric=metric,
                  category=_category(text))


def interpret(text: str, current: str, last: Intent | None = None, *, today: date | None = None) -> Intent:
    text = normalize(text)
    if _OUT_REANALYZE.fullmatch(text):
        return last if last and last.kind in ("monthly","top","counterparty_income","outgoing_to_party","daily_detail") else Intent("detail_clarify")
    if party := _counterparty_request(text, current):
        return party
    if _IN_GENERIC.search(text) and not _OUTGOING.search(text):
        scope = _party_scope(text, current, today)
        return replace(scope, kind="incoming_clarify", metric="income") if scope.kind == "outgoing_to_party" else scope
    if outgoing := _outgoing_request(text, current, last, today):
        return outgoing
    if _PERSONAL_TRANSFER.search(text) and not (_DAY.search(text) and _DAY_LEDGER.search(text)):
        return Intent("counterparty_context_needed")
    if daily := _dated_request(text, current, today):
        return daily
    if last and last.kind in ("monthly", "top", "counterparty_income", "outgoing_to_party"):
        if flow := _correct_flow(text):
            if (last.kind == "counterparty_income" and flow not in ("income", "refund")) or last.kind == "outgoing_to_party":
                return Intent("clarify")
            return replace(last, metric=flow)
        if ledger_reference(text):
            return _query_followup(text, current, last)
    if _CAPABILITIES.search(text):
        return Intent("capabilities")
    for topic, matcher in _PUBLIC_ADVICE:
        if matcher.search(text) and not _PRIVATE_DELIMITER.search(text) and safe_general_question(text):
            return Intent("public_advice", public_hint=topic)
    if flow := _BILL_FLOW.fullmatch(text):
        return Intent("bill_flow", public_hint="organize" if flow["organize"] else "get_started")
    if _HELP.search(text) and _APP_KNOWLEDGE.search(text):
        return Intent("knowledge")
    if _RECENT_DETAILS.search(text) or re.search(r"(?:这笔|那笔|订单号|订单详情|具体订单)", text):
        return Intent("protected_detail")
    sources = _sources(text)
    ledger = uses_ledger(text)
    rule = _RULE.search(text)
    if rule and not (ledger or _category(rule["category"]) is not None or sources):
        rule = None
    sync = bool(_SYNC.search(text) and (ledger or sources))
    if not (sync or rule or ledger):
        if last and last.kind in ("monthly", "top") and (_FOLLOW_ON.fullmatch(text) or re.search(r"^只看", text)):
            return replace(last, category=_category(text) or last.category)
        return Intent("general") if safe_general_question(text) else Intent("protected")
    if (rule or sync) and (_NEGATED.search(text) or (rule and sync) or (sync and len(sources) > 1) or
                           (rule and _RULE.search(rule["category"]))):
        return Intent("clarify", invalid=True)
    if rule:
        prefix = text[:rule.start("merchant")]
        merchant = rule["merchant"]
        match = re.match(r"^(微信(?:支付)?|支付宝|平安(?:银行)?|银行卡)\s*(?:里的?|中的?|上的?|的|[:：])\s*(.+)$", merchant)
        source = _sources(match[1] if match else prefix)
        if match:
            merchant = match[2]
        return Intent("rule", source=source[0] if len(source) == 1 else None,
                      merchant=merchant.strip(' 「」"“”'), category=_category(rule["category"], exact=True))
    if sync:
        start, end, alternate, invalid = period(text, current, current)
        # Missing date is allowed for compatibility only: always show the concrete current month in confirmation.
        return Intent("sync", month=start, end_month=end, source=sources[0] if sources else None,
                      account_hint=text, invalid=invalid, alternative_period=alternate)
    compare = bool(re.search(r"对比|相比|比较|比上[个]?月|环比", text))
    rank = _RANK_EXPLICIT.search(text) or _RANK_PRE.search(text)
    is_rank = bool(rank or _RANK.search(text))
    category = _category(text)
    metric = next((key for word, key in _METRICS if word in text), "summary")
    recognized = bool(is_rank or category or metric != "summary" or re.search(r"消费|账单|支出|趋势|占比|收支", text))
    follow_up = bool(last and last.kind in ("monthly", "top") and re.search(r"那|只看|上[个]?月|本月|这个月", text))
    if not (recognized or follow_up):
        return Intent("clarify")
    dates_text = re.split(r"和上[个]?月|与上[个]?月|比上[个]?月|较上[个]?月", text)[0] if compare else text
    start, end, alternate, invalid = period(dates_text, current, last.month if follow_up and last else current)
    if (invalid or len(sources) > 1 or
            (compare and (start == "1000-01" or start != end or alternate is not None))):
        return Intent("clarify", invalid=True)
    amount = rank[1] if rank else None
    default_limit = 5 if re.search(r"几笔|多笔|排行|排名|列表", text) or not re.search(r"最[大高贵多小低少]|最便宜", text) else 1
    limit = (_NUMBER.get(amount) or (int(amount) if amount and amount.isdecimal() else default_limit))
    chart = "line" if "趋势" in text else "donut" if "占比" in text else "bar" if is_rank or compare else None
    if follow_up and last and not is_rank and metric == "summary" and chart is None:
        if not any(word in text for word in ("月", "到", "至")) and not re.search(r"[0-9]{4}[-/]", text):
            start, end = last.month, last.end_month or last.month
        return replace(last, month=start, end_month=end, category=category or last.category,
                       source=sources[0] if sources else last.source, compare=compare, alternative_period=alternate)
    return Intent("top" if is_rank else "monthly", month=start, end_month=end,
                  metric="net_expense" if compare and metric == "summary" else metric,
                  category=category, source=sources[0] if len(sources) == 1 else None,
                  compare=compare, chart=chart, limit=max(1, min(limit, 10)), alternative_period=alternate,
                  ascending=bool(is_rank and _LOW_RANK.search(text)))
