"""PC 微信 4.0/3.9「账单流水文件 → 查看详情 → 另存为保存」全自动下载采集器。

对应真实微信流程：
1. 用户在手机微信申请下载账单后，PC 微信「微信支付」会收到「账单流水文件」卡片；
2. 本采集器唤醒/聚焦 PC 微信窗口，优先通过 Windows UIA、兜底通过本地离线 RapidOCR 视觉坐标：
   - 在全局搜索中选中「服务号」下的微信支付，兼容独立窗口与内嵌会话；
   - 从最新消息向上查找账单范围符合目标月的卡片，再点击「查看详情」；
3. 自动接管弹出的 Windows 原生「另存为（#32770）」对话框：
   - 读取预填的 `微信支付账单流水文件(...).xlsx` 文件名；
   - 自动保存账单，保留已有的同名文件；
4. 等文件落盘且体积稳定后，交由 SyncEngine 自动上传至归账 Web 网站完成解析入账。

安全与合规说明：
- 全程仅通过官方 Windows UIA 与本机离线 RapidOCR（不联网）操作用户已登录的桌面界面；
- 不注入 DLL、不 Hook 进程、不读取微信本地加密数据库、不收集支付密码。
"""

from __future__ import annotations

import io
import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

from ..desktop import windows_desktop_ready
from ..wechat_supervisor import CHECK_BILL, FIND_DETAIL, FOREGROUND, HISTORY, INIT, OCR, OPEN_CHAT, SEARCH, WINDOW
from .base import CollectResult
from .wechat_month import month_bounds

logger = logging.getLogger("bill_sync_agent.wechat_bill_downloader")

_BILL_CARD_MARKERS = ("账单流水文件", "账单流水文件已生成", "你申请的账单流水文件")
_VIEW_DETAIL_MARKERS = ("查看详情",)
_WECHAT_PAY_MARKERS = ("微信支付",)
_SEARCH_SECTION_END = ("最近使用", "聊天记录", "小程序", "联系人", "群聊", "公众号", "功能", "搜一搜", "网络搜索")
_MAX_HISTORY_SCROLLS = 32
_HISTORY_WHEEL_STEPS = 3
_MAX_BOTTOM_SCROLLS = 8
_SCROLL_SETTLE_SECONDS = 0.35
_FOREGROUND_WAIT_SECONDS = 60
_BILL_DATE = re.compile(r"(\d{4})[年./-](\d{1,2})[月./-](\d{1,2})(?:日|(?=\D|$|(?:[01]\d|2[0-3]):))")
_CST = timezone(timedelta(hours=8))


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


def run_rapidocr_on_image(image_or_path, *, engine=None) -> tuple[list[OcrBox], int, int]:  # noqa: ANN001
    """对 PIL.Image 或图片路径运行本地离线 RapidOCR，返回 (识别框列表, 宽, 高)。"""
    from PIL import Image  # noqa: PLC0415
    if engine is None:
        from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415

        engine = RapidOCR()

    if isinstance(image_or_path, (str, Path)):
        img = Image.open(image_or_path).convert("RGB")
    else:
        img = image_or_path.convert("RGB")
    width, height = img.size

    encoded = io.BytesIO()
    img.save(encoded, format="PNG")
    raw_result, _ = engine(encoded.getvalue())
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
    boxes: Iterable[OcrBox], img_width: int, img_height: int, *,
    detached: bool = False, target_month: str | None = None, allow_month_extract: bool = False,
) -> tuple[int, int] | None:
    """在消息区定位最新一张符合目标账期的卡片及其「查看详情」。"""
    box_list = list(boxes)
    right_min_x = img_width * (0.08 if detached else 0.25)

    if target_month:
        return _locate_monthly_bill(box_list, img_width, img_height, right_min_x, target_month, allow_month_extract)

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
        and b.text.replace(" ", "").rstrip("›>〉→") in _VIEW_DETAIL_MARKERS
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


def _locate_monthly_bill(
    boxes: list[OcrBox], width: int, height: int, right_min_x: float, target_month: str,
    allow_month_extract: bool = False,
) -> tuple[int, int] | None:
    today = datetime.now(_CST).date()
    titles = sorted(
        (box for box in boxes if box.cx >= right_min_x and box.text.replace(" ", "") == "账单流水文件"),
        key=lambda box: box.y1,
        reverse=True,
    )
    next_title_y = float(height)
    for title in titles:
        bottom = min(next_title_y, title.y1 + max(260, height * 0.55))
        next_title_y = title.y1
        card = sorted(
            (
                box for box in boxes
                if title.y2 <= box.cy < bottom
                and abs(box.x1 - title.x1) <= width * 0.35
                and box.cx >= right_min_x
            ),
            key=lambda box: (box.cy, box.x1),
        )
        detail = next(
            (box for box in card if box.text.replace(" ", "").rstrip("›>〉→") in _VIEW_DETAIL_MARKERS),
            None,
        )
        if detail is None:
            continue
        # 同行的日期框可能比“账单范围”高几像素。先按行合并，再拼接换行的日期。
        lines: list[list[OcrBox]] = []
        for box in card:
            if box.cy >= detail.cy:
                break
            if not lines or box.cy - lines[-1][0].cy > (box.y2 - box.y1) * 0.4:
                lines.append([])
            lines[-1].append(box)
        body = "".join(box.text for line in lines for box in sorted(line, key=lambda item: item.x1))
        _, label, range_text = re.sub(r"\s+", "", body).partition("账单范围")
        if not label or "重新申请" in body or "记账日报" in body:
            continue
        dates = _BILL_DATE.findall(range_text.split("备注", 1)[0])
        if len(dates) != 2:
            continue
        try:
            start, end = [date(*(int(part) for part in fields)) for fields in dates]
        except ValueError:
            continue
        selected = month_bounds(start, end, target_month, today)
        if selected and (allow_month_extract or selected == (start, end)):
            return detail.cx, detail.cy
    return None


def _is_search_placeholder(text: str) -> bool:
    """匹配搜索框占位符，兼容深色模式下放大镜图标被误识为 Q/O/0 等前缀的情况。"""
    return text.replace(" ", "").lstrip("QO0o🔍") == "搜索"


def locate_wechat_pay_search_result(
    boxes: Iterable[OcrBox], width: int, height: int
) -> tuple[int, int] | None:
    """只识别搜索下拉区的服务号结果，避开同名网络建议和聊天记录。"""
    box_list = list(boxes)
    rows = sorted(
        (b for b in box_list if b.cx <= width * 0.40 and b.cy >= height * 0.08),
        key=lambda b: b.y1,
    )
    sections = [
        b for b in rows
        if b.cy <= height * 0.50 and b.text.replace(" ", "") == "服务号"
    ]
    if not any(
        b.text.replace(" ", "") == "微信支付" and b.cx < width * 0.23
        and b.cy < height * 0.12 for b in box_list
    ):
        return None
    for section in sections:
        for following in rows:
            if following.y1 <= section.y2:
                continue
            label = following.text.replace(" ", "")
            if label.startswith(_SEARCH_SECTION_END) or label == "服务号":
                break
            if label == "微信支付" and following.cy - section.cy <= height * 0.15:
                return following.cx, following.cy
    if not sections and not any(
        b.text.replace(" ", "").startswith(("搜一搜", "网络搜索", "搜索微信支付")) for b in rows
    ):
        # 深色模式下最顶部的灰字「服务号」可能未被 OCR 识别，仅当存在后续非服务号分组标题时兜底命中第一条结果
        other_sections = [
            b for b in rows
            if b.text.replace(" ", "").startswith(_SEARCH_SECTION_END)
        ]
        if other_sections:
            first_other_y = other_sections[0].y1
            for cand in rows:
                if (
                    height * 0.11 <= cand.cy < first_other_y
                    and cand.cy <= height * 0.28
                    and cand.cx <= width * 0.35
                    and cand.text.replace(" ", "") == "微信支付"
                ):
                    return cand.cx, cand.cy
    return None


@dataclass(frozen=True)
class _ChatFrame:
    bounds: tuple[int, int, int, int]
    boxes: list[OcrBox]
    message_signature: bytes
    detached: bool

    @property
    def width(self) -> int:
        return self.bounds[2] - self.bounds[0]

    @property
    def height(self) -> int:
        return self.bounds[3] - self.bounds[1]

    def is_web_search(self) -> bool:
        # 搜一搜顶部同样会出现「微信支付」，不能将输入框当作聊天标题。
        labels = {b.text.replace(" ", "").upper() for b in self.boxes if b.cy < self.height * 0.32}
        return bool(labels & {"相关搜索", "AI搜索", "微信支付-账号"}) or (
            "搜索" in labels and len(labels & {"全部", "账号", "视频", "文章", "问一问", "百科"}) >= 2
        )

    def is_wechat_pay(self) -> bool:
        if self.is_web_search():
            return False
        min_x, max_x = (0.0, 0.30) if self.detached else (0.22, 0.65)
        return any(
            b.text.replace(" ", "") == "微信支付"
            and min_x * self.width <= b.cx <= max_x * self.width
            and self.height * 0.025 <= b.cy <= self.height * 0.16
            for b in self.boxes
        )

    def position(self, point: tuple[int, int]) -> tuple[int, int]:
        return self.bounds[0] + point[0], self.bounds[1] + point[1]


class _WechatNavigationInterrupted(RuntimeError):
    """前台切换或微信会话发生变化，停止发送鼠标键盘输入。"""

    def __init__(self, message: str, code: str = "WECHAT_NAVIGATION_INTERRUPTED") -> None:
        super().__init__(message)
        self.code = code


def _replace_filename(auto, dlg, edit, pattern, target: Path) -> bool:
    """一次替换文件名，不经过输入法、剪贴板或全局键盘。失败时禁止追加重试。"""
    handle = edit.NativeWindowHandle
    if handle and edit.ClassName == "Edit":
        import ctypes

        if not ctypes.windll.user32.IsChild(ctypes.c_void_p(dlg.NativeWindowHandle), ctypes.c_void_p(handle)):
            return False
        # 让标准编辑框自行产生文本变更通知，使文件选择器同步更新实际保存路径。
        value = ctypes.create_unicode_buffer(str(target))
        auto.SendMessage(handle, 0x00B1, 0, -1)  # EM_SETSEL
        auto.SendMessage(handle, 0x00C2, 0, ctypes.addressof(value))  # EM_REPLACESEL
    else:
        # 部分文件选择器仅暴露 UIA 值。先确认旧值已清空，再写入一次。
        pattern.SetValue("")
        if pattern.Value != "":
            return False
        pattern.SetValue(str(target))
    time.sleep(0.25)
    return pattern.Value == str(target)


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
    return windows_desktop_ready()


def _load_components():
    import uiautomation as auto  # noqa: PLC0415
    from PIL import ImageGrab  # noqa: PLC0415
    from rapidocr_onnxruntime import RapidOCR  # noqa: PLC0415

    return auto, ImageGrab, RapidOCR


class WeChatBillFileDownloader:
    """自动化操作 PC 微信「微信支付 → 账单流水文件 → 查看详情 → 保存」下载最新账单文件。"""

    def __init__(
        self,
        *,
        download_dir: Path,
        system_downloads_dir: Path | None = None,
        save_dialog_timeout: float = 15.0,
        allow_month_extract: bool = False,
    ) -> None:
        self._download_dir = download_dir
        self._system_downloads = system_downloads_dir or (Path.home() / "Downloads")
        self._save_dialog_timeout = save_dialog_timeout
        self._allow_month_extract = allow_month_extract

    def _find_wechat_window(self, auto):  # noqa: ANN001
        """查找已登录的 PC 微信 3.9 或 4.0 主窗口。"""
        process_ids = {
            process.pid for process in auto.GetProcesses(detailedInfo=False)
            if process.exeName.lower() in {"weixin.exe", "wechat.exe"}
        }
        windows = [
            window for window in auto.GetRootControl().GetChildren()
            if window.ProcessId in process_ids and window.Name != "微信支付"
        ]
        main = next(
            (window for window in windows if window.ClassName in {"WeChatMainWndForPC", "mmui::MainWindow"}),
            None,
        )
        if main is not None:
            return main
        return next((window for window in windows if window.Name in {"微信", "WeChat"}), None)

    @staticmethod
    def _capture_chat(window, image_grab, engine, *, detached: bool, search_only: bool = False) -> _ChatFrame:  # noqa: ANN001
        rect = window.BoundingRectangle
        bounds = rect.left, rect.top, rect.right, rect.bottom
        width, height = rect.right - rect.left, rect.bottom - rect.top
        if width < 200 or height < 200:
            raise _WechatNavigationInterrupted("微信窗口当前不可见，请恢复到桌面后重试", "WECHAT_WINDOW_HIDDEN")
        # 搜索结果只在左上方。保留窗口原点和尺寸，供下拉框定位和屏幕坐标换算使用。
        region = bounds
        if search_only:
            region = (rect.left, rect.top, rect.left + int(width * 0.42), rect.top + int(height * 0.67))
        image = image_grab.grab(bbox=region, all_screens=True)
        boxes, _, _ = run_rapidocr_on_image(image, engine=engine)
        if not detached and not any(
            b.cx < width * 0.23 and b.cy < height * 0.13
            and (_is_search_placeholder(b.text) or b.text.replace(" ", "") == "微信支付")
            for b in boxes
        ):
            # The dark-theme search placeholder can be too faint in full-window OCR.
            from PIL import ImageOps

            search_strip = ImageOps.autocontrast(image.crop(
                (0, 0, int(width * 0.24), int(height * 0.13)),
            ).convert("L"))
            enlarged = search_strip.resize((search_strip.width * 2, search_strip.height * 2))
            search_boxes, _, _ = run_rapidocr_on_image(enlarged, engine=engine)
            boxes.extend(
                OcrBox(b.text, b.x1 / 2, b.y1 / 2, b.x2 / 2, b.y2 / 2, b.score)
                for b in search_boxes
                if _is_search_placeholder(b.text) or b.text.replace(" ", "") == "微信支付"
            )
        if (
            not detached
            and any(
                b.cx < width * 0.23 and b.cy < height * 0.12 and b.text.replace(" ", "") == "微信支付"
                for b in boxes
            )
            and not any(
                b.cx <= width * 0.40 and height * 0.08 <= b.cy <= height * 0.28 and b.text.replace(" ", "") == "服务号"
                for b in boxes
            )
        ):
            from PIL import ImageOps

            dx0, dy0 = int(width * 0.04), int(height * 0.08)
            dropdown_strip = ImageOps.autocontrast(image.crop(
                (dx0, dy0, int(width * 0.36), int(height * 0.28)),
            ).convert("L"))
            enlarged_dd = dropdown_strip.resize((dropdown_strip.width * 2, dropdown_strip.height * 2))
            dd_boxes, _, _ = run_rapidocr_on_image(enlarged_dd, engine=engine)
            boxes.extend(
                OcrBox(
                    b.text,
                    dx0 + b.x1 / 2,
                    dy0 + b.y1 / 2,
                    dx0 + b.x2 / 2,
                    dy0 + b.y2 / 2,
                    b.score,
                )
                for b in dd_boxes
                if b.text.replace(" ", "") in {"服务号", "微信支付"}
            )
        if search_only:
            return _ChatFrame(bounds, boxes, b"", detached)
        message_area = image.crop((
            int(width * (0.08 if detached else 0.27)), int(height * 0.14),
            int(width * 0.97), int(height * 0.89),
        ))
        signature = message_area.convert("L").resize((64, 64)).tobytes()
        return _ChatFrame(bounds, boxes, signature, detached)

    @staticmethod
    def _require_foreground(auto, window) -> None:  # noqa: ANN001
        if auto.GetForegroundWindow() != window.NativeWindowHandle:
            raise _WechatNavigationInterrupted("微信窗口已失去前台焦点，请保持窗口可见后重试")

    def _read_active_pay_view(self, auto, main, capture):  # noqa: ANN001
        hwnd = auto.GetForegroundWindow()
        if not hwnd:
            return None
        detached = hwnd != main.NativeWindowHandle or main.Name == "微信支付"
        window = auto.ControlFromHandle(hwnd) if detached else main
        if window is None or window.ProcessId != main.ProcessId:
            return None
        if detached and window.Name != "微信支付":
            return None
        frame = capture(window, detached=detached)
        if frame.is_wechat_pay():
            return window, frame
        return None

    def _open_wechat_pay(self, auto, main, frame, capture):  # noqa: ANN001
        """搜索服务号。结果可以打开独立窗口，也可以在主窗口显示。"""
        self._require_foreground(auto, main)
        hit = locate_wechat_pay_search_result(frame.boxes, frame.width, frame.height)
        if hit is None:
            search = main.EditControl(Name="搜索", searchDepth=8)
            if search.Exists(0.35):
                self._require_foreground(auto, main)
                search.Click(simulateMove=False)
            else:
                search_label = next((
                    b for b in frame.boxes if _is_search_placeholder(b.text)
                    and frame.width * 0.04 <= b.cx <= frame.width * 0.23
                    and frame.height * 0.025 <= b.cy <= frame.height * 0.13
                ), None)
                if search_label is None:
                    return None
                self._require_foreground(auto, main)
                auto.Click(*frame.position((search_label.cx, search_label.cy)))
            self._require_foreground(auto, main)
            auto.SendKeys("{Ctrl}a微信支付")
            for _ in range(5):
                time.sleep(0.35)
                self._require_foreground(auto, main)
                frame = capture(main, detached=False, search_only=True)
                if frame.is_web_search():
                    return None
                hit = locate_wechat_pay_search_result(frame.boxes, frame.width, frame.height)
                if hit is not None:
                    break
            if hit is None:
                self._require_foreground(auto, main)
                auto.SendKeys("{Esc}")
                return None

        self._require_foreground(auto, main)
        auto.Click(*frame.position(hit))
        for _ in range(5):
            time.sleep(0.3)
            view = self._read_active_pay_view(auto, main, capture)
            if view is not None:
                return view
        return None

    def _find_latest_visible_bill(self, auto, window, frame, capture, on_status, *, target_month=None):  # noqa: ANN001
        """优先取已完整显示的指定账期卡片，否则从最新消息向上查找。"""
        def locate(current):
            return locate_bill_file_detail_button(
                current.boxes, current.width, current.height, detached=current.detached,
                target_month=target_month, allow_month_extract=self._allow_month_extract,
            )

        def clipped(current):
            right = current.width * (0.08 if current.detached else 0.25)
            titles = [b for b in current.boxes if b.cx >= right and b.cy > current.height * 0.45
                      and b.text.replace(" ", "") == "账单流水文件"]
            return bool(titles) and not any(
                b.cx >= right and b.cy > max(t.cy for t in titles)
                and b.text.replace(" ", "").rstrip("›>〉→") == "查看详情" for b in current.boxes
            )

        if target_month and frame.is_wechat_pay():
            point = locate(frame)
            if point is not None:
                self._require_foreground(auto, window)
                return frame.position(point)

        def scroll(current, *, toward_newer):
            self._require_foreground(auto, window)
            auto.MoveTo(*current.position((int(current.width * 0.70), int(current.height * 0.61))), waitTime=0)
            if toward_newer:
                auto.WheelDown(wheelTimes=1 if target_month and clipped(current) else 12, waitTime=0)
            else:
                auto.WheelUp(wheelTimes=_HISTORY_WHEEL_STEPS, waitTime=0)
            time.sleep(_SCROLL_SETTLE_SECONDS)
            self._require_foreground(auto, window)
            next_frame = capture(window, detached=current.detached)
            if not next_frame.is_wechat_pay():
                raise _WechatNavigationInterrupted("无法确认微信支付会话标题", "WECHAT_CHAT_UNCONFIRMED")
            return next_frame

        stable = 0
        if target_month and clipped(frame) and on_status:
            on_status(FIND_DETAIL)
        for _ in range(_MAX_BOTTOM_SCROLLS):
            next_frame = scroll(frame, toward_newer=True)
            if target_month:
                point = locate(next_frame)
                if point is not None:
                    return next_frame.position(point)
            stable = stable + 1 if next_frame.message_signature == frame.message_signature else 0
            frame = next_frame
            if stable == 2:
                break
        else:
            raise _WechatNavigationInterrupted("未能回到微信支付的最新消息，请将会话滚到底部后重试", "WECHAT_SCROLL_UNSTABLE")

        stable = 0
        for step in range(_MAX_HISTORY_SCROLLS + 1):
            point = locate(frame)
            if point is not None:
                return frame.position(point)
            if step == _MAX_HISTORY_SCROLLS or stable == 2:
                return None
            if step == 0 and on_status:
                on_status(HISTORY)
            next_frame = scroll(frame, toward_newer=False)
            stable = stable + 1 if next_frame.message_signature == frame.message_signature else 0
            frame = next_frame

    def _select_payment_view(self, auto, main, capture, on_status):  # noqa: ANN001
        current = self._read_active_pay_view(auto, main, capture)
        if current is not None:
            return current

        detached = auto.WindowControl(searchDepth=1, Name="微信支付")
        window = detached if detached.Exists(0.5) and detached.ProcessId == main.ProcessId else main
        window.SetActive()
        time.sleep(0.3)
        if auto.GetForegroundWindow() != window.NativeWindowHandle:
            if on_status:
                on_status(FOREGROUND)
            deadline = time.monotonic() + _FOREGROUND_WAIT_SECONDS
            while time.monotonic() < deadline:
                hwnd = auto.GetForegroundWindow()
                if hwnd == main.NativeWindowHandle:
                    window = main
                    break
                if hwnd:
                    active = auto.ControlFromHandle(hwnd)
                    if active is not None and active.ProcessId == main.ProcessId and active.Name == "微信支付":
                        window = detached = active
                        break
                time.sleep(0.25)
            else:
                raise _WechatNavigationInterrupted("等待微信切到前台超时。", "WECHAT_FOREGROUND_TIMEOUT")
        self._require_foreground(auto, window)
        # 网页触发时前台通常是浏览器。激活后先检查主窗口内已有的会话。
        frame = capture(window, detached=window is detached)
        if frame.is_wechat_pay():
            return window, frame
        if window is main and not frame.is_web_search():
            if on_status:
                on_status(SEARCH)
            # 先找已存在的本地会话。搜索下拉框中的同名候选不作为聊天列表项。
            sidebar = any(_is_search_placeholder(b.text) and b.cx < frame.width * 0.23
                          and b.cy < frame.height * 0.13 for b in frame.boxes)
            point = locate_wechat_pay_chat(
                [b for b in frame.boxes if b.text.replace(" ", "") == "微信支付" and b.cy > frame.height * 0.13],
                frame.width, frame.height,
            ) if sidebar else None
            try:
                if point:
                    self._require_foreground(auto, main)
                    auto.Click(*frame.position(point))
                    time.sleep(0.65)
                    opened = self._read_active_pay_view(auto, main, capture)
                else:
                    opened = self._open_wechat_pay(auto, main, frame, capture)
                if opened is not None:
                    return opened
            except _WechatNavigationInterrupted:
                # 搜索可能打开独立窗口。此处停止所有输入，等待本人回到已验证会话。
                pass

        if on_status:
            on_status(OPEN_CHAT)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            view = self._read_active_pay_view(auto, main, capture)
            if view is not None:
                return view
            time.sleep(0.8)
        return None

    def _find_save_dialog(self, auto):  # noqa: ANN001
        """查找弹出的 Windows 原生另存为（#32770）对话框。"""
        hwnd = auto.GetForegroundWindow()
        dlg = auto.ControlFromHandle(hwnd) if hwnd else None
        if dlg and dlg.ClassName == "#32770" and dlg.Name in ("另存为", "保存", "Save As", "Save"):
            return dlg
        return None

    def _complete_save_dialog(
        self,
        auto,  # noqa: ANN001
        dlg,  # noqa: ANN001
        *,
        before_downloads: dict[Path, float],
        controlled_only: bool = False,
    ) -> Path | None:
        """接管 Windows 另存为对话框：重定向至受控目录或点击保存并返回落盘文件路径。"""
        self._download_dir.mkdir(parents=True, exist_ok=True)
        self._require_foreground(auto, dlg)
        time.sleep(0.3)

        # 读取预填文件名（例如 微信支付账单流水文件(20261102-20261202)_20261202151607）
        file_edit = dlg.EditControl(Name="文件名(N):")
        if not file_edit.Exists(0.6):
            file_edit = dlg.EditControl(Name="File name:")
        if not file_edit.Exists(0.6):
            # 标准文件选择器可能将编辑框嵌套在 ComboBox 下。
            file_edit = dlg.EditControl(AutomationId="1001", searchDepth=7)
        if not file_edit.Exists(0.6):
            file_edit = dlg.ComboBoxControl(AutomationId="1148", searchDepth=7).EditControl()

        target_path: Path | None = None
        if file_edit is not None and file_edit.Exists(0.4):
            try:
                vp = file_edit.GetValuePattern()
                raw_name = (vp.Value or "").strip()
            except Exception:
                raw_name = ""

            if raw_name:
                base_name = Path(raw_name.strip('"')).name
                if controlled_only and (not base_name.startswith("微信支付账单")
                                        or Path(base_name).suffix.lower() not in ("", ".xlsx")):
                    return None
                if not Path(base_name).suffix:
                    base_name = f"{base_name}.xlsx"
                target_path = self._download_dir / base_name
                if target_path.exists():
                    target_path = target_path.with_name(
                        f"{target_path.stem}_{uuid.uuid4().hex[:8]}{target_path.suffix}"
                    )
                try:
                    vp = file_edit.GetValuePattern()
                    if controlled_only:
                        self._require_foreground(auto, dlg)
                        file_edit.SetFocus()
                        if not file_edit.HasKeyboardFocus:
                            return None
                        self._require_foreground(auto, dlg)
                        if not _replace_filename(auto, dlg, file_edit, vp, target_path):
                            return None
                    else:
                        vp.SetValue(str(target_path))
                        time.sleep(0.25)
                except _WechatNavigationInterrupted:
                    raise
                except Exception:
                    # 若 ValuePattern 只读，则保留默认 Downloads 路径直接点保存
                    target_path = None

        if controlled_only and target_path is None:
            return None
        if controlled_only:
            self._require_foreground(auto, dlg)

        # 点击「保存(S)」按钮，兜底发送 Alt+S
        save_btn = dlg.ButtonControl(Name="保存(S)")
        if not save_btn.Exists(0.5):
            save_btn = dlg.ButtonControl(Name="Save")
        has_save_button = save_btn.Exists(0.5)
        self._require_foreground(auto, dlg)
        if controlled_only:
            try:
                if vp.Value != str(target_path) or target_path.exists():
                    return None
            except Exception:
                return None
        if has_save_button:
            save_btn.Click(simulateMove=False)
        else:
            auto.SendKeys("{Alt}s")

        time.sleep(0.6)

        # 只检查前台，遇到覆盖提示时留给用户取消。
        active = auto.ControlFromHandle(auto.GetForegroundWindow())
        if active and active.ClassName == "#32770" and active.Name in ("确认另存为", "Confirm Save As"):
            raise _WechatNavigationInterrupted("检测到同名文件，请取消覆盖后重试。", "WECHAT_SAVE_CONFLICT")

        # 优先等待受控目录目标文件落盘
        if target_path is not None and _wait_file_stable(target_path, timeout_seconds=12.0):
            return target_path
        if controlled_only:
            raise _WechatNavigationInterrupted(
                "已提交保存，但未在本次任务目录检测到完整文件。", "WECHAT_FILE_SAVE_FAILED",
            )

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
        if on_status:
            on_status(INIT)
        if not _has_interactive_desktop():
            return CollectResult(
                source="wechat",
                target_month=target_month,
                error_code="NON_INTERACTIVE_SESSION",
                error_message=(
                    "当前后端/助手运行在后台隔离会话中，无法读取桌面微信窗口。"
                    "请在已解锁的 Windows 桌面运行 start_all.bat，打开并登录电脑版微信后重试。"
                ),
            )
        try:
            auto, ImageGrab, RapidOCR = _load_components()
        except ImportError:
            return CollectResult(
                source="wechat",
                target_month=target_month,
                error_code="WECHAT_AUTO_DEPS_MISSING",
                error_message="微信采集依赖不完整，请重新运行 start_all.bat。",
            )

        try:
            import ctypes  # noqa: PLC0415

            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

        before_downloads = {} if target_month else _snapshot_bill_files(self._system_downloads)

        if on_status:
            on_status(WINDOW)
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

            if on_status:
                on_status(OCR)

            engine = RapidOCR()
            if on_status:
                on_status("正在定位 PC 微信「微信支付」账单流水文件卡片…")

            def capture(window, *, detached, search_only=False):
                return self._capture_chat(window, ImageGrab, engine, detached=detached, search_only=search_only)

            try:
                view = self._select_payment_view(auto, win, capture, on_status)
                if view is None:
                    return CollectResult(
                        source="wechat", target_month=target_month,
                        error_code="WECHAT_PAY_CHAT_NOT_FOUND",
                        error_message="未找到「微信支付」服务号，请在电脑版微信打开该会话后重试",
                    )
                payment_window, frame = view
                if on_status:
                    on_status(CHECK_BILL)
                detail_pos = self._find_latest_visible_bill(
                    auto, payment_window, frame, capture, on_status, target_month=target_month,
                )
                if detail_pos is None:
                    return CollectResult(
                        source="wechat", target_month=target_month,
                        error_code="WECHAT_BILL_PERIOD_NOT_FOUND" if target_month else "WECHAT_BILL_HISTORY_NOT_FOUND",
                        error_message=(
                            f"未能同时确认 {target_month} 的账单范围和查看详情入口，请让完整卡片可见后重试。"
                            if target_month else "未在微信支付近期消息找到可下载的账单流水文件，请确认手机上已申请账单"
                        ),
                    )
                if on_status:
                    on_status("已定位「账单流水文件 → 查看详情」，正在点击下载…")
                self._require_foreground(auto, payment_window)
                auto.Click(*detail_pos)
            except _WechatNavigationInterrupted as exc:
                return CollectResult(
                    source="wechat", target_month=target_month,
                    error_code=exc.code, error_message=str(exc),
                )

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

            try:
                saved_path = self._complete_save_dialog(
                    auto, dlg, before_downloads=before_downloads, controlled_only=bool(target_month),
                )
            except _WechatNavigationInterrupted as exc:
                return CollectResult(source="wechat", target_month=target_month,
                                     error_code=exc.code, error_message=str(exc))
            if saved_path is None:
                return CollectResult(
                    source="wechat",
                    target_month=target_month,
                    error_code="WECHAT_SAVE_PATH_UNVERIFIED" if target_month else "WECHAT_FILE_SAVE_FAILED",
                    error_message="未能确认另存为路径，已停止保存。" if target_month else "没有检测到保存的微信账单文件。",
                )

            logger.info("已自动从 PC 微信下载账单文件")
            return CollectResult(
                source="wechat",
                target_month=target_month,
                files=[saved_path],
            )
