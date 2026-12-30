from app.db.session import SessionLocal
from app.services import higgsfield as h
from app.services.instagram import host_video
from app.services.media_library import as_data_uri, get_assets
from app.core.config import settings

db = SessionLocal()
mascot = get_assets(db, 2, [7])
db.close()
assert mascot, "mascot photo #7 not found"

refs = [as_data_uri(mascot[0]), f"{settings.PUBLIC_BASE_URL}/ui/logos/2_web.png"]

prompt = (
    "Vertical 9:16 animated short film in a voxel pixel-art 3D style, warm mustard yellow and charcoal palette, "
    "playful cartoon motion. The first reference image is the character Bonchbrik, a blocky voxel chef in a white "
    "toque: keep his look exactly. The second reference is the Bonch burgers logo.\n"
    "Shot 1 (0-2s): a dark voxel kitchen with a glowing grill and flying sparks; Bonchbrik hops into frame and waves at the camera. [Push in]\n"
    "Shot 2 (2-4s): close-up, he looks into the camera and says in Russian, cheerful young voice: \"Привет! Я Бончбрик!\" [Static shot]\n"
    "Shot 3 (4-7s): he drops a bun and a patty on the grill, steam rises, and he stacks a juicy burger layer by layer as voxels snap into place; "
    "then he asks in Russian: \"Что вам приготовить?\" [Tracking shot]\n"
    "Shot 4 (7-10s): the finished burger lands in a crafted kraft-cardboard takeaway box with the Bonch burgers logo printed on it, the box flies "
    "toward the camera, Bonchbrik winks. [Push in]\n"
    "No other text, signs or captions anywhere. Ambient sound: grill sizzling, a cash register chime, a light cheerful tune."
)

video = h.generate_post_video(prompt, duration=10, reference_images=refs, with_audio=True)
url = host_video(video, 2)
print("RESULT", len(video), url)
