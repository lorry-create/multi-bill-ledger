"""PC 微信 4.0/3.9「账单流水文件 → 查看详情 → 另存为保存」全自动下载采集器。

对应真实微信流程：
1. 用户在手机微信申请下载账单后，PC 微信「微信支付」会收到「账单流水文件」卡片；
2. 本采集器唤醒/聚焦 PC 微信窗口，优先通过 Windows UIA、兜底通过本地离线 RapidOCR 视觉坐标：
   - 定位并进入「微信支付」会话；
   - 定位最靠下（最新）的「账单流水文件」卡片及其下方的「查看详情」按钮并点击；
3. 自动接管弹出的 Windows 原生「另存为（#32770）」对话框：
   - 读取预填的 `微信支付账单流水文件(...).xlsx` 文件名；
   - 自动将文件保存到受控目录并点击「保存(S)」（自动处理覆盖确认弹窗）；
4. 等文件落盘且体积稳定后，交由 SyncEngine 自动上传至归账 Web 网站完成解析入账。

安全与合规说明：
- 全程仅通过官方 Windows UIA 与本机离线 RapidOCR（不联网）操作用户已登录的桌面界面；
- 不注入 DLL、不 Hook 进程、不读取微信本地加密数据库、不收集支付密码。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from .base import CollectResult

logger = logging.getLogger("bill_sync_agent.wechat_bill_downloader")

_BILL_CARD_MARKERS = ("账单流水文件", "账单流水文件已生成", "你申请的账单流水文件")
_VIEW_DETAIL_MARKERS = ("查看详情",)
_WECHAT_PAY_MARKERS = ("微信支付",)


@dataclass(frozen=True)
class OcrBox:
    text: str
    x1: float
    y1: float
    x2: float
    y2: float
    score: float = 1.0

    @property
    def cx(self) -> int:
        return int(round((self.x1 + self.x2) / 2.0))

    @property
    def cy(self) -> int:
        return int(round((self.y1 + self.y2) / 2.0))


def run_rapidocr_on_image(image_or_path) -> tuple[list[OcrBox], int, int]:  # noqa: ANN001
    """对 PIL.Image 或图片路径运行本地离线 RapidOCR，返回 (识别框列表, 宽, 高)。"""
    from PIL import Image  # noqa: PLC0415
    from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415

    if isinstance(image_or_path, (str, Path)):
        img = Image.open(image_or_path).convert("RGB")
    else:
        img = image_or_path.convert("RGB")
    width, height = img.size

    engine = RapidOCR()
    raw_result, _ = engine(img)
    boxes: list[OcrBox] = []
    if raw_result:
        for item in raw_result:
            if not item or len(item) < 2:
                continue
            poly, text = item[0], str(item[1] or "").strip()
            score = float(item[2]) if len(item) >= 3 and item[2] is not None else 1.0
            if not text or not poly:
                continue
            xs = [float(pt[0]) for pt in poly]
            ys = [float(pt[1]) for pt in poly]
            boxes.append(
                OcrBox(
                    text=text,
                    x1=min(xs),
                    y1=min(ys),
                    x2=max(xs),
                    y2=max(ys),
                    score=score,
                )
            )
    return boxes, width, height


def locate_wechat_pay_chat(
    boxes: Iterable[OcrBox], img_width: int, img_height: int
) -> tuple[int, int] | None:
    """在微信左侧会话栏中定位「微信支付」入口坐标（排除右侧聊天顶栏标题）。"""
    candidates: list[OcrBox] = []
    for b in boxes:
        if b.cx > img_width * 0.24 or b.cy < img_height * 0.09:
            continue
        clean = b.text.replace(" ", "")
        if clean == "微信支付" or (
            any(m in clean for m in _WECHAT_PAY_MARKERS) and "凭证" not in clean
        ):
            candidates.append(b)
    if not candidates:
        return None
    # 优先精确匹配 "微信支付"，再选最靠上的列表项
    candidates.sort(key=lambda b: (0 if b.text.replace(" ", "") == "微信支付" else 1, b.y1))
    chosen = candidates[0]
    return chosen.cx, chosen.cy


def locate_bill_file_detail_button(
    boxes: Iterable[OcrBox], img_width: int, img_height: int
) -> tuple[int, int] | None:
    """在微信右侧消息区定位最新（最靠下）「账单流水文件」卡片对应的「查看详情」按钮坐标。"""
    box_list = list(boxes)
    right_min_x = img_width * 0.25

    anchors = [
        b
        for b in box_list
        if b.cx >= right_min_x
        and any(marker in b.text.replace(" ", "") for marker in _BILL_CARD_MARKERS)
    ]
    if not anchors:
        return None

    # 选最靠下（最新生成）的一张账单流水文件卡片
    latest_anchor = max(anchors, key=lambda b: b.y2)

    # 在该卡片标题下方、合理卡片高度范围内寻找最近的「查看详情」
    max_card_height = max(260.0, img_height * 0.55)
    details = [
        b
        for b in box_list
        if b.cx >= right_min_x
        and any(m in b.text.replace(" ", "") for m in _VIEW_DETAIL_MARKERS)
        and b.y1 >= latest_anchor.y1
        and (b.y2 - latest_anchor.y1) <= max_card_height
        and abs(b.x1 - latest_anchor.x1) <= img_width * 0.35
    ]
    if not details:
        return None

    # 取紧跟该卡片内容下方最近的一个「查看详情」
    details.sort(key=lambda b: b.y1 - latest_anchor.y2)
    chosen = details[0]
    return chosen.cx, chosen.cy


def _wait_file_stable(path: Path, timeout_seconds: float = 15.0) -> bool:
    """等待文件写入完毕且连续两次检查字节数一致。"""
    deadline = time.monotonic() + timeout_seconds
    last_size = -1
    while time.monotonic() < deadline:
        if path.is_file():
            try:
                size = path.stat().st_size
            except OSError:
                size = -1
            if size > 0 and size == last_size:
                return True
            last_size = size
        time.sleep(0.4)
    return path.is_file() and path.stat().st_size > 0


def _snapshot_bill_files(directory: Path) -> dict[Path, float]:
    if not directory.is_dir():
        return {}
    snap: dict[Path, float] = {}
    for p in directory.iterdir():
        if p.is_file() and p.suffix.lower() in {".xlsx", ".csv", ".zip"} and "微信支付账单" in p.name:
            try:
                snap[p] = p.stat().st_mtime
            except OSError:
                pass
    return snap


def _has_interactive_desktop() -> bool:
    """检测当前进程是否运行在可访问桌面窗口的交互式 Windows 会话中。"""
    try:
        import ctypes  # noqa: PLC0415

        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        visible_count = [0]

        def _cb(hwnd, _):  # noqa: ANN001
            if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
                visible_count[0] += 1
                return False
            return True

        user32.EnumWindows(enum_proc(_cb), 0)
        return visible_count[0] > 0
    except Exception:
        return True


class WeChatBillFileDownloader:
    """自动化操作 PC 微信「微信支付 → 账单流水文件 → 查看详情 → 保存」下载最新账单文件。"""

    def __init__(
        self,
        *,
        download_dir: Path,
        system_downloads_dir: Path | None = None,
        save_dialog_timeout: float = 15.0,
    ) -> None:
        self._download_dir = download_dir
        self._system_downloads = system_downloads_dir or (Path.home() / "Downloads")
        self._save_dialog_timeout = save_dialog_timeout

    def _find_wechat_window(self, auto):  # noqa: ANN001
        """查找已登录的 PC 微信 3.9 或 4.0 主窗口。"""
        for cls_name in ("WeChatMainWndForPC", "mmui::MainWindow"):
            win = auto.WindowControl(searchDepth=1, ClassName=cls_name)
            if win.Exists(0.6):
                return win
        for title in ("微信", "WeChat"):
            win = auto.WindowControl(searchDepth=1, Name=title)
            if win.Exists(0.6):
                return win
        # 兜底扫描顶层 Qt 窗口
        root = auto.GetRootControl()
        for child in root.GetChildren():
            nm = (getattr(child, "Name", "") or "").strip()
            cls = (getattr(child, "ClassName", "") or "").strip()
            if nm in ("微信", "WeChat") or ("WeChat" in cls) or ("mmui::MainWindow" in cls):
                return child
        return None

    def _find_save_dialog(self, auto):  # noqa: ANN001
        """查找弹出的 Windows 原生另存为（#32770）对话框。"""
        for title in ("另存为", "保存", "Save As", "Save"):
            dlg = auto.WindowControl(searchDepth=1, ClassName="#32770", Name=title)
            if dlg.Exists(0.4):
                return dlg
        # 微信子进程有时将 #32770 作为主窗口的子窗口弹出
        dlg = auto.WindowControl(searchDepth=2, ClassName="#32770")
        if dlg.Exists(0.4):
            return dlg
        return None

    def _complete_save_dialog(
        self,
        auto,  # noqa: ANN001
        dlg,  # noqa: ANN001
        *,
        before_downloads: dict[Path, float],
    ) -> Path | None:
        """接管 Windows 另存为对话框：重定向至受控目录或点击保存并返回落盘文件路径。"""
        self._download_dir.mkdir(parents=True, exist_ok=True)
        dlg.SetActive()
        time.sleep(0.3)

        # 读取预填文件名（例如 微信支付账单流水文件(20261102-20261202)_20261202151607）
        file_edit = dlg.EditControl(Name="文件名(N):")
        if not file_edit.Exists(0.6):
            file_edit = dlg.EditControl(Name="File name:")
        if not file_edit.Exists(0.6):
            # 兜底取最后一个 EditControl（标准 #32770 中文件名框位于底部）
            edits = [
                c
                for c in dlg.GetChildren()
                if getattr(c, "ControlTypeName", "") == "EditControl"
            ]
            file_edit = edits[-1] if edits else None

        target_path: Path | None = None
        if file_edit is not None and file_edit.Exists(0.4):
            try:
                vp = file_edit.GetValuePattern()
                raw_name = (vp.Value or "").strip()
            except Exception:
                raw_name = ""

            if raw_name:
                base_name = Path(raw_name).name
                if not Path(base_name).suffix:
                    base_name = f"{base_name}.xlsx"
                target_path = self._download_dir / base_name
                try:
                    vp = file_edit.GetValuePattern()
                    vp.SetValue(str(target_path))
                    time.sleep(0.25)
                except Exception:
                    # 若 ValuePattern 只读，则保留默认 Downloads 路径直接点保存
                    target_path = None

        # 点击「保存(S)」按钮，兜底发送 Alt+S
        save_btn = dlg.ButtonControl(Name="保存(S)")
        if not save_btn.Exists(0.5):
            save_btn = dlg.ButtonControl(Name="Save")
        if save_btn.Exists(0.5):
            save_btn.Click(simulateMove=False)
        else:
            auto.SendKeys("{Alt}s")

        time.sleep(0.6)

        # 若弹出「确认另存为 / 已存在，是否替换」弹窗，自动点击「是(Y)」
        confirm_dlg = auto.WindowControl(searchDepth=2, ClassName="#32770", Name="确认另存为")
        if confirm_dlg.Exists(0.8):
            yes_btn = confirm_dlg.ButtonControl(Name="是(Y)")
            if yes_btn.Exists(0.4):
                yes_btn.Click(simulateMove=False)
            else:
                auto.SendKeys("{Alt}y")

        # 优先等待受控目录目标文件落盘
        if target_path is not None and _wait_file_stable(target_path, timeout_seconds=12.0):
            return target_path

        # 兜底：检查系统 Downloads 目录中是否新写入了微信支付账单文件
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            after = _snapshot_bill_files(self._system_downloads)
            newest: list[tuple[float, Path]] = []
            for p, mtime in after.items():
                if p not in before_downloads or mtime > before_downloads[p]:
                    newest.append((mtime, p))
            if newest:
                newest.sort(reverse=True)
                chosen = newest[0][1]
                if _wait_file_stable(chosen, timeout_seconds=6.0):
                    return chosen
            time.sleep(0.4)
        return None

    def download_latest_bill(
        self,
        *,
        target_month: str | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> CollectResult:
        """执行完整自动下载：唤醒微信 -> 进入微信支付 -> 点查看详情 -> 自动另存为。"""
        try:
            import uiautomation as auto  # noqa: PLC0415
            from PIL import ImageGrab  # noqa: PLC0415
        except ImportError as exc:
            return CollectResult(
                source="wechat",
                target_month=target_month,
                error_code="WECHAT_AUTO_DEPS_MISSING",
                error_message=f"缺少本机自动化依赖（uiautomation / Pillow）：{exc}",
            )

        if not _has_interactive_desktop():
            return CollectResult(
                source="wechat",
                target_month=target_month,
                error_code="NON_INTERACTIVE_SESSION",
                error_message=(
                    "当前后端/助手运行在后台隔离会话中，无法读取桌面微信窗口。"
                    "请在本机桌面运行 start_all.bat 启动服务（或点击微信「查看详情 → 保存」到下载目录，助手会在 3 秒内自动抓取导入）。"
                ),
            )

        before_downloads = _snapshot_bill_files(self._system_downloads)

        with auto.UIAutomationInitializerInThread():
            win = self._find_wechat_window(auto)
            if win is None:
                # 尝试用微信默认全局快捷键 Ctrl+Alt+W 唤醒托盘窗口
                try:
                    auto.SendKeys("{Ctrl}{Alt}w")
                    time.sleep(1.2)
                    win = self._find_wechat_window(auto)
                except Exception:
                    win = None

            if win is None:
                return CollectResult(
                    source="wechat",
                    target_month=target_month,
                    error_code="WECHAT_NOT_LOGGED_IN",
                    error_message="未检测到已登录的 PC 微信窗口，请先打开并登录电脑版微信",
                )

            try:
                win.SetActive()
            except Exception:
                pass
            time.sleep(0.4)

            rect = win.BoundingRectangle
            left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
            if right - left < 200 or bottom - top < 200:
                return CollectResult(
                    source="wechat",
                    target_month=target_month,
                    error_code="WECHAT_WINDOW_MINIMIZED",
                    error_message="PC 微信窗口当前处于最小化状态，请先将微信主窗口恢复到桌面",
                )

            if on_status:
                on_status("正在定位 PC 微信「微信支付」账单流水文件卡片…")

            # 1) 截屏并使用离线 RapidOCR 检查当前画面
            shot = ImageGrab.grab(bbox=(left, top, right, bottom))
            boxes, w, h = run_rapidocr_on_image(shot)

            detail_pos = locate_bill_file_detail_button(boxes, w, h)
            if detail_pos is None:
                # 未在右侧看到「账单流水文件」，先点击左侧「微信支付」会话
                pay_pos = locate_wechat_pay_chat(boxes, w, h)
                if pay_pos is not None:
                    auto.Click(left + pay_pos[0], top + pay_pos[1])
                    time.sleep(0.9)
                    shot = ImageGrab.grab(bbox=(left, top, right, bottom))
                    boxes, w, h = run_rapidocr_on_image(shot)
                    detail_pos = locate_bill_file_detail_button(boxes, w, h)
                else:
                    # 尝试 UIA 直接点击「微信支付」会话项
                    pay_item = win.ListItemControl(Name="微信支付")
                    if pay_item.Exists(1.0):
                        pay_item.Click(simulateMove=False)
                        time.sleep(0.9)
                        shot = ImageGrab.grab(bbox=(left, top, right, bottom))
                        boxes, w, h = run_rapidocr_on_image(shot)
                        detail_pos = locate_bill_file_detail_button(boxes, w, h)

            if detail_pos is None:
                return CollectResult(
                    source="wechat",
                    target_month=target_month,
                    error_code="WECHAT_BILL_CARD_NOT_FOUND",
                    error_message=(
                        "未在 PC 微信「微信支付」当前界面找到「账单流水文件 → 查看详情」卡片，"
                        "请先在手机微信申请下载账单并确保该卡片可见"
                    ),
                )

            if on_status:
                on_status("已定位「账单流水文件 → 查看详情」，正在点击下载…")

            # 2) 点击「查看详情」触发 Windows 另存为弹窗
            auto.Click(left + detail_pos[0], top + detail_pos[1])

            # 3) 等待并自动接管 Windows「另存为」弹窗
            dlg = None
            deadline = time.monotonic() + self._save_dialog_timeout
            while time.monotonic() < deadline:
                dlg = self._find_save_dialog(auto)
                if dlg is not None:
                    break
                time.sleep(0.35)

            if dlg is None:
                return CollectResult(
                    source="wechat",
                    target_month=target_month,
                    error_code="WECHAT_SAVE_DIALOG_TIMEOUT",
                    error_message="点击「查看详情」后未检测到系统另存为弹窗（账单链接可能已过期或微信弹出二次确认）",
                )

            if on_status:
                on_status("正在自动保存微信账单 XLSX 文件…")

            saved_path = self._complete_save_dialog(
                auto, dlg, before_downloads=before_downloads
            )
            if saved_path is None:
                return CollectResult(
                    source="wechat",
                    target_month=target_month,
                    error_code="WECHAT_FILE_SAVE_FAILED",
                    error_message="已点击保存但未在目标目录检测到落盘的微信账单文件",
                )

            logger.info("已自动从 PC 微信下载账单文件：%s", saved_path)
            return CollectResult(
                source="wechat",
                target_month=target_month,
                files=[saved_path],
            )
