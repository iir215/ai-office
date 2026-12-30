"""Sales statistics from the parsed YesPOS receipts (pos_events with kind receipt/refund).

Two sources feed pos_events: the live bot notifications (with items and payment methods) and the
imported YesPOS sales export (app/pos_archive_import.py: per-receipt totals and cost, no items).
The same receipt from both sources is recognised by its exact local time and counted once.

Days are local (Tashkent) days: a receipt counts on the date printed on it, or on sent_at
shifted by POS_TZ_OFFSET_HOURS when the printed date is missing.
"""
import json
from collections import Counter
from collections import defaultdict
from datetime import date
from datetime import datetime
from datetime import timedelta

from app.core.config import settings
from app.models.pos_event import PosEvent


def local_now() -> datetime:
    return datetime.utcnow() + timedelta(hours=settings.POS_TZ_OFFSET_HOURS)


def _local_time(event: PosEvent, data: dict) -> datetime:
    if data.get("datetime"):
        return datetime.fromisoformat(data["datetime"])
    return event.sent_at + timedelta(hours=settings.POS_TZ_OFFSET_HOURS)


def _sales(db, company_id: int, start: date, end: date) -> list[tuple[datetime, str, dict]]:
    """(local time, kind, data) for receipts and refunds with local date in [start, end]."""
    # sent_at is UTC; widen by a day on both sides, then filter on the local time.
    events = (
        db.query(PosEvent)
        .filter(PosEvent.company_id == company_id)
        .filter(PosEvent.kind.in_(["receipt", "refund"]))
        .filter(PosEvent.sent_at >= datetime.combine(start - timedelta(days=1), datetime.min.time()))
        .filter(PosEvent.sent_at < datetime.combine(end + timedelta(days=2), datetime.min.time()))
        .all()
    )
    # One receipt can arrive twice (bot repeat, or bot + archive). Keep the copy with items and
    # take the cost from the archive copy.
    merged: dict[tuple, tuple[datetime, str, dict]] = {}
    for event in events:
        data = json.loads(event.parsed_json or "{}")
        moment = _local_time(event, data)
        if not start <= moment.date() <= end:
            continue
        key = (event.kind, moment.isoformat(timespec="seconds"))
        if key not in merged:
            merged[key] = (moment, event.kind, data)
            continue
        kept = merged[key][2]
        if data.get("items") and not kept.get("items"):
            data = {**data, "cost": kept.get("cost", data.get("cost")), "client": kept.get("client", data.get("client"))}
            merged[key] = (moment, event.kind, data)
        elif kept.get("cost") is None and data.get("cost") is not None:
            kept["cost"] = data["cost"]
    return list(merged.values())


WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def period_stats(db, company_id: int, start: date, end: date) -> dict:
    rows = _sales(db, company_id, start, end)
    receipts = [d for _, k, d in rows if k == "receipt"]
    refunds = [d for _, k, d in rows if k == "refund"]

    revenue = sum(d.get("payable") or 0 for d in receipts)
    refunded = -sum(d.get("payable") or 0 for d in refunds)
    discounts = sum(d.get("discount") or 0 for d in receipts)

    products: dict[str, dict] = defaultdict(lambda: {"qty": 0.0, "sum": 0.0, "receipts": 0})
    for d in receipts:
        for item in d.get("items", []):
            p = products[item["name"]]
            p["qty"] += item.get("qty") or 0
            p["sum"] += item.get("sum") or 0
            p["receipts"] += 1

    payments: Counter = Counter()
    for d in receipts:
        for method, amount in d.get("payments", {}).items():
            payments[method] += amount

    by_hour: Counter = Counter()
    by_day: Counter = Counter()
    by_weekday: dict[int, dict] = defaultdict(lambda: {"receipts": 0, "revenue": 0.0, "days": set()})
    by_employee: dict[str, dict] = defaultdict(lambda: {"receipts": 0, "revenue": 0.0})
    by_client: dict[str, dict] = defaultdict(lambda: {"receipts": 0, "revenue": 0.0})
    for moment, kind, d in rows:
        if kind != "receipt":
            continue
        amount = d.get("payable") or 0
        by_hour[moment.hour] += amount
        by_day[moment.date().isoformat()] += amount
        w = by_weekday[moment.weekday()]
        w["receipts"] += 1
        w["revenue"] += amount
        w["days"].add(moment.date())
        e = by_employee[d.get("employee") or "—"]
        e["receipts"] += 1
        e["revenue"] += amount
        if d.get("client"):
            c = by_client[d["client"]]
            c["receipts"] += 1
            c["revenue"] += amount

    # Cost is known only for archive receipts, and is 0 where YesPOS has no cost for the product.
    with_cost = [d for d in receipts if d.get("cost") is not None]
    costed = [d for d in with_cost if d["cost"] > 0]
    costed_revenue = sum(d.get("payable") or 0 for d in costed)
    costed_cost = sum(d["cost"] for d in costed)

    count = len(receipts)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "receipts": count,
        "revenue": revenue,
        "avg_check": revenue / count if count else 0,
        "items_per_check": (
            sum(len(d["items"]) for d in receipts if d.get("items"))
            / sum(1 for d in receipts if d.get("items"))
            if any(d.get("items") for d in receipts)
            else None
        ),
        "discounts": discounts,
        "refunds": len(refunds),
        "refunded": refunded,
        "products": sorted(
            ({"name": n, **v} for n, v in products.items()), key=lambda p: p["sum"], reverse=True
        ),
        "payments": dict(payments),
        "by_hour": {h: by_hour[h] for h in sorted(by_hour)},
        "by_day": {d: by_day[d] for d in sorted(by_day)},
        "by_weekday": {
            WEEKDAYS[i]: {"receipts": w["receipts"], "revenue": w["revenue"], "days": len(w["days"])}
            for i, w in sorted(by_weekday.items())
        },
        "by_employee": dict(by_employee),
        "by_client": dict(by_client),
        "receipts_with_items": sum(1 for d in receipts if d.get("items")),
        "receipts_with_cost_info": len(with_cost),
        "costed_receipts": len(costed),
        "costed_revenue": costed_revenue,
        "costed_cost": costed_cost,
    }


def stock_alerts(db, company_id: int, start: date, end: date) -> list[dict]:
    """Latest minimum-stock alert per product in the period."""
    events = (
        db.query(PosEvent)
        .filter(PosEvent.company_id == company_id)
        .filter(PosEvent.kind == "stock")
        .filter(PosEvent.sent_at >= datetime.combine(start - timedelta(days=1), datetime.min.time()))
        .filter(PosEvent.sent_at < datetime.combine(end + timedelta(days=2), datetime.min.time()))
        .order_by(PosEvent.sent_at.asc())
        .all()
    )
    latest: dict[str, dict] = {}
    for event in events:
        moment = event.sent_at + timedelta(hours=settings.POS_TZ_OFFSET_HOURS)
        if not start <= moment.date() <= end:
            continue
        data = json.loads(event.parsed_json or "{}")
        if data.get("product"):
            latest[data["product"]] = data
    return list(latest.values())


def _money(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ") + " сум"


def format_stats(stats: dict, alerts: list[dict] | None = None, top: int = 15) -> str:
    """Plain-text block with the figures, for the owner and as input for the agent."""
    period = stats["start"] if stats["start"] == stats["end"] else f"{stats['start']} — {stats['end']}"
    if not stats["receipts"]:
        lines = [f"Период: {period}. Чеков продаж в YesPOS нет."]
    else:
        lines = [
            f"Период: {period}",
            f"Выручка: {_money(stats['revenue'])}",
            f"Чеков: {stats['receipts']}, средний чек: {_money(stats['avg_check'])}"
            + (f", позиций в чеке: {stats['items_per_check']:.1f}" if stats["items_per_check"] is not None else ""),
        ]
        if stats["discounts"]:
            lines.append(f"Скидки: {_money(stats['discounts'])}")
        if stats["refunds"]:
            lines.append(f"Возвраты: {stats['refunds']} на {_money(stats['refunded'])}")
        if stats["costed_receipts"]:
            margin = stats["costed_revenue"] - stats["costed_cost"]
            lines.append(
                f"Себестоимость (только {stats['costed_receipts']} чеков, где она заведена в YesPOS, на выручку "
                f"{_money(stats['costed_revenue'])}): {_money(stats['costed_cost'])}, валовая маржа {_money(margin)} "
                f"({margin / stats['costed_revenue'] * 100:.0f}%)"
            )
        zero_cost = stats["receipts_with_cost_info"] - stats["costed_receipts"]
        if zero_cost:
            lines.append(f"Чеков с нулевой себестоимостью (не заведена в YesPOS): {zero_cost}")
        if stats["payments"]:
            lines.append("Оплата: " + ", ".join(f"{m} {_money(v)}" for m, v in stats["payments"].items()))
        if stats["by_client"]:
            lines.append(
                "Чеки на клиента (вероятно, внутренние — персонал, кухня): "
                + ", ".join(f"{n} — {c['receipts']} чек., {_money(c['revenue'])}" for n, c in stats["by_client"].items())
            )
        if stats["products"]:
            lines.append(
                f"Продажи по товарам (есть только в {stats['receipts_with_items']} из {stats['receipts']} чеков — "
                "пришедших от кассового бота; кол-во, выручка, доля в выручке этих чеков):"
            )
            items_revenue = sum(p["sum"] for p in stats["products"])
            for p in stats["products"][:top]:
                share = p["sum"] / items_revenue * 100 if items_revenue else 0
                lines.append(f"  - {p['name']}: {p['qty']:g} шт., {_money(p['sum'])}, {share:.0f}%")
            if len(stats["products"]) > top:
                lines.append(f"  … ещё позиций: {len(stats['products']) - top}")
        else:
            lines.append("Разбивки по товарам за период нет (в архивной выгрузке YesPOS только итоги чеков).")
        lines.append("Выручка по часам: " + ", ".join(f"{h}:00 {_money(v)}" for h, v in stats["by_hour"].items()))
        calendar_days = (date.fromisoformat(stats["end"]) - date.fromisoformat(stats["start"])).days + 1
        if calendar_days > 1:
            sale_days = len(stats["by_day"])
            lines.append(
                f"Дней с продажами: {sale_days} из {calendar_days} календарных. В среднем за день с продажами: "
                f"{_money(stats['revenue'] / sale_days)}, за календарный день: {_money(stats['revenue'] / calendar_days)} "
                "(периоды разной длины сравнивай по этим средним, а не по итоговой выручке)"
            )
        if len(stats["by_day"]) > 1:
            lines.append("Выручка по дням: " + ", ".join(f"{d} {_money(v)}" for d, v in stats["by_day"].items()))
            lines.append(
                "По дням недели (всего / дней / в среднем за день): "
                + ", ".join(
                    f"{w} {_money(v['revenue'])} / {v['days']} / {_money(v['revenue'] / v['days'])}"
                    for w, v in stats["by_weekday"].items()
                )
            )
        lines.append(
            "По сотрудникам: "
            + ", ".join(f"{n} — {e['receipts']} чек., {_money(e['revenue'])}" for n, e in stats["by_employee"].items())
        )
    if alerts:
        lines.append("Минимальный запас (последнее уведомление по товару):")
        for a in alerts:
            lines.append(f"  - {a['product']} (SKU {a.get('sku', '?')}): остаток {a.get('current')}, минимум {a.get('minimum')}")
    return "\n".join(lines)


def report_text(db, company_id: int, start: date, end: date) -> str:
    return format_stats(period_stats(db, company_id, start, end), stock_alerts(db, company_id, start, end))
