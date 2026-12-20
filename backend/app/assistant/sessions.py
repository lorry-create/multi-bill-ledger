"""Bounded server-side state for the local assistant."""

import hashlib
import json
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from threading import RLock

from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .. import models
from ..contracts import AssistantMessage, AssistantReply, ErrorDetails, Source
from ..db import as_utc, utcnow
from ..errors import ApiError
from ..services.dedupe import CST
from . import knowledge, tools
from .graph import AssistantGraph, Execution
from .history import HistoryNotFound, HistoryStore
from .intent import CATEGORY_NAMES, SOURCES, Intent, counterparty_followup, interpret, valid_month


def uid():
    return str(uuid.uuid4())


@dataclass
class Proposal:
    id: str
    intent: Intent
    expiry: datetime
    account_id: str | None
    card: dict


@dataclass
class Receipt:
    digest: str
    result: AssistantReply | ApiError | None = None
    size: int = 0
    # Only completed, committed display answers without any control token may leave the live cache.
    display_only: bool = False


@dataclass
class Room:
    id: str
    owner: tuple[str, str]
    expires: datetime
    absolute: datetime
    revision: int = 0
    thread: str | None = None
    busy: bool = False
    action: Proposal | None = None
    choice_id: str | None = None
    choices: dict = field(default_factory=dict)
    choice_labels: dict[str, str] = field(default_factory=dict)
    last: Intent | None = None
    last_lane: str | None = None
    public_memory: deque[knowledge.PublicPair] = field(
        default_factory=lambda: deque(maxlen=knowledge.PUBLIC_CONTEXT_PAIRS),
    )
    receipts: dict[str, Receipt] = field(default_factory=dict)
    size: int = 0


class AssistantService:
    def __init__(self, session_factory, settings):
        self.factory = session_factory
        self.key = settings.data_encryption_key
        self.history = HistoryStore(session_factory, self.key)
        self.public = knowledge.PublicAdvice(
            settings.assistant_deepseek_api_key, settings.assistant_deepseek_enabled, settings.assistant_deepseek_model,
        )
        self.graph = AssistantGraph()
        self.rooms: dict[str, Room] = {}
        self.expired: dict[str, tuple[tuple[str, str], datetime]] = {}
        self.rates: dict[tuple[str, bool], deque] = {}
        self.lock = RLock()
        self.cache_size = 0

    def _drop(self, room: Room, *, remember: bool = False):
        self.rooms.pop(room.id, None)
        self.cache_size -= room.size
        self.graph.clear(room.thread)
        room.public_memory.clear()
        room.last = None
        room.last_lane = None
        if remember:
            self.expired[room.id] = (room.owner, utcnow() + timedelta(minutes=5))
            if len(self.expired) > 200:
                self.expired.pop(next(iter(self.expired)))

    def sweep(self, now=None):
        with self.lock:
            now = now or utcnow()
            for room in list(self.rooms.values()):
                if room.busy:
                    continue
                if room.expires <= now:
                    self._drop(room, remember=True)
                elif room.action and room.action.expiry <= now:
                    room.action = None
                    self.graph.clear(room.thread)
                    room.thread = None
            self.expired = {k: v for k, v in self.expired.items() if v[1] > now}
            for bucket in list(self.rates):
                if self.rates[bucket][-1] + 60 <= time.monotonic():
                    del self.rates[bucket]

    def revoke_session(self, session_id: str):
        with self.lock:
            for room in list(self.rooms.values()):
                if room.owner[1] == session_id:
                    if room.busy:
                        room.expires = room.absolute = utcnow()
                        room.public_memory.clear()
                        room.last = None
                        room.last_lane = None
                    else:
                        self._drop(room)

    def _install_room(self, owner, auth_expiry, room_id, context=None):
        now = utcnow()
        end = min(as_utc(auth_expiry), now + timedelta(hours=2))
        if end <= now:
            raise ApiError("AUTH_REQUIRED", 401, "登录已过期。")
        room = Room(room_id, owner, min(end, now + timedelta(minutes=30)), end)
        if context:
            room.revision = context["revision"]
            room.last_lane = context["lane"]
            if context["last"]:
                room.last = Intent(**context["last"])
            room.public_memory.extend(context["public_pairs"])
        self.expired.pop(room_id, None)
        self.rooms[room_id] = room
        return self._view(room)

    def _can_switch(self, owner):
        old = [room for room in self.rooms.values() if room.owner[0] == owner[0]]
        if any(room.busy for room in old):
            raise ApiError("ASSISTANT_BUSY", 409, "仍有提交待核实，请稍后再切换会话。")
        if not old and len(self.rooms) >= 200:
            raise ApiError("ASSISTANT_LIMIT", 429, "对话已达上限。",
                           ErrorDetails(retry_after_seconds=30), headers={"Retry-After": "30"})
        return old

    def open(self, owner, auth_expiry):
        with self.lock:
            self.sweep()
            old = self._can_switch(owner)
            room_id = uid()
            self.history.create(owner[0], room_id)
            for room in old:
                self._drop(room)
            return self._install_room(owner, auth_expiry, room_id)

    def resume(self, owner, auth_expiry):
        """Explicit CSRF-protected action: rebuild capability-free live state from owned history."""
        with self.lock:
            self.sweep()
            old = self._can_switch(owner)
            room_id = self.history.active(owner[0])
            if room_id is None:
                return None
            context = self.history.working_context(owner[0], room_id)
            for room in old:
                self._drop(room)
            return self._install_room(owner, auth_expiry, room_id, context)

    def clear_public_context(self, owner, room_id):
        with self.lock:
            room = self._room(owner, room_id)
            if room.busy:
                raise ApiError("ASSISTANT_BUSY", 409, "请等当前回复完成，再关闭模型上下文。")
            self.history.clear_public_context(owner[0], room_id)
            room.public_memory.clear()

    def history_page(self, owner, room_id=None, *, limit=50, before=None):
        active_id = self.history.active(owner[0])
        room_id = room_id or active_id
        if room_id is None:
            return dict(conversation=None, entries=[], next_before=None)
        try:
            turns, next_before = self.history.load(owner[0], room_id, limit=limit, before=before)
        except HistoryNotFound:
            raise ApiError("RESOURCE_NOT_FOUND", 404, "历史会话不存在。") from None
        entries = []
        for turn in turns:
            if turn["user_text"] is not None:
                entries.append(dict(id=turn["request_id"] + "-u", role="user", text=turn["user_text"],
                                    chart=None, mode="local", degradation=None, sources=[], created_at=turn["created_at"]))
            reply = turn["reply"]
            if reply.get("message"):
                msg = reply["message"]
                entries.append(dict(id=msg["id"], role="assistant", text=msg["text"],
                                    chart=msg["chart"], mode=reply["mode"], degradation=reply["degradation"],
                                    sources=msg["sources"], ledger_analysis=msg.get("ledger_analysis"),
                                    created_at=turn["created_at"]))
        conversation = None
        if active_id == room_id:
            with self.lock:
                active = self.rooms.get(room_id)
                if active and active.owner == owner:
                    conversation = self._view(active) | {"pending_action": None}
            if conversation is None:
                context = self.history.working_context(owner[0], room_id)
                conversation = dict(conversation_id=room_id, revision=context["revision"],
                                    expires_at=utcnow() + timedelta(minutes=30), pending_action=None)
        return dict(conversation=conversation, entries=entries, next_before=next_before)

    def list_history(self, owner, *, limit=20):
        return dict(threads=self.history.list_threads(owner[0], limit=limit))

    def _room(self, owner, id):
        self.sweep()
        room = self.rooms.get(id)
        if room and room.owner == owner and room.expires > utcnow() and self.history.active(owner[0]) == id:
            return room
        if self.expired.get(id, (None,))[0] == owner:
            raise ApiError("ASSISTANT_EXPIRED", 410, "对话已过期，请开始新对话。")
        raise ApiError("RESOURCE_NOT_FOUND", 404, "对话不存在。")

    @staticmethod
    def _view(room):
        return dict(conversation_id=room.id, revision=room.revision, expires_at=room.expires,
                    pending_action=room.action.card if room.action and not room.busy else None)

    def view(self, owner, id):
        with self.lock:
            return self._view(self._room(owner, id))

    def close(self, owner, id):
        with self.lock:
            room = self._room(owner, id)
            if room.busy:
                raise ApiError("ASSISTANT_BUSY", 409, "仍有提交待核实。")
            self.history.archive(owner[0], id)
            self._drop(room)

    @staticmethod
    def _receipt(room, request_id, receipt):
        if isinstance(receipt.result, ApiError):
            raise receipt.result
        return receipt.result or dict(status="processing", request_id=request_id, revision=room.revision)

    def receipt(self, owner, id, request_id):
        with self.lock:
            room = self._room(owner, id)
            receipt = room.receipts.get(request_id)
            if receipt is not None:
                return self._receipt(room, request_id, receipt)
            stored = self.history.display_receipt(owner[0], id, request_id)
            if stored is not None:
                return AssistantReply.model_validate(stored)
            raise ApiError("RESOURCE_NOT_FOUND", 404, "未找到本次提交，或原操作回执已失效。")

    def _trim_display_receipts(self, room, keep=40):
        for key, receipt in list(room.receipts.items()):
            if len(room.receipts) <= keep:
                break
            if receipt.display_only and isinstance(receipt.result, AssistantReply):
                room.receipts.pop(key)
                room.size -= receipt.size
                self.cache_size -= receipt.size

    def _rate(self, owner, decision, now):
        times = self.rates.setdefault((owner[0], decision), deque())
        while times and times[0] + 60 <= now:
            times.popleft()
        if len(times) >= (5 if decision else 20):
            wait = max(1, int(times[0] + 61 - now))
            raise ApiError("ASSISTANT_RATE_LIMITED", 429, "请求较频繁，请稍后再试。",
                           ErrorDetails(retry_after_seconds=wait), headers={"Retry-After": str(wait)})
        times.append(now)

    def _archive_turn(self, room, request_id, shown_input, reply, *, display_receipt=False):
        payload = reply.model_dump(mode="json")
        msg = payload["message"]
        # Preserve meaningful card/option summaries while the store strips all control tokens.
        if pending := msg.get("pending_action"):
            preview = pending.get("preview") or {}
            fields = []
            for k in ("source", "start_month", "end_month", "merchant", "category", "effect", "verification"):
                if val := preview.get(k):
                    fields.append(SOURCES.get(val, CATEGORY_NAMES.get(val, val)))
            if fields:
                msg["text"] += "（当时待核对：" + " / ".join(fields) + "）"
        if choices := msg.get("clarification"):
            labels = [option["label"] for option in choices["options"]]
            if labels:
                msg["text"] += "（当时选项：" + " / ".join(labels) + "）"
        msg["text"] = msg["text"][:knowledge.MAX_DISPLAY_TEXT]
        pair = knowledge.public_memory_pair(shown_input, msg["text"]) if (
            shown_input and reply.mode == "cloud_public" and reply.degradation is None
        ) else None
        if not self.history.append(room.owner[0], room.id, request_id, shown_input, payload,
                                   scope=asdict(room.last) if room.last else None,
                                   cloud_public=pair, lane=room.last_lane, display_receipt=display_receipt):
            raise ApiError("IDEMPOTENCY_CONFLICT", 409, "此请求已经记录；请刷新历史。")

    def _archive_error(self, room, request_id, shown_input, exc):
        # An official error reply is a display record, not an active capability.
        failure = AssistantReply(conversation_id=room.id, request_id=request_id, revision=room.revision,
            mode="local", degradation=None, message=AssistantMessage(id=uid(), kind="notice",
            text=exc.message, chart=None, pending_action=None, client_action=None, clarification=None, sources=[]))
        try:
            self._archive_turn(room, request_id, shown_input, failure)
        except (ApiError, HistoryNotFound, SQLAlchemyError):
            # Never substitute the storage error for the original business error.
            pass

    def run(self, owner, id, request, local, action_id=None):
        digest = hashlib.sha256(f"{action_id}:{request.model_dump_json()}".encode()).hexdigest()
        request_id = request.request_id
        with self.lock:
            room = self._room(owner, id)
            receipt = room.receipts.get(request_id)
            if receipt:
                if receipt.digest != digest:
                    raise ApiError("IDEMPOTENCY_CONFLICT", 409, "同一请求编号不能用于不同内容。")
                return self._receipt(room, request_id, receipt)
            if room.busy or room.revision != request.expected_revision:
                raise ApiError("ASSISTANT_REVISION_CONFLICT", 409, "对话已更新，请重新核对。")
            if self.history.seen_request(owner[0], id, request_id):
                raise ApiError("IDEMPOTENCY_CONFLICT", 409, "此请求已经处理；请刷新历史，勿重复提交。")
            proposal = room.action
            if action_id is None and proposal:
                raise ApiError("ASSISTANT_ACTION_PENDING", 409, "请先确认或取消当前操作。")
            if action_id is not None and (proposal is None or proposal.id != action_id):
                raise ApiError("ASSISTANT_EXPIRED", 410, "此确认卡已失效。")
            # The page's receipt cache is bounded independently of durable transcript length.
            # Never clear live or uncertain approvals to make room for a different request.
            if room.size >= 490_000:
                self._trim_display_receipts(room, keep=0)
            if self.cache_size >= 31 * 1024 * 1024:
                for other_room in self.rooms.values():
                    if not other_room.busy:
                        self._trim_display_receipts(other_room, keep=0)
                        if self.cache_size < 31 * 1024 * 1024:
                            break
            if room.size >= 490_000 or self.cache_size >= 31 * 1024 * 1024:
                raise ApiError("ASSISTANT_LIMIT", 429, "尚未核实的操作回执过多。请先核对操作状态；历史记录仍保留。",
                               ErrorDetails(retry_after_seconds=30), headers={"Retry-After": "30"})
            self._rate(owner, action_id is not None, time.monotonic())
            room.busy = True
            room.receipts[request_id] = receipt = Receipt(digest)
            if action_id is not None:
                shown_input = "确认操作" if request.decision == "confirm" else "取消操作"
            elif request.input.kind == "user_text":
                shown_input = request.input.text
            elif request.input.kind == "select_option":
                shown_input = room.choice_labels.get(request.input.option_id, "选择一个澄清选项")
            else:
                shown_input = knowledge.PUBLIC_TOPICS[request.input.topic][0]

        turn = Turn(self, room, local)
        try:
            if proposal is not None:
                assert room.thread
                turn.proposal = proposal
                self.graph.invoke(room.thread, Command(resume=request.decision == "confirm"),
                                  Execution(turn.plan, turn.execute))
            else:
                turn.input = request.input
                room.thread = uid()
                self.graph.invoke(room.thread, {}, Execution(turn.plan, turn.execute))
            assert turn.reply
            reply = AssistantReply(conversation_id=id, request_id=request_id, revision=room.revision + 1,
                                   mode=turn.mode, degradation=turn.degradation, message=turn.reply)
            display_only = action_id is None and not any(
                (turn.reply.pending_action, turn.reply.client_action, turn.reply.clarification)
            )
            self._archive_turn(room, request_id, shown_input, reply, display_receipt=display_only)
        except ApiError as exc:
            receipt.result = exc
            self._archive_error(room, request_id, shown_input, exc)
            raise
        except SQLAlchemyError:
            receipt.result = ApiError("SERVICE_UNAVAILABLE", 503, "账本暂不可用，请先核对操作状态。")
            raise receipt.result from None
        except Exception:
            receipt.result = ApiError("ASSISTANT_UNAVAILABLE", 503, "助手暂未完成，请先核对操作状态。")
            raise receipt.result from None
        else:
            with self.lock:
                receipt.result = reply
                receipt.size = len(reply.model_dump_json().encode())
                receipt.display_only = display_only
                room.size += receipt.size
                self.cache_size += receipt.size
                room.revision += 1
                room.expires = min(room.absolute, utcnow() + timedelta(minutes=30))
                self._trim_display_receipts(room)
            return reply
        finally:
            with self.lock:
                room.action = turn.pending if isinstance(receipt.result, AssistantReply) else None
                if room.action is None:
                    self.graph.clear(room.thread)
                    room.thread = None
                room.busy = False
                if room.expires <= utcnow():
                    self._drop(room, remember=True)


class Turn:
    def __init__(self, service, room, local):
        self.service = service
        self.room = room
        self.local = local
        self.user_id, self.session_id = room.owner
        self.today = utcnow().astimezone(CST).date()
        self.current = self.today.isoformat()[:7]
        self.reply = None
        self.pending = None
        self.proposal = None
        self.input = None
        self.mode = "local"
        self.degradation = None
        self.routed_local = False
        self.private_preview = False

    def say(self, text, *, kind="answer", chart=None, pending=None, action=None, clarification=None, sources=(),
            ledger_analysis=None):
        sources = list(sources)
        if self.routed_local and len(sources) < 3:
            sources.append({"id": "deepseek_intent", "label": "DeepSeek 判断意图 · 归账处理"})
        self.reply = AssistantMessage(id=uid(), kind=kind, text=text, chart=chart, pending_action=pending,
                                      client_action=action, clarification=clarification, sources=sources,
                                      ledger_analysis=ledger_analysis)

    def choose(self, text, options, *, sources=()):
        self.room.choice_id = uid()
        cards = []
        self.room.choices = {}
        self.room.choice_labels = {}
        for label, intent, account in options[:12]:
            id = uid()
            self.room.choices[id] = (intent, account)
            self.room.choice_labels[id] = label
            cards.append({"id": id, "label": label})
        self.say(text, kind="clarification", clarification={"question_id": self.room.choice_id, "options": cards}, sources=sources)

    def freeze(self, kind, intent, preview, account_id=None):
        id = uid()
        expiry = min(utcnow() + timedelta(seconds=120), self.room.expires)
        card = dict(action_id=id, kind=kind, expires_at=expiry, preview=preview)
        self.pending = Proposal(id, intent, expiry, account_id, card)
        self.say("请核对并确认这项操作。", kind="confirmation", pending=card)
        return id

    def remember_counterparty_scope(self, intent, *, ask_for_name=True):
        self.room.last = replace(intent, counterparty=None, counterparty_exact=False) if ask_for_name else intent
        self.room.last_lane = "counterparty_pending" if ask_for_name else "counterparty_no_match"

    @staticmethod
    def counterparty_prompt_source(kind):
        if kind == "outgoing_to_party":
            return {"id": "ledger_recipient_needed", "label": "收款方"}
        return {"id": "ledger_payer_needed", "label": "付款方"}

    def plan(self):
        if self.input.kind == "public_topic":
            self._public_help(self.input.topic)
            return None
        selected = None
        text = ""
        model_context = ()
        model_code = None
        model_deadline = 0.0
        ledger_plan = None
        awaiting_name = self.room.last_lane == "counterparty_pending"
        previous_query = self.room.last if self.room.last_lane in ("ledger_query", "counterparty_pending", "counterparty_no_match") else None
        if self.input.kind == "select_option":
            selected = self.room.choices.get(self.input.option_id) if self.room.choice_id == self.input.question_id else None
            if selected is None:
                raise ApiError("ASSISTANT_EXPIRED", 410, "选项已失效，请重新提问。")
        else:
            text = self.input.text
            continuation = counterparty_followup(text, self.current, previous_query, awaiting_name=awaiting_name)
            if continuation is not None:
                selected = (continuation, None)
            if self.input.allow_cloud is True and continuation is None:
                # The privacy-minimized router handles turns without a local continuation.
                # Bounded and safely detached; deliberately never read or transmit the full transcript.
                context = self.service.history.working_context(self.user_id, self.room.id)
                model_context = context["public_pairs"]
                model_deadline = time.monotonic() + 24.0
                decision, model_code, self.private_preview = self.service.public.decide_route(
                    text, has_local_context=previous_query is not None or self.room.last_lane == "ledger",
                    public_history=model_context,
                    prior_read=tools.QUERY_OPERATIONS.get(previous_query.kind) if previous_query else None,
                )
                if model_code:
                    self._degrade_public(model_code, "改用归账本地处理。")
                elif isinstance(decision, knowledge.RouteAnswer) and not self.private_preview:
                    self._cloud_answer(text, decision.answer)
                    return None
                elif isinstance(decision, knowledge.RouteLedger):
                    self.routed_local = True
                    ledger_plan = decision.query
                # A claimed general answer to an abstracted private message is ignored.
            elif self.input.allow_cloud is not True:
                # Backstop: an explicit local message cannot preserve already allowed model context.
                if self.room.public_memory:
                    self.service.history.clear_public_context(self.user_id, self.room.id)
                    self.room.public_memory.clear()
        intent, account_id = selected or (interpret(text, self.current, previous_query, today=self.today), None)
        self.room.choices = {}
        self.room.choice_labels = {}
        self.room.choice_id = None
        if not self.private_preview and intent.kind in ("general", "public_advice", "capabilities"):
            self.room.last_lane = "public"
        else:
            # Updated to ledger_query only after a successful local read; actions are never reused as queries.
            self.room.last_lane = "ledger"
        if intent.invalid:
            self.say("请明确一个操作和有效账期。例如：导入支付宝前三个月账单，或查 2026-09 至 2026-11 的净支出。"
                     "一次最多三个连续月，不接受未来月份。", kind="clarification")
        elif intent.kind == "knowledge":
            self._help(text)
        elif intent.kind == "capabilities":
            self.say("我可以查本人的已确认账单，比较月度净支出，找出金额最大的几笔消费，或准备账单同步和分类规则。"
                     "可以直接问「本月餐饮花了多少」「导入支付宝前三个月账单」或「日常怎么省钱」。私人账本不会发给模型。")
        elif intent.kind in ("general", "public_advice"):
            if self.private_preview:
                self.say("请说明你想查看的账期和指标，或要导入的来源。"
                         "如果这是日常问题，可以去掉私人内容再问。", kind="clarification")
            else:
                # One non-tool recovery only for safe, opted-in general turns with no usable reply.
                # No retry on provider rate limits, timeout, auth or disabled settings.
                if self.routed_local or model_code == "MODEL_INVALID_RESPONSE":
                    self.routed_local = False
                    remaining = min(10.0, model_deadline - time.monotonic())
                    if remaining >= 2.0:
                        answer, reason = self.service.public.recover_general(
                            text, public_history=model_context, timeout=remaining,
                        )
                        if answer is not None:
                            self._cloud_answer(text, answer)
                            return None
                        self._degrade_public(reason, "本次没有可显示的在线回答。")
                    else:
                        self._degrade_public("MODEL_TIMEOUT", "本次没有可显示的在线回答。")
                self._general_fallback(text, intent.public_hint)
        elif intent.alternative_period is None and (intent.kind in ("outgoing_clarify", "incoming_clarify") or (
            intent.kind in ("outgoing_to_party", "counterparty_income") and intent.counterparty is None
        )):
            outgoing = intent.kind in ("outgoing_clarify", "outgoing_to_party")
            kind = "outgoing_to_party" if outgoing else "counterparty_income"
            self.remember_counterparty_scope(replace(intent, kind=kind))
            source = self.counterparty_prompt_source(kind)
            label = source["label"]
            self.say(f"请直接回复账本上的{label}名称，例如「{label}是某某单位」。"
                     "我会沿用这一轮的账期和方向。请勿提供账号或卡号。", kind="clarification",
                     sources=[source])
        elif intent.kind == "counterparty_context_needed":
            self.say("请说明要查你转给对方的金额，还是对方转给你的金额。可以加上日期或月份。", kind="clarification")
        elif intent.kind == "detail_clarify":
            self.say("请指定一个明确的日期、账单范围或对方名称，再查本人已导入且确认的记录。"
                     "例如「查昨天的退款」或「查 11 月 12 日的微信消费」。", kind="clarification")
        elif intent.kind == "protected_detail":
            self.say("这条问题还不能唯一确定交易。可以说出具体日期和来源，"
                     "例如「查昨天的微信消费」，或打开流水页核对对应订单；无需复制完整订单号。", kind="clarification")
        elif intent.kind == "protected":
            self.say("这条内容可能涉及私人信息，原始内容未发给 DeepSeek。请勿粘贴密码、凭据或完整账单。"
                     "如想查归账账本，可直接给出月份和指标，例如「本月最大的一笔消费」。", kind="clarification")
        elif intent.kind == "bill_flow":
            self._bill_flow()
        elif intent.kind == "sync_instructions":
            self.say("若想发起同步，请继续说清平台和账期，比如「导入支付宝前三个月账单」，我会先让你核对。"
                     "公网不能拉起本机采集；你可从官方入口导出文件再上传待核对。",
                     sources=[{"id": "kb_sync", "label": "本机账单同步"}])
        elif intent.kind == "import_instructions":
            self.say("在支付平台或银行的官方页面导出本人账单；在归账的导入页选择来源和文件，再到待核对检查月份、金额与分类。"
                     "不要把账号密码或验证码交给归账。",
                     sources=[{"id": "kb_sync", "label": "官方文件导入说明"}])
        elif intent.kind == "clarify":
            needed = {
                "daily_detail": "想查具体哪一天？可以加上来源和分类，例如「查昨天的支付宝退款」。",
                "outgoing_to_party": "请把收款方和要查的方向写在同一句里，例如「查本月我给某单位转了多少钱」。",
                "counterparty_income": "请把付款方、方向和所需账期写在同一句里，例如「某单位本月给我转了多少钱」。",
                "rank": "要排消费、收入还是退款？例如「上个月最大的三笔收入」。",
                "aggregate": "请给出要统计的账期和指标，例如「本月净支出是多少」。",
            }
            hint = needed.get(ledger_plan.operation) if self.private_preview and ledger_plan is not None else None
            self.say(hint or "请明确一个操作，或提供账期、平台与分类。例如：本月净支出是多少？", kind="clarification")
        elif intent.alternative_period:
            start, end = intent.alternative_period
            self.choose("最近几个月是否包含本月？请选择实际账期。", [
                (f"不含本月：{intent.month} 至 {intent.end_month}",
                 replace(intent, alternative_period=None), account_id),
                (f"包含本月：{start} 至 {end}",
                 replace(intent, month=start, end_month=end, alternative_period=None), account_id),
            ])
        elif intent.kind in tools.QUERY_OPERATIONS:
            # Trust explicit locally validated slots over an AI guess. Any mismatch stays local.
            agreed = ledger_plan is None or ledger_plan.operation == tools.QUERY_OPERATIONS[intent.kind]
            if not agreed:
                self.routed_local = False
            with self.service.factory() as db:
                result = tools.query_bills(db, self.user_id, self.service.key, intent, today=self.today)
            # Do not hold a DB transaction or send a model call while identity/date is unresolved.
            if result.choices:
                self.remember_counterparty_scope(intent)
                self.choose(result.text, [
                    (f"使用账本名称：{label}", replace(intent, counterparty=label, counterparty_exact=True), None)
                    for label in result.choices
                ], sources=[self.counterparty_prompt_source(intent.kind)])
            else:
                analysis = None
                sources = [tools.LEDGER_SOURCE]
                if (self.input.kind == "user_text" and self.input.allow_cloud is True
                    and self.input.allow_ledger_analysis is True and result.facts is not None):
                    if self.routed_local and agreed and utcnow() < self.room.absolute:
                        remaining = min(10.0, model_deadline - time.monotonic())
                        comment, code = self.service.public.explain_ledger(result.facts, timeout=remaining)
                        if comment is not None and not code:
                            analysis = dict(status="answered", text=comment)
                            sources.append({"id":"deepseek_ledger_explanation", "label":"DeepSeek 解读 · 已核对金额"})
                        else:
                            analysis = dict(status="unavailable", text=None, code=code or "MODEL_INVALID_RESPONSE")
                    elif selected is None and (model_code or not self.routed_local or not agreed):
                        analysis = dict(status="unavailable", text=None, code=model_code or "MODEL_INVALID_RESPONSE")
                self.say(result.text, chart=result.chart, sources=sources, ledger_analysis=analysis)
                if intent.kind in ("monthly","top","daily_detail") or result.selected_label is not None:
                    self.room.last = replace(intent, counterparty=result.selected_label, counterparty_exact=True
                                             ) if result.selected_label is not None else intent
                    self.room.last_lane = "ledger_query"
                elif intent.kind in ("outgoing_to_party", "counterparty_income"):
                    self.remember_counterparty_scope(intent, ask_for_name=False)
        elif intent.kind in ("sync", "rule"):
            with self.service.factory() as db:
                if intent.kind == "sync":
                    return self._sync(db, intent, account_id)
                return self._rule(db, intent)
        return None

    def _cloud_answer(self, text, answer):
        self.room.choices = {}
        self.room.choice_labels = {}
        self.room.choice_id = None
        self.routed_local = False
        self.mode = "cloud_public"
        self.degradation = None
        self.say(answer)
        if utcnow() < self.room.absolute:
            self.room.last_lane = "public"
            pair = knowledge.public_memory_pair(text, answer)
            if pair is not None:
                self.room.public_memory.append(pair)
                window = knowledge.public_memory_window(self.room.public_memory)
                self.room.public_memory.clear()
                self.room.public_memory.extend(window)

    def _help(self, text):
        hits = knowledge.search(text)
        if not hits:
            self.say("可以询问净支出、跨源对账、自动同步、分类规则或隐私保护。", kind="clarification")
            return
        self.say(hits[0]["answer"], sources=[{"id": hit["id"], "label": hit["title"]} for hit in hits])

    def _degrade_public(self, reason, fallback_label):
        messages = {
            "MODEL_CONSENT_REQUIRED": "本轮未允许 DeepSeek，",
            "MODEL_DISABLED": "服务端未开启 DeepSeek，",
            "MODEL_NOT_CONFIGURED": "服务端缺少有效的 DeepSeek 配置，",
            "MODEL_AUTH_FAILED": "DeepSeek 拒绝了本次凭据或权限，",
            "MODEL_TIMEOUT": "DeepSeek 等待超时，",
            "MODEL_RATE_LIMITED": "DeepSeek 暂时繁忙，",
            "MODEL_UNAVAILABLE": "DeepSeek 暂不可用，",
            "MODEL_INVALID_RESPONSE": "DeepSeek 回复格式无效，",
            "MODEL_PRIVATE_LOCAL_ONLY": "本轮可能涉及私人信息，",
        }
        code = reason if reason in messages else "MODEL_UNAVAILABLE"
        self.degradation = {"code": code, "message": messages[code] + fallback_label}

    def _public_help(self, topic, allow_cloud=True):
        response, reason = (self.service.public.answer(topic) if allow_cloud else
                            (None, "MODEL_CONSENT_REQUIRED"))
        if response is not None and reason is None:
            self.mode = "cloud_public"
            self.say(response)
            return
        self._degrade_public(reason, "已使用本地建议。")
        self.say(knowledge.PUBLIC_TOPICS[topic][1])

    def _general_fallback(self, text, topic):
        reason = (self.degradation or {}).get("code", "MODEL_CONSENT_REQUIRED")
        if topic in knowledge.PUBLIC_TOPICS:
            self._degrade_public(reason, "已使用本地建议。")
            self.say(knowledge.PUBLIC_TOPICS[topic][1])
        elif text.strip("。！!?？，, ").lower() in {"你好", "您好", "嗨", "hi", "hello"}:
            self._degrade_public(reason, "已使用本地助手。")
            self.say("你好！可以问我日常问题，也可以查归账里的已确认账单，或说清平台和月份让归账准备导入。")
        else:
            self._degrade_public(reason, "目前没有在线回答。")
            self.say("我暂时没法在线回答这个日常问题。归账的查账和导入功能仍可使用。", kind="notice")

    def _bill_flow(self):
        self.choose("你希望先做哪一步？还没有创建同步或导入任务。", [
            (f"看 {self.current} 已确认账单汇总", Intent("monthly", month=self.current, end_month=self.current), None),
            ("我想发起账单同步", Intent("sync_instructions"), None),
            ("查看账单导出和上传说明", Intent("import_instructions"), None),
        ])

    def _sync(self, db, intent, account_id):
        source_help = [{"id": "kb_sync", "label": "本机账单同步"}]
        if not self.local:
            self.say("当前公网页面不能拉起本机桌面助手。请在本机归账发起同步，或从官方入口导出所选账期文件后上传到归账待核对。",
                     kind="notice", sources=source_help)
            return None
        if intent.source == Source.wechat.value and intent.month != intent.end_month:
            self.say("微信一次仅支持一个月。请选择单月同步，或按官方流程分月导出后上传待核对。此次未创建同步任务。",
                     kind="notice", sources=source_help)
            return None
        if intent.source is None:
            self.choose("请选择账单来源。", [(label, replace(intent, source=code, account_hint=""), None)
                                             for code, label in SOURCES.items()])
            return None
        if intent.source == Source.bank.value and account_id is None:
            cards = tools.sync_accounts(db, self.user_id, self.service.key)
            matches = tools.matching_accounts(cards, intent.account_hint)
            if len(matches) != 1:
                if not cards:
                    self.say("请先在银行账户页添加启用且填写尾号的平安借记卡。", kind="notice")
                else:
                    self.choose("请选择本人平安借记卡。", [
                        (tools.account_display(card), replace(intent, account_hint=""), card.id)
                        for card in matches or cards
                    ])
                return None
            account_id = matches[0].id
        intent = replace(intent, account_hint="")
        account = tools.validate_sync(db, self.user_id, self.service.key, intent, self.current, True, account_id)
        return self.freeze("sync_statement", intent, {
            "source": intent.source, "account_display": tools.account_display(account) if account else None,
            "start_month": intent.month, "end_month": intent.end_month, "review_required": True,
            "verification": "如需验证，请本人在官方窗口完成；采集后先待核对。",
        }, account_id)

    def _rule(self, db, intent):
        if not intent.merchant or intent.category == "pending":
            self.say("请提供具体商户和有效类别，例如把微信里的瑞幸咖啡设为餐饮。", kind="clarification")
            return None
        if intent.source is None:
            self.choose("请选择规则适用的账单来源。", [
                (label, replace(intent, source=source), None) for source, label in SOURCES.items()
            ])
            return None
        name = tools.rule_name(intent.source, intent.merchant)
        if intent.category is None:
            self.choose("请选择分类。", [(label, replace(intent, category=code), None)
                                          for code, label in CATEGORY_NAMES.items() if code != "pending"])
            return None
        match = tools.existing_rule(db, self.user_id, self.service.key, intent.source, name)
        if match is not None:
            text = "已有相同规则。" if match[0].enabled and match[1] == intent.category else "此商户已有不同或停用的规则，请前往分类规则页核对。"
            self.say(text, kind="notice")
            return None
        return self.freeze("create_rule", replace(intent, merchant=name), {
            "source": intent.source, "merchant": name, "category": intent.category, "effect": "仅影响后续导入",
        })

    def execute(self, approved):
        if not approved:
            self.say("已取消本次操作。", kind="notice")
            return
        proposal = self.proposal
        assert proposal is not None
        if proposal.expiry <= utcnow():
            raise ApiError("ASSISTANT_EXPIRED", 410, "确认卡已过期。")
        with self.service.factory() as db:
            session = db.scalar(select(models.UserSession).join(models.User).where(
                models.UserSession.id == self.session_id, models.UserSession.user_id == self.user_id,
                models.UserSession.expires_at > utcnow(), models.User.is_active.is_(True),
            ))
            if session is None:
                raise ApiError("AUTH_REQUIRED", 401, "登录已过期。")
            intent = proposal.intent
            if intent.kind == "rule":
                self.say(tools.write_confirmed_rule(db, self.user_id, self.service.key, intent), kind="notice",
                         sources=[{"id": "classification_rules", "label": "分类规则"}])
                return
            tools.validate_sync(db, self.user_id, self.service.key, intent, self.current, self.local, proposal.account_id)
        self.say("已授权本次采集，将打开同步页检查助手。", kind="notice", action={
            "action_id": proposal.id, "kind": "start_sync", "route": "/auto-sync",
            "expires_at": min(utcnow() + timedelta(seconds=60), self.room.expires), "request_id": uid(),
            "params": {"source": intent.source, "start_month": intent.month, "end_month": intent.end_month,
                       "account_id": proposal.account_id, "require_review": True},
        })
