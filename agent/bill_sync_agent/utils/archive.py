"""账单压缩包解压、编码探测与来源自动识别。"""

from __future__ import annotations

import zipfile
from pathlib import Path

_BILL_SUFFIXES = {".csv", ".xlsx"}


def extract_bill_files(
    archive_path: Path,
    dest_dir: Path,
    *,
    password: str | None = None,
) -> list[Path]:
    """解压 ZIP（支持 AES 加密，若已安装 pyzipper）并返回其中的 CSV/XLSX 账单文件路径。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    if archive_path.suffix.lower() in _BILL_SUFFIXES:
        return [archive_path]
    if archive_path.suffix.lower() != ".zip":
        raise ValueError(f"不支持的压缩格式：{archive_path.suffix}")

    pwd_bytes = password.encode("utf-8") if password else None
    opener = zipfile.ZipFile
    try:
        import pyzipper  # noqa: PLC0415

        opener = pyzipper.AESZipFile  # type: ignore[assignment]
    except ImportError:
        pass

    extracted: list[Path] = []
    with opener(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename
            # 处理 Windows 中文 ZIP 常见的 CP437 -> GBK 文件名乱码
            try:
                fixed_name = raw_name.encode("cp437").decode("gbk")
            except (UnicodeEncodeError, UnicodeDecodeError):
                fixed_name = raw_name
            basename = Path(fixed_name).name
            if Path(basename).suffix.lower() not in _BILL_SUFFIXES:
                continue
            target = dest_dir / basename
            data = zf.read(info, pwd=pwd_bytes)
            target.write_bytes(data)
            extracted.append(target)
    return extracted


_OFFICIAL_BILL_NAME_HINTS = (
    "微信支付账单",
    "wechat_bill",
    "alipay_record",
    "支付宝交易明细",
    "支付宝账单",
    "平安银行",
    "建设银行",
    "招商银行",
    "工商银行",
)

_IGNORE_NAME_PREFIXES = ("账单导出", "~$")


def is_official_bill_filename(file_path: Path) -> bool:
    """共享目录（如 Downloads / 微信接收目录）安全白名单：只抓取明确为官方导出的账单文件。"""
    name = file_path.name
    if any(name.startswith(prefix) for prefix in _IGNORE_NAME_PREFIXES):
        return False
    lower = name.lower()
    return any(hint in lower or hint in name for hint in _OFFICIAL_BILL_NAME_HINTS)


def detect_bill_source(file_path: Path) -> str | None:
    """根据文件名与 CSV 表头关键字自动识别账单平台（alipay / wechat / bank）。"""
    name = file_path.name
    if any(name.startswith(prefix) for prefix in _IGNORE_NAME_PREFIXES):
        return None
    lower_name = name.lower()
    if "alipay" in lower_name or "支付宝" in name:
        return "alipay"
    if "wechat" in lower_name or "微信支付账单" in name or "微信" in name:
        return "wechat"
    if any(k in name or k in lower_name for k in ("平安银行", "建设银行", "招商银行", "工商银行", "pingan", "ccb", "cmb", "icbc")):
        return "bank"

    if file_path.suffix.lower() == ".csv":
        sample_bytes = file_path.read_bytes()[:4096]
        text = ""
        for encoding in ("utf-8-sig", "gb18030", "utf-8"):
            try:
                text = sample_bytes.decode(encoding, errors="ignore")
                break
            except Exception:
                continue
        if "支付宝" in text or "交易号" in text or ("收/支" in text and "商品说明" in text):
            return "alipay"
        if "微信支付账单" in text or "微信昵称" in text or "交易单号" in text:
            return "wechat"
    return None
