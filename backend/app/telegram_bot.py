import json
import secrets
import time

import bcrypt
import httpx

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.agent import Agent
from app.models.company import Company
from app.models.invite import Invite
from app.models.pending_post import PendingPost
from app.models.shop_order import ShopOrder
from app.models.user import User
from app.services import voice
from app.services.director import get_or_create_conversation, handle_user_message
from app.services.instagram import get_permalink, publish_pending
from app.services.media_library import delete_asset, list_assets, rename_asset, save_photo
from app.services.shop import apply_action
from app.services.telegram import answer_callback_query, edit_message, notify_company, send_message

API_URL = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}"

BTN_INTERLOCUTOR = "🧑‍💼 Собеседник"
BTN_SWITCH_COMPANY = "🏢 Сменить компанию"
BTN_NEW_CHAT = "🔄 Новый диалог"
BTN_AGENTS = "📋 Агенты"
BTN_NEW_AGENT = "➕ Новый агент"
BTN_BACK = "⬅️ Назад"
BTN_DIRECTOR = "Director"

# In-memory per-chat state; lost on restart, acceptable for v1.
active_company: dict[int, int] = {}
active_interlocutor: dict[int, str] = {}
active_conversations: dict[tuple[int, int], int] = {}
pending_agent_creation: dict[int, dict] = {}
menu_state: dict[int, str] = {}
# Albums arrive as separate messages sharing a media_group_id; only the first carries the caption.
album_captions: dict[str, str] = {}


def get_updates(offset: int) -> list[dict]:
    resp = httpx.get(
        f"{API_URL}/getUpdates",
        params={"offset": offset, "timeout": 25},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json().get("result", [])


def download_telegram_file(file_id: str) -> bytes:
    # Errors are re-raised without the URL: it contains the bot token.
    try:
        info = httpx.get(f"{API_URL}/getFile", params={"file_id": file_id}, timeout=30)
        info.raise_for_status()
        file_path = info.json()["result"]["file_path"]
        resp = httpx.get(f"https://api.telegram.org/file/bot{settings.TELEGRAM_BOT_TOKEN}/{file_path}", timeout=60)
        resp.raise_for_status()
        return resp.content
    except Exception as exc:
        raise RuntimeError(f"не удалось скачать файл из Telegram ({type(exc).__name__})") from None


def get_linked_users(db, chat_id: int) -> list[User]:
    return db.query(User).filter(User.telegram_chat_id == str(chat_id)).all()


def get_active_user(db, chat_id: int) -> User | None:
    users = get_linked_users(db, chat_id)
    if not users:
        return None

    company_id = active_company.get(chat_id)
    if company_id:
        for u in users:
            if u.company_id == company_id:
                return u

    active_company[chat_id] = users[0].company_id
    return users[0]


def main_keyboard(chat_id: int) -> dict:
    interlocutor = active_interlocutor.get(chat_id, BTN_DIRECTOR)
    return {
        "keyboard": [
            [f"{BTN_INTERLOCUTOR}: {interlocutor}"],
            [BTN_SWITCH_COMPANY, BTN_NEW_CHAT],
            [BTN_AGENTS, BTN_NEW_AGENT],
        ],
        "resize_keyboard": True,
    }


def company_keyboard(users: list[User]) -> dict:
    rows = [[u.company.name] for u in users]
    rows.append([BTN_BACK])
    return {"keyboard": rows, "resize_keyboard": True}


def interlocutor_keyboard(agents: list[Agent]) -> dict:
    rows = [[BTN_DIRECTOR]] + [[a.name] for a in agents]
    rows.append([BTN_BACK])
    return {"keyboard": rows, "resize_keyboard": True}


def worker_agents(db, company_id: int) -> list[Agent]:
    return (
        db.query(Agent)
        .filter(Agent.company_id == company_id)
        .filter(Agent.role_type == "worker")
        .filter(Agent.is_active.is_(True))
        .all()
    )


def handle_new_agent_step(db, chat_id: int, company_id: int, text: str) -> None:
    state = pending_agent_creation[chat_id]

    if state["step"] == "name":
        state["name"] = text.strip()
        state["step"] = "prompt"
        send_message(chat_id, f"Хорошо, агент «{state['name']}». Теперь опиши одним сообщением, что он должен делать (это станет его системным промптом).")
        return

    name = state["name"]
    prompt = text.strip()
    del pending_agent_creation[chat_id]

    existing = (
        db.query(Agent)
        .filter(Agent.company_id == company_id)
        .filter(Agent.name == name)
        .first()
    )
    if existing:
        send_message(chat_id, f"Агент с именем «{name}» уже есть в команде.", main_keyboard(chat_id))
        return

    agent = Agent(
        company_id=company_id,
        name=name,
        role_type="worker",
        system_prompt=prompt,
        status="idle",
        is_active=True,
        notify_owner=False,
    )
    db.add(agent)
    db.commit()
    send_message(chat_id, f"Готово! Агент «{name}» добавлен в команду.", main_keyboard(chat_id))


def try_accept_invite(db, chat_id: int, from_user: dict) -> User | None:
    username = (from_user.get("username") or "").strip().lstrip("@")
    if not username:
        return None

    invite = (
        db.query(Invite)
        .filter(Invite.telegram_username.ilike(username))
        .filter(Invite.status == "pending")
        .first()
    )
    if not invite:
        return None

    full_name = " ".join(
        part for part in [from_user.get("first_name"), from_user.get("last_name")] if part
    ).strip() or username

    user = User(
        company_id=invite.company_id,
        role_id=invite.role_id,
        full_name=full_name,
        email=f"tg_{chat_id}@telegram.local",
        password_hash=bcrypt.hashpw(secrets.token_hex(16).encode(), bcrypt.gensalt()).decode(),
        is_active=True,
        telegram_chat_id=str(chat_id),
    )
    db.add(user)
    invite.status = "accepted"
    db.commit()
    db.refresh(user)

    company = db.query(Company).filter(Company.id == invite.company_id).first()
    try:
        notify_company(db, invite.company_id, f"✅ {full_name} (@{username}) получил доступ к «{company.name}» по приглашению.")
    except Exception:
        pass

    return user


def handle_order_callback(db, callback: dict) -> None:
    """Team buttons on shop orders: ord:<accept|ready|done|cancel>:<order id>."""
    callback_id = callback["id"]
    try:
        _, action, order_id = callback.get("data", "").split(":")
        order = db.query(ShopOrder).filter(ShopOrder.id == int(order_id)).first()
    except ValueError:
        answer_callback_query(callback_id)
        return
    if not order:
        answer_callback_query(callback_id, "Заказ не найден")
        return

    # Only people linked to the order's company may change it.
    sender = str((callback.get("from") or {}).get("id", ""))
    member = (
        db.query(User)
        .filter(User.telegram_chat_id == sender, User.company_id == order.company_id)
        .first()
    )
    if not member:
        answer_callback_query(callback_id, "Нет доступа")
        return

    error = apply_action(db, order, action)
    answer_callback_query(callback_id, error or "Готово")


def handle_callback(db, callback: dict) -> None:
    callback_id = callback["id"]
    data = callback.get("data", "")

    if data.startswith("ord:"):
        handle_order_callback(db, callback)
        return

    try:
        action, pending_id_str = data.split(":")
        pending_id = int(pending_id_str)
    except (ValueError, KeyError):
        answer_callback_query(callback_id)
        return

    pending = db.query(PendingPost).filter(PendingPost.id == pending_id).first()

    if not pending or pending.status != "pending":
        answer_callback_query(callback_id, "Уже обработано или не найдено")
        return

    if action == "post_approve":
        try:
            media_id = publish_pending(
                pending.company_id,
                pending.media_type,
                pending.image_url,
                pending.caption,
                pending.instagram_container_id,
            )
            pending.status = "published"
            db.commit()
            permalink = get_permalink(pending.company_id, media_id)
            answer_callback_query(callback_id, "Опубликовано!")
            result_line = f"✅ Опубликовано: {permalink}"
        except Exception as exc:
            pending.status = "failed"
            db.commit()
            answer_callback_query(callback_id, "Ошибка публикации")
            result_line = f"❌ Не удалось опубликовать: {exc}"
    elif action == "post_reject":
        pending.status = "rejected"
        db.commit()
        answer_callback_query(callback_id, "Отклонено")
        result_line = "❌ Отклонено, публикация не выполнена."
    else:
        answer_callback_query(callback_id)
        return

    is_video = pending.media_type == "REELS"
    final_text = (
        f"{'🎬' if is_video else '📸'} Пост:\n\n{pending.caption}\n\n"
        f"{'Видео' if is_video else 'Фото'}: {pending.image_url}\n\n{result_line}"
    )

    for item in json.loads(pending.notified_messages or "[]"):
        try:
            edit_message(item["chat_id"], item["message_id"], final_text)
        except Exception:
            pass


def handle_photo(db, chat_id: int, message: dict) -> None:
    user = get_active_user(db, chat_id)
    if not user:
        send_message(chat_id, "Этот Telegram-аккаунт пока не привязан ни к одной компании в системе.")
        return

    if message.get("photo"):
        file_id = max(message["photo"], key=lambda p: p.get("file_size") or p["width"] * p["height"])["file_id"]
    else:
        file_id = message["document"]["file_id"]

    caption = (message.get("caption") or "").strip()
    group = message.get("media_group_id")
    if group:
        if caption:
            album_captions[group] = caption
        else:
            caption = album_captions.get(group, "")
        if len(album_captions) > 200:
            album_captions.clear()

    asset = save_photo(db, user.company_id, download_telegram_file(file_id), caption)
    total = len(list_assets(db, user.company_id))
    if caption:
        note = f"📷 Сохранил в библиотеку «{asset.label}» (№{asset.id}). Всего фото у «{user.company.name}»: {total}."
    else:
        note = (
            f"📷 Сохранил как «{asset.label}» (№{asset.id}). Всего фото: {total}.\n"
            f"Чтобы назвать: /name {asset.id} фудтрак. Фото с подписью сохраняются сразу с названием."
        )
    send_message(chat_id, note, main_keyboard(chat_id))


def handle_photo_command(db, chat_id: int, user: User, text: str) -> bool:
    """/photos, /name <id> <label>, /delphoto <id>. Returns True when handled."""
    if text == "/photos":
        assets = list_assets(db, user.company_id)
        if not assets:
            send_message(chat_id, "Библиотека фото пуста. Отправь фото боту (лучше с подписью: что на нём).", main_keyboard(chat_id))
        else:
            lines = [f"№{a.id} — {a.label}" for a in assets]
            send_message(chat_id, f"Фото «{user.company.name}»:\n" + "\n".join(lines), main_keyboard(chat_id))
        return True

    if text.startswith("/name"):
        parts = text.split(maxsplit=2)
        if len(parts) < 3 or not parts[1].isdigit():
            send_message(chat_id, "Формат: /name 5 фудтрак", main_keyboard(chat_id))
        else:
            asset = rename_asset(db, user.company_id, int(parts[1]), parts[2])
            send_message(chat_id, f"Теперь №{asset.id} называется «{asset.label}»." if asset else "Такого фото нет.", main_keyboard(chat_id))
        return True

    if text.startswith("/delphoto"):
        parts = text.split()
        if len(parts) != 2 or not parts[1].isdigit():
            send_message(chat_id, "Формат: /delphoto 5", main_keyboard(chat_id))
        else:
            ok = delete_asset(db, user.company_id, int(parts[1]))
            send_message(chat_id, "Фото удалено." if ok else "Такого фото нет.", main_keyboard(chat_id))
        return True

    return False


def handle_voice(db, chat_id: int, message: dict) -> None:
    """Voice note from a linked user: transcribe, pass to the current interlocutor, reply by voice."""
    if not get_linked_users(db, chat_id):
        send_message(chat_id, "Этот Telegram-аккаунт пока не привязан ни к одной компании в системе.")
        return

    media = message.get("voice") or message.get("audio") or {}
    if (media.get("duration") or 0) > voice.MAX_VOICE_SECONDS:
        send_message(chat_id, f"Голосовое длиннее {voice.MAX_VOICE_SECONDS // 60} минут — разбей, пожалуйста, на части.")
        return

    voice.send_chat_action(chat_id, "typing")
    text = voice.transcribe(download_telegram_file(media["file_id"]))
    if not text:
        send_message(chat_id, "Не расслышал, что в голосовом. Попробуй ещё раз или напиши текстом.", main_keyboard(chat_id))
        return

    send_message(chat_id, f"🎤 {text}")
    handle_message(db, chat_id, text, message.get("from", {}), reply_by_voice=True)


def send_reply(chat_id: int, reply: str, reply_by_voice: bool) -> None:
    """Text reply; after a voice note also a voice reply (the text stays for figures and names)."""
    send_message(chat_id, reply, main_keyboard(chat_id))
    if not reply_by_voice or not reply.strip():
        return
    try:
        voice.send_chat_action(chat_id, "record_voice")
        voice.send_voice(chat_id, voice.synthesize(voice.spoken_version(reply)))
    except Exception as exc:
        print(f"voice reply failed: {type(exc).__name__}: {exc}")


def handle_message(db, chat_id: int, text: str, from_user: dict | None = None, reply_by_voice: bool = False) -> None:
    users = get_linked_users(db, chat_id)
    if not users:
        new_user = try_accept_invite(db, chat_id, from_user or {})
        if new_user:
            send_message(chat_id, f"Добро пожаловать! У тебя открыт доступ к «{new_user.company.name}».", main_keyboard(chat_id))
            return
        send_message(chat_id, "Этот Telegram-аккаунт пока не привязан ни к одной компании в системе.")
        return

    menu = menu_state.get(chat_id)

    if text in ("/start", "/help"):
        menu_state.pop(chat_id, None)
        user = get_active_user(db, chat_id)
        send_message(chat_id, f"Привет! Сейчас говорим от лица компании «{user.company.name}».", main_keyboard(chat_id))
        return

    if text == BTN_BACK:
        menu_state.pop(chat_id, None)
        send_message(chat_id, "Ок.", main_keyboard(chat_id))
        return

    if text == BTN_SWITCH_COMPANY:
        menu_state[chat_id] = "company"
        send_message(chat_id, "Выбери компанию:", company_keyboard(users))
        return

    if menu == "company":
        chosen = next((u for u in users if u.company.name == text), None)
        if not chosen:
            send_message(chat_id, "Не узнал компанию, выбери из списка.", company_keyboard(users))
            return
        active_company[chat_id] = chosen.company_id
        active_interlocutor.pop(chat_id, None)
        menu_state.pop(chat_id, None)
        send_message(chat_id, f"Переключился на «{chosen.company.name}».", main_keyboard(chat_id))
        return

    user = get_active_user(db, chat_id)

    if text.startswith(BTN_INTERLOCUTOR):
        menu_state[chat_id] = "interlocutor"
        send_message(chat_id, "С кем говорить?", interlocutor_keyboard(worker_agents(db, user.company_id)))
        return

    if menu == "interlocutor":
        agents = worker_agents(db, user.company_id)
        if text == BTN_DIRECTOR:
            active_interlocutor.pop(chat_id, None)
        elif any(a.name == text for a in agents):
            active_interlocutor[chat_id] = text
        else:
            send_message(chat_id, "Не узнал агента, выбери из списка.", interlocutor_keyboard(agents))
            return
        menu_state.pop(chat_id, None)
        send_message(chat_id, f"Теперь говоришь с: {text}", main_keyboard(chat_id))
        return

    if handle_photo_command(db, chat_id, user, text):
        return

    if text == BTN_NEW_CHAT or text == "/newchat":
        active_conversations.pop((chat_id, user.company_id), None)
        send_message(chat_id, "Начинаем новый диалог с Director.", main_keyboard(chat_id))
        return

    if text == BTN_AGENTS or text == "/agents":
        agents = db.query(Agent).filter(Agent.company_id == user.company_id).all()
        if not agents:
            send_message(chat_id, "Пока нет ни одного агента.", main_keyboard(chat_id))
            return
        lines = [
            f"• {a.name} ({'Director' if a.role_type == 'director' else 'агент'}) — {a.status}"
            for a in agents
        ]
        send_message(chat_id, "\n".join(lines), main_keyboard(chat_id))
        return

    if text == BTN_NEW_AGENT or text == "/newagent":
        pending_agent_creation[chat_id] = {"step": "name"}
        send_message(chat_id, "Как назвать нового агента?")
        return

    if chat_id in pending_agent_creation:
        handle_new_agent_step(db, chat_id, user.company_id, text)
        return

    interlocutor = active_interlocutor.get(chat_id)
    outgoing = f"@{interlocutor} {text}" if interlocutor else text

    conv_key = (chat_id, user.company_id)
    conversation = get_or_create_conversation(db, user.company_id, user.id, active_conversations.get(conv_key))
    active_conversations[conv_key] = conversation.id

    if reply_by_voice:
        voice.send_chat_action(chat_id, "typing")
    reply = handle_user_message(db, conversation, outgoing)
    send_reply(chat_id, reply, reply_by_voice)


def main() -> None:
    if not settings.TELEGRAM_BOT_TOKEN:
        print("TELEGRAM_BOT_TOKEN is not set, telegram_bot will not start.")
        return

    offset = 0
    initial = get_updates(0)
    if initial:
        offset = initial[-1]["update_id"] + 1

    print("Telegram bot polling started.")
    while True:
        try:
            updates = get_updates(offset)
        except Exception as exc:
            print(f"getUpdates failed: {type(exc).__name__}")
            time.sleep(3)
            continue

        for update in updates:
            offset = update["update_id"] + 1

            callback = update.get("callback_query")
            if callback:
                db = SessionLocal()
                try:
                    handle_callback(db, callback)
                except Exception as exc:
                    print(f"callback handling failed: {exc}")
                finally:
                    db.close()
                continue

            message = update.get("message")
            if not message:
                continue

            document = message.get("document") or {}
            if message.get("photo") or (document.get("mime_type") or "").startswith("image/"):
                db = SessionLocal()
                try:
                    handle_photo(db, message["chat"]["id"], message)
                except Exception as exc:
                    send_message(message["chat"]["id"], f"Не удалось сохранить фото: {exc}")
                finally:
                    db.close()
                continue

            if message.get("voice") or message.get("audio"):
                db = SessionLocal()
                try:
                    handle_voice(db, message["chat"]["id"], message)
                except Exception as exc:
                    send_message(message["chat"]["id"], f"Не удалось обработать голосовое: {exc}")
                finally:
                    db.close()
                continue

            if "text" not in message:
                continue

            chat_id = message["chat"]["id"]
            text = message["text"]
            from_user = message.get("from", {})

            db = SessionLocal()
            try:
                handle_message(db, chat_id, text, from_user)
            except Exception as exc:
                send_message(chat_id, f"Произошла ошибка: {exc}")
            finally:
                db.close()


if __name__ == "__main__":
    main()
