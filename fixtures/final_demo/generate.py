"""Generate the synthetic-only Final demo data. Never reads a real statement."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path


MONTH = "2026-11"
ROOT = Path(__file__).resolve().parent
MERCHANT = "青屿三号窗口"
OTHER = "云芽工作室"
MANIFEST = {
    "synthetic": True,
    "month": MONTH,
    "timezone": "Asia/Shanghai",
    "files": {
        "seed_wechat": {"file": "01_wechat_seed.csv", "source": "wechat", "method": "file"},
        "platform_alipay": {"file": "02_alipay_refund.csv", "source": "alipay", "method": "file"},
        "bank": {"file": "03_bank_overlap.csv", "source": "bank", "method": "file"},
        "screenshot": {"file": "04_wechat_missing_year.png", "source": "wechat", "method": "screenshot"},
        "rule_on": {"file": "05_wechat_rule_on.csv", "source": "wechat", "method": "file"},
        "rule_off": {"file": "06_wechat_rule_off.csv", "source": "wechat", "method": "file"},
    },
    "bank_account": {"bank_code": "other", "alias": "青屿演示卡", "account_type": "debit"},
    "events": {
        "seed_wechat": [
            {"id": "WX-DEMO-001", "amount_fen": 8000, "flow": "expense", "merchant": MERCHANT, "at": "2026-11-06 12:05:00"},
        ],
        "platform_alipay": [
            {"id": "ALI-DEMO-001", "amount_fen": 2000, "flow": "expense", "merchant": "青屿文具摊", "at": "2026-11-05 18:20:00"},
            {"id": "ALI-DEMO-002", "amount_fen": 1300, "flow": "refund", "merchant": "青屿文具摊", "at": "2026-11-07 10:17:00"},
        ],
        "bank": [
            {"id": "BANK-DEMO-001", "amount_fen": 8000, "flow": "expense", "merchant": MERCHANT, "at": "2026-11-06 12:06:00"},
            {"id": "BANK-DEMO-002", "amount_fen": 1300, "flow": "income", "merchant": "青屿文具摊", "at": "2026-11-07 10:18:00"},
        ],
        "rule_on": [
            {"id": "WX-DEMO-101", "amount_fen": 1800, "flow": "expense", "merchant": MERCHANT, "at": "2026-11-10 12:08:00"},
            {"id": "WX-DEMO-102", "amount_fen": 1900, "flow": "expense", "merchant": MERCHANT, "at": "2026-11-11 12:11:00"},
            {"id": "WX-DEMO-103", "amount_fen": 2200, "flow": "expense", "merchant": OTHER, "at": "2026-11-12 15:38:00"},
        ],
        "rule_off": [
            {"id": "WX-DEMO-201", "amount_fen": 1200, "flow": "expense", "merchant": MERCHANT, "at": "2026-11-13 12:09:00"},
            {"id": "WX-DEMO-202", "amount_fen": 1400, "flow": "expense", "merchant": MERCHANT, "at": "2026-11-14 12:18:00"},
            {"id": "WX-DEMO-203", "amount_fen": 1600, "flow": "expense", "merchant": OTHER, "at": "2026-11-15 15:32:00"},
        ],
    },
    "reconciliation": [
        {"relation_type": "r1_same_expense", "platform_event": "WX-DEMO-001", "bank_event": "BANK-DEMO-001"},
        {"relation_type": "r4_refund_dedupe", "platform_event": "ALI-DEMO-002", "bank_event": "BANK-DEMO-002"},
    ],
    "ocr": {
        "merchant": "青屿地铁", "flow": "expense", "amount_fen": 1234,
        "missing_fields": ["occurred_at"], "confirmed_at": "2026-11-08T12:30:00+08:00",
        "resolve_instruction": "2026",
    },
    "rule": {
        "source": "wechat", "normalized_merchant": MERCHANT, "category": "dining",
        "seed_event": "WX-DEMO-001", "enabled_hit_ids": ["WX-DEMO-101", "WX-DEMO-102"],
        "enabled_nonhit_ids": ["WX-DEMO-103"], "disabled_hit_ids": [],
        "disabled_nonhit_ids": ["WX-DEMO-201", "WX-DEMO-202", "WX-DEMO-203"],
    },
    "expected_fen": {
        "before_reconciliation": {"gross_expense_fen": 18000, "refund_fen": 1300, "income_fen": 1300, "net_expense_fen": 16700},
        "after_reconciliation": {"gross_expense_fen": 10000, "refund_fen": 1300, "income_fen": 0, "net_expense_fen": 8700},
        "after_ocr": {"gross_expense_fen": 11234, "refund_fen": 1300, "income_fen": 0, "net_expense_fen": 9934},
        "after_rule_on": {"gross_expense_fen": 17134, "refund_fen": 1300, "income_fen": 0, "net_expense_fen": 15834},
        "after_rule_off_confirmed": {"gross_expense_fen": 21334, "refund_fen": 1300, "income_fen": 0, "net_expense_fen": 20034},
    },
}


def yuan(fen: int) -> str:
    return f"{fen // 100}.{fen % 100:02d}"


def write_csv(role: str, rows: list[list[str]]) -> None:
    path = ROOT / MANIFEST["files"][role]["file"]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


def write_wechat(role: str) -> None:
    events = MANIFEST["events"][role]
    rows = [
        ["微信支付账单明细"], ["微信昵称：[青屿合成演示]"],
        ["起始时间：[2026-11-01 00:00:00] 终止时间：[2026-11-30 23:59:59]"],
        ["演示数据，不是实际导出"], ["----------------------微信支付账单明细列表--------------------"],
        ["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号"],
    ]
    for e in events:
        desc = "校园小卖部采购" if role == "seed_wechat" else "青屿合成交易"
        channel = "银行卡" if role == "seed_wechat" else "零钱"
        rows.append([
            e["at"], "商户消费", e["merchant"], desc, "支出", yuan(e["amount_fen"]),
            channel, "支付成功", e["id"],
        ])
    write_csv(role, rows)


def generate_csv() -> None:
    for role in ("seed_wechat", "rule_on", "rule_off"):
        write_wechat(role)
    ali = [
        ["支付宝交易记录明细查询"], ["账号:[synthetic@example.invalid]"], ["演示数据，不是实际导出"],
        ["交易号", "交易创建时间", "付款时间", "交易对方", "商品名称", "金额（元）", "收/支", "交易状态"],
    ]
    for e in MANIFEST["events"]["platform_alipay"]:
        refund = e["flow"] == "refund"
        ali.append([
            e["id"], e["at"], e["at"], e["merchant"], "文具退款" if refund else "学习用品",
            yuan(e["amount_fen"]), "收入" if refund else "支出", "退款成功" if refund else "交易成功",
        ])
    write_csv("platform_alipay", ali)
    rows = [["青屿演示银行流水，不是实际导出"], ["交易时间", "交易金额", "对方户名", "摘要", "交易流水号"]]
    for e in MANIFEST["events"]["bank"]:
        amount = yuan(e["amount_fen"])
        exp = e["flow"] == "expense"
        rows.append([e["at"], ("-" if exp else "+") + amount, e["merchant"],
                     "微信支付 快捷消费" if exp else "支付宝入账", e["id"]])
    write_csv("bank", rows)


def generate_screenshot(font: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (760, 540), "#ffffff")
    draw = ImageDraw.Draw(img)
    title = ImageFont.truetype(str(font), 32)
    body = ImageFont.truetype(str(font), 27)
    minor = ImageFont.truetype(str(font), 20)
    for index, line in enumerate((
        "账单详情", "青屿地铁", "-12.34", "当前状态 支付成功",
        "商品 地铁乘车", "支付时间 11月8日 12:30",
    )):
        y = 35 + index * 64
        draw.text((42, y), line, font=title if index < 3 else body, fill="#121212")
    draw.line((42, 433, 712, 433), fill="#c8d2dc", width=2)
    draw.text((42, 458), "决赛演示合成数据", font=minor, fill="#34475a")
    img.save(ROOT / MANIFEST["files"]["screenshot"]["file"])


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--font", type=Path, required=True, help="Path to a local CJK font")
    settings = args.parse_args()
    generate_csv()
    generate_screenshot(settings.font)
    (ROOT / "manifest.json").write_text(
        json.dumps(MANIFEST, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
