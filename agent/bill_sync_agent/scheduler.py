"""同步编排器与定时任务调度：负责心跳认领、支付宝月度同步、微信定期采集与收件箱监听。"""

from __future__ import annotations

import logging
import tempfile
import threading
from contextlib import nullcontext

from httpx import HTTPError
from pathlib import Path
from typing import Any

from .api_client import SyncApiClient, SyncApiError
from .collectors.alipay_playwright import AlipayPlaywrightCollector, previous_month
from .collectors.pingan_playwright import PinganPlaywrightCollector
from .collectors.inbox_watchdog import InboxWatcher
from .collectors.wechat_bill_file_downloader import WeChatBillFileDownloader
from .collectors.wechat_pc_uia import WeChatPcUiaCollector, discover_wechat_file_dirs
from .config import AgentConfig
from .notifier import notify
from .utils.fingerprint import LocalFingerprintStore
from .wechat_supervisor import FOREGROUND, OPEN_CHAT, UPLOAD, collect_wechat_bounded

logger = logging.getLogger("bill_sync_agent.scheduler")


class SyncEngine:
    """核心同步运行时，既可供托盘模式后台运行，也可供 CLI 单次触发。"""

    def __init__(self, config: AgentConfig, api_client: SyncApiClient, *, requested_only: bool = False) -> None:
        self._requested_only = requested_only
        self._config = config
        self._api = api_client
        self._store = LocalFingerprintStore(config.cache_db_path)
        self._alipay = AlipayPlaywrightCollector(
            profile_dir=config.browser_profile_dir,
            download_dir=config.download_dir,
            login_timeout_seconds=config.alipay_login_timeout_seconds,
        )
        self._wechat = WeChatPcUiaCollector()
        self._wechat_downloader = WeChatBillFileDownloader(
            download_dir=config.download_dir,
            system_downloads_dir=config.download_dir if requested_only else None,
        )
        shared_dirs: list[Path] = []
        if not requested_only:
            downloads_dir = Path.home() / "Downloads"
            if downloads_dir.is_dir():
                shared_dirs.append(downloads_dir)
            shared_dirs.extend(discover_wechat_file_dirs())
        self._inbox = InboxWatcher(
            config.inbox_dir,
            self._store,
            on_bill_file=self._handle_inbox_file,
            shared_watch_dirs=shared_dirs,
        )
        self._stop = threading.Event()
        self.fatal_stop_event = threading.Event()
        self._sync_lock = threading.Lock()
        self._scheduler = None
        self._hb_thread: threading.Thread | None = None
        self._active_task: threading.Thread | None = None

    # ---------------------------------------------------------------- 单次同步动作

    def run_alipay_sync(
        self,
        *,
        target_month: str | None = None,
        target_end_month: str | None = None,
        run_id: str | None = None,
        auto_confirm: bool | None = None,
    ) -> dict[str, Any]:
        month = target_month or previous_month()
        with self._sync_lock:
            def _on_wait(msg: str) -> None:
                notify("支付宝账单获取需要确认", msg)
                if run_id:
                    try:
                        self._api.update_run(run_id, status="waiting_login", message=msg)
                    except (SyncApiError, HTTPError):
                        pass

            period = {"end_month": target_end_month} if target_end_month else {}
            result = self._alipay.collect(target_month=month, on_waiting_login=_on_wait, **period)
            if result.error_code:
                notify("支付宝自动同步失败", result.error_message or result.error_code)
                if run_id:
                    try:
                        self._api.update_run(
                            run_id,
                            status="failed",
                            error_code=result.error_code,
                            message=result.error_message,
                        )
                    except SyncApiError:
                        pass
                return {"status": "failed", "error_code": result.error_code, "message": result.error_message}

            if target_end_month and run_id and len(result.files) != 1:
                self._api.update_run(run_id, status="failed", error_code="ALIPAY_RANGE_FILE_COUNT")
                return {"status": "failed", "error_code": "ALIPAY_RANGE_FILE_COUNT"}

            last_resp: dict[str, Any] = {}
            for bill_path in result.files:
                try:
                    resp = self._api.ingest_file(
                        source="alipay",
                        file_path=bill_path,
                        target_month=month,
                        **({"target_end_month": target_end_month} if target_end_month else {}),
                        run_id=run_id,
                        auto_confirm=auto_confirm,
                    )
                except SyncApiError as exc:
                    if not run_id or exc.status_code not in {413, 415, 422}:
                        raise
                    self._api.update_run(run_id, status="failed", error_code=exc.code)
                    return {"status": "failed", "error_code": exc.code}
                last_resp = self._api.wait_for_run(resp["run_id"], timeout=60.0)
                scope = f"{month} 至 {target_end_month}" if target_end_month else month
                self._notify_run_result("支付宝", scope, last_resp)
            return last_resp

    def run_pingan_sync(
        self, *, target_month: str, run_id: str, account_last4: str, target_end_month: str | None = None,
    ) -> None:
        def progress(message: str) -> None:
            waiting = message.startswith("请在平安")
            try:
                self._api.update_run(run_id, status="waiting_login" if waiting else "running",
                                     error_code="PINGAN_WAITING" if waiting else None, message=message)
            except (SyncApiError, HTTPError):
                pass

        with self._sync_lock:
            self._config.download_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="pingan-run-", dir=self._config.download_dir) as tmp:
                result = PinganPlaywrightCollector().collect(
                    month=target_month, account_last4=account_last4, directory=Path(tmp),
                    stop=self._stop, on_waiting=progress,
                    **({"end_month": target_end_month} if target_end_month else {}),
                )
                if result.error_code:
                    self._api.update_run(run_id, status="failed", error_code=result.error_code)
                    return
                try:
                    receipt = self._api.ingest_file(
                        source="bank", file_path=result.files[0], target_month=target_month,
                        run_id=run_id, auto_confirm=False, account_last4=account_last4,
                        **({"target_end_month": target_end_month} if target_end_month else {}),
                    )
                except SyncApiError as exc:
                    if exc.status_code in {413, 415, 422}:
                        self._api.update_run(run_id, status="failed", error_code=exc.code)
                        return
                    raise
                self._api.wait_for_run(receipt["run_id"], timeout=60.0)

    def run_wechat_bill_download_sync(
        self,
        *,
        target_month: str | None = None,
        run_id: str | None = None,
        auto_confirm: bool | None = None,
    ) -> dict[str, Any]:
        """优先执行 PC 微信「账单流水文件 → 查看详情 → 自动另存为 → 上传入账」全自动流程。"""
        isolated = self._requested_only and target_month is not None
        with self._sync_lock, (
            tempfile.TemporaryDirectory(prefix="wechat-run-", dir=self._config.download_dir)
            if isolated else nullcontext()
        ) as folder:
            def _on_status(msg: str) -> None:
                logger.info(msg)
                if msg in (FOREGROUND, OPEN_CHAT):
                    notify("需要打开微信支付会话", msg)
                if run_id:
                    try:
                        self._api.update_run(run_id, status="running", message=msg)
                    except (SyncApiError, HTTPError):
                        # A brief loopback outage cannot remove the local hard deadline.
                        logger.warning("无法回报微信采集进度")

            if isolated:
                dl = collect_wechat_bounded(
                    target_month, Path(folder), status=_on_status, cancelled=self._stop.is_set,
                )
            else:
                dl = self._wechat_downloader.download_latest_bill(
                    target_month=target_month, on_status=_on_status,
                )
            if dl.files:
                if isolated:
                    _on_status(UPLOAD)
                last_resp: dict[str, Any] = {}
                for bill_path in dl.files:
                    try:
                        resp = self._api.ingest_file(
                            source="wechat", file_path=bill_path, target_month=target_month,
                            run_id=run_id, auto_confirm=auto_confirm,
                        )
                    except SyncApiError as exc:
                        return {"status": "failed", "error_code": exc.code, "message": exc.message}
                    last_resp = self._api.wait_for_run(resp["run_id"], timeout=60.0)
                    self._notify_run_result("微信支付", target_month or "账单", last_resp)
                return last_resp
            return {
                "status": "failed",
                "error_code": dl.error_code or "WECHAT_DOWNLOAD_FAILED",
                "message": dl.error_message or "未下载到微信账单文件",
            }

    def run_wechat_sync(
        self,
        *,
        target_month: str | None = None,
        run_id: str | None = None,
        auto_confirm: bool | None = None,
        trigger_type: str = "realtime",
    ) -> dict[str, Any]:
        # 指定账期的手动任务只接收该月的账单流水文件。
        if trigger_type == "manual":
            dl_resp = self.run_wechat_bill_download_sync(
                target_month=target_month,
                run_id=run_id,
                auto_confirm=auto_confirm,
            )
            if dl_resp.get("status") in {"completed", "needs_review", "running"}:
                return dl_resp
            if target_month or dl_resp.get("error_code") not in {
                "WECHAT_BILL_CARD_NOT_FOUND",
                "WECHAT_AUTO_DEPS_MISSING",
            }:
                if run_id:
                    try:
                        self._api.update_run(
                            run_id,
                            status="failed",
                            error_code=dl_resp.get("error_code"),
                            message=dl_resp.get("message"),
                        )
                    except SyncApiError:
                        pass
                return dl_resp

        with self._sync_lock:
            result = self._wechat.collect(target_month=target_month)
            if result.error_code:
                if run_id:
                    try:
                        self._api.update_run(
                            run_id,
                            status="failed",
                            error_code=result.error_code,
                            message=result.error_message,
                        )
                    except SyncApiError:
                        pass
                return {"status": "failed", "error_code": result.error_code, "message": result.error_message}

            fresh_records = [
                rec
                for rec in result.records
                if not self._store.is_seen("wechat", rec.external_event_id)
            ]
            if not fresh_records:
                if run_id:
                    try:
                        self._api.update_run(
                            run_id,
                            status="completed",
                            message="PC 微信「微信支付」暂无新的未同步账单卡片",
                        )
                    except SyncApiError:
                        pass
                return {"status": "completed", "fetched_count": 0, "imported_count": 0}

            resp = self._api.ingest_records(
                source="wechat",
                records=[rec.to_payload() for rec in fresh_records],
                trigger_type=trigger_type,
                target_month=target_month,
                run_id=run_id,
                auto_confirm=auto_confirm,
            )
            self._store.mark_seen(
                "wechat", [rec.external_event_id for rec in fresh_records]
            )
            self._notify_run_result("微信支付", target_month or "近期", resp)
            return resp

    def _handle_inbox_file(self, source: str, file_path: Path) -> None:
        logger.info("收件箱检测到新账单：source=%s file=%s", source, file_path.name)
        resp = self._api.ingest_file(source=source, file_path=file_path)
        final = self._api.wait_for_run(resp["run_id"], timeout=60.0)
        label = "支付宝" if source == "alipay" else "微信"
        self._notify_run_result(label, file_path.name, final)

    def _notify_run_result(self, platform: str, scope: str, run_info: dict[str, Any]) -> None:
        status = run_info.get("status")
        if status == "completed":
            imported = run_info.get("imported_count", 0)
            skipped = run_info.get("skipped_duplicate_count", 0)
            if imported > 0:
                notify(
                    f"{platform}自动入账成功",
                    f"{scope} 新增 {imported} 笔（跳过重复 {skipped} 笔）",
                    launch_url=f"{self._config.web_url}/transactions",
                )
        elif status == "needs_review":
            batch_id = run_info.get("import_batch_id") or run_info.get("batch_id")
            url = (
                f"{self._config.web_url}/import/{batch_id}"
                if batch_id
                else f"{self._config.web_url}/sync"
            )
            notify(
                f"{platform}账单需要人工复核",
                run_info.get("message") or "存在缺失字段或疑似重复项，请前往导入中心确认",
                launch_url=url,
            )

    # ---------------------------------------------------------------- 后台守护与调度

    def start(self) -> None:
        self._stop.clear()
        if not self._requested_only:
            self._inbox.start()
        self._hb_thread = threading.Thread(
            target=self._heartbeat_loop, name="sync-heartbeat", daemon=True
        )
        self._hb_thread.start()
        if not self._requested_only:
            self._start_scheduler()
        logger.info("自动同步引擎已启动 backend=%s inbox=%s", self._config.backend_url, self._config.inbox_dir)

    def stop(self) -> None:
        self._stop.set()
        if not self._requested_only:
            self._inbox.stop()
        if self._scheduler is not None:
            try:
                self._scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._scheduler = None
        if self._hb_thread is not None:
            self._hb_thread.join(timeout=3)
            self._hb_thread = None
        if self._active_task is not None:
            self._active_task.join(timeout=4)
            self._active_task = None

    def _start_scheduler(self) -> None:
        try:
            from apscheduler.schedulers.background import BackgroundScheduler  # noqa: PLC0415
            from apscheduler.triggers.cron import CronTrigger  # noqa: PLC0415
            from apscheduler.triggers.interval import IntervalTrigger  # noqa: PLC0415
        except ImportError:
            logger.warning("未安装 apscheduler，仅启用心跳认领与收件箱监听")
            return

        sched = BackgroundScheduler()
        # 每月 1 日 10:00 自动拉取支付宝上月账单
        sched.add_job(
            lambda: self.run_alipay_sync(target_month=previous_month()),
            CronTrigger(day=1, hour=10, minute=0),
            id="alipay_monthly",
            misfire_grace_time=3600 * 24 * 7,
            replace_existing=True,
        )
        # 定期读取 PC 微信「微信支付」会话新卡片
        sched.add_job(
            lambda: self.run_wechat_sync(trigger_type="realtime"),
            IntervalTrigger(seconds=self._config.wechat_poll_seconds),
            id="wechat_realtime",
            replace_existing=True,
        )
        sched.start()
        self._scheduler = sched

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                # 只为用户点选的平台打开窗口。心跳不等同于平台已登录。
                statuses = {} if self._requested_only else {
                    "alipay": "online", "wechat": self._wechat.check_online()
                }
                if self._requested_only:
                    busy = self._active_task is not None and self._active_task.is_alive()
                    hb = self._api.heartbeat(
                        connector_statuses=statuses, claim_limit=int(not busy), can_collect_pingan=True,
                        can_collect_month_range=True,
                    )
                else:
                    hb = self._api.heartbeat(connector_statuses=statuses, claim_limit=1, can_collect_month_range=True)
                tasks = hb.get("pending_runs", [])
                if self._requested_only and tasks:
                    self._active_task = threading.Thread(
                        target=self._run_pending_tasks, args=(tasks,), name="sync-requested-job", daemon=True,
                    )
                    self._active_task.start()
                else:
                    self._run_pending_tasks(tasks)
            except SyncApiError as exc:
                logger.warning("同步心跳返回错误：%s", exc)
                if exc.status_code == 401 or exc.code in {
                    "SYNC_TOKEN_REVOKED",
                    "SYNC_TOKEN_INVALID",
                    "SYNC_TOKEN_EXPIRED",
                }:
                    logger.error("同步令牌已失效或被吊销，桌面助手自动退出以避免无效重试")
                    self._stop.set()
                    self.fatal_stop_event.set()
                    break
            except Exception as exc:
                logger.debug("无法连接后端或心跳异常：%s", exc)
            self._stop.wait(self._config.heartbeat_interval_seconds)

    def _run_pending_tasks(self, tasks: list[dict[str, Any]]) -> None:
        for task in tasks:
            job_id, src = task["run_id"], task["source"]
            end_month = task.get("target_end_month")
            period = {"target_end_month": end_month} if end_month else {}
            try:
                if src == "alipay":
                    self.run_alipay_sync(
                        target_month=task.get("target_month"), run_id=job_id, auto_confirm=task.get("auto_confirm"),
                        **period,
                    )
                elif src == "wechat":
                    self.run_wechat_sync(
                        target_month=task.get("target_month"), run_id=job_id, auto_confirm=task.get("auto_confirm"),
                        trigger_type="manual",
                    )
                elif src == "bank" and self._requested_only:
                    self.run_pingan_sync(
                        target_month=task.get("target_month") or "",
                        run_id=job_id, account_last4=task.get("account_last4") or "",
                        **period,
                    )
            except Exception as exc:
                logger.warning("%s 同步任务异常：%s", src, type(exc).__name__)
                try:
                    # Server refuses to overwrite an expired or already imported job.
                    self._api.update_run(
                        job_id, status="failed", error_code="AGENT_SYNC_FAILED",
                        message="桌面助手处理异常，可重试。",
                    )
                except (SyncApiError, HTTPError):
                    logger.warning("无法回报桌面助手终态")
