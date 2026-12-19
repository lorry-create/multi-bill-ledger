"""Read-only, single-candidate what-if projection using the real monthly totals."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass

from sqlalchemy import and_, or_, select, true
from sqlalchemy.orm import Session, aliased

from .. import models
from ..reconciliation_schemas import (
    ReconciliationImpact,
    ReconciliationImpactMetric,
    ReconciliationRelationType,
)
from . import reconciliation, reporting


@dataclass(frozen=True)
class _Edge:
    link_id: str
    relation_type: str
    primary_txn_id: str
    secondary_txn_id: str


def stale_preview():
    return reconciliation._conflict(
        "RECONCILIATION_PREVIEW_STALE", "对账状态或月度账单已变化，请刷新预览后再确认",
    )


def _amounts(before: int, after: int) -> ReconciliationImpactMetric:
    return ReconciliationImpactMetric(before_fen=before, delta_fen=after - before, after_fen=after)


def _stamp(txn: models.Transaction):
    return (
        txn.id, txn.version, txn.month_index,
        hashlib.sha256(txn.encrypted_payload.encode("utf-8")).hexdigest(),
    )


def _preview_token(key, user_id, month, version, edge, sides, stored, edges) -> str:
    # Sign the inputs, not only the sums: an equal-amount replacement is still drift.
    material = json.dumps(
        [user_id, month, version, [edge.link_id, edge.relation_type, edge.primary_txn_id, edge.secondary_txn_id],
         [_stamp(row) for row in sides], [_stamp(stored[tid]) for tid in sorted(stored)],
         [(link.link_id, link.relation_type, link.primary_txn_id, link.secondary_txn_id) for link in edges]],
        separators=(",", ":"),
    ).encode("utf-8")
    secret = hmac.digest(key.encode("utf-8"), b"reconciliation-impact:v1", "sha256")
    return "v1." + hmac.new(secret, material, "sha256").hexdigest()


def _preview_statement(user_id: str, link_id: str, month: str):
    monthly = reporting.monthly_input_statement(user_id, month).subquery()
    month_txn = aliased(models.Transaction, monthly)
    candidate = models.ReconciliationLink
    primary = aliased(models.Transaction, name="preview_primary")
    secondary = aliased(models.Transaction, name="preview_secondary")
    other = aliased(models.ReconciliationLink)
    occupied = (
        select(other.id).where(
            other.user_id == user_id, other.id != candidate.id, other.status == "confirmed",
            or_(other.primary_txn_id.in_((candidate.primary_txn_id, candidate.secondary_txn_id)),
                other.secondary_txn_id.in_((candidate.primary_txn_id, candidate.secondary_txn_id))),
        ).correlate(candidate).exists()
    )
    return (
        select(
            month_txn, monthly.c.link_id, monthly.c.relation_type, monthly.c.primary_txn_id,
            monthly.c.secondary_txn_id, candidate, primary, secondary,
            occupied.label("occupied"),
        )
        .select_from(candidate)
        .outerjoin(primary, and_(
            primary.id == candidate.primary_txn_id, primary.user_id == user_id, primary.status == "confirmed",
        ))
        .outerjoin(secondary, and_(
            secondary.id == candidate.secondary_txn_id, secondary.user_id == user_id, secondary.status == "confirmed",
        ))
        .outerjoin(monthly, true())
        .where(candidate.id == link_id, candidate.user_id == user_id)
        .execution_options(populate_existing=True)
    )


def preview_reconciliation_impact(
    db: Session, user_id: str, key: str, link_id: str, *, month: str,
    expected_version: int, relation_type: ReconciliationRelationType, confirming: bool = False,
) -> ReconciliationImpact:
    # All input rows, pair/ownership metadata and existing edges share one DB statement snapshot.
    joined = db.execute(_preview_statement(user_id, link_id, month)).all()
    if not joined:
        raise reconciliation._not_found()
    subject = joined[0]
    candidate = subject.ReconciliationLink
    if candidate.status != "pending" or candidate.version != expected_version:
        raise stale_preview()
    primary, secondary = subject.preview_primary, subject.preview_secondary
    if primary is None or secondary is None or primary.id == secondary.id:
        raise reporting._incomplete_report()
    if month not in (primary.month_index, secondary.month_index):
        if confirming:
            raise stale_preview()
        raise reconciliation._unprocessable("month", "INVALID_MONTH", "请选择关联双方中的一个账期")
    if subject.occupied:
        raise reconciliation._conflict(
            "RECONCILIATION_CONFLICT", "其中一笔交易已归属其他已确认对账组，请先撤销原关联后再操作",
        )

    stored, edges = reporting.collect_monthly_input(joined)
    raw_rows = {
        txn_id: reporting.read_monthly_transaction(key, txn.encrypted_payload, month)[0]
        for txn_id, txn in stored.items()
    }
    # Another period's paired record is checked for integrity, never summed or returned.
    for side in (primary, secondary):
        if side.id not in raw_rows:
            reporting.read_monthly_transaction(key, side.encrypted_payload, side.month_index)
    if reconciliation.candidate_no_longer_matches(db, key, candidate, primary, secondary):
        raise stale_preview()
    proposed = _Edge(link_id, relation_type, primary.id, secondary.id)
    before = reporting.compute_totals(list(reporting.included_monthly_rows(
        raw_rows, reporting.monthly_exclusions(stored, edges),
    ).values()))
    after = reporting.compute_totals(list(reporting.included_monthly_rows(
        raw_rows, reporting.monthly_exclusions(stored, [*edges, proposed]),
    ).values()))
    return ReconciliationImpact(
        link_id=link_id, month=month, relation_type=relation_type, version=expected_version,
        net_expense=_amounts(before.net_expense_fen, after.net_expense_fen),
        income=_amounts(before.income_fen, after.income_fen),
        preview_token=_preview_token(key, user_id, month, expected_version, proposed, (primary, secondary), stored, edges),
    )


def assert_preview_current(
    db: Session, user_id: str, key: str, link_id: str, *, month: str,
    expected_version: int, relation_type: ReconciliationRelationType, token: str,
) -> None:
    snapshot = preview_reconciliation_impact(
        db, user_id, key, link_id, month=month, expected_version=expected_version,
        relation_type=relation_type, confirming=True,
    )
    if not hmac.compare_digest(token, snapshot.preview_token):
        raise stale_preview()
