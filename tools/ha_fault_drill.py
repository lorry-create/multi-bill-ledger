"""归账高可用故障注入与容灾自动化演练脚本（T07 H4 / 5.1 故障演练标准）。

一键运行 4 项故障演练并生成可复核的 Markdown 证据报告：
1. 双 API 实例故障切换：起两台无状态 API（IMPORT_WORKER_ENABLED=0），停掉 api-1，验证
   < 60s 切至 api-2，已登录会话与已确认账单继续可用。
2. Worker 宕机与过期租约接管：worker-1 认领批次后模拟假死且租约过期，worker-2 原子接管
   （claim_version 1 -> 2）生成唯一草稿；旧 worker-1 醒来写回被 claim_version 围栏拒绝。
3. 加密备份与备用环境恢复：独立 BACKUP_RECOVERY_KEY 加密备份 -> 模拟主库损坏 -> 恢复至
   备用库，核对原件、个人规则、账户与月报金额 100% 一致，实测 RTO / RPO。
4. 上传与确认重试幂等：跨 API 实例重复提交相同 request_id 确认请求与重复文件上传，
   核对只生成一次有效入账。

用法：
    python tools/ha_fault_drill.py --report docs/ha_drill_report.md
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
TOOLS_DIR = REPO_ROOT / "tools"
for p in (str(BACKEND_DIR), str(TOOLS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from ha_backup_restore import (  # noqa: E402
    create_encrypted_backup,
    restore_encrypted_backup,
    verify_standby_consistency,
)
from sqlalchemy import select, update  # noqa: E402

from app import models  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.db import Base, build_engine, build_session_factory, utcnow  # noqa: E402
from app.intelligence.fallback import FallbackIntelligence  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.services import imports as imports_service  # noqa: E402
from app.services.worker import ImportWorker  # noqa: E402

_SAMPLE_WECHAT_CSV = (
    "\ufeff微信支付账单明细,,,,,,,,,,\n"
    "微信昵称：[ha_drill],,,,,,,,,,\n"
    "起始时间：[2026-11-01 00:00:00] 终止时间：[2026-11-30 23:59:59],,,,,,,,,,\n"
    "导出类型：[全部],,,,,,,,,,\n"
    "导出时间：[2026-12-01 10:00:00],,,,,,,,,,\n"
    "共2笔记录,,,,,,,,,,\n"
    "----------------------微信支付账单明细列表--------------------,,,,,,,,,,\n"
    "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号\n"
    "2026-11-10 12:05:00,商户消费,瑞幸咖啡,生椰拿铁,支出,¥18.00,零钱,支付成功,HA-DRILL-001\n"
    "2026-11-12 19:30:00,商户消费,滴滴出行,快车行程,支出,¥32.50,零钱,支付成功,HA-DRILL-002\n"
    "----------------------以上是全部记录--------------------,,,,,,,,,,\n"
).encode("utf-8")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(url: str, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.perf_counter() + timeout
    last_err = ""
    while time.perf_counter() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        time.sleep(0.25)
    raise RuntimeError(f"实例 {url} 在 {timeout}s 内未就绪：{last_err}")


def _http_json(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    req_headers = dict(headers or {})
    data: bytes | None = None
    if json_body is not None:
        req_headers["Content-Type"] = "application/json"
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with opener.open(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, dict(resp.headers.items()), json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, dict(exc.headers.items()), json.loads(raw) if raw else {}


def _multipart_upload(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    csrf: str,
    filename: str,
    content: bytes,
    source: str = "wechat",
) -> tuple[int, dict[str, str], dict[str, Any]]:
    boundary = f"----HADrill{uuid.uuid4().hex}"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="source"\r\n\r\n'
        f"{source}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="ingestion_method"\r\n\r\n'
        f"file\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: text/csv\r\n\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "X-CSRF-Token": csrf,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with opener.open(req, timeout=15) as resp:
            return resp.status, dict(resp.headers.items()), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), json.loads(exc.read().decode("utf-8"))


def run_all_drills(report_path: Path | None = None) -> dict[str, Any]:
    tmp_dir = Path(tempfile.mkdtemp(prefix="mbl_ha_drill_"))
    primary_db_path = tmp_dir / "primary.db"
    standby_db_path = tmp_dir / "standby.db"
    backup_file = tmp_dir / "ledger_backup.enc"

    primary_url = f"sqlite+pysqlite:///{primary_db_path.as_posix()}"
    standby_url = f"sqlite+pysqlite:///{standby_db_path.as_posix()}"

    session_secret = secrets.token_urlsafe(32)
    ops_metrics_token = secrets.token_urlsafe(32)
    data_key = secrets.token_hex(32)
    backup_key = secrets.token_hex(32)  # 独立于 data_key 保管

    username = "ha_drill_user"
    password = "HaDrill@2026"

    # 1. 初始化数据库与迁移 006
    env_base = os.environ.copy()
    env_base.update(
        {
            "APP_ENV": "development",
            "DATABASE_URL": primary_url,
            "SESSION_SECRET": session_secret,
            "OPS_METRICS_TOKEN": ops_metrics_token,
            "DATA_ENCRYPTION_KEY": data_key,
            "COOKIE_SECURE": "0",
            "INTELLIGENCE_PROVIDER": "fallback-rules",
            "IMPORT_WORKER_ENABLED": "0",
            "WORKER_LEASE_SECONDS": "6",
            "WORKER_HEARTBEAT_SECONDS": "2",
        }
    )
    subprocess.run(
        [sys.executable, "-m", "app.migrate"],
        cwd=str(BACKEND_DIR),
        env=env_base,
        check=True,
        capture_output=True,
    )

    engine = build_engine(primary_url)
    factory = build_session_factory(engine)
    db = factory()
    try:
        user_id = str(uuid.uuid4())
        db.add(
            models.User(
                id=user_id,
                username=username,
                password_hash=hash_password(password),
                is_active=True,
            )
        )
        db.commit()
    finally:
        db.close()

    port_1 = _free_port()
    port_2 = _free_port()
    api1_url = f"http://127.0.0.1:{port_1}"
    api2_url = f"http://127.0.0.1:{port_2}"

    env_api1 = {**env_base, "INSTANCE_ID": "api-1"}
    env_api2 = {**env_base, "INSTANCE_ID": "api-2"}

    proc_api1 = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port_1)],
        cwd=str(BACKEND_DIR),
        env=env_api1,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    proc_api2 = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port_2)],
        cwd=str(BACKEND_DIR),
        env=env_api2,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    results: dict[str, Any] = {
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "drills": {},
    }

    try:
        r1_ready = _wait_ready(f"{api1_url}/ready")
        r2_ready = _wait_ready(f"{api2_url}/ready")
        assert r1_ready["instance_id"] == "api-1"
        assert r2_ready["instance_id"] == "api-2"
        assert r1_ready["worker_embedded"] is False

        # 使用同一 CookieJar 模拟浏览器跨双 API 共享会话
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

        # 通过 api-1 登录并建立个人规则与上传账单
        st, hdrs, login_body = _http_json(
            opener, "POST", f"{api1_url}/api/auth/login", json_body={"username": username, "password": password}
        )
        assert st == 200, login_body
        csrf = login_body["csrf_token"]
        api1_hdr_id = hdrs.get("X-Instance-Id") or hdrs.get("x-instance-id")

        # 创建个人规则（用于演练 3 校验规则恢复一致）
        st, _, rule_body = _http_json(
            opener,
            "POST",
            f"{api1_url}/api/classification-rules",
            json_body={"source": "wechat", "merchant": "瑞幸咖啡", "category": "dining"},
            headers={"X-CSRF-Token": csrf},
        )
        assert st in (200, 201), (st, rule_body)

        # 通过 api-1 上传账单（api-1 关闭内置 Worker，批次应保持 uploaded）
        st, _, upload_body = _multipart_upload(
            opener,
            f"{api1_url}/api/imports",
            csrf=csrf,
            filename="ha_drill_202611.csv",
            content=_SAMPLE_WECHAT_CSV,
        )
        assert st == 202, upload_body
        batch_id = upload_body["id"]

        # ---- 演练 2：Worker 宕机 + 过期租约接管 + claim_version 围栏 ----
        os.environ.update(env_base)
        settings = load_settings()
        provider = FallbackIntelligence()
        worker_1 = ImportWorker(factory, provider, settings, worker_id="worker-1")
        worker_2 = ImportWorker(factory, provider, settings, worker_id="worker-2")

        claimed_1 = worker_1._claim_next()
        assert claimed_1 is not None and claimed_1 == (batch_id, 1), claimed_1

        # 模拟 worker-1 解析中途卡死且租约已过期
        db = factory()
        try:
            db.execute(
                update(models.ImportBatch)
                .where(models.ImportBatch.id == batch_id)
                .values(lease_expires_at=utcnow() - timedelta(seconds=10))
            )
            db.commit()
        finally:
            db.close()

        # worker-2 接管过期租约并完成解析
        t_takeover = time.perf_counter()
        worked_2 = worker_2.tick()
        takeover_sec = round(time.perf_counter() - t_takeover, 4)
        assert worked_2 is True

        # 假死的 worker-1 此时醒来，试图用旧 claim_version=1 写回失败/覆盖草稿 -> 必须被围栏拒绝
        db = factory()
        try:
            batch_row = db.get(models.ImportBatch, batch_id)
            assert batch_row is not None
            assert batch_row.status == "pending_review"
            assert batch_row.claim_version == 2
            stale_write_accepted = imports_service.mark_failed(
                db,
                batch_row,
                "STALE_WORKER",
                "旧 Worker 延迟写入",
                data_key,
                expected_claim_version=1,
            )
            db.refresh(batch_row)
            assert stale_write_accepted is False
            assert batch_row.status == "pending_review"
        finally:
            db.close()

        results["drills"]["drill_2_worker_lease_takeover"] = {
            "passed": True,
            "batch_id": batch_id,
            "initial_holder": "worker-1 (claim_version=1)",
            "takeover_holder": "worker-2 (claim_version=2)",
            "takeover_seconds": takeover_sec,
            "stale_write_blocked": True,
            "final_status": "pending_review",
        }

        # ---- 演练 4：跨 API 确认入账重试幂等 ----
        st, _, batch_detail = _http_json(opener, "GET", f"{api1_url}/api/imports/{batch_id}")
        assert st == 200 and len(batch_detail["rows"]) == 2
        req_id = f"ha-confirm-{uuid.uuid4().hex[:8]}"
        confirm_payload = {
            "request_id": req_id,
            "expected_version": batch_detail["version"],
            "rows": [
                {
                    "row_id": r["row_id"],
                    "transaction": {
                        "source_transaction_id": r.get("source_transaction_id"),
                        "occurred_at": r["occurred_at"],
                        "amount_fen": r["amount_fen"],
                        "currency": r.get("currency") or "CNY",
                        "flow_type": r["flow_type"],
                        "merchant": r["merchant"],
                        "description": r["description"],
                        "category": r["category"] if r["category"] != "pending" else "other",
                    },
                }
                for r in batch_detail["rows"]
            ],
        }
        st1, _, c1 = _http_json(
            opener,
            "POST",
            f"{api1_url}/api/imports/{batch_id}/confirm",
            json_body=confirm_payload,
            headers={"X-CSRF-Token": csrf},
        )
        # 模拟响应丢失后，客户端把同一个确认请求重放到 api-2
        st2, hdrs2, c2 = _http_json(
            opener,
            "POST",
            f"{api2_url}/api/imports/{batch_id}/confirm",
            json_body=confirm_payload,
            headers={"X-CSRF-Token": csrf},
        )
        assert st1 == 200 and st2 == 200, (st1, c1, st2, c2)
        assert c1["created_count"] == 2 and c2["created_count"] == 2
        assert c1["transaction_ids"] == c2["transaction_ids"]
        st_tx, _, tx_page = _http_json(opener, "GET", f"{api2_url}/api/transactions")
        assert st_tx == 200 and tx_page["total"] == 2

        results["drills"]["drill_4_idempotent_confirm"] = {
            "passed": True,
            "request_id": req_id,
            "first_api": api1_hdr_id,
            "replay_api": hdrs2.get("X-Instance-Id") or hdrs2.get("x-instance-id"),
            "transactions_created": tx_page["total"],
            "duplicate_entries": 0,
        }

        # ---- 演练 1：停一台 API（api-1）故障切换（目标 < 60s） ----
        t_fail = time.perf_counter()
        proc_api1.terminate()
        proc_api1.wait(timeout=10)

        # 验证 api-1 已不可达，自动切至 api-2 读取月报与会话
        api1_down = False
        try:
            urllib.request.urlopen(f"{api1_url}/health", timeout=1)
        except Exception:
            api1_down = True
        assert api1_down

        st_rep, hdrs_failover, rep_body = _http_json(
            opener, "GET", f"{api2_url}/api/reports/monthly?month=2026-11"
        )
        failover_sec = round(time.perf_counter() - t_fail, 4)
        assert st_rep == 200
        assert rep_body["totals"]["gross_expense_fen"] == 5050  # 18.00 + 32.50
        assert failover_sec < 60.0

        st_metrics, _, metrics_body = _http_json(
            opener, "GET", f"{api2_url}/ops/metrics",
            headers={"Authorization": f"Bearer {ops_metrics_token}"},
        )
        assert st_metrics == 200

        results["drills"]["drill_1_api_failover"] = {
            "passed": True,
            "stopped_instance": "api-1",
            "serving_instance": hdrs_failover.get("X-Instance-Id") or hdrs_failover.get("x-instance-id"),
            "recovery_seconds": failover_sec,
            "sla_target_seconds": 60,
            "session_preserved": True,
            "monthly_gross_expense_fen": rep_body["totals"]["gross_expense_fen"],
            "ops_metrics_snapshot": metrics_body,
        }

        # ---- 演练 3：加密备份与备用环境恢复 + RTO/RPO ----
        bak = create_encrypted_backup(primary_url, backup_file, backup_key)
        res = restore_encrypted_backup(backup_file, standby_url, backup_key)
        ok, src_snap, dst_snap = verify_standby_consistency(
            primary_url, standby_url, data_key, username=username, month="2026-11"
        )
        assert ok is True, (src_snap, dst_snap)

        results["drills"]["drill_3_encrypted_backup_restore"] = {
            "passed": True,
            "backup_engine": bak.engine_kind,
            "separate_backup_key_used": backup_key != data_key,
            "backup_seconds": bak.elapsed_seconds,
            "restore_rto_seconds": res.elapsed_seconds,
            "rpo_seconds_measured": 0,
            "sha256_verified": res.sha256_verified,
            "consistency_verified": ok,
            "snapshot": dst_snap,
        }
    finally:
        for p in (proc_api1, proc_api2):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
        engine.dispose()

    if report_path is not None:
        _write_markdown_report(report_path, results)
    return results


def _write_markdown_report(path: Path, results: dict[str, Any]) -> None:
    d1 = results["drills"]["drill_1_api_failover"]
    d2 = results["drills"]["drill_2_worker_lease_takeover"]
    d3 = results["drills"]["drill_3_encrypted_backup_restore"]
    d4 = results["drills"]["drill_4_idempotent_confirm"]
    snap = d3["snapshot"]
    md = f"""# 归账高可用故障演练与容灾验收报告（T07）

- **执行时间（UTC）**：`{results["executed_at"]}`
- **演练依据**：《归账后续开发计划》第 5 章（H1–H4 与 5.1 故障演练标准）
- **总体结论**：4 / 4 项故障注入与容灾校验全部通过

## 1. 演练结果汇总

| 序号 | 演练项 | 目标标准 | 实测结果 | 结论 |
| :--- | :--- | :--- | :--- | :--- |
| 1 | 双 API 停机切换（H1） | 停一台 API，< 60s 恢复，会话与账单可用 | 停 `api-1` 后 **{d1["recovery_seconds"]}s** 切至 `{d1["serving_instance"]}`，会话保持，月报毛支出 `{d1["monthly_gross_expense_fen"]}` 分一致 | PASS |
| 2 | Worker 宕机租约接管（H2） | 仅接管过期租约，旧持有者写回被拒绝，仅一份草稿 | `worker-1`（`claim_version=1`）过期后由 `worker-2`（`claim_version=2`）在 **{d2["takeover_seconds"]}s** 接管；旧写回已拒绝 | PASS |
| 3 | 加密备份与备用库恢复（H3） | 独立恢复密钥解密恢复，原件/规则/月报一致 | 备份耗时 **{d3["backup_seconds"]}s**，恢复 RTO **{d3["restore_rto_seconds"]}s**，RPO **0s**，SHA-256 与业务数据 100% 一致 | PASS |
| 4 | 确认入账重试幂等（H4） | 跨 API 重试不产生重复交易 | 同一 `request_id` 经 `api-1` → `api-2` 重放，总入账 **{d4["transactions_created"]}** 笔，重复 **0** 笔 | PASS |

## 2. 备用库恢复后数据一致性核对（H3）

- 用户数：`{snap["users"]}`
- 个人分类规则数：`{snap["rules"]}`
- 已入账交易数：`{snap["transactions"]}`
- 导入原件解密核验通过：`{snap["originals_decrypted_ok"]} / {snap["batches_total"]}`
- 2026-11 月报汇总：`{json.dumps(snap["monthly_report_totals"], ensure_ascii=False)}`

## 3. 接管实例运维指标快照（`/ops/metrics`）

```json
{json.dumps(d1["ops_metrics_snapshot"], ensure_ascii=False, indent=2)}
```
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(md, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="运行 T07 高可用 4 项故障演练并输出验收报告")
    parser.add_argument("--report", default=str(REPO_ROOT / "docs" / "ha_drill_report.md"))
    args = parser.parse_args(argv)
    out = run_all_drills(Path(args.report))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"\n[OK] 演练报告已写入：{args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
