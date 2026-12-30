import json

from app.db.session import SessionLocal
from app.models.agent import Agent
from app.models.pending_post import PendingPost
from app.services.instagram import create_video_container, host_video, wait_for_video_container_ready
from app.services.telegram import notify_company

COMPANY_ID = 2
CAPTION = (
    "Бончбрик знает, как выглядит идеальный бургер 🍔✨\n"
    "Bonchbrik mukammal burger qanday bo‘lishini biladi 🍔✨\n\n"
    "Ежедневно 10:00–22:00. Студентам скидка 10% 🎓\n"
    "Har kuni 10:00–22:00. Talabalarga 10% chegirma 🎓\n\n"
    "#bonchburgers #бургеры #burger #bonchbrik"
)

with open("/tmp/bonchbrik2.mp4", "rb") as f:
    video_url = host_video(f.read(), COMPANY_ID)
print("HOSTED", video_url)

db = SessionLocal()
agent = (
    db.query(Agent)
    .filter(Agent.company_id == COMPANY_ID, Agent.can_publish_instagram.is_(True), Agent.is_active.is_(True))
    .first()
)
container_id = create_video_container(COMPANY_ID, video_url, CAPTION)
wait_for_video_container_ready(COMPANY_ID, container_id)
pending = PendingPost(
    company_id=COMPANY_ID,
    agent_id=agent.id,
    instagram_container_id=container_id,
    image_url=video_url,
    caption=CAPTION,
    status="pending",
    media_type="REELS",
)
db.add(pending)
db.commit()
db.refresh(pending)
sent = notify_company(
    db,
    COMPANY_ID,
    f"🎬 [{agent.name}] Новый ролик с Бончбриком готов к публикации (сделан в кабинете Higgsfield).\n\nПодпись:\n{CAPTION}\n\nВидео: {video_url}",
    reply_markup={
        "inline_keyboard": [
            [
                {"text": "✅ Опубликовать", "callback_data": f"post_approve:{pending.id}"},
                {"text": "❌ Отклонить", "callback_data": f"post_reject:{pending.id}"},
            ]
        ]
    },
)
pending.notified_messages = json.dumps(sent)
db.commit()
print("PENDING", pending.id)
