import asyncio
import shutil

from telethon import TelegramClient

from app.core.config import settings

shutil.copyfile("/app/pos_session/reader.session", "/tmp/reader_copy.session")


async def main():
    client = TelegramClient("/tmp/reader_copy", int(settings.TELEGRAM_API_ID), settings.TELEGRAM_API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        print("NOT AUTHORIZED")
        return
    found = False
    async for d in client.iter_dialogs():
        kind = "group" if d.is_group else "channel" if d.is_channel else "bot" if getattr(d.entity, "bot", False) else "user"
        if kind in ("group", "channel"):
            print(f"DIALOG {kind} id={d.id} title={d.name!r}")
        if kind in ("group", "channel") and "yes" in (d.name or "").lower():
            found = True
            n = 0
            async for m in client.iter_messages(d, limit=40):
                s = await m.get_sender()
                if not getattr(s, "bot", False):
                    continue  # never read people's messages
                n += 1
                if n <= 6:
                    text = (m.text or "").replace("\n", " | ")[:330]
                    print(f"  MSG id={m.id} {m.date:%Y-%m-%d %H:%M} UTC from @{s.username}: {text}")
            print(f"  bot messages among last 40: {n}")
    if not found:
        print("NO GROUP WITH 'yes' IN TITLE")
    await client.disconnect()


asyncio.run(main())
