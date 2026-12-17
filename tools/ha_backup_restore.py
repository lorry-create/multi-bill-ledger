"""高可用加密备份、异地/备用库恢复与金额一致性校验工具（T07 H3）。

特点：
1. 使用独立的备份恢复密钥（BACKUP_RECOVERY_KEY）以 AES-256-GCM 封装数据库快照，
   与业务数据密钥（DATA_ENCRYPTION_KEY）分离保管。
2. 同时支持 SQLite（在线热备 `sqlite3.Connection.backup`）与 PostgreSQL（`pg_dump`/`psql`）。
3. 恢复后自动逐项核对：用户数、银行账户、个人分类规则、原件密文可解密性、以及指定月份月报金额口径。

用法示例：
    python tools/ha_backup_restore.py backup --database-url sqlite+pysqlite:///... --output backup.enc --backup-key ...
    python tools/ha_backup_restore.py restore --input backup.enc --target-database-url sqlite+pysqlite:///... --backup-key ...
    python tools/ha_backup_restore.py verify --source-url ... --target-url ... --data-key ... --username demo_a --month 2026-11
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import func, select  # noqa: E402

from app import models  # noqa: E402
from app.crypto import decrypt_bytes, encrypt_bytes  # noqa: E402
from app.db import build_engine, build_session_factory  # noqa: E402
from app.services import reporting  # noqa: E402


def _sqlite_path_from_url(database_url: str) -> Path:
    if not database_url.startswith("sqlite"):
        raise ValueError(f"非 SQLite 连接串：{database_url}")
    # 支持 sqlite:///path 与 sqlite+pysqlite:///path
    raw = database_url.split(":///", 1)[1]
    return Path(raw)


def _pg_cli_url(database_url: str) -> str:
    return database_url.replace("postgresql+psycopg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )


@dataclass
class BackupResult:
    engine_kind: str
    output_path: Path
    raw_bytes: int
    encrypted_bytes: int
    sha256: str
    elapsed_seconds: float


@dataclass
class RestoreResult:
    engine_kind: str
    target_database_url: str
    restored_bytes: int
    sha256_verified: bool
    elapsed_seconds: float


def create_encrypted_backup(
    database_url: str,
    output_path: Path,
    backup_key: str,
) -> BackupResult:
    """导出在线快照 -> gzip 压缩 -> 独立恢复密钥 AES-256-GCM 加密落盘。"""
    t0 = time.perf_counter()
    if not backup_key.strip():
        raise ValueError("必须提供独立的 BACKUP_RECOVERY_KEY")

    if database_url.startswith("sqlite"):
        engine_kind = "sqlite"
        src_path = _sqlite_path_from_url(database_url)
        if not src_path.is_file():
            raise FileNotFoundError(f"源 SQLite 数据库不存在：{src_path}")
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            with contextlib.closing(sqlite3.connect(src_path)) as src_conn, contextlib.closing(
                sqlite3.connect(tmp_path)
            ) as dst_conn:
                src_conn.backup(dst_conn)
            raw_bytes = tmp_path.read_bytes()
        finally:
            tmp_path.unlink(missing_ok=True)
    elif database_url.startswith("postgresql"):
        engine_kind = "postgresql"
        proc = subprocess.run(
            ["pg_dump", "--clean", "--if-exists", _pg_cli_url(database_url)],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"pg_dump 失败：{proc.stderr.decode('utf-8', 'replace')}")
        raw_bytes = proc.stdout
    else:
        raise ValueError(f"不支持的数据库方言：{database_url}")

    digest = hashlib.sha256(raw_bytes).hexdigest()
    compressed = gzip.compress(raw_bytes, compresslevel=6)
    cipher = encrypt_bytes(backup_key, compressed)

    envelope = {
        "format": "mbl-ha-backup-v1",
        "engine": engine_kind,
        "sha256": digest,
        "raw_size": len(raw_bytes),
        "created_at_epoch": int(time.time()),
        "ciphertext": cipher,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
    output_path.write_bytes(encoded)
    elapsed = round(time.perf_counter() - t0, 4)
    return BackupResult(
        engine_kind=engine_kind,
        output_path=output_path,
        raw_bytes=len(raw_bytes),
        encrypted_bytes=len(encoded),
        sha256=digest,
        elapsed_seconds=elapsed,
    )


def restore_encrypted_backup(
    input_path: Path,
    target_database_url: str,
    backup_key: str,
) -> RestoreResult:
    """使用独立恢复密钥解密备份，校验 SHA-256 并恢复到备用数据库。"""
    t0 = time.perf_counter()
    envelope = json.loads(input_path.read_text(encoding="utf-8"))
    if envelope.get("format") != "mbl-ha-backup-v1":
        raise ValueError("不支持的备份文件格式")

    compressed = decrypt_bytes(backup_key, envelope["ciphertext"])
    raw_bytes = gzip.decompress(compressed)
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != envelope.get("sha256"):
        raise ValueError("备份校验和不一致，文件可能已损坏")

    engine_kind = str(envelope["engine"])
    if engine_kind == "sqlite":
        dst_path = _sqlite_path_from_url(target_database_url)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(raw_bytes)
    elif engine_kind == "postgresql":
        proc = subprocess.run(
            ["psql", "-v", "ON_ERROR_STOP=1", _pg_cli_url(target_database_url)],
            input=raw_bytes,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"psql 恢复失败：{proc.stderr.decode('utf-8', 'replace')}")
    else:
        raise ValueError(f"未知备份引擎：{engine_kind}")

    elapsed = round(time.perf_counter() - t0, 4)
    return RestoreResult(
        engine_kind=engine_kind,
        target_database_url=target_database_url,
        restored_bytes=len(raw_bytes),
        sha256_verified=True,
        elapsed_seconds=elapsed,
    )


def _snapshot_db_state(
    database_url: str, data_key: str, *, username: str | None = None, month: str | None = None
) -> dict[str, Any]:
    engine = build_engine(database_url)
    factory = build_session_factory(engine)
    try:
        db = factory()
        try:
            users = int(db.scalar(select(func.count()).select_from(models.User)) or 0)
            accounts = int(db.scalar(select(func.count()).select_from(models.Account)) or 0)
            rules = int(db.scalar(select(func.count()).select_from(models.ClassificationRule)) or 0)
            txns = int(db.scalar(select(func.count()).select_from(models.Transaction)) or 0)
            recons = int(db.scalar(select(func.count()).select_from(models.ReconciliationLink)) or 0)

            batches = db.scalars(select(models.ImportBatch)).all()
            originals_ok = 0
            for batch in batches:
                if batch.encrypted_original:
                    decrypt_bytes(data_key, batch.encrypted_original)
                    originals_ok += 1

            report_totals: dict[str, Any] | None = None
            if username and month:
                user = db.scalar(select(models.User).where(models.User.username == username))
                if user is not None:
                    rep = reporting.build_monthly_report(db, user.id, month, data_key)
                    report_totals = rep.totals.model_dump(mode="json")

            return {
                "users": users,
                "accounts": accounts,
                "rules": rules,
                "transactions": txns,
                "reconciliation_links": recons,
                "batches_total": len(batches),
                "originals_decrypted_ok": originals_ok,
                "monthly_report_totals": report_totals,
            }
        finally:
            db.close()
    finally:
        engine.dispose()


def verify_standby_consistency(
    source_url: str,
    target_url: str,
    data_key: str,
    *,
    username: str | None = None,
    month: str | None = None,
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    src = _snapshot_db_state(source_url, data_key, username=username, month=month)
    dst = _snapshot_db_state(target_url, data_key, username=username, month=month)
    return src == dst, src, dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="归账高可用加密备份、恢复与校验工具（T07 H3）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bak = sub.add_parser("backup", help="创建加密备份")
    p_bak.add_argument("--database-url", required=True)
    p_bak.add_argument("--output", required=True)
    p_bak.add_argument("--backup-key", default=os.environ.get("BACKUP_RECOVERY_KEY", ""))

    p_res = sub.add_parser("restore", help="解密并恢复到备用库")
    p_res.add_argument("--input", required=True)
    p_res.add_argument("--target-database-url", required=True)
    p_res.add_argument("--backup-key", default=os.environ.get("BACKUP_RECOVERY_KEY", ""))

    p_ver = sub.add_parser("verify", help="核对主库与备用库原件、规则与月报金额一致")
    p_ver.add_argument("--source-url", required=True)
    p_ver.add_argument("--target-url", required=True)
    p_ver.add_argument("--data-key", default=os.environ.get("DATA_ENCRYPTION_KEY", ""))
    p_ver.add_argument("--username", default=None)
    p_ver.add_argument("--month", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "backup":
        res = create_encrypted_backup(args.database_url, Path(args.output), args.backup_key)
        print(json.dumps(res.__dict__, default=str, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "restore":
        res = restore_encrypted_backup(Path(args.input), args.target_database_url, args.backup_key)
        print(json.dumps(res.__dict__, default=str, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "verify":
        ok, src, dst = verify_standby_consistency(
            args.source_url, args.target_url, args.data_key, username=args.username, month=args.month
        )
        print(json.dumps({"match": ok, "source": src, "standby": dst}, ensure_ascii=False, indent=2))
        return 0 if ok else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
