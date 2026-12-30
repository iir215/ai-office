import base64
import os
import subprocess
import threading
import time

import cv2
import numpy as np
import requests
from insightface.app import FaceAnalysis
from openai import OpenAI

# Secrets come from environment variables (never hard-code them: the repo is public).
TOKEN = os.environ["AION_CAMERA_TOKEN"]  # access token of the camera user on the site
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]
BASE_URL = "https://aionbusiness.uz"
CAMERA_ID = 1
CAMERA_INDEX = 0
FFMPEG_PATH = r"C:\Users\User\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0-full_build\bin\ffmpeg.exe"
AUDIO_DEVICE = "audio=Микрофон (2- Realtek(R) Audio)"
# Audio + video together exceed this PC's ~350KB/s uplink and starve the
# video frame push (visibly drops to ~1fps) - disabled until that's solved.
ENABLE_AUDIO = False

HEADERS = {"Authorization": f"Bearer {TOKEN}"}
JPEG_QUALITY = 45
FRAME_WIDTH, FRAME_HEIGHT, TARGET_FPS = 640, 360, 15
RECOGNITION_INTERVAL = 5
EMPLOYEE_RESYNC_INTERVAL = 300
MATCH_THRESHOLD = 0.35
SIGHTING_COOLDOWN = 120

openai_client = OpenAI(api_key=OPENAI_API_KEY)

face_app = FaceAnalysis(name="buffalo_l")
face_app.prepare(ctx_id=0, det_size=(640, 640))

latest_frame_lock = threading.Lock()
latest_frame: bytes | None = None


def frame_push_worker() -> None:
    last_sent = None
    while True:
        with latest_frame_lock:
            data = latest_frame
        if data is not None and data != last_sent:
            try:
                requests.post(
                    f"{BASE_URL}/cameras/{CAMERA_ID}/frame",
                    headers=HEADERS,
                    files={"frame": ("frame.jpg", data, "image/jpeg")},
                    timeout=5,
                )
                last_sent = data
            except Exception as exc:
                print("frame push failed:", exc)
        time.sleep(0.1)


def fetch_employees() -> list[dict]:
    try:
        resp = requests.get(f"{BASE_URL}/employees/", headers=HEADERS, timeout=10)
        resp.raise_for_status()
        result = []
        for emp in resp.json():
            photo_resp = requests.get(
                f"{BASE_URL}/employees/{emp['id']}/photo", headers=HEADERS, timeout=10
            )
            photo_resp.raise_for_status()
            img = cv2.imdecode(np.frombuffer(photo_resp.content, np.uint8), cv2.IMREAD_COLOR)
            faces = face_app.get(img)
            if faces:
                result.append(
                    {"id": emp["id"], "name": emp["full_name"], "embedding": faces[0].normed_embedding}
                )
        print(f"Synced {len(result)} employee face(s).")
        return result
    except Exception as exc:
        print("employee sync failed:", exc)
        return []


def describe_scene_ru(jpeg_bytes: bytes) -> str:
    b64 = base64.b64encode(jpeg_bytes).decode()
    try:
        resp = requests.post(
            "http://localhost:11434/api/generate",
            json={
                "model": "moondream",
                "prompt": "Describe what is happening in this image in one short sentence.",
                "images": [b64],
                "stream": False,
            },
            timeout=30,
        )
        resp.raise_for_status()
        en_text = resp.json().get("response", "").strip()
    except Exception as exc:
        print("moondream failed:", exc)
        return "Сотрудник в кадре."

    try:
        chat = openai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Translate the following English scene description into a short, "
                        "natural Russian sentence. Output only the translation."
                    ),
                },
                {"role": "user", "content": en_text},
            ],
        )
        return (chat.choices[0].message.content or "").strip() or "Сотрудник в кадре."
    except Exception as exc:
        print("translate failed:", exc)
        return "Сотрудник в кадре."


def post_sighting(employee_id: int, jpeg_bytes: bytes, comment: str) -> None:
    try:
        requests.post(
            f"{BASE_URL}/employees/{employee_id}/sightings",
            headers=HEADERS,
            data={"comment": comment},
            files={"photo": ("sighting.jpg", jpeg_bytes, "image/jpeg")},
            timeout=15,
        )
    except Exception as exc:
        print("post sighting failed:", exc)


def recognition_worker() -> None:
    employees = fetch_employees()
    last_sync = time.time()
    last_seen: dict[int, float] = {}

    while True:
        time.sleep(RECOGNITION_INTERVAL)

        if time.time() - last_sync > EMPLOYEE_RESYNC_INTERVAL:
            employees = fetch_employees()
            last_sync = time.time()
        if not employees:
            continue

        with latest_frame_lock:
            data = latest_frame
        if data is None:
            continue

        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        faces = face_app.get(img)
        for face in faces:
            best, best_sim = None, 0.0
            for emp in employees:
                sim = float(np.dot(face.normed_embedding, emp["embedding"]))
                if sim > best_sim:
                    best, best_sim = emp, sim

            if best and best_sim > MATCH_THRESHOLD:
                now = time.time()
                if now - last_seen.get(best["id"], 0) > SIGHTING_COOLDOWN:
                    last_seen[best["id"]] = now
                    comment = describe_scene_ru(data)
                    post_sighting(best["id"], data, comment)
                    print(f"Sighting: {best['name']} (sim={best_sim:.2f}) - {comment}")


def audio_push_worker() -> None:
    cmd = [
        FFMPEG_PATH, "-f", "dshow", "-i", AUDIO_DEVICE,
        "-f", "mp3", "-b:a", "64k", "pipe:1",
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except Exception as exc:
        print("ffmpeg audio start failed:", exc)
        return

    buffer = b""
    while True:
        chunk = proc.stdout.read(4096)
        if not chunk:
            break
        buffer += chunk
        if len(buffer) >= 16384:
            try:
                requests.post(
                    f"{BASE_URL}/cameras/{CAMERA_ID}/audio", headers=HEADERS, data=buffer, timeout=5
                )
            except Exception as exc:
                print("audio push failed:", exc)
            buffer = b""


def main() -> None:
    global latest_frame

    cap = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_DSHOW)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, FRAME_WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, FRAME_HEIGHT)
    cap.set(cv2.CAP_PROP_FPS, TARGET_FPS)

    threading.Thread(target=frame_push_worker, daemon=True).start()
    threading.Thread(target=recognition_worker, daemon=True).start()
    if ENABLE_AUDIO:
        threading.Thread(target=audio_push_worker, daemon=True).start()

    print("Camera pipeline started.")
    while True:
        ret, frame = cap.read()
        if not ret:
            time.sleep(0.5)
            continue
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if ok:
            with latest_frame_lock:
                latest_frame = buf.tobytes()
        time.sleep(1 / TARGET_FPS)


if __name__ == "__main__":
    main()
