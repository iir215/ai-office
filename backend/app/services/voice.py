"""Voice messages for the Telegram bot: speech to text for the owner's voice notes and text to
speech for the agents' replies (OpenAI audio API, the same key as the agents)."""
import json
import re

import httpx

from app.core.config import settings
from app.services.openai_client import client

MAX_VOICE_SECONDS = 300
# Longer replies (or ones with lists and tables) are retold briefly for the voice note; the full
# text is always sent too.
MAX_SPOKEN_CHARS = 600

TTS_INSTRUCTIONS = (
    "Говори на языке текста (обычно русский, иногда узбекский), естественно и тепло, "
    "в спокойном деловом темпе, как живой помощник руководителя. Правильные ударения, "
    "суммы читай полностью."
)

SPOKEN_PROMPT = (
    "Перескажи ответ для голосового сообщения владельцу бизнеса: на том же языке, разговорным "
    f"языком, не длиннее {MAX_SPOKEN_CHARS} символов. Только главное: ключевые цифры и выводы, "
    "без таблиц, списков, markdown, эмодзи и ссылок. Ничего не добавляй от себя. Полный текст "
    "владелец получит отдельным сообщением — если что-то не вошло, можно сказать «подробности в тексте»."
)


def transcribe(audio: bytes, filename: str = "voice.ogg") -> str:
    result = client.audio.transcriptions.create(model=settings.OPENAI_STT_MODEL, file=(filename, audio))
    return (result.text or "").strip()


def _plain(text: str) -> str:
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_#`|>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def spoken_version(text: str) -> str:
    """Text to read aloud: short plain replies as they are, the rest retold briefly."""
    plain = _plain(text)
    has_structure = bool(re.search(r"^\s*([-*•#|]|\d+[.)])", text, re.MULTILINE))
    if len(plain) <= MAX_SPOKEN_CHARS and not has_structure:
        return plain
    response = client.chat.completions.create(
        model=settings.OPENAI_MODEL,
        messages=[{"role": "system", "content": SPOKEN_PROMPT}, {"role": "user", "content": text}],
    )
    return _plain(response.choices[0].message.content or "") or plain[:MAX_SPOKEN_CHARS]


def synthesize(text: str) -> bytes:
    """Ogg/Opus audio, the format Telegram shows as a voice message."""
    response = client.audio.speech.create(
        model=settings.OPENAI_TTS_MODEL,
        voice=settings.OPENAI_TTS_VOICE,
        input=text,
        instructions=TTS_INSTRUCTIONS,
        response_format="opus",
    )
    return response.content


def send_voice(chat_id: int | str, audio: bytes, reply_markup: dict | None = None) -> None:
    data = {"chat_id": str(chat_id)}
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup)
    try:
        resp = httpx.post(
            f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendVoice",
            data=data,
            files={"voice": ("reply.ogg", audio, "audio/ogg")},
            timeout=60,
        )
        resp.raise_for_status()
    except Exception as exc:
        # Re-raised without the URL: it contains the bot token.
        raise RuntimeError(f"не удалось отправить голосовое ({type(exc).__name__})") from None


def send_chat_action(chat_id: int | str, action: str) -> None:
    try:
        httpx.post(
            f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendChatAction",
            json={"chat_id": chat_id, "action": action},
            timeout=10,
        )
    except Exception:
        pass
