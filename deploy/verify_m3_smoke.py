"""Exercise the production HTTP stack with only the final-demo synthetic fixture."""
from __future__ import annotations

import http.cookiejar
import io
import json
import os
import re
import secrets
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from pypdf import PdfReader
from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app import models
from app.config import load_settings
from app.db import build_engine, build_session_factory, session_scope
from app.migrate import VERSION
from app.security import hash_password


def require(ok, checkpoint):
    if not ok:
        raise AssertionError(checkpoint)


class Client:
    def __init__(self, base):
        self.base = base
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = None

    def request(self, path, *, code=200, body=None, content_type=None, method=None):
        headers = {}
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            content_type = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        if self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        req = Request(self.base + path, data=body, headers=headers, method=method)
        try:
            response = self.opener.open(req, timeout=20)
        except HTTPError as exc:
            response = exc
        with response:
            require(response.code == code, f"{req.get_method()} {path}: {response.code} != {code}")
            return response.headers, response.read()

    def json(self, *args, **kwargs):
        return json.loads(self.request(*args, **kwargs)[1])


def synthetic_users():
    settings = load_settings()
    db = make_url(settings.database_url)
    require(
        os.getenv("M3_VERIFICATION_ONLY") == "1"
        and settings.is_production
        and db.database == "ledger_m3_verification"
        and db.get_backend_name() == "postgresql"
        and db.host in {"db", "127.0.0.1"}
        and not settings.allow_test_doubles
        and not settings.deepseek_api_key
        and not settings.cookie_secure,
        "Refusing to create users outside the disposable M3 PostgreSQL fixture",
    )
    credentials = [(f"m3_{secrets.token_hex(8)}", secrets.token_urlsafe(24)) for _ in range(2)]
    engine = build_engine(settings.database_url)
    try:
        with session_scope(build_session_factory(engine)) as session:
            for model in (models.User, models.Transaction, models.ImportBatch):
                require(session.scalar(select(func.count()).select_from(model)) == 0,
                        "The verification database must be empty")
            for username, password in credentials:
                session.add(models.User(
                    id=str(uuid.uuid4()), username=username, password_hash=hash_password(password), is_active=True,
                ))
    finally:
        engine.dispose()
    return credentials


def login(base, username, password):
    client = Client(base)
    client.csrf = client.json("/api/auth/login", body={"username": username, "password": password})["csrf_token"]
    require(client.json("/api/auth/me")["user"]["username"] == username, "Real login session cookie")
    return client


def multipart(fields, name, content, mime):
    b = "LedgerM3" + uuid.uuid4().hex
    chunks = [
        f'--{b}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        for key, value in fields.items()
    ]
    chunks.append(
        f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
        f'Content-Type: {mime}\r\n\r\n'.encode()
    )
    chunks.extend([content, f"\r\n--{b}--\r\n".encode()])
    return b"".join(chunks), f"multipart/form-data; boundary={b}"


def upload(a, b, root, spec, *, account_id=None):
    filename = spec["file"]
    require(re.fullmatch(r"0[1-6]_[a-z_]+\.(csv|png)", filename) is not None, "Unexpected fixture name")
    target = root / filename
    require(target.is_file() and not target.is_symlink(), "Fixture must be a regular bundled file")
    fields = {"source": spec["source"], "ingestion_method": spec["method"]}
    if account_id:
        fields["account_id"] = account_id
    mime = "image/png" if spec["method"] == "screenshot" else "text/csv"
    body, content_type = multipart(fields, filename, target.read_bytes(), mime)
    batch = a.json("/api/imports", code=202, body=body, content_type=content_type)
    path = f"/api/imports/{batch['id']}"
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        state = a.json(path)
        if state["status"] == "pending_review":
            b.request(path, code=404)
            b.request(path + "/original", code=404)
            return path, state
        require(state["status"] not in {"failed", "completed"}, f"{filename} stopped in {state['status']}")
        time.sleep(0.4)
    raise AssertionError(f"{filename}: review timed out")


def csv_rows(batch, events):
    rows = {row["source_transaction_id"]: row for row in batch["rows"]}
    require(len(batch["rows"]) == len(events) == len(rows)
            and set(rows) == {event["id"] for event in events}, "Parsed source IDs")
    for event in events:
        row = rows[event["id"]]
        require(row["amount_fen"] == event["amount_fen"]
                and row["flow_type"] == event["flow"]
                and row["merchant"] == event["merchant"]
                and datetime.fromisoformat(row["occurred_at"]) == datetime.fromisoformat(event["at"] + "+08:00"),
                f"Parsed CSV values for {event['id']}")
    return rows


def confirm(a, b, path, batch, rows_and_categories):
    outgoing = []
    for row, category in rows_and_categories:
        txn = {key: row[key] for key in (
            "source_transaction_id", "occurred_at", "amount_fen", "currency",
            "flow_type", "merchant", "description",
        )}
        txn["category"] = category
        outgoing.append({"row_id": row["row_id"], "allow_suspected_duplicate": False, "transaction": txn})
    body = {"request_id": str(uuid.uuid4()), "expected_version": batch["version"], "rows": outgoing}
    b.request(path + "/confirm", code=404, body=body)
    result = a.json(path + "/confirm", body=body)
    require(result["created_count"] == len(outgoing) and result["duplicate_count"] == 0, "Reviewed rows posted exactly once")


def transactions(client, query=""):
    return {tx["source_transaction_id"]: tx for tx in client.json("/api/transactions?page_size=100" + query)["items"]}


def report(a, path, expected):
    value = a.json(path)
    require(all(value["totals"][key] == amount for key, amount in expected.items()), "Monthly posted totals")
    return value


def verify_evidence(value, ids, raw, final):
    evidence = value.get("net_expense_evidence")
    require(evidence is not None, "Report returns complete net-expense evidence")
    require(
        evidence["raw_net_expense_fen"] == raw
        and evidence["final_net_expense_fen"] == final == value["totals"]["net_expense_fen"]
        and evidence["adjustment_fen"] == final - raw == -8000,
        "Raw to signed adjustment to the official monthly total",
    )
    adjustments = {item["relation_type"]: item for item in evidence["adjustments"]}
    require(
        set(adjustments) == set(ids)
        and {k: row["adjustment_fen"] for k, row in adjustments.items()}
        == {"r1_same_expense": -8000, "r4_refund_dedupe": 0},
        "Exactly two confirmed adjustment rows with correct signed impact",
    )
    for name, row in adjustments.items():
        require(row["link_id"] == ids[name] and row["primary"]["disposition"] == "retained"
                and row["secondary"]["disposition"] == "excluded"
                and row["secondary"]["source"] == "bank", f"Traceable sides for {name}")


def pdf_check(a, month, expected_fen):
    headers, pdf = a.request(f"/api/exports/monthly.pdf?month={month}")
    require(headers["Content-Type"].startswith("application/pdf") and pdf.startswith(b"%PDF-"), "Monthly PDF response")
    text = "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    amount = f"{expected_fen // 100}.{expected_fen % 100:02d}"
    require("收支月报" in text and "净支出对账拆解" in text and f"正式净支出 {amount}" in text
            and "预算执行" in text, "Chinese PDF labels, evidence, budget, and identical amount")
    require(b"/ToUnicode" in pdf and b"/FontFile2" in pdf, "Embedded Chinese TrueType and Unicode map")
    print(f"PASS：中文 PDF {len(pdf)} 字节，中文可提取，正式净支出 ¥{amount}。", flush=True)


def main():
    base = os.getenv("M3_SMOKE_WEB", "http://web")
    ready_base = os.getenv("M3_SMOKE_PRIVATE", "http://127.0.0.1:8000")
    loopback = r"http://127\.0\.0\.1:[0-9]{1,5}"
    require((base == "http://web" or re.fullmatch(loopback, base)) and re.fullmatch(loopback, ready_base),
            "Local-only verifier endpoint")
    root = Path(os.environ["M3_FIXTURE_DIR"])
    fixture = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    require(fixture["synthetic"] is True and fixture["timezone"] == "Asia/Shanghai", "Only the reviewed synthetic fixture")
    month, files, events = (fixture[k] for k in ("month", "files", "events"))
    report_path = f"/api/reports/monthly?month={month}"
    expected = fixture["expected_fen"]
    ready = Client(ready_base).json("/ready")
    require(ready["status"] == "ready" and ready["db"] == "ok" and ready["worker_embedded"] is True
            and ready["migration_version"] == VERSION, "Private database and active worker readiness")
    a, b = (login(base, *pair) for pair in synthetic_users())
    report(a, report_path, {"net_expense_fen": 0})
    a.request("/api/sync/official-api/connections", code=404)
    a.request("/api/sync/mail/config", code=404)
    a.request("/api/sync/local-agent/install-deps", method="POST", code=403)
    print(f"PASS：内网 PostgreSQL /ready，迁移 {VERSION}，高级入口按预期关闭。", flush=True)

    cards = fixture["bank_account"]
    account = a.json("/api/accounts", code=201, body={
        "bank_code": "other" if cards["bank_code"] == "generic_bank" else cards["bank_code"],
        "alias": cards["alias"], "account_type": cards["account_type"],
    })
    for role in ("seed_wechat", "platform_alipay", "bank"):
        path, batch = upload(a, b, root, files[role], account_id=account["id"] if role == "bank" else None)
        rows = csv_rows(batch, events[role])
        confirm(a, b, path, batch, [
            (row, "dining" if event_id == "BANK-DEMO-001" else "shopping")
            for event_id, row in rows.items()
        ])
    report(a, report_path, expected["before_reconciliation"])
    tx = transactions(a)
    a.json("/api/reconciliations/scan", body={"month": month, "use_ai": False})
    candidates = a.json(f"/api/reconciliations?month={month}&status=pending")["items"]
    link_ids = {}
    for link in fixture["reconciliation"]:
        relation = link["relation_type"]
        platform_id, bank_id = (tx[link[key]]["id"] for key in ("platform_event", "bank_event"))
        matches = [p for p in candidates if p["relation_type"] == relation
                   and p["primary_txn"]["id"] == platform_id and p["secondary_txn"]["id"] == bank_id]
        require(len(matches) == 1, f"Local reconciliation proposes {relation}")
        item = matches[0]
        decision = a.json(f"/api/reconciliations/{item['id']}/decision",
                          body={"action": "confirm", "expected_version": item["version"]})
        require(decision["status"] == "confirmed" and decision["excluded_txn_ids"] == [bank_id],
                f"Only the duplicate bank row is excluded for {relation}")
        b.request(f"/api/reconciliations/{item['id']}/audits", code=404)
        link_ids[relation] = item["id"]
    after_recon = report(a, report_path, expected["after_reconciliation"])
    verify_evidence(after_recon, link_ids, 16700, 8700)
    filtered = transactions(a, "&exclude_reconciled=true")
    require("BANK-DEMO-001" not in filtered and "BANK-DEMO-002" not in filtered
            and "WX-DEMO-001" in filtered and "ALI-DEMO-002" in filtered, "List and report share confirmed exclusions")
    print("PASS：微信/支付宝/银行 CSV → 人工确认 → 对账 −8000/0 分，净支出 16700→8700 分。", flush=True)

    path, batch = upload(a, b, root, files["screenshot"])
    ocr = fixture["ocr"]
    require(len(batch["rows"]) == 1, "Live OCR returned one review row")
    row = batch["rows"][0]
    require(row["occurred_at"] is None and row["amount_fen"] == ocr["amount_fen"]
            and row["merchant"] == ocr["merchant"] and row["flow_type"] == ocr["flow"],
            "Live OCR extracts amount/merchant/flow but does not invent a year")
    report(a, report_path, expected["after_reconciliation"])
    resolved = a.json(path + "/resolve-missing", body={
        "expected_version": batch["version"], "default_year": int(ocr["resolve_instruction"]),
    })
    fixed = resolved["rows"][0]
    require(datetime.fromisoformat(fixed["occurred_at"]) == datetime.fromisoformat(ocr["confirmed_at"])
            and fixed["amount_fen"] == ocr["amount_fen"], "User's explicit year resolves the actual OCR row")
    confirm(a, b, path, resolved, [(fixed, "transport")])
    report(a, report_path, expected["after_ocr"])
    print("PASS：真实截图 OCR 缺年份，人工补齐后入账 1234 分；草稿不改变报表。", flush=True)

    scope = fixture["rule"]
    seed = transactions(a)[scope["seed_event"]]
    correction = {"expected_version": seed["version"], "changes": {"category": scope["category"]}, "remember_rule": True}
    b.request(f"/api/transactions/{seed['id']}", code=404, method="PATCH", body=correction)
    saved = a.json(f"/api/transactions/{seed['id']}", method="PATCH", body=correction)["remember_rule_result"]
    require(saved["status"] == "saved" and saved.get("rule_id"), "Rule save has an actual server receipt")
    rule_id = saved["rule_id"]
    own_rules = a.json("/api/classification-rules")["items"]
    rule = next(row for row in own_rules if row["id"] == rule_id)
    require(rule["enabled"] and rule["source"] == scope["source"] and rule["category"] == scope["category"],
            "Enabled rule is scoped to the corrected platform and category")
    a.json("/api/budgets", method="PUT", body={"month": month, "category": "dining", "amount_fen": 10000})

    for role, state, totals_stage in (
        ("rule_on", "enabled", "after_rule_on"),
        ("rule_off", "disabled", "after_rule_off_confirmed"),
    ):
        if state == "disabled":
            disabled = a.json(f"/api/classification-rules/{rule_id}", method="PATCH",
                              body={"expected_version": rule["version"], "enabled": False})
            require(disabled["enabled"] is False, "Rule was disabled")
        path, batch = upload(a, b, root, files[role])
        rows = csv_rows(batch, events[role])
        hit = {key for key, row in rows.items() if row["classification_source"] == "user_rule"}
        miss = set(rows) - hit
        require(hit == set(scope[f"{state}_hit_ids"]) and miss == set(scope[f"{state}_nonhit_ids"]),
                f"Rule {state}: exact hit and independent control IDs")
        require(all(rows[key]["category"] == scope["category"] for key in hit), "Personal rule assigns dining")
        confirm(a, b, path, batch, [(row, "dining" if key in hit else "other") for key, row in rows.items()])
        snapshot = report(a, report_path, expected[totals_stage])
        final = expected[totals_stage]["net_expense_fen"]
        verify_evidence(snapshot, link_ids, final + 8000, final)
        budget = next(row for row in snapshot["budgets"] if row["category"] == "dining")
        require((budget["budget_fen"], budget["spent_fen"], budget["remaining_fen"], budget["over_fen"])
                == (10000, 11700, -1700, 1700), "Budget omits duplicated bank expense and retains learning results")
        print(f"PASS：规则 {state}，{len(hit)}/{len(rows)} 命中；预算已用 11700 分，正式净支出 {final} 分。", flush=True)
        if state == "enabled":
            pdf_check(a, month, final)

    current = transactions(a)
    require(all(current[key]["category"] == scope["category"] and current[key]["classification_source"] == "user_rule"
                for key in scope["enabled_hit_ids"]), "Disabling the rule does not alter posted classifications")
    report(b, report_path, {"net_expense_fen": 0})
    pdf_check(a, month, expected["after_rule_off_confirmed"]["net_expense_fen"])
    print("PASS：两账号原件、入账、纠错和对账互相隔离；停用不重写历史。", flush=True)


if __name__ == "__main__":
    main()
