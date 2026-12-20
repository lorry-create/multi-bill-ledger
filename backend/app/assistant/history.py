"""Owner-scoped, encrypted, non-executable assistant chat archive."""

from __future__ import annotations

import re
from unicodedata import normalize
from copy import deepcopy

from sqlalchemy import select, update

from ..crypto import decrypt_json, dedupe_digest, encrypt_json
from ..db import as_utc, begin_sqlite_write, utcnow
from ..models import AssistantArchive, AssistantArchiveTurn, User
from .intent import CATEGORY_NAMES, SOURCES, valid_month
from .knowledge import PUBLIC_CONTEXT_PAIRS, public_memory_pair, public_memory_window


class HistoryNotFound(LookupError):
    """The archive is missing or belongs to another owner."""


_CREDENTIAL = re.compile(
    r"(?is)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk|rk|pk)[_-][A-Za-z0-9_-]{12,}\b|"
    r"\b(?:gh[pousr]_[A-Za-z0-9]{15,}|github_pat_[A-Za-z0-9_]{18,}|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})\b|"
    r"\bBearer[ \t]+[A-Za-z0-9._\-+/=]{8,}|"
    r"(?:密码|验证码|授权码|支付口令|密钥|(?<!\w)pin|password|passwd|otp|api[-_ ]?key|"
    r"access[-_ ]?token|refresh[-_ ]?token|client[-_ ]?secret|cvv)"
    r"[ \t]*(?:(?:[=:：]|为|是)[ \t]*(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s，。；、！？；,;]+)|"
    r"[ \t]+[A-Za-z0-9!@$%_+-]{4,})"
)

_METRICS = {"summary", "net_expense", "gross_expense", "income", "refund", "balance"}
_COUNTERPARTY_SCOPE_LANES = {"counterparty_pending", "counterparty_no_match"}
_LANES = {"public", "ledger", "ledger_query"} | _COUNTERPARTY_SCOPE_LANES
_CHARTS = {None, "bar", "donut", "line"}
_PAGE_MAX = 61
_CONTEXT_SCAN_MAX = 90


def redact_credentials(text: str) -> str:
    redacted = _CREDENTIAL.sub("[已隐藏凭据]", text)
    normalized = normalize("NFKC", redacted)
    return _CREDENTIAL.sub("[已隐藏凭据]", normalized) if _CREDENTIAL.search(normalized) else redacted


def _redact_tree(value):
    if isinstance(value, dict):
        return {key: _redact_tree(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_tree(item) for item in value]
    if isinstance(value, str):
        return redact_credentials(value)
    return value


def _display_reply(reply: dict) -> dict:
    """Persist display data, not capabilities, auth IDs, or unrecognized keys."""
    result = {key: deepcopy(reply[key]) for key in (
        "conversation_id", "request_id", "revision", "mode", "degradation",
    ) if key in reply}
    raw_message = reply.get("message")
    if isinstance(raw_message, dict):
        result["message"] = {
            **{key: deepcopy(raw_message[key]) for key in (
                "id", "kind", "text", "chart", "sources", "ledger_analysis",
            ) if key in raw_message},
            "pending_action": None, "client_action": None, "clarification": None,
        }
    return _redact_tree(result)


def _scope(value: dict | None, lane: str | None = None) -> dict | None:
    if not isinstance(value, dict) or value.get("kind") not in ("monthly", "top", "counterparty_income", "outgoing_to_party", "daily_detail"):
        return None
    month = value.get("month")
    end = value.get("end_month") or month
    if not all(isinstance(part, str) and valid_month(part, "9999-12") for part in (month, end)):
        return None
    metric, source, category, chart = (value.get(field) for field in ("metric", "source", "category", "chart"))
    limit = value.get("limit")
    extra = {}
    if value["kind"] in ("counterparty_income", "outgoing_to_party"):
        party = value.get("counterparty")
        if lane in _COUNTERPARTY_SCOPE_LANES and party is None:
            extra = dict(cumulative=value.get("cumulative") is True)
        elif (not isinstance(party, str) or not 1 <= len(party) <= 120 or
                redact_credentials(party) != party or
                (lane != "counterparty_no_match" and value.get("counterparty_exact") is not True)):
            return None
        else:
            extra = dict(counterparty=party, counterparty_exact=value.get("counterparty_exact") is True,
                         cumulative=value.get("cumulative") is True)
    if value["kind"] == "daily_detail" or (value["kind"] in ("outgoing_to_party", "counterparty_income") and value.get("day") is not None):
        day = value.get("day")
        try:
            from datetime import date
            parsed = date.fromisoformat(day)
            if parsed.isoformat() != day or not day.startswith(month + "-") or end != month:
                return None
        except (ValueError, TypeError):
            return None
        extra["day"] = day
    return {
        **extra, "kind": value["kind"], "month": month, "end_month": end,
        "metric": metric if metric in _METRICS else "summary",
        "source": source if source in SOURCES else None,
        "category": category if category in CATEGORY_NAMES else None,
        "chart": chart if chart in _CHARTS else None,
        "limit": min(10, max(1, limit)) if type(limit) is int else 5,
        "compare": value.get("compare") is True, "ascending": value.get("ascending") is True,
    }


def _iso(value):
    return as_utc(value).isoformat() if value is not None else None


class HistoryStore:
    def __init__(self, factory, key: str):
        self.factory = factory
        self.key = key

    @staticmethod
    def _owned(db, user_id, room_id, *, require_active=False, lock=False):
        stmt = select(AssistantArchive).where(
            AssistantArchive.id == room_id, AssistantArchive.user_id == user_id,
        )
        if require_active:
            stmt = stmt.where(AssistantArchive.closed_at.is_(None))
        if lock:
            stmt = stmt.with_for_update()
        record = db.scalar(stmt)
        if record is None:
            raise HistoryNotFound("conversation unavailable")
        return record

    def _record_key(self, user_id: str, row: AssistantArchiveTurn) -> str:
        # Domain separation and binding to owner/conversation/request/position:
        # moving encrypted payloads to another row or another user fails verification.
        return dedupe_digest(self.key, "assistant-archive-v1", user_id, row.conversation_id,
                             row.request_id, str(row.sequence))

    def _payload(self, user_id: str, row: AssistantArchiveTurn) -> dict:
        return decrypt_json(self._record_key(user_id, row), row.encrypted_payload)

    def exists(self, user_id: str, room_id: str) -> bool:
        with self.factory() as db:
            return db.scalar(select(AssistantArchive.id).where(
                AssistantArchive.user_id == user_id, AssistantArchive.id == room_id,
            )) is not None

    def seen_request(self, user_id: str, room_id: str, request_id: str) -> bool:
        """Check durable idempotency before a restored actor can invoke a tool."""
        with self.factory() as db:
            return db.scalar(select(AssistantArchiveTurn.sequence).join(
                AssistantArchive, AssistantArchive.id == AssistantArchiveTurn.conversation_id,
            ).where(AssistantArchive.user_id == user_id, AssistantArchive.id == room_id,
                    AssistantArchiveTurn.request_id == request_id)) is not None

    def active(self, user_id: str) -> str | None:
        with self.factory() as db:
            return db.scalar(select(AssistantArchive.id).where(
                AssistantArchive.user_id == user_id, AssistantArchive.closed_at.is_(None),
            ).order_by(AssistantArchive.updated_at.desc(), AssistantArchive.id.desc()).limit(1))

    def create(self, user_id: str, room_id: str) -> str:
        with self.factory.begin() as db:
            begin_sqlite_write(db)
            # Serialize creation by owner across independent processes/connections.
            # No global table lock; SQLite's writer lock covers this before the read.
            if db.scalar(select(User.id).where(User.id == user_id).with_for_update()) is None:
                raise HistoryNotFound("conversation unavailable")
            existing = db.get(AssistantArchive, room_id)
            if existing is not None:
                if existing.user_id == user_id and existing.closed_at is None:
                    return room_id
                raise HistoryNotFound("conversation unavailable")
            now = utcnow()
            db.execute(update(AssistantArchive).where(
                AssistantArchive.user_id == user_id, AssistantArchive.closed_at.is_(None),
            ).values(closed_at=now))
            db.add(AssistantArchive(id=room_id, user_id=user_id, created_at=now, updated_at=now))
        return room_id

    def archive(self, user_id: str, room_id: str) -> bool:
        with self.factory.begin() as db:
            begin_sqlite_write(db)
            item = self._owned(db, user_id, room_id, lock=True)
            if item.closed_at is not None:
                return False
            item.closed_at = utcnow()
            # Retain local transcript, never make a closed conversation's public context replayable.
            item.cloud_watermark = item.last_sequence
            return True

    close = archive

    def clear_public_context(self, user_id: str, room_id: str):
        """Invalidate past public context without deleting the local audit transcript."""
        with self.factory.begin() as db:
            begin_sqlite_write(db)
            item = self._owned(db, user_id, room_id, lock=True)
            item.cloud_watermark = item.last_sequence

    def append(self, user_id: str, room_id: str, request_id: str, user_text: str | None,
               reply: dict, scope: dict | None = None, cloud_public: tuple[str, str] | None = None,
               *, lane: str | None = None, display_receipt: bool = False) -> bool:
        with self.factory.begin() as db:
            begin_sqlite_write(db)
            item = self._owned(db, user_id, room_id, require_active=True, lock=True)
            duplicate = db.scalar(select(AssistantArchiveTurn.sequence).where(
                AssistantArchiveTurn.conversation_id == room_id, AssistantArchiveTurn.request_id == request_id,
            ))
            if duplicate is not None:
                return False
            now = utcnow()
            archived_text = redact_credentials(user_text) if isinstance(user_text, str) else None
            display = _display_reply(reply)
            # Caller may nominate a pair only from a successful opt-in public response.
            # Recheck both original display fields; a pair is not an alternative data channel.
            pair = None
            answer = (reply.get("message") or {}).get("text")
            if (display.get("mode") == "cloud_public" and not display.get("degradation")
                    and isinstance(archived_text, str) and isinstance(answer, str)
                    and archived_text == user_text and redact_credentials(answer) == answer
                    and isinstance(cloud_public, (tuple, list)) and len(cloud_public) == 2):
                original_pair = public_memory_pair(archived_text, answer)
                if original_pair is not None and tuple(cloud_public) == original_pair:
                    pair = original_pair
            item.last_sequence += 1
            item.updated_at = now
            row = AssistantArchiveTurn(conversation_id=room_id, sequence=item.last_sequence,
                                       request_id=request_id, created_at=now)
            row.encrypted_payload = encrypt_json(self._record_key(user_id, row), {
                "user_text": archived_text, "reply": display, "last": _scope(scope, lane),
                "lane": lane if lane in _LANES else None, "public_pair": pair,
                "display_receipt": display_receipt is True and not any(
                    (reply.get("message") or {}).get(k) for k in ("pending_action", "client_action", "clarification")
                ),
            })
            db.add(row)
        return True

    def display_receipt(self, user_id: str, room_id: str, request_id: str) -> dict | None:
        """Recover a committed view, never a confirmation, choice, or client operation."""
        with self.factory() as db:
            self._owned(db, user_id, room_id, require_active=True)
            row = db.scalar(select(AssistantArchiveTurn).where(
                AssistantArchiveTurn.conversation_id == room_id, AssistantArchiveTurn.request_id == request_id,
            ))
            if row is None:
                return None
            payload = self._payload(user_id, row)
            return payload["reply"] if payload.get("display_receipt") is True else None

    def list_threads(self, user_id: str, limit: int = 20) -> list[dict]:
        limit = min(50, max(1, int(limit)))
        with self.factory() as db:
            return [{
                "conversation_id": r.id, "created_at": _iso(r.created_at),
                "updated_at": _iso(r.updated_at), "closed_at": _iso(r.closed_at),
            } for r in db.scalars(select(AssistantArchive).where(AssistantArchive.user_id == user_id)
                                   .order_by(AssistantArchive.updated_at.desc(), AssistantArchive.id.desc()).limit(limit))]

    def load(self, user_id: str, room_id: str, limit: int = 60,
             before: int | None = None) -> tuple[list[dict], int | None]:
        limit = min(_PAGE_MAX, max(1, int(limit)))
        with self.factory() as db:
            self._owned(db, user_id, room_id)
            stmt = select(AssistantArchiveTurn).where(AssistantArchiveTurn.conversation_id == room_id)
            if before is not None:
                stmt = stmt.where(AssistantArchiveTurn.sequence < before)
            rows = list(db.scalars(stmt.order_by(AssistantArchiveTurn.sequence.desc()).limit(limit + 1)))
            next_before = rows[limit - 1].sequence if len(rows) > limit else None
            result = []
            for row in reversed(rows[:limit]):
                payload = self._payload(user_id, row)
                result.append({
                    "sequence": row.sequence, "request_id": row.request_id, "created_at": _iso(row.created_at),
                    "user_text": payload.get("user_text"), "reply": payload["reply"],
                })
            return result, next_before

    def working_context(self, user_id: str, room_id: str) -> dict:
        """Bounded restoration; transcript contents are never forwarded wholesale."""
        with self.factory() as db:
            root = self._owned(db, user_id, room_id)
            result = {"last": None, "lane": None, "public_pairs": [], "revision": 0}
            if not root.last_sequence:
                return result
            cursor = db.scalars(select(AssistantArchiveTurn).where(
                AssistantArchiveTurn.conversation_id == room_id,
                AssistantArchiveTurn.sequence <= root.last_sequence,
            ).order_by(AssistantArchiveTurn.sequence.desc()).limit(_CONTEXT_SCAN_MAX))
            pairs = []
            for index, row in enumerate(cursor):
                # Always hydrate the most recent local query scope, but decrypt no
                # earlier revoked records for cloud context.
                if index and (root.closed_at is not None or row.sequence <= root.cloud_watermark):
                    break
                payload = self._payload(user_id, row)
                if index == 0:
                    revision = payload["reply"].get("revision")
                    lane = payload.get("lane")
                    result.update(last=_scope(payload.get("last"), lane), lane=lane,
                                  revision=revision if type(revision) is int and revision >= 0 else row.sequence)
                if root.closed_at is not None or row.sequence <= root.cloud_watermark:
                    break
                pair = payload.get("public_pair")
                if isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) for v in pair):
                    vetted = public_memory_pair(*pair)
                    if vetted is not None:
                        pairs.append(vetted)
                        if len(pairs) == PUBLIC_CONTEXT_PAIRS:
                            break
            result["public_pairs"] = public_memory_window(reversed(pairs))
            return result
