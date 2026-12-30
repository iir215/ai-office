"""Daily sales report: at POS_REPORT_HOUR (local time) the "Финансовый контролёр" agent of each
company with YesPOS data analyses the day's receipts and the result goes to the owner in Telegram.

Each report is stored as a Task for that agent (instructions start with REPORT_MARKER + date), which
also marks the day as done, so restarts never send a report twice.
"""
import time
from datetime import datetime
from datetime import timedelta

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.agent import Agent
from app.models.pos_event import PosEvent
from app.models.task import Task
from app.services import pos_analytics
from app.services.openai_client import client
from app.services.telegram import notify_company

CHECK_INTERVAL_SECONDS = 300
REPORT_MARKER = "[Отчёт по продажам YesPOS"
FINANCE_AGENT_NAME = "Финансовый контролёр"

ANALYSIS_REQUEST = (
    "Ты получил данные о продажах из кассы YesPOS (из уведомлений кассового бота). "
    "Сделай для владельца короткий, но полезный разбор дня на русском языке:\n"
    "1) итог дня в 2–3 строках: выручка, чеки, средний чек и сравнение с прошлым днём и с тем же днём прошлой недели;\n"
    "2) что продаётся лучше и хуже всего, какие позиции дают основную выручку;\n"
    "3) пиковые и пустые часы, что это значит для смен и закупок;\n"
    "4) оплата (наличные/карта), скидки, возвраты, работа сотрудников — только если есть что заметить;\n"
    "5) проблемы в данных: отрицательные или нулевые остатки, подозрительные суммы;\n"
    "6) 2–3 конкретные рекомендации на завтра.\n"
    "Опирайся только на цифры ниже, ничего не придумывай. Если данных мало (например, один-два чека), "
    "так и скажи и не делай далеко идущих выводов. Не используй таблицы Markdown — это сообщение в Telegram.\n\n"
)


def _already_reported(db, agent: Agent, day_marker: str) -> bool:
    return (
        db.query(Task.id)
        .filter(Task.assigned_agent_id == agent.id)
        .filter(Task.instructions.startswith(day_marker))
        .first()
        is not None
    )


def build_input(db, company_id: int, day) -> str:
    today = pos_analytics.report_text(db, company_id, day, day)
    yesterday = pos_analytics.format_stats(pos_analytics.period_stats(db, company_id, day - timedelta(days=1), day - timedelta(days=1)), top=8)
    last_week_day = pos_analytics.format_stats(pos_analytics.period_stats(db, company_id, day - timedelta(days=7), day - timedelta(days=7)), top=8)
    week = pos_analytics.format_stats(pos_analytics.period_stats(db, company_id, day - timedelta(days=6), day), top=10)
    return (
        f"=== Сегодня ===\n{today}\n\n=== Вчера ===\n{yesterday}\n\n"
        f"=== Тот же день прошлой недели ===\n{last_week_day}\n\n=== Последние 7 дней ===\n{week}"
    )


def report_company(db, company_id: int, day) -> None:
    agent = (
        db.query(Agent)
        .filter(Agent.company_id == company_id)
        .filter(Agent.name == FINANCE_AGENT_NAME)
        .filter(Agent.is_active.is_(True))
        .first()
    )
    director = (
        db.query(Agent)
        .filter(Agent.company_id == company_id)
        .filter(Agent.role_type == "director")
        .first()
    )
    if not agent or not director:
        return

    day_marker = f"{REPORT_MARKER} {day.isoformat()}]"
    if _already_reported(db, agent, day_marker):
        return

    stats = pos_analytics.period_stats(db, company_id, day, day)
    instructions = f"{day_marker}\n{ANALYSIS_REQUEST}{build_input(db, company_id, day)}"
    task = Task(
        company_id=company_id,
        director_agent_id=director.id,
        assigned_agent_id=agent.id,
        instructions=instructions,
        status="running",
        started_at=datetime.utcnow(),
    )
    db.add(task)
    db.commit()

    try:
        if stats["receipts"]:
            response = client.chat.completions.create(
                model=settings.OPENAI_MODEL,
                messages=[
                    {"role": "system", "content": agent.system_prompt},
                    {"role": "user", "content": instructions[len(day_marker) + 1:]},
                ],
            )
            analysis = response.choices[0].message.content or ""
        else:
            analysis = (
                "За сегодня в YesPOS нет ни одного чека продажи. Если точка работала, проверьте в кабинете "
                "YesPOS, что уведомления о продажах включены для всех касс."
            )
        task.status = "done"
        task.result = analysis
    except Exception as exc:
        task.status = "failed"
        task.error = str(exc)
        analysis = None
    task.finished_at = datetime.utcnow()
    db.commit()

    if analysis:
        try:
            notify_company(db, company_id, f"📊 [{agent.name}] Продажи за {day.strftime('%d.%m.%Y')}\n\n{analysis}")
        except Exception as exc:
            print(f"report notify failed for company {company_id}: {exc}")


def run_once(db) -> None:
    now = pos_analytics.local_now()
    if now.hour < settings.POS_REPORT_HOUR:
        return
    company_ids = [cid for (cid,) in db.query(PosEvent.company_id).distinct().all()]
    for company_id in company_ids:
        try:
            report_company(db, company_id, now.date())
        except Exception as exc:
            db.rollback()
            print(f"pos report failed for company {company_id}: {exc}")


def main() -> None:
    if not settings.OPENAI_API_KEY:
        print("OPENAI_API_KEY is not set, pos_reports will not start.")
        return
    print(f"pos_reports started, report at {settings.POS_REPORT_HOUR}:00 local time")
    while True:
        db = SessionLocal()
        try:
            run_once(db)
        except Exception as exc:
            print(f"pos_reports run failed: {exc}")
        finally:
            db.close()
        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
