"""去重与月份归属的唯一口径。

为什么要单独一个文件：同一笔交易会在三个地方被判断"是不是重复"——
处理批次时给草稿标 `duplicate_status`、确认入账时撞唯一约束、
重传同一份文件时的对照。三处只要算法有一点点不同，就会出现
"界面说重复、入账却成功"或者反过来的鬼故事，而且没人能快速定位。

两条纪律（来自 docs/13、docs/02）：
1. 摘要必须包含**事件性质**（flow_type）。同一订单号既可能是支出也可能是退款，
   只用订单号会把其中一条误删。
2. 没有可靠事件号时只识别同一原件的同一行，跨原件的相似交易交给用户核对。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..crypto import dedupe_digest

CST = timezone(timedelta(hours=8))

# 摘要算法一旦变化必须换版本前缀，避免新旧摘要混在同一个唯一索引里互相误判
_DIGEST_VERSION = "v1"


def flow_value(flow_type: object) -> str:
    """FlowType 枚举或字符串都能取到稳定值（库里读出来的是字符串）。"""
    return str(getattr(flow_type, "value", flow_type))


def month_index(occurred_at: datetime) -> str:
    """按 Asia/Shanghai 归月。跨时区导入不能按 UTC 切，否则月初月末会串月。

    朴素时间（无 tzinfo）按上海时间解释——契约要求确认时带时区，这里只是
    兜底，不让一条数据把整批打挂。
    """
    if occurred_at.tzinfo is None:
        local = occurred_at.replace(tzinfo=CST)
    else:
        local = occurred_at.astimezone(CST)
    return local.strftime("%Y-%m")


def day_key(occurred_at: datetime) -> str:
    """内容指纹里的"同一天"按上海时区的自然日，和报表归月口径保持一致。"""
    return _local(occurred_at).strftime("%Y-%m-%d")


def _local(occurred_at: datetime) -> datetime:
    if occurred_at.tzinfo is None:
        return occurred_at.replace(tzinfo=CST)
    return occurred_at.astimezone(CST)


def row_digest(
    master: str,
    *,
    source: object,
    flow_type: object,
    source_transaction_id: str | None,
    row_id: str,
    document_id: str | None = None,
    account_id: str | None = None,
) -> str | None:
    """仅为有可靠事件号，或可定位到同一原件行的记录返回精确判重键。"""
    platform = str(getattr(source, "value", source))
    order_id = (source_transaction_id or "").strip()
    if order_id:
        # 保持历史有单号记录的摘要兼容。
        return dedupe_digest(master, _DIGEST_VERSION, "order", platform, flow_value(flow_type), order_id)
    if document_id is None:
        return None
    return dedupe_digest(master, _DIGEST_VERSION, "document_row", platform, account_id or "", document_id, row_id)
