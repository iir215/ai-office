import json

from app.db.session import SessionLocal
from app.models.agent import Agent
from app.models.pending_post import PendingPost
from app.services.instagram import create_video_container, wait_for_video_container_ready
from app.services.telegram import notify_company

COMPANY_ID = 2
VIDEO_URL = "https://aionbusiness.uz/ui/videos/66150fdf640e4750a27143e210814971.mp4"
CAPTION = (
    "Привет! Я Бончбрик 👨‍🍳🍔 Что вам приготовить?\n"
    "Salom! Men Bonchbrik! Nima tayyorlab beray?\n\n"
    "Ежедневно 10:00–22:00. Студентам скидка 10% 🎓\n"
    "Har kuni 10:00–22:00. Talabalarga 10% chegirma 🎓\n\n"
    "#bonchburgers #бургеры #burger #bonchbrik"
)

db = SessionLocal()
agent = (
    db.query(Agent)
    .filter(Agent.company_id == COMPANY_ID, Agent.can_publish_instagram.is_(True), Agent.is_active.is_(True))
    .first()
)
container_id = create_video_container(COMPANY_ID, VIDEO_URL, CAPTION)
wait_for_video_container_ready(COMPANY_ID, container_id)
pending = PendingPost(
    company_id=COMPANY_ID,
    agent_id=agent.id,
    instagram_container_id=container_id,
    image_url=VIDEO_URL,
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
    f"🎬 [{agent.name}] Ролик с Bonchbrik готов к публикации.\n\nПодпись:\n{CAPTION}\n\nВидео: {VIDEO_URL}",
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
