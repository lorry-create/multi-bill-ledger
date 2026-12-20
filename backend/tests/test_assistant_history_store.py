"""Durable assistant memory tests. Never uses real records, credentials or network."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import inspect, select
from sqlalchemy.dialects import postgresql

from app.assistant.history import HistoryNotFound, HistoryStore
from app.assistant.knowledge import public_memory_pair
from app.crypto import CryptoError
from app.db import Base, build_engine, build_session_factory
from app.migrate import VERSION, ddl_statements, main
from app.models import AssistantArchiveTurn, SchemaMigration, User


KEY = "synthetic-archive-test-master"
Q = "请说说云为什么会飘动"
A = "空气在运动，云也会随气流移动。"


def uid():
    return str(uuid4())


def reply(text, revision=1, mode="local", **message):
    return {
        "conversation_id": uid(), "request_id": uid(), "revision": revision,
        "mode": mode, "degradation": None,
        "message": {"id": uid(), "kind": "answer", "text": text, "chart": None, "sources": [], **message},
    }


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name, "history.db")
        self.url = f"sqlite+pysqlite:///{self.db_path.as_posix()}"
        self.engine = build_engine(self.url)
        self.addCleanup(self.engine.dispose)
        self.factory = build_session_factory(self.engine)
        self.user, self.other, self.room = uid(), uid(), uid()
        # Simulate an existing 014 database without either archive table.
        Base.metadata.create_all(self.engine, tables=[
            table for table in Base.metadata.sorted_tables if not table.name.startswith("assistant_archive")
        ])
        with self.factory.begin() as db:
            db.add_all([User(id=self.user, username="HistoryTester", password_hash="fixture-only"),
                        User(id=self.other, username="OtherHistoryTester", password_hash="fixture-only"),
                        SchemaMigration(version="014", name="fixture previous version", checksum="0" * 64)])
        with patch.dict(os.environ, {
            "APP_ENV": "test", "DATABASE_URL": self.url,
            "SESSION_SECRET": "synthetic-test-session", "DATA_ENCRYPTION_KEY": KEY,
        }), patch("app.migrate.build_engine", return_value=self.engine):
            self.assertEqual(main([]), 0)
            self.assertEqual(main(["--check"]), 0)
        self.store = HistoryStore(self.factory, KEY)
        self.assertEqual(self.store.create(self.user, self.room), self.room)

    def test_upgrade_adds_tables_without_losing_old_data_and_pg_ddl_compiles(self):
        self.assertEqual(VERSION, "015")
        self.assertTrue({"assistant_archives", "assistant_archive_turns"} <= set(inspect(self.engine).get_table_names()))
        with self.factory() as db:
            self.assertEqual(db.get(User, self.user).username, "HistoryTester")
            self.assertEqual(db.get(SchemaMigration, "014").checksum, "0" * 64)
            self.assertIsNotNone(db.get(SchemaMigration, "015"))
        sql = "\n".join(ddl_statements(postgresql.dialect()))
        self.assertIn("CREATE TABLE assistant_archive_turns", sql)
        self.assertIn("FOREIGN KEY(conversation_id) REFERENCES assistant_archives (id) ON DELETE CASCADE", sql)
        self.assertIn("CONSTRAINT uq_assistant_archive_turn_request UNIQUE (conversation_id, request_id)", sql)

    def test_owner_isolation_archive_new_and_idempotence(self):
        self.assertEqual(self.store.active(self.user), self.room)
        self.assertEqual(self.store.create(self.user, self.room), self.room)
        self.assertIsNone(self.store.active(self.other))
        self.assertFalse(self.store.exists(self.other, self.room))
        for call in (self.store.load, self.store.working_context, self.store.archive, self.store.clear_public_context,
                     self.store.create):
            with self.assertRaises(HistoryNotFound):
                call(self.other, self.room)
        with self.assertRaises(HistoryNotFound):
            self.store.append(self.other, self.room, uid(), "other owner", reply("must not write"))
        request = uid()
        self.assertTrue(self.store.append(self.user, self.room, request, Q, reply(A)))
        self.assertFalse(self.store.append(self.user, self.room, request, "different", reply("duplicate")))
        self.assertTrue(HistoryStore(self.factory, KEY).seen_request(self.user, self.room, request))
        self.assertFalse(self.store.seen_request(self.other, self.room, request))
        new_room = self.store.create(self.user, uid())
        self.assertEqual(self.store.active(self.user), new_room)
        self.assertEqual(self.store.load(self.user, self.room)[0][0]["user_text"], Q)
        self.assertIsNotNone(self.store.list_threads(self.user)[1]["closed_at"])
        self.assertEqual(self.store.list_threads(self.other), [])
        with self.assertRaises(HistoryNotFound):
            self.store.append(self.user, self.room, uid(), Q, reply(A))
        self.assertFalse(self.store.archive(self.user, self.room))
        self.assertTrue(self.store.archive(self.user, new_room))
        self.assertIsNone(self.store.active(self.user))

    def test_storage_encrypted_and_restore_is_display_only(self):
        q = "查询测试金额 ¥321.98；密码是 FixtureSecretOnly；ａｐｉ ｋｅｙ＝ＷＩＤＥＳＥＣＲＥＴ"
        private_key = "sk-fixtureA1B2C3D4E5F6"
        chart = {"kind": "bar", "points": [{"key": "fixture", "label": "虚构商户", "value_fen": 32198}]}
        output = reply("已展示虚构数据：" + private_key, chart=chart, pending_action={"secret": "ACTION-FIXTURE"},
                       client_action={"params": "DO-NOT-STORE"}, clarification={"options": ["NO-OLD-CLICK"]})
        request = uid()
        self.assertTrue(self.store.append(self.user, self.room, request, q, output))
        with self.factory() as db:
            row = db.scalar(select(AssistantArchiveTurn))
            self.assertTrue(row.encrypted_payload.startswith("v1."))
            for forbidden in ("32198", private_key, "FixtureSecretOnly", "虚构商户"):
                self.assertNotIn(forbidden, row.encrypted_payload)
        reopened = HistoryStore(self.factory, KEY)
        items, next_before = reopened.load(self.user, self.room)
        self.assertIsNone(next_before)
        self.assertEqual(items[0]["request_id"], request)
        self.assertNotIn("FixtureSecretOnly", items[0]["user_text"])
        self.assertNotIn("WIDESECRET", items[0]["user_text"])
        self.assertNotIn("ＷＩＤＥＳＥＣＲＥＴ", items[0]["user_text"])
        display = items[0]["reply"]["message"]
        self.assertNotIn(private_key, display["text"])
        self.assertEqual(display["chart"], chart)
        for name in ("pending_action", "client_action", "clarification"):
            self.assertIsNone(display[name])
        self.assertNotIn("ACTION-FIXTURE", str(items))

    def test_working_context_only_opted_in_safe_pairs_and_logout_style_epoch_reset(self):
        pair = public_memory_pair(Q, A)
        self.assertIsNotNone(pair)
        unsafe = "我家的账单"
        self.store.append(self.user, self.room, uid(), unsafe, reply(A, mode="cloud_public"), cloud_public=pair)
        self.store.append(self.user, self.room, uid(), Q, reply(A, revision=2), cloud_public=pair)
        self.assertEqual(self.store.working_context(self.user, self.room)["public_pairs"], [])
        self.store.append(self.user, self.room, uid(), Q, reply(A, revision=3, mode="cloud_public"),
                          cloud_public=pair, lane="public")
        self.store.append(self.user, self.room, uid(), "账单测试", reply("本地金额汇总", revision=4),
                          scope={"kind": "top", "month": "2026-12", "metric": "income", "ascending": True,
                                 "merchant": "should-not-restore", "account_hint": "fixture-private"},
                          lane="ledger_query")
        context = HistoryStore(self.factory, KEY).working_context(self.user, self.room)
        self.assertEqual(context["public_pairs"], [pair])
        self.assertEqual(context["revision"], 4)
        self.assertEqual(context["lane"], "ledger_query")
        self.assertEqual(context["last"]["metric"], "income")
        self.assertTrue(context["last"]["ascending"])
        self.assertNotIn("merchant", context["last"])
        self.store.clear_public_context(self.user, self.room)
        context = self.store.working_context(self.user, self.room)
        self.assertEqual(context["public_pairs"], [])
        self.assertEqual(context["last"]["metric"], "income")
        self.assertEqual(len(self.store.load(self.user, self.room)[0]), 4)
        self.assertIn(Q, [row["user_text"] for row in self.store.load(self.user, self.room)[0]])
        self.store.append(self.user, self.room, uid(), Q, reply(A, revision=5, mode="cloud_public"),
                          cloud_public=pair, lane="public")
        self.assertEqual(self.store.working_context(self.user, self.room)["public_pairs"], [pair])

    def test_pagination_and_swapped_ciphertext_rejected(self):
        for revision in range(1, 8):
            self.store.append(self.user, self.room, uid(), Q, reply(str(revision), revision))
        page, before = self.store.load(self.user, self.room, limit=3)
        self.assertEqual([r["sequence"] for r in page], [5, 6, 7])
        earlier, before = self.store.load(self.user, self.room, limit=3, before=before)
        self.assertEqual([r["sequence"] for r in earlier], [2, 3, 4])
        last, before = self.store.load(self.user, self.room, limit=3, before=before)
        self.assertEqual([r["sequence"] for r in last], [1])
        self.assertIsNone(before)
        with self.factory.begin() as db:
            a = db.get(AssistantArchiveTurn, (self.room, 1))
            b = db.get(AssistantArchiveTurn, (self.room, 2))
            a.encrypted_payload, b.encrypted_payload = b.encrypted_payload, a.encrypted_payload
        with self.assertRaises(CryptoError):
            self.store.load(self.user, self.room, limit=8)

    def test_parallel_duplicate_request_persists_once(self):
        request = uid()
        barrier = Barrier(2)
        def append():
            barrier.wait(timeout=5)
            return self.store.append(self.user, self.room, request, Q, reply(A))
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(append), pool.submit(append)
            self.assertEqual(sorted((a.result(timeout=10), b.result(timeout=10))), [False, True])
        self.assertEqual(len(self.store.load(self.user, self.room)[0]), 1)


if __name__ == "__main__":
    unittest.main()
