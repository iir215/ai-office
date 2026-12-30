"""Parses the YesPOS bot notifications stored in pos_events.

Known formats (seen in the bot chat):

    ПРОДАЖА №: 653
    Дата : 14:09:49 13-11-2026
    Филиал : ...
    Касса : Kassa-1
    Сотрудник : ...
    -----------------------------
    1) Турецкий чай (чашка)
        1.00 x 5,000.00 = 5,000.00
    -----------------------------
    Общий: 5,000.00
    Скидки: 0.00
    К оплате: 5,000.00
        Наличные : 5,000.00

    Уведомление о минимальном запасе
    Объект: ...
    Товар: Турецкий чай (чашка)
    SKU: 10037
    Текущий запас: -126.00
    Минимальный запас: 0.00

Anything else is kept as kind="other" with no parsed data, so new formats are never lost.
"""
import re
from datetime import datetime

RECEIPT_RE = re.compile(r"ПРОДАЖА\s*№\s*:?\s*(\d+)", re.IGNORECASE)
REFUND_RE = re.compile(r"ВОЗВРАТ\s*№\s*:?\s*(\d+)", re.IGNORECASE)
ITEM_NAME_RE = re.compile(r"^\s*\d+\)\s*(.+?)\s*$")
ITEM_QTY_RE = re.compile(r"^\s*([\d.,]+)\s*[xх×*]\s*([\d.,]+)\s*=\s*([\d.,]+)\s*$", re.IGNORECASE)
FIELD_RE = re.compile(r"^\s*([^:]+?)\s*:\s*(.*?)\s*$")

TOTAL_KEYS = {"общий": "total", "скидки": "discount", "к оплате": "payable"}
HEADER_KEYS = {"филиал": "branch", "касса": "register", "сотрудник": "employee"}


def _num(text: str) -> float | None:
    text = (text or "").strip().replace(" ", "").replace(",", "")
    try:
        return float(text)
    except ValueError:
        return None


def _parse_date(text: str) -> str | None:
    for fmt in ("%H:%M:%S %d-%m-%Y", "%d-%m-%Y %H:%M:%S", "%H:%M %d-%m-%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).isoformat()
        except ValueError:
            continue
    return None


def _parse_sale(text: str, number: str, kind: str) -> dict:
    data: dict = {"number": int(number), "items": [], "payments": {}}
    lines = text.splitlines()
    after_payable = False
    pending_name: str | None = None

    for line in lines:
        if not line.strip() or set(line.strip()) <= {"-"}:
            continue

        name_match = ITEM_NAME_RE.match(line)
        if name_match:
            pending_name = name_match.group(1)
            continue

        qty_match = ITEM_QTY_RE.match(line)
        if qty_match and pending_name:
            data["items"].append(
                {
                    "name": pending_name,
                    "qty": _num(qty_match.group(1)),
                    "price": _num(qty_match.group(2)),
                    "sum": _num(qty_match.group(3)),
                }
            )
            pending_name = None
            continue

        field = FIELD_RE.match(line)
        if not field:
            continue
        key, value = field.group(1).strip().lower(), field.group(2)

        if key.startswith("дата"):
            data["datetime"] = _parse_date(value)
        elif key in HEADER_KEYS:
            data[HEADER_KEYS[key]] = value
        elif key in TOTAL_KEYS:
            data[TOTAL_KEYS[key]] = _num(value)
            if TOTAL_KEYS[key] == "payable":
                after_payable = True
        elif after_payable and _num(value) is not None:
            # Every "<method> : <amount>" line after "К оплате" is a payment (Наличные, Пластик, Click...).
            method = field.group(1).strip()
            data["payments"][method] = data["payments"].get(method, 0.0) + _num(value)

    if kind == "refund":
        for key in ("total", "discount", "payable"):
            if data.get(key) is not None:
                data[key] = -abs(data[key])
    return data


def _parse_stock(text: str) -> dict:
    data: dict = {}
    for line in text.splitlines():
        field = FIELD_RE.match(line)
        if not field:
            continue
        key, value = field.group(1).strip().lower(), field.group(2)
        if key == "товар":
            data["product"] = value
        elif key == "sku":
            data["sku"] = value
        elif key == "текущий запас":
            data["current"] = _num(value)
        elif key == "минимальный запас":
            data["minimum"] = _num(value)
        elif key == "объект":
            data["branch"] = value
    return data


def parse(text: str) -> tuple[str, dict | None]:
    """Returns (kind, data). kind is "receipt", "refund", "stock" or "other"."""
    text = text or ""
    receipt = RECEIPT_RE.search(text)
    if receipt:
        return "receipt", _parse_sale(text, receipt.group(1), "receipt")
    refund = REFUND_RE.search(text)
    if refund:
        return "refund", _parse_sale(text, refund.group(1), "refund")
    if "минимальном запасе" in text.lower():
        return "stock", _parse_stock(text)
    return "other", None
