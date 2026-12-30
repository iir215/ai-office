import json
from datetime import date
from datetime import datetime
from datetime import timedelta

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.agent import Agent
from app.models.message import Message
from app.models.task import Task
from app.services import pos_analytics
from app.services.openai_client import client
from app.services.telegram import notify_company
from app.services.web_search import web_search

MAX_TOOL_ROUNDS = 5

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web for current information, trends, or news relevant to the task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "pos_sales",
            "description": (
                "Sales of this company from the YesPOS cash register: revenue, receipts, average check, "
                "sales per product, payment methods, revenue by hour/day, per employee, minimum-stock alerts. "
                "Use it for any question about sales, revenue or what sells. Dates are local (Tashkent)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date_from": {"type": "string", "description": "First day, YYYY-MM-DD."},
                    "date_to": {"type": "string", "description": "Last day, YYYY-MM-DD (inclusive)."},
                },
                "required": ["date_from", "date_to"],
            },
        },
    },
]

MAX_POS_PERIOD_DAYS = 92


def _pos_sales(company_id: int, args: dict) -> str:
    try:
        start = date.fromisoformat(args.get("date_from", ""))
        end = date.fromisoformat(args.get("date_to", ""))
    except ValueError:
        return "Укажи даты в формате YYYY-MM-DD."
    if end < start:
        start, end = end, start
    if end - start > timedelta(days=MAX_POS_PERIOD_DAYS):
        return f"Период слишком длинный: не больше {MAX_POS_PERIOD_DAYS} дней за один запрос."
    db = SessionLocal()
    try:
        return pos_analytics.report_text(db, company_id, start, end)
    finally:
        db.close()


def _run_completion_with_tools(system_prompt: str, instructions: str, company_id: int) -> str:
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": instructions},
    ]

    for _ in range(MAX_TOOL_ROUNDS):
        response = client.chat.completions.create(
            model=settings.OPENAI_MODEL,
            messages=messages,
            tools=TOOLS,
        )

        choice = response.choices[0]
        tool_calls = choice.message.tool_calls

        if not tool_calls:
            return choice.message.content or ""

        messages.append(choice.message)

        for tool_call in tool_calls:
            args = json.loads(tool_call.function.arguments or "{}")

            if tool_call.function.name == "web_search":
                result = web_search(args.get("query", ""))
            elif tool_call.function.name == "pos_sales":
                result = _pos_sales(company_id, args)
            else:
                result = f"Unknown tool: {tool_call.function.name}"

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result,
                }
            )

    return (
        "I looked into this but couldn't finish within the allowed "
        "number of steps. Please try rephrasing the task."
    )


def run_agent_task(task_id: int) -> None:
    db = SessionLocal()
    try:
        task = db.query(Task).filter(Task.id == task_id).first()
        if not task:
            return

        agent = (
            db.query(Agent)
            .filter(Agent.id == task.assigned_agent_id)
            .first()
        )
        if not agent:
            task.status = "failed"
            task.error = "Assigned agent not found"
            task.finished_at = datetime.utcnow()
            db.commit()
            return

        task.status = "running"
        task.started_at = datetime.utcnow()
        agent.status = "busy"
        db.commit()

        try:
            today = pos_analytics.local_now().date().isoformat()
            result_text = _run_completion_with_tools(
                agent.system_prompt, f"(Сегодня {today}.)\n{task.instructions}", task.company_id
            )

            task.status = "done"
            task.result = result_text
            task.finished_at = datetime.utcnow()
            agent.status = "idle"

            if task.conversation_id:
                db.add(
                    Message(
                        conversation_id=task.conversation_id,
                        sender_type="agent",
                        agent_id=agent.id,
                        content=result_text,
                    )
                )

            db.commit()

            if agent.notify_owner or task.conversation_id:
                notify_safe(db, task.company_id, f"[{agent.name}] {result_text}")
        except Exception as exc:
            db.rollback()
            task.status = "failed"
            task.error = str(exc)
            task.finished_at = datetime.utcnow()
            agent.status = "idle"
            db.commit()

            if agent.notify_owner or task.conversation_id:
                notify_safe(db, task.company_id, f"[{agent.name}] Задача завершилась с ошибкой: {exc}")
    finally:
        db.close()


def notify_safe(db, company_id: int, text: str) -> None:
    try:
        notify_company(db, company_id, text)
    except Exception:
        pass
