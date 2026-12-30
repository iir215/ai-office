import json
import os
import shutil
import uuid

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.agent import Agent
from app.models.pending_post import PendingPost
from app.services.instagram import VIDEO_DIR, create_video_container, wait_for_video_container_ready
from app.services.telegram import notify_company
from app.workers.instagram_jobs import client

COMPANY_ID = 2
AGENT_ID = 12  # SMM-щик

# The reel already carries the logo in its design, so skip the logo overlay.
os.makedirs(VIDEO_DIR, exist_ok=True)
filename = f"{uuid.uuid4().hex}.mp4"
shutil.copyfile("/tmp/foodtruck.mp4", os.path.join(VIDEO_DIR, filename))
video_url = f"{settings.PUBLIC_BASE_URL}/ui/videos/{filename}"
print("HOSTED", video_url)

db = SessionLocal()
agent = db.get(Agent, AGENT_ID)
resp = client.chat.completions.create(
    model=settings.OPENAI_MODEL,
    messages=[
        {"role": "system", "content": agent.system_prompt},
        {
            "role": "user",
            "content": (
                "Подготовь подпись (caption) для Reels в Instagram. Ролик на 24 секунды снят у нашего фудтрака: "
                "неоновая вывеска, котлета на гриле и готовый бургер, свежевыжатые фреши (от 15 000 сум), "
                "турецкий чай (5 000 сум за чашку), общий вид со столиками, в конце — адрес и часы работы 10:00–22:00. "
                "Диктор зовёт гостей к метро Беруний. Напиши коротко и живо: сначала на русском, затем то же на узбекском "
                "(латиницей), в конце 4–6 хэштегов. Используй только факты из своих знаний о бренде, ничего не выдумывай. "
                "Только текст подписи."
            ),
        },
    ],
)
caption = (resp.choices[0].message.content or "").strip()
print("CAPTION\n" + caption)

container_id = create_video_container(COMPANY_ID, video_url, caption)
wait_for_video_container_ready(COMPANY_ID, container_id)
pending = PendingPost(
    company_id=COMPANY_ID,
    agent_id=agent.id,
    instagram_container_id=container_id,
    image_url=video_url,
    caption=caption,
    status="pending",
    media_type="REELS",
)
db.add(pending)
db.commit()
db.refresh(pending)
sent = notify_company(
    db,
    COMPANY_ID,
    f"🎬 [{agent.name}] Ролик про фудтрак готов к публикации (смонтирован из ваших кадров, с озвучкой).\n\nПодпись:\n{caption}\n\nВидео: {video_url}",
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
