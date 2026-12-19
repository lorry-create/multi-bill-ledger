"""与 multi-bill-ledger 后端 /api/sync/agent/* 通信的客户端。"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import socket
import time
from pathlib import Path
from typing import Any

import httpx

from . import __version__

logger = logging.getLogger("bill_sync_agent.api_client")


class SyncApiError(RuntimeError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(f"[{status_code} {code}] {message}")
        self.status_code = status_code
        self.code = code
        self.message = message


class SyncApiClient:
    def __init__(
        self,
        backend_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = backend_url.rstrip("/")
        self._token = token.strip()
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self._base_url,
            timeout=timeout,
            headers={"Authorization": f"Bearer {self._token}"},
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._token}"}
        if extra:
            headers.update(extra)
        return headers

    def _handle_response(self, response: httpx.Response) -> dict[str, Any]:
        if 200 <= response.status_code < 300:
            if not response.content:
                return {}
            return response.json()
        code = "HTTP_ERROR"
        message = response.text[:300]
        try:
            body = response.json()
            err = body.get("error") or {}
            code = str(err.get("code") or code)
            message = str(err.get("message") or message)
        except Exception:
            pass
        raise SyncApiError(response.status_code, code, message)

    def heartbeat(
        self,
        connector_statuses: dict[str, str] | None = None,
        hostname: str | None = None,
        claim_limit: int | None = None,
        can_collect_pingan: bool = False,
        can_collect_month_range: bool = False,
    ) -> dict[str, Any]:
        connectors = {
            src: {"status": status}
            for src, status in (connector_statuses or {}).items()
        }
        payload = {
            "agent_version": __version__,
            "hostname": hostname or socket.gethostname(),
            "connectors": connectors,
        }
        if claim_limit is not None:
            payload["claim_limit"] = claim_limit
        if can_collect_pingan:
            payload["can_collect_pingan"] = True
        if can_collect_month_range:
            payload["can_collect_month_range"] = True
        resp = self._client.post(
            "/api/sync/agent/heartbeat",
            json=payload,
            headers=self._headers(),
            timeout=3,
        )
        return self._handle_response(resp)

    def update_run(
        self,
        run_id: str,
        *,
        status: str,
        error_code: str | None = None,
        message: str | None = None,
        timeout: float = 4,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"status": status}
        if error_code is not None:
            payload["error_code"] = error_code
        if message is not None:
            payload["message"] = message
        resp = self._client.patch(
            f"/api/sync/agent/runs/{run_id}",
            json=payload,
            headers=self._headers(),
            timeout=timeout,
        )
        return self._handle_response(resp)

    def get_run(self, run_id: str) -> dict[str, Any]:
        resp = self._client.get(
            f"/api/sync/agent/runs/{run_id}",
            headers=self._headers(),
        )
        return self._handle_response(resp)

    def ingest_file(
        self,
        *,
        source: str,
        file_path: Path,
        target_month: str | None = None,
        run_id: str | None = None,
        auto_confirm: bool | None = None,
        idempotency_key: str | None = None,
        account_last4: str | None = None,
        target_end_month: str | None = None,
    ) -> dict[str, Any]:
        raw = file_path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()[:24]
        scope = target_month or "auto"
        if target_end_month:
            scope = f"{scope}:{target_end_month}"
        idem = idempotency_key or f"file:{source}:{scope}:{digest}"

        data: dict[str, str] = {"source": source}
        if target_month:
            data["target_month"] = target_month
        if target_end_month:
            data["target_end_month"] = target_end_month
        if run_id:
            data["run_id"] = run_id
        if auto_confirm is not None:
            data["auto_confirm"] = "true" if auto_confirm else "false"
        if account_last4 is not None:
            data["account_last4"] = account_last4

        mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        files = {"file": (file_path.name, raw, mime)}
        resp = self._client.post(
            "/api/sync/agent/ingest/file",
            data=data,
            files=files,
            headers=self._headers({"Idempotency-Key": idem}),
        )
        return self._handle_response(resp)

    def ingest_records(
        self,
        *,
        source: str,
        records: list[dict[str, Any]],
        trigger_type: str = "realtime",
        target_month: str | None = None,
        run_id: str | None = None,
        auto_confirm: bool | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        event_ids = ",".join(sorted(str(item["external_event_id"]) for item in records))
        digest = hashlib.sha256(event_ids.encode("utf-8")).hexdigest()[:24]
        idem = idempotency_key or f"rec:{source}:{digest}"

        payload: dict[str, Any] = {
            "source": source,
            "trigger_type": trigger_type,
            "records": records,
        }
        if target_month:
            payload["target_month"] = target_month
        if run_id:
            payload["run_id"] = run_id
        if auto_confirm is not None:
            payload["auto_confirm"] = auto_confirm

        resp = self._client.post(
            "/api/sync/agent/ingest/records",
            json=payload,
            headers=self._headers({"Idempotency-Key": idem}),
        )
        return self._handle_response(resp)

    def wait_for_run(
        self, run_id: str, *, poll_interval: float = 1.0, timeout: float = 60.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            info = self.get_run(run_id)
            if info.get("status") in {"completed", "needs_review", "failed"}:
                return info
            if time.monotonic() >= deadline:
                return info
            time.sleep(poll_interval)
