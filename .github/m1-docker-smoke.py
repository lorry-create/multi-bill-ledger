"""One-off M1 Docker CI gate. No external providers, no production data."""
from __future__ import annotations

import http.cookiejar
import io
import json
import os
import secrets
import time
import uuid
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader
from sqlalchemy.engine import make_url

from app import models
from app.config import load_settings
from app.db import build_engine, build_session_factory, session_scope
from app.migrate import VERSION
from app.security import hash_password


def require(condition, checkpoint):
    if not condition:
        raise AssertionError(checkpoint)


class Client:
    def __init__(self, base):
        self.base = base
        self.http = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = None

    def req(self, path, *, code=200, body=None, content_type=None, method=None, header=False):
        headers = {}
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode()
            content_type = "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        if self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        request = Request(self.base + path, data=body, headers=headers, method=method)
        try:
            response = self.http.open(request, timeout=30)
        except HTTPError as error:
            response = error
        with response:
            require(response.code == code, f"{request.get_method()} {path}: {response.code} != {code}")
            data = response.read()
            return (response.headers, data) if header else data

    def json(self, *args, **kwargs):
        return json.loads(self.req(*args, **kwargs))


def seed():
    settings = load_settings()
    db = make_url(settings.database_url)
    require(
        os.getenv("M1_CI_SYNTHETIC_ONLY") == "1" and settings.is_production
        and db.database == "ledger_m1_ci" and db.get_backend_name() == "postgresql"
        and not settings.allow_test_doubles and not settings.deepseek_api_key
        and not settings.cookie_secure,
        "Refusing to create synthetic users outside the isolated M1 PostgreSQL gate",
    )
    credentials = [(f"m1_a_{secrets.token_hex(5)}", secrets.token_urlsafe(24)),
                   (f"m1_b_{secrets.token_hex(5)}", secrets.token_urlsafe(24))]
    engine = build_engine(settings.database_url)
    try:
        with session_scope(build_session_factory(engine)) as session:
            for name, password in credentials:
                session.add(models.User(id=str(uuid.uuid4()), username=name,
                                        password_hash=hash_password(password), is_active=True))
    finally:
        engine.dispose()
    return credentials


def login(base, username, password):
    client = Client(base)
    client.csrf = client.json("/api/auth/login", body={"username": username, "password": password})["csrf_token"]
    require(client.json("/api/auth/me")["user"]["username"] == username, "real session cookie")
    return client


def multipart(kind, name, content, mime):
    boundary = "LedgerM1" + uuid.uuid4().hex
    pieces = []
    for key, value in {"ingestion_method":kind, "source":"wechat"}.items():
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    pieces.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
        f'Content-Type: {mime}\r\n\r\n'.encode()
    )
    pieces.extend([content, f"\r\n--{boundary}--\r\n".encode()])
    return b"".join(pieces), f"multipart/form-data; boundary={boundary}"


def upload(a, b, kind, name, data, mime):
    body, content_type = multipart(kind, name, data, mime)
    batch_id = a.json("/api/imports", code=202, body=body, content_type=content_type)["id"]
    path = f"/api/imports/{batch_id}"
    cutoff = time.monotonic() + 120
    while time.monotonic() < cutoff:
        state = a.json(path)
        if state["status"] == "pending_review":
            b.req(path, code=404)
            b.req(path + "/original", code=404)
            return path, state
        require(state["status"] not in {"failed", "completed"}, f"{kind} import stops in {state['status']}")
        time.sleep(.5)
    raise AssertionError(f"{kind} review timed out")


def confirm(a, b, path, batch, amount, occurred_at):
    row = next((candidate for candidate in batch["rows"] if candidate["amount_fen"] == amount), None)
    require(row is not None, f"Draft did not contain source amount {amount}")
    txn = {k: row[k] for k in ("source_transaction_id", "merchant", "description")}
    txn.update(amount_fen=row["amount_fen"], currency="CNY", flow_type="expense",
               occurred_at=occurred_at, category="dining")
    request = {
        "request_id":str(uuid.uuid4()), "expected_version":batch["version"],
        "rows":[{"row_id":row["row_id"], "allow_suspected_duplicate":False, "transaction":txn}],
    }
    b.req(path + "/confirm", code=404, body=request)
    a.req(path + "/confirm", body=request)


def draw_synthetic_ocr():
    font = ImageFont.truetype(os.environ["PDF_FONT_PATH"], 33)
    image = Image.new("RGB", (760, 480), "white")
    pen = ImageDraw.Draw(image)
    lines = ("支付成功", "-35.00", "交易时间 2026年11月30日18:42:03",
             "商户名称 星巴克咖啡", "交易单号 420000199920261130180001337")
    for index, line in enumerate(lines, 1):
        pen.text((42, 48 * index), line, fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def main():
    # docker compose exec: the API container can reach the reverse proxy by Compose DNS.
    base = "http://web"
    private = Client("http://127.0.0.1:8000").json("/ready")
    require(private.get("status") == "ready" and private.get("db") == "ok"
            and private.get("migration_version") == VERSION and private.get("worker_embedded") is True,
            "container-only readiness/migration/worker")
    print(f"PASS private PostgreSQL readiness, migration version {VERSION}, embedded worker")
    (a_name, a_password), (b_name, b_password) = seed()
    a, b = login(base, a_name, a_password), login(base, b_name, b_password)
    for path in ("/api/sync/official-api/connections", "/api/sync/mail/config"):
        a.req(path, code=404)
    a.req("/api/sync/local-agent/install-deps", code=403, method="POST")
    print("PASS public advanced connectors disabled and desktop installation rejected")
    report = "/api/reports/monthly?month=2026-11"
    require(a.json(report)["totals"]["net_expense_fen"] == 0, "fresh account spend starts at 0")

    csv = "\r\n".join((
        "微信支付账单明细",
        "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注",
        "2026-11-10 09:05:12,商户消费,赛场测试咖啡,演示账单,支出,¥12.34,零钱,支付成功,4200001000202611100001,MC20261110001,/",
        "",
    )).encode("utf-8-sig")
    path, batch = upload(a, b, "file", "synthetic-wechat.csv", csv, "text/csv")
    require(a.json(report)["totals"]["net_expense_fen"] == 0, "CSV pending review is not in posted totals")
    confirm(a, b, path, batch, 1234, "2026-11-10T09:05:12+08:00")
    require(a.json(report)["totals"]["net_expense_fen"] == 1234, "CSV confirmation increases spend by 1234 fen")

    path, batch = upload(a, b, "screenshot", "synthetic-wechat.png", draw_synthetic_ocr(), "image/png")
    require(a.json(report)["totals"]["net_expense_fen"] == 1234, "OCR pending review is not in posted totals")
    confirm(a, b, path, batch, 3500, "2026-11-30T18:42:03+08:00")
    require(a.json(report)["totals"]["net_expense_fen"] == 4734, "combined net spend is 4734 fen")
    require(b.json(report)["totals"]["net_expense_fen"] == 0, "other account's total stays 0")
    print("PASS synthetic CSV and live RapidOCR drafts → review → confirmation → net 4734 fen; cross-account read/write denied")

    headers, pdf = a.req("/api/exports/monthly.pdf?month=2026-11", header=True)
    require(headers["Content-Type"].startswith("application/pdf") and pdf.startswith(b"%PDF-"), "PDF response")
    text = "".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    require("收支月报" in text and "净支出" in text and "47.34" in text, "extractable Chinese title, net label and value")
    require(b"/ToUnicode" in pdf and b"/FontFile2" in pdf, "embedded TrueType font and Unicode map")
    print(f"PASS Chinese PDF ({len(pdf)} bytes), embedded TrueType, extractable Chinese and 47.34")


if __name__ == "__main__":
    main()
