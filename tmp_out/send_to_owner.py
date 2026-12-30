import sys

import httpx

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.user import User

path, caption = sys.argv[1], sys.argv[2]
db = SessionLocal()
user = db.query(User).filter(User.id == 3, User.company_id == 2).first()
chat_id = user.telegram_chat_id if user else None
db.close()
if not chat_id:
    raise SystemExit("owner chat id not found")

with open(path, "rb") as f:
    resp = httpx.post(
        f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendVideo",
        data={"chat_id": chat_id, "caption": caption, "supports_streaming": "true", "width": "1920", "height": "1080"},
        files={"video": ("itogi.mp4", f, "video/mp4")},
        timeout=180,
    )
print("status", resp.status_code, resp.json().get("ok"), (resp.json().get("description") or ""))
