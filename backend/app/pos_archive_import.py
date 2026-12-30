"""Imports a YesPOS sales export ("Документы по продаже", .xlsx) into pos_events as receipts/refunds.

The export has one row per document: №, Тип продажи (Продажа/Возврат), Дата создания, Автор
("<employee> / <shift>"), Примечание (document number), Клиент, Филиал, Стоимость (cost), Цена (amount).
No items and no payment methods. Rows are stored with sender_id=ARCHIVE_SENDER_ID and the document
number as tg_message_id, so importing a newer export again only adds the missing documents.

    docker compose exec worker python -m app.pos_archive_import /tmp/sales.xlsx [company_id]
"""
import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from datetime import timedelta

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.pos_event import PosEvent

ARCHIVE_SENDER_ID = 0
ARCHIVE_SENDER = "yespos_archive"
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
COLUMNS = {
    "№": "row",
    "Тип продажи": "type",
    "Дата создания": "created",
    "Автор": "author",
    "Примечание": "doc",
    "Клиент": "client",
    "Филиал": "branch",
    "Стоимость": "cost",
    "Цена": "amount",
}
KINDS = {"продажа": "receipt", "возврат": "refund"}


def _read_rows(path: str) -> list[dict]:
    """Rows of the first sheet as {column letter: text}; no openpyxl needed."""
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))

    rows = []
    for row in sheet.find("m:sheetData", NS).findall("m:row", NS):
        cells = {}
        for c in row.findall("m:c", NS):
            column = "".join(ch for ch in c.get("r") if ch.isalpha())
            value = c.find("m:v", NS)
            if c.get("t") == "s" and value is not None:
                cells[column] = shared[int(value.text)]
            elif c.get("t") == "inlineStr":
                cells[column] = "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
            else:
                cells[column] = value.text if value is not None else ""
        rows.append(cells)
    return rows


def _number(text: str) -> float:
    return float((text or "0").replace(" ", "").replace(",", ".") or 0)


def parse_export(path: str) -> list[dict]:
    rows = _read_rows(path)
    header_at = next(i for i, r in enumerate(rows) if "Тип продажи" in r.values())
    letters = {COLUMNS[v]: k for k, v in rows[header_at].items() if v in COLUMNS}
    missing = set(COLUMNS.values()) - set(letters)
    if missing:
        raise ValueError(f"unexpected export layout, missing columns: {sorted(missing)}")

    docs = []
    for r in rows[header_at + 1:]:
        kind = KINDS.get((r.get(letters["type"]) or "").strip().lower())
        if not kind:
            continue  # the "Жами" total row and blank rows
        author = r.get(letters["author"]) or ""
        employee, _, shift = author.rpartition(" / ")
        created = datetime.strptime(r[letters["created"]].strip(), "%Y-%m-%d %H:%M:%S")
        docs.append(
            {
                "kind": kind,
                "doc": int(_number(r[letters["doc"]])),
                "created": created,
                "data": {
                    "number": int(_number(r[letters["doc"]])),
                    "datetime": created.isoformat(),
                    "employee": employee or author,
                    "shift": shift or None,
                    "client": (r.get(letters["client"]) or "").strip() or None,
                    "branch": r.get(letters["branch"]) or None,
                    "payable": _number(r.get(letters["amount"])),
                    "cost": abs(_number(r.get(letters["cost"]))),
                    "items": [],
                    "payments": {},
                    "source": "archive",
                },
                "text": " | ".join(f"{name}: {r.get(letters[key], '')}" for name, key in COLUMNS.items()),
            }
        )
    return docs


def import_export(path: str, company_id: int) -> tuple[int, int]:
    docs = parse_export(path)
    db = SessionLocal()
    try:
        existing = {
            n
            for (n,) in db.query(PosEvent.tg_message_id)
            .filter(PosEvent.company_id == company_id, PosEvent.sender_id == ARCHIVE_SENDER_ID)
            .all()
        }
        added = 0
        for doc in docs:
            if doc["doc"] in existing:
                continue
            db.add(
                PosEvent(
                    company_id=company_id,
                    sender_id=ARCHIVE_SENDER_ID,
                    sender_username=ARCHIVE_SENDER,
                    tg_message_id=doc["doc"],
                    sent_at=doc["created"] - timedelta(hours=settings.POS_TZ_OFFSET_HOURS),
                    text=doc["text"],
                    kind=doc["kind"],
                    parsed_json=json.dumps(doc["data"], ensure_ascii=False),
                )
            )
            added += 1
        db.commit()
        return len(docs), added
    finally:
        db.close()


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    company_id = int(sys.argv[2]) if len(sys.argv) > 2 else settings.SHOP_COMPANY_ID
    total, added = import_export(sys.argv[1], company_id)
    print(f"export rows: {total}, newly imported: {added}, company {company_id}")


if __name__ == "__main__":
    main()
