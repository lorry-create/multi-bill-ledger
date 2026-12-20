import copy
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import models
from app.assistant.intent import interpret, offset_month, safe_general_question
from app.assistant.knowledge import ENDPOINT, PUBLIC_TOPICS, PublicAdvice
from app.config import load_settings
from app.crypto import encrypt_json
from app.db import Base, utcnow
from app.security import hash_password
from app.services.dedupe import CST

BASE = "/api/assistant/conversations"
PASSWORD = "AssistantDemo@123"


class AssistantTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        database_url = f"sqlite+pysqlite:///{Path(temp.name, 'ai.db').as_posix()}"
        with patch.dict(os.environ, APP_ENV="test", SESSION_SECRET="synthetic-session-only",
                        DATABASE_URL=database_url, DATA_ENCRYPTION_KEY="synthetic-key-only",
                        ASSISTANT_DEEPSEEK_ENABLED="0", ASSISTANT_DEEPSEEK_API_KEY=""):
            from app.main import create_app

            settings = replace(load_settings(), import_worker_enabled=False, cookie_secure=False, deepseek_api_key="")
            self.app = create_app(settings)
        Base.metadata.create_all(self.app.state.engine)
        self.addCleanup(self.app.state.engine.dispose)
        self.month = utcnow().astimezone(CST).strftime("%Y-%m")
        self.owner = str(uuid4())
        self.bob = str(uuid4())
        with self.app.state.session_factory() as db:
            db.add_all([models.User(id=id, username=name, password_hash=hash_password(PASSWORD), is_active=True)
                        for id, name in ((self.owner, "assistant-a"), (self.bob, "assistant-b"))])
            db.flush()
            for id, name, amount, flow, category in [
                (self.owner, "合成商户甲", 12000, "expense", "dining"),
                (self.owner, "合成商户乙", 3000, "expense", "transport"),
                (self.owner, "合成商户甲", 2000, "refund", "dining"),
                (self.owner, "合成转账", 99999, "transfer", "other"),
                (self.bob, "乙用户不可见", 888888, "expense", "dining"),
            ]:
                txn = str(uuid4())
                db.add(models.Transaction(id=txn, user_id=id, month_index=self.month, source="wechat",
                    status="confirmed", flow_type=flow, category=category, dedupe_digest=txn,
                    encrypted_payload=encrypt_json(settings.data_encryption_key, {
                        "amount_fen": amount, "flow_type": flow, "category": category, "currency": "CNY",
                        "merchant": name, "description": "不能外发的合成敏感摘要",
                        "occurred_at": self.month + "-01T09:00:00+08:00",
                    })))
            db.commit()
        self.a, self.h = self.login("assistant-a")
        self.b, self.bh = self.login("assistant-b")

    def login(self, name):
        client = TestClient(self.app)
        self.addCleanup(client.close)
        response = client.post("/api/auth/login", json={"username": name, "password": PASSWORD})
        self.assertEqual(200, response.status_code, response.text)
        return client, {"X-CSRF-Token": response.json()["csrf_token"]}

    def open(self):
        r = self.a.post(BASE, headers=self.h, json={})
        self.assertEqual(201, r.status_code, r.text)
        return f"{BASE}/{r.json()['conversation_id']}"

    def ask(self, base, text, revision=0, cloud=None, analysis=None):
        item = {"kind": "user_text", "text": text}
        if cloud is not None:
            item["allow_cloud"] = cloud
        if analysis is not None:
            item["allow_ledger_analysis"] = analysis
        return self.a.post(base + "/messages", headers=self.h, json={
            "request_id": str(uuid4()), "expected_revision": revision, "input": item,
        })

    def decide(self, base, pending, revision, decision="confirm", request_id=None):
        return self.a.post(f"{base}/actions/{pending['action_id']}/decision", headers=self.h, json={
            "request_id": request_id or str(uuid4()), "expected_revision": revision, "decision": decision,
        })

    def count(self, model):
        with self.app.state.session_factory() as db:
            return db.scalar(select(func.count()).select_from(model))

    def test_local_rank_category_report_and_knowledge(self):
        base = self.open()
        with patch("app.assistant.knowledge._default_transport", side_effect=AssertionError("private egress")):
            reply = self.ask(base, "本月最大几笔消费")
            self.assertEqual(200, reply.status_code, reply.text)
            self.assertEqual("local", reply.json()["mode"])
            message = reply.json()["message"]
            self.assertEqual([12000, 3000], [p["value_fen"] for p in message["chart"]["points"]])
            self.assertNotIn("乙用户", reply.text)
            detail = self.ask(base, "本月餐饮净支出多少", 1).json()["message"]["text"]
            self.assertIn("100.00", detail)
            report = self.a.get("/api/reports/monthly", params={"month": self.month}).json()
            self.assertEqual(13000, report["totals"]["net_expense_fen"])
            summary = self.ask(base, "本月净支出是多少", 2).json()["message"]["text"]
            self.assertIn("130.00", summary)
            answer = self.ask(base, "净支出为什么和原始支出不一样", 3)
            self.assertIn("毛支出－退款", answer.json()["message"]["text"])
            self.assertIn("kb_net", answer.text)

    def test_platform_filters_and_chart_values_reuse_confirmed_scope(self):
        base = self.open()
        no_alipay = self.ask(base, "本月支付宝净支出是多少")
        self.assertEqual(200, no_alipay.status_code, no_alipay.text)
        self.assertIn("支付宝净支出 ¥0.00", no_alipay.json()["message"]["text"])
        trend = self.ask(base, "本月微信净支出趋势", 1).json()["message"]["chart"]
        self.assertEqual("line", trend["kind"])
        self.assertEqual(13000, sum(point["value_fen"] for point in trend["points"]))
        share = self.ask(base, "本月餐饮占比", 2).json()["message"]["chart"]
        self.assertEqual("donut", share["kind"])
        self.assertEqual([12000, 3000], [point["value_fen"] for point in share["points"]])
        compare = self.ask(base, "本月净支出和上月对比", 3).json()["message"]
        self.assertIn("本月至今", compare["text"])
        self.assertEqual([0, 13000], [point["value_fen"] for point in compare["chart"]["points"]])

    def test_cookie_csrf_and_login_session_isolation(self):
        base = self.open()
        request = {"request_id": str(uuid4()), "expected_revision": 0,
                   "input": {"kind": "user_text", "text": "本月最大几笔消费"}}
        r = self.a.post(base + "/messages", json=request)
        self.assertEqual(403, r.status_code)
        self.assertEqual("private, no-store", r.headers["cache-control"])
        self.assertEqual(404, self.b.post(base + "/messages", headers=self.bh, json=request).status_code)
        other, headers = self.login("assistant-a")
        self.assertEqual(404, other.get(base).status_code)
        self.assertEqual(404, other.post(base + "/messages", headers=headers, json=request).status_code)
        bad = copy.deepcopy(request)
        bad["user_id"] = self.bob
        self.assertEqual(422, self.a.post(base + "/messages", headers=self.h, json=bad).status_code)

    def test_rule_consent_is_one_time_and_channel_is_blocked(self):
        base = self.open()
        turn = self.ask(base, "把微信里的瑞幸咖啡设成餐饮分类规则")
        self.assertEqual(200, turn.status_code, turn.text)
        pending = turn.json()["message"]["pending_action"]
        self.assertEqual("瑞幸咖啡", pending["preview"]["merchant"])
        self.assertEqual(0, self.count(models.ClassificationRule))
        self.assertEqual(404, self.b.get(base).status_code)
        request = str(uuid4())
        result = self.decide(base, pending, 1, request_id=request)
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual(result.json(), self.decide(base, pending, 1, request_id=request).json())
        self.assertEqual(1, self.count(models.ClassificationRule))
        self.assertEqual(5, self.count(models.Transaction))
        blocked = self.ask(base, "把微信里的财付通设成餐饮分类规则", 2)
        self.assertEqual(422, blocked.status_code)
        self.assertEqual("ASSISTANT_CHANNEL_MERCHANT", blocked.json()["error"]["code"])
        other_channel = self.ask(base, "把微信里的支付宝（中国）设成餐饮分类规则", 2)
        self.assertEqual(422, other_channel.status_code)
        self.assertEqual("ASSISTANT_CHANNEL_MERCHANT", other_channel.json()["error"]["code"])

    def test_sync_confirm_only_issues_review_action(self):
        response = self.a.post("/api/accounts", headers=self.h, json={
            "bank_code":"pingan", "alias":"合成工资卡", "account_type":"debit", "card_last4":"4818",
        })
        self.assertEqual(201, response.status_code, response.text)
        base = self.open()
        proposal = self.ask(base, "帮我导入当前月平安银行账单")
        self.assertEqual(200, proposal.status_code, proposal.text)
        self.assertEqual(0, self.count(models.SyncRun))
        pending = proposal.json()["message"]["pending_action"]
        self.assertEqual(self.month, pending["preview"]["start_month"])
        dispatch = self.decide(base, pending, 1)
        self.assertEqual(200, dispatch.status_code, dispatch.text)
        action = dispatch.json()["message"]["client_action"]
        self.assertEqual("/auto-sync", action["route"])
        self.assertEqual(response.json()["id"], action["params"]["account_id"])
        self.assertTrue(action["params"]["require_review"])
        self.assertEqual(0, self.count(models.SyncRun))

    def test_ambiguous_sync_period_and_compound_rule_never_create_cards(self):
        base = self.open()
        for revision, text in enumerate(("同步 2025-09、2025-10、2025-11 的平安银行账单",
                                          "把微信里的瑞幸咖啡设为餐饮并把星巴克设为餐饮")):
            response = self.ask(base, text, revision)
            self.assertEqual(200, response.status_code, response.text)
            message = response.json()["message"]
            self.assertEqual("clarification", message["kind"])
            self.assertIsNone(message["pending_action"])
        self.assertEqual(0, self.count(models.SyncRun))
        self.assertEqual(0, self.count(models.ClassificationRule))

    def test_cancel_expiry_and_confirm_error_dont_write(self):
        base = self.open()
        proposed = self.ask(base, "把微信里的瑞幸咖啡设成餐饮分类规则").json()["message"]["pending_action"]
        self.assertEqual(200, self.decide(base, proposed, 1, "cancel").status_code)
        self.assertEqual(410, self.decide(base, proposed, 2).status_code)
        second = self.ask(base, "把微信里的瑞幸咖啡设成餐饮分类规则", 2).json()["message"]["pending_action"]
        room = self.app.state.assistant.rooms[base.rsplit("/", 1)[-1]]
        room.action.expiry = utcnow() - timedelta(seconds=1)
        self.assertEqual(410, self.decide(base, second, 3).status_code)
        self.assertEqual(0, self.count(models.ClassificationRule))

    def ask_public(self, base, topic, revision=0, **extra):
        return self.a.post(base + "/messages", headers=self.h, json={
            "request_id": str(uuid4()), "expected_revision": revision,
            "input": {"kind": "public_topic", "topic": topic, **extra},
        })

    def test_cloud_public_dedicated_allowlist_and_real_reply_with_fake_transport(self):
        self.app.state.assistant.public.enabled = True
        self.app.state.assistant.public.key = "synthetic-only"
        base = self.open()
        fake = {"choices": [{"finish_reason": "stop", "message": {"content": '{"answer":"先给弹性消费定周上限。"}'}}]}
        with patch("app.assistant.knowledge._default_transport", return_value=(200, fake)) as outbound:
            self.assertEqual(200, self.ask(base, "净支出为什么少了 我的卡号 1234567890").status_code)
            for ask, excerpt, reason in (("日常消费怎么控制", "周限额", "MODEL_CONSENT_REQUIRED"),
                                         ("怎么省钱", "储蓄", "MODEL_CONSENT_REQUIRED"),
                                         ("你能做什么", "已确认账单", None), ("你好", "已确认账单", "MODEL_CONSENT_REQUIRED")):
                rev = self.a.get(base).json()["revision"]
                reply = self.ask(base, ask, rev)
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual(reason, (reply.json()["degradation"] or {}).get("code"))
                self.assertIn(excerpt, reply.json()["message"]["text"])
            self.assertEqual(422, self.ask_public(base, "saving", 5, text="私人账单不出站").status_code)
            self.assertEqual(422, self.ask_public(base, "arbitrary-merchant-123456", 5).status_code)
            outbound.assert_not_called()
            answer = self.ask_public(base, "saving", 5)
        self.assertEqual(200, answer.status_code, answer.text)
        self.assertEqual("cloud_public", answer.json()["mode"])
        self.assertIsNone(answer.json()["degradation"])
        self.assertEqual("先给弹性消费定周上限。", answer.json()["message"]["text"])
        self.assertIsNone(answer.json()["message"]["pending_action"])
        self.assertIsNone(answer.json()["message"]["client_action"])
        outbound.assert_called_once()
        url, headers, payload, timeout = outbound.call_args.args
        self.assertEqual(ENDPOINT, url)
        self.assertEqual("Bearer synthetic-only", headers["Authorization"])
        self.assertEqual("deepseek-flash", payload["model"])
        self.assertEqual(PUBLIC_TOPICS["saving"][0], payload["messages"][1]["content"])
        self.assertEqual(2, len(payload["messages"]))
        for bad in ("1234567890", "13000", "不能外发", "合成商户", self.owner, "私人账单"):
            self.assertNotIn(bad, str(payload))
        self.assertLessEqual(timeout, 5)
        self.assertEqual(0, self.count(models.SyncRun))

    def test_provider_degradations_never_emit_action(self):
        base = self.open()
        self.app.state.assistant.public.enabled = True
        absent = self.ask_public(base, "saving")
        self.assertEqual("MODEL_NOT_CONFIGURED", absent.json()["degradation"]["code"])
        self.assertIsNone(absent.json()["message"]["client_action"])
        self.app.state.assistant.public.enabled = True
        self.app.state.assistant.public.key = "synthetic-only"
        for rev, stub, expected in (
            (1, (429, {}), "MODEL_RATE_LIMITED"), (2, (503, {}), "MODEL_UNAVAILABLE"),
            (3, (200, {"choices":[{"message":{"content":"   "}}]}), "MODEL_INVALID_RESPONSE"),
            (4, (200, {"choices":[{"message":{"content":
                 '{"answer":"not permitted", "action":"start_sync"}'}}]}), "MODEL_INVALID_RESPONSE"),
            (5, (200, {"choices":[{"message":{"content": '{"answer":"   "}'}}]}),
             "MODEL_INVALID_RESPONSE"),
            (6, (401, {}), "MODEL_AUTH_FAILED"), (7, (403, {}), "MODEL_AUTH_FAILED"),
        ):
            with patch("app.assistant.knowledge._default_transport", return_value=stub):
                result = self.ask_public(base, "saving", rev)
            self.assertEqual(200, result.status_code, result.text)
            self.assertEqual("local", result.json()["mode"])
            self.assertEqual(expected, result.json()["degradation"]["code"])
            self.assertIsNone(result.json()["message"]["pending_action"])
            self.assertIsNone(result.json()["message"]["client_action"])
        advisor = PublicAdvice("synthetic", True)
        for error, code in ((TimeoutError(), "MODEL_TIMEOUT"), (ConnectionError(), "MODEL_UNAVAILABLE")):
            with patch("app.assistant.knowledge._default_transport", side_effect=error):
                self.assertEqual((None, code), advisor.answer("saving"))

    @staticmethod
    def router_response(route, **kwargs):
        return 200, {"choices":[{"finish_reason":"stop","message":{
            "content":json.dumps({"route":route, **kwargs}, ensure_ascii=False),
        }}]}

    def test_router_is_first_for_general_and_ordinary_questions_without_local_parser(self):
        base = self.open()
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-only"
        with patch("app.assistant.knowledge._default_transport",
                   return_value=self.router_response("answer", answer="通用问题的测试答复。")) as outbound, \
                patch("app.assistant.sessions.interpret", side_effect=AssertionError("provider route must come first")):
            for rev, query in enumerate(("今日天气怎么样", "为什么天空是蓝色的", "如何提高财政支出效率", "你好",
                                         "你能做什么", "我想做个预算，能给点建议吗？")):
                with self.subTest(query=query):
                    reply = self.ask(base, query, rev, cloud=True)
                    self.assertEqual(200, reply.status_code, reply.text)
                    self.assertEqual("cloud_public", reply.json()["mode"])
                    self.assertEqual("通用问题的测试答复。", reply.json()["message"]["text"])
                    url, _, payload, timeout = outbound.call_args.args
                    self.assertEqual(ENDPOINT, url)
                    self.assertEqual(query, payload["messages"][-1]["content"])
                    self.assertIn("禁止编造实时结果", payload["messages"][0]["content"])
                    self.assertLessEqual(len(payload["messages"]), 8)
                    self.assertEqual(0, (len(payload["messages"]) - 2) % 2)
                    self.assertEqual(18, timeout)
                    self.assertNotIn("tools", payload)
                    self.assertIsNone(reply.json()["message"]["client_action"])
                    self.assertIsNone(reply.json()["message"]["pending_action"])
        self.assertEqual(6, outbound.call_count)

    def test_router_fallback_and_strict_route_schema_never_emit_action(self):
        base = self.open()
        with patch("app.assistant.knowledge._default_transport", side_effect=AssertionError("not authorized")):
            strict = self.ask(base, "今日天气怎么样", 0, cloud="true")
            self.assertEqual(422, strict.status_code, strict.text)
            without = self.ask(base, "今日天气怎么样", 0)
            self.assertEqual("MODEL_CONSENT_REQUIRED", without.json()["degradation"]["code"])
            decline = self.ask(base, "最近花钱有点多，想收一收。", 1, cloud=False)
            self.assertEqual("MODEL_CONSENT_REQUIRED", decline.json()["degradation"]["code"])
            self.assertIn("周限额", decline.json()["message"]["text"])
            disabled = self.ask(base, "我想开始攒钱，有什么简单的办法？", 2, cloud=True)
            self.assertEqual("MODEL_DISABLED", disabled.json()["degradation"]["code"])
        self.app.state.assistant.public.enabled = True
        self.app.state.assistant.public.key = "synthetic-only"
        for rev, stub, error in (
            (3, (429, {}), "MODEL_RATE_LIMITED"),
            (4, self.router_response("local_ledger", args={"source":"alipay","start_month":"2026-01"}), "MODEL_INVALID_RESPONSE"),
            (5, self.router_response("write", amount=123), "MODEL_INVALID_RESPONSE"),
            (6, self.router_response("answer", answer=""), "MODEL_INVALID_RESPONSE"),
        ):
            with patch("app.assistant.knowledge._default_transport", return_value=stub) as outbound:
                reply = self.ask(base, "今日天气怎么样", rev, cloud=True)
            self.assertEqual(200, reply.status_code, reply.text)
            self.assertEqual(error, reply.json()["degradation"]["code"])
            self.assertEqual("local", reply.json()["mode"])
            self.assertIsNone(reply.json()["message"]["pending_action"])
            self.assertIsNone(reply.json()["message"]["client_action"])
            self.assertEqual(1 if error == "MODEL_RATE_LIMITED" else 2, outbound.call_count)
        self.assertEqual(0, self.count(models.SyncRun))

    def test_exact_spending_rank_and_private_details_are_routed_before_local_parser(self):
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-only"
        base = self.open()
        query = "我想查询一下最近花费最多的一笔是哪一笔"
        with patch("app.assistant.knowledge._default_transport",
                   return_value=self.router_response("local_ledger")) as outbound:
            def not_before_provider(text, current, last, *, today=None):
                self.assertGreater(outbound.call_count, 0)
                return interpret(text, current, last, today=today)
            with patch("app.assistant.sessions.interpret", side_effect=not_before_provider):
                result = self.ask(base, query, 0, cloud=True)
            self.assertEqual(200, result.status_code, result.text)
            self.assertEqual("local", result.json()["mode"])
            message = result.json()["message"]
            self.assertEqual([12000], [x["value_fen"] for x in message["chart"]["points"]])
            self.assertIn("120.00", message["text"])
            self.assertEqual(["ledger_report","deepseek_intent"], [x["id"] for x in message["sources"]])
            prompt = outbound.call_args.args[2]["messages"][1]["content"]
            self.assertNotIn(query, prompt)
            self.assertIn("查看本人账本或交易", json.loads(prompt)["hints"])
            self.assertNotIn("合成商户", str(outbound.call_args.args[2]))
            queries = ("查一下这笔订单 ORDER-DEMO-F1CT123", "昨天那笔花了多少", "我昨天在全家刷了五十块，是什么类别",
                       "本月餐饮占比", "把微信里的瑞幸咖啡设为餐饮并把星巴克设为餐饮",
                       "我昨天在全家买咖啡花了十块", "我的交易尾号8891", "帮我理解这个 token=abcdefg",
                       "我的电话是 13800138000", "ORDER-TEST-ABC123")
            for rev, guarded in enumerate(queries, 1):
                with self.subTest(guarded=guarded):
                    self.assertFalse(safe_general_question(guarded))
                    response = self.ask(base, guarded, rev, cloud=True)
                    self.assertEqual(200, response.status_code, response.text)
                    self.assertEqual("local", response.json()["mode"])
                    self.assertIsNone(response.json()["message"]["client_action"])
                    self.assertIsNone(response.json()["message"]["pending_action"])
                    payload = outbound.call_args.args[2]
                    self.assertEqual("privacy_abstraction", json.loads(payload["messages"][1]["content"])["kind"])
                    for private_piece in (query, guarded, "ORDER-DEMO-F1CT123", "全家", "瑞幸", "五十",
                                          "星巴克", "8891", "abcdefg", "13800138000", "ABC123",
                                          "合成商户", self.owner, "120.00"):
                        self.assertNotIn(private_piece, str(payload))
            self.assertEqual(1 + len(queries), outbound.call_count)

    def test_cloud_import_local_confirmation_replayed_once_and_bad_answer_overridden(self):
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-only"
        base = self.open()
        text = "导入支付宝前三个月账单"
        request = {"request_id":str(uuid4()), "expected_revision":0,
                   "input":{"kind":"user_text","text":text,"allow_cloud":True}}
        with patch("app.assistant.knowledge._default_transport",
                   return_value=self.router_response("local_ledger")) as outbound:
            def verify_first(original, current, last, *, today=None):
                outbound.assert_called_once()
                return interpret(original, current, last, today=today)
            with patch("app.assistant.sessions.interpret", side_effect=verify_first):
                reply = self.a.post(base + "/messages", headers=self.h, json=request)
            self.assertEqual(200, reply.status_code, reply.text)
            repeated = self.a.post(base + "/messages", headers=self.h, json=request)
            self.assertEqual(reply.json(), repeated.json())
            outbound.assert_called_once()
        message = reply.json()["message"]
        self.assertEqual("local", reply.json()["mode"])
        self.assertEqual(["deepseek_intent"], [x["id"] for x in message["sources"]])
        self.assertIsNone(message["client_action"])
        card = message["pending_action"]
        self.assertEqual(offset_month(self.month,-3), card["preview"]["start_month"])
        self.assertEqual(offset_month(self.month,-1), card["preview"]["end_month"])
        sent = outbound.call_args.args[2]["messages"][1]["content"]
        self.assertIn("账单导入或同步", json.loads(sent)["hints"])
        for private_piece in (text, "支付宝", self.month, self.owner):
            self.assertNotIn(private_piece, sent)
        self.assertEqual(0, self.count(models.SyncRun))
        confirm_id = str(uuid4())
        with patch("app.assistant.knowledge._default_transport", side_effect=AssertionError("approval is local")):
            approved = self.decide(base, card, 1, request_id=confirm_id)
            self.assertEqual(200, approved.status_code, approved.text)
            self.assertEqual(approved.json(), self.decide(base, card, 1, request_id=confirm_id).json())
        action = approved.json()["message"]["client_action"]
        self.assertEqual([], approved.json()["message"]["sources"])
        self.assertEqual(0, self.count(models.SyncRun))
        payload = {k: action["params"][k] for k in ("source","start_month","end_month","account_id")}
        payload["request_id"] = action["request_id"]
        queued = self.a.post("/api/sync/monthly-runs", headers=self.h, json=payload)
        self.assertEqual(202, queued.status_code, queued.text)
        self.assertEqual(queued.json(), self.a.post("/api/sync/monthly-runs", headers=self.h, json=payload).json())
        self.assertEqual(1, self.count(models.SyncRun))
        with patch("app.assistant.knowledge._default_transport",
                   return_value=self.router_response("answer", answer="已经自动进口了。")) as outbound:
            override = self.ask(base, text, 2, cloud=True)
        outbound.assert_called_once()
        self.assertEqual("local", override.json()["mode"])
        self.assertNotIn("自动进口", override.json()["message"]["text"])
        self.assertIsNone(override.json()["message"]["client_action"])
        self.assertIsNotNone(override.json()["message"]["pending_action"])
        self.assertEqual([], override.json()["message"]["sources"])
        self.assertEqual(1, self.count(models.SyncRun))

    def test_public_context_dialog_roles_bound_and_private_turn_does_not_mix(self):
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic"
        base = self.open()
        calls = []

        def mock_transport(_endpoint, _headers, payload, _timeout):
            calls.append(payload)
            prompt = payload["messages"][-1]["content"]
            if prompt.startswith('{"kind": "privacy_abstraction"'):
                return self.router_response("local_ledger")
            if "泄露示例" in prompt:
                return self.router_response("answer", answer="示例：账户尾号 9876，不应保存。")
            return self.router_response("answer", answer="牛肉丸口感紧实有弹性。")

        with patch("app.assistant.knowledge._default_transport", side_effect=mock_transport):
            first = self.ask(base, "请用一句话介绍潮汕牛肉丸。", 0, cloud=True)
            self.assertEqual("cloud_public", first.json()["mode"], first.text)
            follow = self.ask(base, "那它的口感呢？", 1, cloud=True)
            self.assertEqual("cloud_public", follow.json()["mode"], follow.text)
            self.assertEqual(["system","user","assistant","user"], [m["role"] for m in calls[1]["messages"]])
            self.assertEqual("请用一句话介绍潮汕牛肉丸。", calls[1]["messages"][1]["content"])
            self.assertIn("牛肉丸口感紧实有弹性", calls[1]["messages"][2]["content"])
            self.assertEqual("那它的口感呢？", calls[1]["messages"][-1]["content"])
            query = self.ask(base, "本月最大的一笔消费", 2, cloud=True)
            self.assertEqual("local", query.json()["mode"])
            self.assertEqual(2, len(calls[2]["messages"]))
            self.assertNotIn("牛肉丸", str(calls[2]))
            self.assertNotIn("本月最大的一笔消费", str(calls[2]))
            protected = self.ask(base, "多少钱？", 3, cloud=True)
            self.assertEqual("local", protected.json()["mode"])
            self.assertNotIn("牛肉丸", str(calls[3]))
            self.assertIsNone(protected.json()["message"]["chart"])
            self.ask(base, "为什么天空是蓝色的？", 4, cloud=True)
            latest = self.ask(base, "那它的颜色呢？", 5, cloud=True)
            self.assertEqual("cloud_public", latest.json()["mode"])
            self.assertNotIn("合成商户", str(calls[5]))
            self.assertNotIn("120.00", str(calls[5]))
            self.assertIn("为什么天空是蓝色的？", str(calls[5]))
            self.assertLessEqual(len(calls[5]["messages"]), 8)
            self.ask(base, "举一个泄露示例", 6, cloud=True)
            self.ask(base, "猫为什么爱太阳？", 7, cloud=True)
            self.assertNotIn("9876", str(calls[-1]))
            self.assertNotIn("举一个泄露示例", str(calls[-1]))
            self.assertEqual(8, len(calls))

    def test_incomplete_personal_transfer_queries_send_only_abstract_hints(self):
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic"
        base = self.open()
        prompts = ("我和合成对方甲最近的转账情况", "合成对方甲的所有转账", "合成对方甲汇款给我了吗")
        with patch("app.assistant.knowledge._default_transport", return_value=self.router_response(
                "answer", answer="这是不应使用的通用回答。")) as outbound:
            for rev, question in enumerate(prompts):
                response = self.ask(base, question, rev, cloud=True)
                self.assertEqual(200, response.status_code, response.text)
                self.assertEqual("local", response.json()["mode"])
                self.assertEqual("clarification", response.json()["message"]["kind"])
                packet = outbound.call_args.args[2]
                self.assertEqual("privacy_abstraction", json.loads(packet["messages"][-1]["content"])["kind"])
                self.assertNotIn("合成对方甲", str(packet))
        self.assertEqual(len(prompts), outbound.call_count)

    def test_public_memory_reset_opt_out_and_user_session_isolation(self):
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic"
        base = self.open()
        with patch("app.assistant.knowledge._default_transport",
                   return_value=self.router_response("answer", answer="这是上一个公开主题。")) as outbound:
            self.assertEqual(200, self.ask(base, "请介绍仙人掌。", 0, cloud=True).status_code)
            self.assertEqual(200, self.ask(base, "它怎么适应干旱？", 1, cloud=False).status_code)
            self.assertEqual(200, self.ask(base, "那新的话题呢？", 2, cloud=True).status_code)
            self.assertEqual(2, outbound.call_count)
            self.assertEqual(2, len(outbound.call_args.args[2]["messages"]))
            opened = self.b.post(BASE, headers=self.bh, json={}).json()["conversation_id"]
            other = self.b.post(f"{BASE}/{opened}/messages", headers=self.bh, json={
                "request_id":str(uuid4()),"expected_revision":0,
                "input":{"kind":"user_text","text":"开始新会话。","allow_cloud":True},
            })
            self.assertEqual(200, other.status_code, other.text)
            self.assertEqual(2, len(outbound.call_args.args[2]["messages"]))
            self.assertEqual(204, self.a.delete(base, headers=self.h).status_code)
            new = self.open()
            self.assertEqual(200, self.ask(new, "另一个主题。", 0, cloud=True).status_code)
            self.assertEqual(2, len(outbound.call_args.args[2]["messages"]))
            room_id = new.rsplit("/", 1)[-1]
            room = self.app.state.assistant.rooms[room_id]
            self.assertEqual(1, len(room.public_memory))
            self.app.state.assistant.revoke_session(room.owner[1])
            self.assertEqual(0, len(room.public_memory))
            self.assertNotIn(room_id, self.app.state.assistant.rooms)

    def test_ledger_followups_ascending_previous_month_source_and_read_scope(self):
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic"
        past = offset_month(self.month, -1)
        with self.app.state.session_factory() as db:
            for period, source, amount, kind, state in (
                (self.month, "alipay", 1500, "expense", "confirmed"),
                (self.month, "wechat", 10, "expense", "deleted"),
                (self.month, "wechat", 15, "refund", "confirmed"),
                (self.month, "wechat", 20, "transfer", "confirmed"),
                (past, "wechat", 3500, "expense", "confirmed"),
                (past, "alipay", 2000, "expense", "confirmed"),
            ):
                txn = str(uuid4())
                db.add(models.Transaction(id=txn, user_id=self.owner, month_index=period, source=source,
                    status=state, flow_type=kind, category="dining", dedupe_digest=txn,
                    encrypted_payload=encrypt_json(self.app.state.settings.data_encryption_key, {
                        "amount_fen": amount, "flow_type": kind, "category": "dining", "currency": "CNY",
                        "merchant": "私有合成交易", "description": "不可外发", "occurred_at":period+"-01T14:00:00+08:00",
                    })))
            db.commit()
        base = self.open()
        with patch("app.assistant.knowledge._default_transport",
                   return_value=self.router_response("local_ledger")) as outbound:
            for rev, (query, amount, period) in enumerate((
                ("本月最大的一笔消费", 12000, self.month),
                ("那最小的呢", 1500, self.month),
                ("那上个月呢", 2000, past),
                ("只看微信", 3500, past),
                ("刚才那条", 3500, past),
            )):
                result = self.ask(base, query, rev, cloud=True)
                self.assertEqual(200, result.status_code, result.text)
                msg = result.json()["message"]
                self.assertEqual([amount], [point["value_fen"] for point in msg["chart"]["points"]], query)
                self.assertEqual(period, msg["chart"]["period"]["start_month"])
                self.assertIsNone(msg["client_action"])
                payload = outbound.call_args.args[2]
                self.assertEqual(2, len(payload["messages"]))
                self.assertEqual("privacy_abstraction", json.loads(payload["messages"][-1]["content"])["kind"])
                for private in ("微信", "alipay", "私有合成交易", "不可外发", past, query):
                    self.assertNotIn(private, str(payload))
            self.assertEqual(5, outbound.call_count)

    def _write_fixture_rows(self, rows):
        with self.app.state.session_factory() as db:
            for month, source, amount, flow, merchant, category in rows:
                txn = str(uuid4())
                db.add(models.Transaction(id=txn, user_id=self.owner, month_index=month, source=source,
                    status="confirmed", flow_type=flow, category=category, dedupe_digest=txn,
                    encrypted_payload=encrypt_json(self.app.state.settings.data_encryption_key, {
                        "amount_fen": amount, "flow_type": flow, "category": category, "currency": "CNY",
                        "merchant": merchant, "description": "不可外发", "occurred_at":month+"-01T14:00:00+08:00",
                    })))
            db.commit()

    def test_ledger_income_refund_and_expense_charts_and_fluent_correction(self):
        self._write_fixture_rows([
            (self.month, "wechat", 76500, "income", "合成工资", "salary"),
            (self.month, "wechat", 96000, "expense", "合成采购", "shopping"),
            (self.month, "wechat", 3500, "refund", "合成退货1", "shopping"),
            (self.month, "wechat", 2200, "refund", "合成退货2", "shopping"),
        ])
        base = self.open()
        for rev, (question, metric, values, text) in enumerate((
            ("让我查看我最大的收入", "income", [76500], "合成工资"),
            ("查看本月最大的支出", "expense_amount", [96000], "合成采购"),
            ("我说的是收入是不是支出", "income", [76500], "合成工资"),
            ("本月三笔最大的退款", "refund", [3500, 2200, 2000], "退款"),
        )):
            reply = self.ask(base, question, rev)
            self.assertEqual(200, reply.status_code, reply.text)
            chart = reply.json()["message"]["chart"]
            self.assertEqual(("bar", metric, values), (chart["kind"],chart["metric"],[p["value_fen"] for p in chart["points"]]))
            self.assertIn(text, reply.json()["message"]["text"])
        self.assertEqual("general", interpret("收入是不是支出", self.month).kind)

    def test_ledger_totals_default_to_bar_retain_signed_zero_and_old_graphs(self):
        old = offset_month(self.month, -1)
        self._write_fixture_rows([
            (old, "alipay", 9000, "refund", "只有退款", "shopping"),
            (self.month, "wechat", 65000, "income", "合成到账", "salary"),
        ])
        base = self.open()
        for rev, (question, kind, metric, vals) in enumerate((
            ("本月微信收入", "bar", "income", [65000]),
            ("本月支付宝收入", "bar", "income", [0]),
            (f"{old}支付宝净支出", "bar", "net_expense", [-9000]),
            (f"{old}至{self.month}支付宝净支出", "bar", "net_expense", [-9000, 0]),
            ("本月餐饮占比", "donut", "gross_expense", [12000, 3000]),
        )):
            reply = self.ask(base, question, rev)
            self.assertEqual(200, reply.status_code, reply.text)
            chart = reply.json()["message"]["chart"]
            self.assertEqual((kind,metric,vals), (chart["kind"],chart["metric"],[p["value_fen"] for p in chart["points"]]))
            if vals == [0]:
                self.assertIn("没有符合条件",reply.json()["message"]["text"])
        trend = self.ask(base,"本月净支出趋势",5)
        self.assertEqual("line",trend.json()["message"]["chart"]["kind"])
        no_rank = self.ask(base,"本月支付宝最大的一笔收入",6)
        self.assertIsNone(no_rank.json()["message"]["chart"])
        explanation = self.ask(base,"净支出为什么和原始支出不一样",7)
        self.assertIsNone(explanation.json()["message"]["chart"])

    def test_durable_history_owner_resume_display_only_and_cloud_subset(self):
        assert self.app.state.assistant.history is not None
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic"
        base = self.open()
        rid = base.rsplit("/",1)[-1]
        sent = []
        def mock_transport(_endpoint,_headers,payload,_timeout):
            sent.append(payload)
            if payload["messages"][-1]["content"].startswith('{"kind": "privacy_abstraction"'):
                return self.router_response("local_ledger")
            return self.router_response("answer", answer="牛肉丸味浓且弹牙。")
        with patch("app.assistant.knowledge._default_transport", side_effect=mock_transport):
            original = self.ask(base,"请介绍潮汕牛肉丸。",0,cloud=True)
            self.assertEqual("cloud_public",original.json()["mode"],original.text)
            private = self.ask(base,"本月最大的一笔消费，API key=sk-cannot-retain-123456789",1,cloud=True)
            self.assertEqual("local",private.json()["mode"],private.text)
            proposed = self.ask(base,"导入支付宝前三个月账单",2,cloud=True)
            self.assertEqual(200,proposed.status_code,proposed.text)
            card = proposed.json()["message"]["pending_action"]
            self.assertIsNotNone(card)
            self.assertEqual(0,self.count(models.SyncRun))
            self.assertEqual(404,self.b.get(f"{base}/history").status_code)
            self.assertEqual([],self.b.get(BASE+"/active/history").json()["entries"])
            history = self.a.get(BASE+"/active/history")
            self.assertEqual(200,history.status_code,history.text)
            self.assertEqual("private, no-store",history.headers["cache-control"])
            self.assertEqual(6,len(history.json()["entries"]))
            self.assertNotIn(card["action_id"],history.text)
            self.assertNotIn("sk-cannot-retain-123456789",history.text)
            self.assertIn("合成商户甲",history.text)
            self.assertIn("当时待核对",history.text)
            self.assertEqual([12000],[p["value_fen"] for p in history.json()["entries"][3]["chart"]["points"]])
            page1=self.a.get(BASE+"/active/history?limit=1").json()
            self.assertEqual(2,len(page1["entries"]))
            page2=self.a.get(BASE+"/active/history",params={"limit":1,"before":page1["next_before"]}).json()
            self.assertNotEqual(page1["entries"][0]["id"],page2["entries"][0]["id"])
            self.assertEqual(403,self.a.post(BASE+"/active/resume",json={}).status_code)
            resumed=self.a.post(BASE+"/active/resume",headers=self.h,json={})
            self.assertEqual(200,resumed.status_code,resumed.text)
            self.assertEqual(None,resumed.json()["conversation"]["pending_action"])
            self.assertEqual(410,self.decide(base,card,3).status_code)
            stale=self.a.post(base+"/messages",headers=self.h,json={
                "request_id":original.json()["request_id"],"expected_revision":3,
                "input":{"kind":"user_text","text":"请介绍潮汕牛肉丸。","allow_cloud":True},
            })
            self.assertEqual("IDEMPOTENCY_CONFLICT",stale.json()["error"]["code"])
            recalled=self.ask(base,"口感呢？",3,cloud=True)
            self.assertEqual("cloud_public",recalled.json()["mode"],recalled.text)
            payload=sent[-1]
            self.assertIn("请介绍潮汕牛肉丸。",str(payload))
            for sensitive in ("合成商户甲","120.00","支付宝","sk-cannot-retain","前三个月"):
                self.assertNotIn(sensitive,str(payload))
            clear=self.a.post(base+"/context/clear",headers=self.h,json={})
            self.assertEqual(204,clear.status_code,clear.text)
            gone=self.ask(base,"换一个话题。",4,cloud=True)
            self.assertEqual(200,gone.status_code,gone.text)
            self.assertEqual(2,len(sent[-1]["messages"]))
            self.assertEqual(204,self.a.delete(base,headers=self.h).status_code)
            self.assertEqual(None,self.a.post(BASE+"/active/resume",headers=self.h,json={}).json()["conversation"])
            self.assertGreater(len(self.a.get(f"{base}/history").json()["entries"]),6)
            self.assertEqual(rid,self.a.get(BASE+"/history").json()["threads"][0]["conversation_id"])
            self.assertIsNotNone(self.a.get(BASE+"/history").json()["threads"][0]["closed_at"])
        self.assertEqual(0,self.count(models.SyncRun))

    def test_explicit_top_three_colloquial_counts_and_honest_shortfall(self):
        for phrase in ("给我列出前3个最大的花费", "给我列出前三个最大花费", "列出前3项最大花费",
                       "列出前三笔最大花费", "本月三笔最大的退款"):
            with self.subTest(phrase=phrase):
                parsed = interpret(phrase, self.month)
                self.assertEqual(("top", 3), (parsed.kind, parsed.limit))
                self.assertFalse(safe_general_question(phrase))
        base = self.open()
        short = self.ask(base, "给我列出前3个最大的花费")
        self.assertEqual(200, short.status_code, short.text)
        self.assertIn("只有 2 笔符合条件", short.json()["message"]["text"])
        self.assertEqual(2, len(short.json()["message"]["chart"]["points"]))
        self._write_fixture_rows([(self.month, "alipay", 700, "expense", "最小的合成消费", "dining")])
        full = self.ask(base, "给我列出前3个最大的花费", 1)
        self.assertEqual(200, full.status_code, full.text)
        self.assertEqual([12000, 3000, 700], [p["value_fen"] for p in full.json()["message"]["chart"]["points"]])
        self.assertNotIn("只有", full.json()["message"]["text"])

    def test_long_dialogue_evicts_only_committed_display_receipts_with_no_replay(self):
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic"
        service = self.app.state.assistant
        base = self.open()
        rid = base.rsplit("/", 1)[-1]
        first_id = str(uuid4())
        first_request = {"request_id":first_id, "expected_revision":0,
                         "input":{"kind":"user_text","text":"导入支付宝前三个月账单","allow_cloud":False}}
        ask = self.a.post(base + "/messages", headers=self.h, json=first_request)
        self.assertEqual(200, ask.status_code, ask.text)
        self.assertEqual(409, self.ask(base, "本月收入", 1).status_code)
        card = ask.json()["message"]["pending_action"]
        decision_id = str(uuid4())
        cancelled = self.decide(base, card, 1, decision="cancel", request_id=decision_id)
        self.assertEqual(200, cancelled.status_code, cancelled.text)
        responses = iter([self.router_response("local_ledger")] * 5 + [
            (429, {}), TimeoutError("synthetic"), (200, {"choices":[{"finish_reason":"length","message":{"content":"{"}}]}),
        ] + [self.router_response("local_ledger")]*37)
        def provider(*args):
            r = next(responses)
            if isinstance(r, Exception):
                raise r
            return r
        read_ids = []
        deferrals = []
        with patch.object(service, "_rate"), patch("app.assistant.knowledge._default_transport", side_effect=provider) as outbound:
            for turn in range(45):
                request_id = str(uuid4())
                reply = self.a.post(base+"/messages",headers=self.h,json={
                    "request_id":request_id,"expected_revision":turn+2,
                    "input":{"kind":"user_text","text":"本月净支出是多少","allow_cloud":True},
                })
                self.assertEqual(200, reply.status_code, reply.text)
                self.assertEqual(turn+3, reply.json()["revision"])
                self.assertEqual("bar", reply.json()["message"]["chart"]["kind"])
                if error := reply.json()["degradation"]:
                    deferrals.append(error["code"])
                read_ids.append(request_id)
            self.assertEqual(45,outbound.call_count)
        self.assertEqual(["MODEL_RATE_LIMITED", "MODEL_TIMEOUT", "MODEL_INVALID_RESPONSE"],deferrals)
        room = service.rooms[rid]
        self.assertLessEqual(len(room.receipts),40)
        self.assertNotIn(read_ids[0],room.receipts)
        self.assertIn(first_id,room.receipts)
        self.assertIn(decision_id,room.receipts)
        recovered = self.a.get(f"{base}/requests/{read_ids[0]}")
        self.assertEqual(200,recovered.status_code,recovered.text)
        self.assertIsNone(recovered.json()["message"]["client_action"])
        self.assertIsNone(recovered.json()["message"]["pending_action"])
        self.assertEqual(404,self.b.get(f"{base}/requests/{read_ids[0]}").status_code)
        self.assertEqual(0,self.count(models.SyncRun))
        self.assertEqual(200,self.a.post(BASE+"/active/resume",headers=self.h,json={}).status_code)
        denied_decision_receipt = self.a.get(f"{base}/requests/{decision_id}")
        self.assertEqual(404,denied_decision_receipt.status_code,denied_decision_receipt.text)
        self.assertEqual(404,self.a.get(f"{base}/requests/{first_id}").status_code)
        latest = self.a.get(base).json()["revision"]
        replay = self.a.post(base+"/messages",headers=self.h,json={
            "request_id":read_ids[0],"expected_revision":latest,
            "input":{"kind":"user_text","text":"本月净支出是多少","allow_cloud":False},
        })
        self.assertEqual((409,"IDEMPOTENCY_CONFLICT"),(replay.status_code,replay.json()["error"]["code"]))
        continued = self.ask(base,"本月净支出是多少",latest)
        self.assertEqual(200,continued.status_code,continued.text)

    def test_counterparty_income_to_date_prompts_for_ambiguous_registered_name(self):
        older = offset_month(self.month,-5)
        stored = "合成信息职业技术学院对公账户"
        alias = "合成信息职业技术大学"
        self._write_fixture_rows([
            (older, "alipay", 3500, "income", stored, "other"),
            (self.month, "wechat", 8000, "income", stored, "other"),
            (self.month, "wechat", 22000, "expense", stored, "other"),
            (self.month, "wechat", 66000, "transfer", stored, "other"),
            (self.month, "wechat", 2000, "refund", stored, "other"),
            (self.month, "wechat", 900000, "income", "无关示例", "other"),
        ])
        q = f"我要帮我查一下{alias}给我转了多少钱 目前为止"
        self.assertEqual("counterparty_income", interpret(q,self.month).kind)
        self.assertTrue(interpret(q,self.month).cumulative)
        base=self.open()
        advisor=self.app.state.assistant.public
        advisor.enabled,advisor.key=True,"synthetic"
        with patch("app.assistant.knowledge._default_transport",
                   return_value=self.router_response("local_ledger")) as outbound:
            pending=self.ask(base,q,0,cloud=True)
        self.assertEqual(200,pending.status_code,pending.text)
        message=pending.json()["message"]
        self.assertIn("不会自动合并",message["text"])
        choice=message["clarification"]
        self.assertEqual(1,len(choice["options"]))
        self.assertIn(stored,choice["options"][0]["label"])
        self.assertIsNone(message["chart"])
        outbound.assert_called_once()
        payload=outbound.call_args.args[2]
        for private in (alias,stored,"11500",self.owner,q):
            self.assertNotIn(private,str(payload))
        with patch("app.assistant.knowledge._default_transport",
                   side_effect=AssertionError("local candidate must not call provider")):
            selected=self.a.post(base+"/messages",headers=self.h,json={
                "expected_revision":1, "request_id":str(uuid4()),
                "input":{"kind":"select_option","question_id":choice["question_id"],"option_id":choice["options"][0]["id"]},
            })
            self.assertEqual(200,selected.status_code,selected.text)
            answered=selected.json()["message"]
            self.assertEqual(11500,answered["chart"]["points"][0]["value_fen"])
            self.assertEqual({"start_month":older,"end_month":self.month},answered["chart"]["period"])
            self.assertIn("2 笔已确认且计入统计的收入",answered["text"])
            self.assertIn("内部转账",answered["text"])
            exact=self.ask(base,f"请查一下{stored}给我退了多少钱",2)
            self.assertEqual(200,exact.status_code,exact.text)
            self.assertEqual(2000,exact.json()["message"]["chart"]["points"][0]["value_fen"])
            missing=self.ask(base,"虚构实验室给我转了多少钱 目前为止",3)
            self.assertEqual(200,missing.status_code,missing.text)
            self.assertIn("不代表银行账户未发生",missing.json()["message"]["text"])
            self.assertIsNone(missing.json()["message"]["chart"])
        outgoing = interpret("我给虚构实验室转了多少钱", self.month)
        self.assertEqual("outgoing_to_party", outgoing.kind)
        self.assertEqual("虚构实验室", outgoing.counterparty)
        self.assertFalse(safe_general_question("虚构实验室给我转了多少钱"))

    def test_general_tech_safe_plain_formats_and_bounded_recovery_after_private_lane(self):
        self.app.state.assistant.public.enabled=True
        self.app.state.assistant.public.key="synthetic"
        base=self.open()
        self.assertEqual(200,self.ask(base,"本月净支出",0).status_code)
        technical="给我 HTML 例子和学习链接。"
        rich="示例：\n```html\n<input type=\"text\">\n```\n链接：https://example.com/guide\n数学：$a<b$。"
        with patch("app.assistant.knowledge._default_transport",return_value=self.router_response("answer",answer=rich)) as outbound:
            direct=self.ask(base,technical,1,cloud=True)
        self.assertEqual(200,direct.status_code,direct.text)
        self.assertEqual(rich,direct.json()["message"]["text"])
        outbound.assert_called_once()
        self.assertEqual(200,self.ask(base,"本月净支出",2).status_code)
        learning="刚才提到的职业技术教育怎么学呢"
        recovered_reply=(200,{"choices":[{"finish_reason":"length","message":{"content":"学习建议。"+"中"*3750}}]})
        with patch("app.assistant.knowledge._default_transport",
                   side_effect=[self.router_response("local_ledger"),recovered_reply]) as outbound:
            recovered=self.ask(base,learning,3,cloud=True)
        self.assertEqual(200,recovered.status_code,recovered.text)
        msg=recovered.json()["message"]
        self.assertEqual("cloud_public",recovered.json()["mode"])
        self.assertIn("剩余部分可继续问",msg["text"])
        self.assertLessEqual(len(msg["text"]),3600)
        self.assertEqual(2,outbound.call_count)
        first, second=outbound.call_args_list
        self.assertEqual(learning,first.args[2]["messages"][-1]["content"])
        self.assertNotIn("response_format",second.args[2])
        self.assertLessEqual(second.args[3],10)
        self.assertNotIn("净支出",second.args[2]["messages"][-1]["content"])
        self.assertIsNone(msg["client_action"])
        history=self.a.get(BASE+"/active/history")
        self.assertEqual(msg["text"],history.json()["entries"][-1]["text"])


    def _transfer_fixture(self):
        from app.assistant.intent import previous_month
        prior = previous_month(self.month)
        rows = [
            (self.owner, prior, "钟某合成收款账户甲", 13205, "expense", "跨行转账 · 原始说明不外发", "confirmed"),
            (self.owner, self.month, "钟某合成收款账户甲", 9501, "expense", "网银转账", "confirmed"),
            (self.owner, self.month, "钟某合成收款账户甲", 67000, "income", "转入", "confirmed"),
            (self.owner, self.month, "钟某合成收款账户甲", 38000, "expense", "普通零售消费", "confirmed"),
            (self.owner, self.month, "钟某合成收款账户甲", 41004, "transfer", "微信转账，不计收支", "confirmed"),
            (self.owner, self.month, "钟某合成收款账户甲", 55001, "refund", "转账退款", "confirmed"),
            (self.owner, self.month, "钟某合成收款账户甲", 99501, "expense", "转账", "pending"),
            (self.owner, self.month, "钟某合成收款账户乙", 16008, "expense", "转账", "confirmed"),
            (self.bob, self.month, "钟某合成收款账户甲", 98765, "expense", "转账", "confirmed"),
            (self.owner, self.month, "合成方向不清账户", 30882, "transfer", "转账", "confirmed"),
        ]
        with self.app.state.session_factory() as db:
            for user, month, label, value, flow, note, status in rows:
                txn = str(uuid4())
                db.add(models.Transaction(id=txn, user_id=user, month_index=month, source="bank",
                    flow_type=flow, category="other", status=status, dedupe_digest=txn,
                    encrypted_payload=encrypt_json("synthetic-key-only", {
                        "amount_fen":value,"flow_type":flow,"category":"other","currency":"CNY",
                        "merchant":label,"description":note,"occurred_at":month+"-01T09:00:00+08:00",
                        "source_transaction_id":"synthetic-NEVER-EGRESS-459153",
                    })))
            db.commit()
        return prior

    def test_outgoing_followups_stay_local_after_no_match_and_after_resume(self):
        self._transfer_fixture()
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-key"
        base = self.open()
        with patch("app.assistant.knowledge._default_transport", return_value=self.router_response(
                "local_ledger", query={"operation": "outgoing_to_party"})) as provider:
            first = self.ask(base, "查本月有没有给虚构收款单位转过账", cloud=True)
            self.assertEqual(200, first.status_code, first.text)
            self.assertIn("未找到", first.json()["message"]["text"])
            followup = self.ask(base, "那给钟某合成收款账户甲呢", 1, cloud=True, analysis=True)
            self.assertEqual(200, followup.status_code, followup.text)
            self.assertEqual("local", followup.json()["mode"])
            self.assertIn("¥95.01", followup.json()["message"]["text"])
            self.assertNotIn("¥132.05", followup.json()["message"]["text"])
            self.assertEqual(1, provider.call_count)

            missing = self.ask(base, "查本月账单有没有转出", 2, cloud=False)
            self.assertEqual("clarification", missing.json()["message"]["kind"])
            resumed = self.a.post(BASE + "/active/resume", headers=self.h, json={})
            self.assertEqual(200, resumed.status_code, resumed.text)
            reply = self.ask(base, "收款方就是钟某合成收款账户乙", 3, cloud=True)
            self.assertEqual(200, reply.status_code, reply.text)
            self.assertIn("¥160.08", reply.json()["message"]["text"])
            self.assertEqual(1, provider.call_count)
            self.assertEqual(404, self.b.get(base + "/history").status_code)

    def test_outgoing_query_distinguishes_a_same_name_purchase(self):
        base = self.open()
        result = self.ask(base, "查一下我给合成商户乙转了多少钱")
        self.assertEqual(200, result.status_code, result.text)
        message = result.json()["message"]
        self.assertIn("未找到该对方已确认且能核实方向的转出", message["text"])
        self.assertIn("1 笔同名普通支出，合计 ¥30.00", message["text"])
        self.assertIsNone(message["chart"])
        self.assertIsNone(message["ledger_analysis"])

    def test_counterparty_switches_direction_and_reuses_date_without_sending_names(self):
        self._transfer_fixture()
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-key"
        base = self.open()
        with patch("app.assistant.knowledge._default_transport", return_value=self.router_response(
                "local_ledger", query={"operation": "outgoing_to_party"})) as provider:
            outgoing = self.ask(base, f"查询一下 {self.month}-01 我给钟某合成收款账户甲转了多少钱", cloud=True)
            self.assertEqual(200, outgoing.status_code, outgoing.text)
            self.assertIn("¥95.01", outgoing.json()["message"]["text"])
            incoming = self.ask(base, "钟某合成收款账户甲给我了多少钱", 1, cloud=True)
            msg = incoming.json()["message"]
            self.assertIn("¥670.00", msg["text"])
            self.assertIn(self.month + "-01", msg["text"])
            self.assertNotIn("¥95.01", msg["text"])
            back = self.ask(base, "那我给它的呢", 2, cloud=True)
            self.assertIn("¥95.01", back.json()["message"]["text"])
            incoming_scope = self.ask(base, "查本月账单里的转入记录", 3)
            self.assertEqual("ledger_payer_needed", incoming_scope.json()["message"]["sources"][0]["id"])
            payer = self.ask(base, "钟某合成收款账户甲", 4, cloud=True)
            self.assertIn("¥670.00", payer.json()["message"]["text"])
            self.assertEqual(1, provider.call_count)
            self.assertNotIn("钟某合成收款账户甲", str(provider.call_args.args[2]))

    def test_tool_loop_checks_outgoing_direction_sends_only_consented_verified_aggregate(self):
        from app.assistant import knowledge
        prior = self._transfer_fixture()
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-key"
        base = self.open()
        reads = []
        def provider(_endpoint, _headers, payload, timeout):
            self.assertNotIn("tools", payload)
            self.assertEqual(2, len(payload["messages"]))
            content = json.loads(payload["messages"][-1]["content"])
            outbound = json.dumps(content,ensure_ascii=False)
            for private in ("钟", "收款账户", "原始说明", "synthetic-NEVER-EGRESS", self.owner,
                            self.bob, "13205", "9501", "41004", "98765", prior+"-01", self.month+"-01"):
                self.assertNotIn(private, outbound)
            reads.append(content)
            if content["kind"] == "privacy_abstraction":
                if "counterparty_income" in content["query_hints"]:
                    return self.router_response("local_ledger", query={"operation":"counterparty_income"})
                self.assertIn("outgoing_to_party", content["query_hints"])
                return self.router_response("local_ledger", query={"operation":"outgoing_to_party"})
            self.assertTrue(2.0 <= timeout <= 10.0)
            self.assertEqual(content,{
                "kind":"query_bills_result","operation":"outgoing_to_party","metric":"outgoing_transfer",
                "status":"matched","record_count":2,"summary_total_fen":22706,"unverified_direction":True,
            })
            return (200,{"choices":[{"message":{"content":json.dumps({"finding":"matched","focus":"direction"})}}]})
        with patch.object(knowledge, "_default_transport", side_effect=provider):
            before = self.count(models.Transaction)
            # A prior read establishes a different counterparty. The new explicit party wins.
            first = self.ask(base, "留在前一轮的某测试公司给我转了多少钱 目前为止", cloud=True)
            self.assertEqual(200, first.status_code, first.text)
            self.assertIsNone(first.json()["message"]["ledger_analysis"])
            phrase = "那查一下我的账单有没有给钟某合成收款账户甲这个账户转过帐，分别是多少"
            r = self.ask(base, phrase, first.json()["revision"], cloud=True, analysis=True)
            self.assertEqual(200, r.status_code, r.text)
            msg = r.json()["message"]
            self.assertEqual("answered", msg["ledger_analysis"]["status"])
            self.assertIn("不纳入", msg["ledger_analysis"]["text"])
            self.assertIn("¥227.06", msg["text"])
            self.assertIn("¥132.05", msg["text"])
            self.assertIn("¥95.01", msg["text"])
            self.assertNotIn("¥410.04", msg["text"])
            self.assertNotIn("¥987.65", msg["text"])
            self.assertNotIn("净支出", msg["text"])
            self.assertEqual([9501,13205], [p["value_fen"] for p in msg["chart"]["points"]])
            self.assertEqual(["privacy_abstraction","privacy_abstraction","query_bills_result"],
                             [x["kind"] for x in reads])
            rev = r.json()["revision"]
            follow = self.ask(base, "分析刚才查到的转账", rev, cloud=True, analysis=True)
            self.assertEqual(200, follow.status_code, follow.text)
            self.assertEqual("answered",follow.json()["message"]["ledger_analysis"]["status"])
            self.assertEqual(5, len(reads))
            rev = follow.json()["revision"]
            no_analysis = self.ask(base, phrase, rev, cloud=True, analysis=False)
            self.assertEqual(200, no_analysis.status_code, no_analysis.text)
            self.assertIsNone(no_analysis.json()["message"]["ledger_analysis"])
            self.assertEqual(6, len(reads))
            rev = no_analysis.json()["revision"]
            no_route = self.ask(base, phrase, rev, cloud=False, analysis=True)
            self.assertEqual(200, no_route.status_code, no_route.text)
            self.assertIsNone(no_route.json()["message"]["ledger_analysis"])
            self.assertEqual(6, len(reads))
            rev = no_route.json()["revision"]
            not_boolean = self.ask(base, phrase, rev, cloud=True, analysis="true")
            self.assertEqual(422, not_boolean.status_code, not_boolean.text)
            self.assertEqual(6, len(reads))
            page = self.a.get(base + "/history")
            self.assertEqual(200, page.status_code, page.text)
            self.assertEqual(2, sum((entry.get("ledger_analysis") or {}).get("status")=="answered"
                                    for entry in page.json()["entries"]))
            self.assertEqual(404, self.b.get(base + "/history").status_code)
            no_csrf = self.a.post(base + "/messages", json={
                "request_id":str(uuid4()),"expected_revision":rev,
                "input":{"kind":"user_text","text":phrase,"allow_cloud":True,"allow_ledger_analysis":True},
            })
            self.assertEqual(403, no_csrf.status_code, no_csrf.text)
            self.assertEqual(before, self.count(models.Transaction))

    def test_short_payee_requires_selection_and_unknown_direction_is_not_verified(self):
        from app.assistant import knowledge
        self._transfer_fixture()
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-key"
        base = self.open()
        with patch.object(knowledge,"_default_transport",return_value=self.router_response(
                "local_ledger",query={"operation":"outgoing_to_party"})) as provider:
            response = self.ask(base, "那查一下我的账单有没有给钟这个账户转过帐，分别是多少", cloud=True, analysis=True)
            self.assertEqual(200, response.status_code, response.text)
            data = response.json()
            self.assertEqual(1, provider.call_count)
            self.assertIsNone(data["message"]["ledger_analysis"])
            select_info = data["message"]["clarification"]
            self.assertEqual(2, len(select_info["options"]))
            chosen = next(option for option in select_info["options"] if option["label"].endswith("甲"))
            picked = self.a.post(base + "/messages", headers=self.h, json={
                "request_id":str(uuid4()), "expected_revision":data["revision"],
                "input":{"kind":"select_option","question_id":select_info["question_id"],"option_id":chosen["id"]},
            })
            self.assertEqual(200,picked.status_code,picked.text)
            self.assertEqual(1, provider.call_count)
            self.assertIn("¥227.06",picked.json()["message"]["text"])
            none = self.ask(base, "查我的账单有没有给合成方向不清账户转过账", picked.json()["revision"])
            self.assertEqual(200,none.status_code,none.text)
            self.assertIn("不能算作给对方付款",none.json()["message"]["text"])
            self.assertNotIn("308.82",none.json()["message"]["text"])
            self.assertIsNone(none.json()["message"]["chart"])

    def test_date_detail_preserves_local_single_row_and_rejects_model_invented_result_or_sql(self):
        from app.assistant import knowledge
        base = self.open()
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-key"
        day = self.month + "-01"
        question = f"帮我查 {day} 的微信餐饮消费明细"
        tool_seen = []
        def provider(_endpoint,_headers,payload,_timeout):
            data=json.loads(payload["messages"][-1]["content"])
            self.assertNotIn(day,payload["messages"][-1]["content"])
            if data["kind"] == "privacy_abstraction":
                return self.router_response("local_ledger",query={"operation":"daily_detail"})
            tool_seen.append(data)
            self.assertEqual(1, data["record_count"])
            self.assertNotIn("summary_total_fen",data)
            # A hallucinated result cannot replace verified local amount or label.
            return (200,{"choices":[{"message":{"content":json.dumps({"finding":"empty","focus":"amount","amount_fen":999})}}]})
        with patch.object(knowledge,"_default_transport",side_effect=provider):
            r = self.ask(base,question,cloud=True,analysis=True)
            self.assertEqual(200,r.status_code,r.text)
            data=r.json()
            self.assertEqual("unavailable",data["message"]["ledger_analysis"]["status"])
            self.assertEqual("MODEL_INVALID_RESPONSE",data["message"]["ledger_analysis"]["code"])
            self.assertIn("合成商户甲",data["message"]["text"])
            self.assertIn("¥120.00",data["message"]["text"])
            self.assertNotIn("退款",data["message"]["text"])
            self.assertEqual(12000,data["message"]["chart"]["points"][0]["value_fen"])
            self.assertEqual(1,len(tool_seen))
        with patch.object(knowledge,"_default_transport",return_value=self.router_response(
                "local_ledger",query={"operation":"daily_detail","sql":"DELETE FROM transactions"})) as provider_bad:
            bad = self.ask(base, question, data["revision"], cloud=True, analysis=True)
            self.assertEqual(200,bad.status_code,bad.text)
            self.assertEqual(1,provider_bad.call_count)
            self.assertEqual("MODEL_INVALID_RESPONSE",bad.json()["message"]["ledger_analysis"]["code"])
            self.assertIn("¥120.00",bad.json()["message"]["text"])
            self.assertIsNone(bad.json()["message"]["pending_action"])
            self.assertIsNone(bad.json()["message"]["client_action"])
            self.assertEqual(5,self.count(models.Transaction))


    def test_allowlisted_query_matrix_paraphrases_dates_directions_corrections_and_public_question(self):
        from app.assistant import knowledge
        self._transfer_fixture()
        advisor = self.app.state.assistant.public
        advisor.enabled, advisor.key = True, "synthetic-key"
        base = self.open()
        day = self.month + "-01"
        packets = []
        chosen_route = None
        def verify(_url, _headers, payload, _timeout):
            content = payload["messages"][-1]["content"]
            if not content.startswith("{"):
                self.assertEqual("解释一下为什么纸艺阴影会有深浅。", content)
                return self.router_response("answer", answer="纸艺阴影的深浅取决于光源和遮挡。")
            info = json.loads(content)
            packets.append(info)
            if info["kind"] == "privacy_abstraction":
                for part in ("钟某","餐饮",day,"订单号","SEQ-FIX-482735","消费明细怎么查","退款能列一下"):
                    self.assertNotIn(part,content)
                return self.router_response("local_ledger",query={"operation":chosen_route})
            return (200,{"choices":[{"message":{"content":json.dumps(
                {"finding":info["status"],"focus":"coverage"})}}]})
        cases = [
            (f"{day} 的微信餐饮消费明细怎么查", "daily_detail", "¥120.00"),
            (f"支付宝 {day} 的退款能列一下吗", "daily_detail", "没有符合"),
            (f"能列一下微信 {day} 的退款吗", "daily_detail", "¥20.00"),
            ("想看看本月净支出", "aggregate", "净支出"),
            ("微信本月最大的一笔消费是哪笔", "rank", "¥120.00"),
            ("钟某合成收款账户甲给我汇款了多少钱 到目前为止", "counterparty_income", "¥670.00"),
            ("我给钟某合成收款账户甲转了多少钱", "outgoing_to_party", "¥227.06"),
            ("帮我解读刚才的查询结果", "outgoing_to_party", "¥227.06"),
            (f"{day} 我给钟某合成收款账户甲转过账吗", "outgoing_to_party", "¥95.01"),
        ]
        rev = 0
        with patch.object(knowledge,"_default_transport",side_effect=verify):
            for question, op, expected in cases:
                chosen_route = op
                r = self.ask(base,question,rev,cloud=True,analysis=True)
                self.assertEqual(200,r.status_code,question + " " + r.text)
                data=r.json(); rev=data["revision"]
                self.assertIn(expected,data["message"]["text"],msg=question)
                self.assertEqual("answered",data["message"]["ledger_analysis"]["status"],msg=question)
                self.assertIsNone(data["message"]["pending_action"])
                self.assertEqual(op, packets[-1]["operation"])
                if question.startswith(day):
                    self.assertNotIn("¥132.05", data["message"]["text"])
                    self.assertEqual(1, packets[-1]["record_count"])
                    self.assertNotIn("summary_total_fen", packets[-1])
            chosen_route = "daily_detail"
            id_query = self.ask(base,"帮我查订单号 SEQ-FIX-482735 具体消费",rev,cloud=True,analysis=True)
            self.assertEqual(200,id_query.status_code,id_query.text)
            self.assertEqual("clarification",id_query.json()["message"]["kind"])
            self.assertIsNone(id_query.json()["message"]["ledger_analysis"])
            self.assertIsNone(id_query.json()["message"]["chart"])
            self.assertNotIn("净支出",id_query.json()["message"]["text"])
            rev=id_query.json()["revision"]
            chosen_route = "aggregate"
            mismatch=self.ask(base,f"查{day}的微信退款明细",rev,cloud=True,analysis=True)
            self.assertEqual(200,mismatch.status_code,mismatch.text)
            self.assertEqual("unavailable",mismatch.json()["message"]["ledger_analysis"]["status"])
            self.assertEqual("local",mismatch.json()["mode"])
            self.assertIn("¥20.00",mismatch.json()["message"]["text"])
            self.assertNotIn("净支出",mismatch.json()["message"]["text"])
            self.assertFalse(any(s["id"]=="deepseek_intent" for s in mismatch.json()["message"]["sources"]))
            rev=mismatch.json()["revision"]
            public=self.ask(base,"解释一下为什么纸艺阴影会有深浅。",rev,cloud=True,analysis=True)
            self.assertEqual(200,public.status_code,public.text)
            self.assertEqual("cloud_public",public.json()["mode"])
            self.assertIsNone(public.json()["message"]["ledger_analysis"])
            self.assertEqual(9,sum(packet["kind"]=="query_bills_result" for packet in packets))

    def test_prior_month_ranges_parsing_and_rank(self):
        for date, prompt, expected in (
            ("2026-12", "自动导入前三个月支付宝账单", ("2026-09", "2026-11")),
            ("2026-01", "帮我导入前3个月的平安银行", ("2025-10", "2025-12")),
            ("2026-12", "导入 2026年9月到11月 支付宝账单", ("2026-09", "2026-11")),
            ("2026-12", "导入 2026-09 至 2026-11 支付宝账单", ("2026-09", "2026-11")),
            ("2026-12", "查询最近3个月且不含本月的净支出", ("2026-09", "2026-11")),
            ("2026-12", "查询最近3个月含本月的净支出", ("2026-10", "2026-12")),
        ):
            intent = interpret(prompt, date)
            self.assertFalse(intent.invalid, prompt)
            self.assertEqual(expected, (intent.month, intent.end_month), prompt)
            self.assertIsNone(intent.alternative_period, prompt)
        ambiguous = interpret("支付宝自动导入最近三个月账单", "2026-01")
        self.assertEqual(("2025-10", "2025-12"), (ambiguous.month, ambiguous.end_month))
        self.assertEqual(("2025-11", "2026-01"), ambiguous.alternative_period)
        self.assertEqual("2025-12", interpret("上月支出", "2026-01").month)
        for prompt in ("不要同步平安银行", "导入前年支付宝账单", "导入前四个月支付宝账单",
                       "同步 2026-10 至 2027-01 支付宝账单", "同步 2026-10、2026-11 支付宝账单"):
            self.assertTrue(interpret(prompt, "2026-12").invalid, prompt)
        self.assertEqual(3, interpret("帮我看看最大的三笔消费", "2026-12").limit)

    def test_scope_three_months_for_private_stats_and_top_three(self):
        end = self.month
        start = offset_month(end, -2)
        with self.app.state.session_factory() as db:
            for idx, (month, amount) in enumerate(((start, 1000), (offset_month(end, -1), 2000),
                                                    (offset_month(end, -3), 999999))):
                txn = str(uuid4())
                db.add(models.Transaction(id=txn, user_id=self.owner, month_index=month, source="wechat",
                    status="confirmed", flow_type="expense", category="dining", dedupe_digest=txn,
                    encrypted_payload=encrypt_json(self.app.state.settings.data_encryption_key, {
                        "amount_fen": amount, "flow_type": "expense", "category": "dining", "currency": "CNY",
                        "merchant": f"合成跨月 {idx}", "description": "no egress",
                        "occurred_at": month + "-01T09:00:00+08:00",
                    })))
            db.commit()
        base = self.open()
        with patch("app.assistant.knowledge._default_transport", side_effect=AssertionError("private egress")):
            top = self.ask(base, f"帮我看看{start}至{end}最大的三笔消费")
            self.assertEqual(200, top.status_code, top.text)
            self.assertEqual([12000, 3000, 2000], [item["value_fen"] for item in top.json()["message"]["chart"]["points"]])
            latest = self.ask(base, f"{start}至{end}净支出趋势", 1)
            self.assertEqual(200, latest.status_code, latest.text)
            self.assertIn("¥160.00", latest.json()["message"]["text"])
            self.assertEqual([1000, 2000, 13000], [item["value_fen"] for item in latest.json()["message"]["chart"]["points"]])

    def test_range_confirmation_dispatches_single_replay_safe_task(self):
        base = self.open()
        response = self.ask(base, "导入支付宝最近三个月账单")
        self.assertEqual(200, response.status_code, response.text)
        ask = response.json()["message"]["clarification"]
        chosen = self.a.post(base + "/messages", headers=self.h, json={
            "request_id": str(uuid4()), "expected_revision": 1,
            "input": {"kind": "select_option", "question_id": ask["question_id"], "option_id": ask["options"][0]["id"]},
        })
        self.assertEqual(200, chosen.status_code, chosen.text)
        card = chosen.json()["message"]["pending_action"]
        self.assertEqual(offset_month(self.month, -3), card["preview"]["start_month"])
        self.assertEqual(offset_month(self.month, -1), card["preview"]["end_month"])
        self.assertEqual(0, self.count(models.SyncRun))
        req_id = str(uuid4())
        accepted = self.decide(base, card, 2, request_id=req_id)
        self.assertEqual(200, accepted.status_code, accepted.text)
        self.assertEqual(accepted.json(), self.decide(base, card, 2, request_id=req_id).json())
        self.assertEqual(0, self.count(models.SyncRun))
        action = accepted.json()["message"]["client_action"]
        payload = {k: action["params"][k] for k in ("source","start_month","end_month","account_id")}
        payload["request_id"] = action["request_id"]
        queued = self.a.post("/api/sync/monthly-runs", headers=self.h, json=payload)
        self.assertEqual(202, queued.status_code, queued.text)
        self.assertEqual(1, len(queued.json()["items"]))
        self.assertEqual(queued.json(), self.a.post("/api/sync/monthly-runs", headers=self.h, json=payload).json())
        self.assertEqual(1, self.count(models.SyncRun))
        self.assertEqual(404, self.b.get("/api/sync/monthly-runs/"+payload["request_id"]).status_code)

    def test_multi_month_wechat_and_production_bank_remain_blocked(self):
        base = self.open()
        wechat = self.ask(base, "导入微信前三个月账单")
        self.assertEqual(200, wechat.status_code, wechat.text)
        self.assertIn("仅支持一个月", wechat.json()["message"]["text"])
        self.assertIsNone(wechat.json()["message"]["pending_action"])
        self.app.state.settings = replace(self.app.state.settings, app_env="production")
        bank = self.ask(base, "导入平安银行前三个月账单", 1)
        self.assertEqual(200, bank.status_code, bank.text)
        self.assertIn("公网", bank.json()["message"]["text"])
        self.assertIsNone(bank.json()["message"]["pending_action"])
        self.assertEqual(0, self.count(models.SyncRun))
