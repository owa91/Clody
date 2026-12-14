import os
import datetime
import firebase_admin
from firebase_admin import credentials, messaging
from db import *
from ext import load_data

BASE_URL = os.getenv("PUBLIC_BASE_URL", "https://clody.lol").rstrip("/")

if not firebase_admin._apps:
    cred = credentials.Certificate("firebase.json")
    firebase_admin.initialize_app(cred)


def _avatar_url(image):
    if not image or not isinstance(image, str):
        return None
    if image.startswith("http://") or image.startswith("https://"):
        return image
    return f"{BASE_URL}/cdn/avatar/{image.lstrip('/')}"


def _topic_for_user(uid):
    return f"user_{uid}"


def send_push(uid, title, body, isbench, bench_id, image=None):
    user = User.query.filter_by(id=uid).first()
    if user is None:
        return
    data = load_data(user)

    if data.get("online"):
        return

    body_text = "" if body is None else str(body)
    if len(body_text) > 300:
        body_text = body_text[:297] + "..."

    message = messaging.Message(
        notification=messaging.Notification(
            title=str(title or "Clody"),
            body=body_text,
            image=_avatar_url(image),
        ),
        topic=_topic_for_user(uid),
        data={
            "type": "message",
            "isbench": "1" if isbench else "0",
            "id": "" if bench_id is None else str(bench_id),
        },
        android=messaging.AndroidConfig(
            priority="high",
            notification=messaging.AndroidNotification(
                channel_id="clody_messages",
            ),
        ),
    )

    try:
        messaging.send(message)
    except Exception as e:
        print(f"[push] send_push failed for user {uid}: {e}")


def send_call(uid, bench, bench_id):
    user = User.query.filter_by(id=uid).first()
    if user is None:
        return
    data = load_data(user)

    if data.get("online"):
        return

    message = messaging.Message(
        data={
            "type": "incoming_call",
            "bench": str(bench or "Звонок Clody"),
            "id": "" if bench_id is None else str(bench_id),
        },
        android=messaging.AndroidConfig(
            priority="high",
            ttl=datetime.timedelta(seconds=30),
        ),
        topic=_topic_for_user(uid),
    )

    try:
        messaging.send(message)
    except Exception as e:
        print(f"[push] send_call failed for user {uid}: {e}")
