import time
import base64
import hashlib
import threading
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from werkzeug.security import check_password_hash
from flask_socketio import SocketIO

import db
from db import *
import json
import resend
from dotenv import load_dotenv
import os
from flask import render_template
import random
import openai as oa
import push

load_dotenv()

socketio = SocketIO()

token_p_avatars = {}
token_b_cdn = {}
_flask_app = None

resend.api_key = os.getenv("EMAIL_API_KEY")
openai = oa.OpenAI(api_key=os.getenv("API_KEY_AI"), base_url=os.getenv("BASE_URL_AI"))

def init_app(app):
    global _flask_app
    _flask_app = app
    socketio.init_app(app)

def load_data(user):
    if not user.data:
        return {}
    try:
        return json.loads(user.data)
    except (TypeError, ValueError):
        return {}

def is_warn_active(warn, now=None):
    if now is None:
        now = time.time()
    time_to = warn.get("time_to") if isinstance(warn, dict) else None
    if time_to is None:
        return True
    return time_to > now

def active_warns(data, now=None):
    if now is None:
        now = time.time()
    return [w for w in (data.get("warns") or []) if is_warn_active(w, now)]

def check_session(session, allow_unverified=False, header_authorization: str=None, allow_bots=True, allow_bans=False, only_bots=False):
    if header_authorization and allow_bots:
        parts = header_authorization.split()
        if len(parts) != 2:
            return False

        try:
            id = int(parts[0])
        except ValueError:
            return False
        token = parts[1]

        bot = Bot.query.filter_by(user=id).first()
        if bot is None:
            return False
        elif not check_password_hash(bot.token, token):
            return False
        else:
            return id

    if only_bots:
        return False

    if session.get("user") is None:
        return False

    user = User.query.filter_by(id=session["user"]["id"]).first()

    if user is None:
        return False

    data = load_data(user)

    if data.get("logout_devices_at") is not None and data.get("logout_devices_at") >= session["user"]["login_at"]:
        return False

    if not allow_unverified and data.get("email") is None:
        return False
    elif len(active_warns(data)) >= 5 and not allow_bans:
        return False

    return session["user"]["id"]

def is_anonymous(user_id):
    user = User.query.filter_by(id=user_id).first()
    if user is None:
        return False
    return not (load_data(user).get("settings") or {}).get("accepts_friend_requests", True)

def are_friends(a_id, b_id):
    user = User.query.filter_by(id=a_id).first()
    if user is None:
        return False
    return b_id in (load_data(user).get("friends") or [])

def visible_author(author_id, viewer_id):
    if author_id == viewer_id:
        return author_id
    if not is_anonymous(author_id):
        return author_id
    if are_friends(author_id, viewer_id):
        return author_id
    return None

def send_message(id, message):
    user = User.query.filter_by(id=id).first()
    if user is None:
        return

    data = load_data(user)

    branch = None
    if data.get("system_branch") is not None:
        branch = Branch.query.filter_by(id=data["system_branch"]).first()

    created = branch is None
    if created:
        branch = Branch(members=[id, 0], owner=0, ispm=True, messages=[])
        db.session.add(branch)
        db.session.flush()

        branches = [b for b in (data.get("branches") or []) if b is not None]
        if branch.id not in branches:
            branches.append(branch.id)

        data["branches"] = branches
        data["system_branch"] = branch.id
        user.data = json.dumps(data)

    bmessage = BMessage(branch=branch.id, content=message, created_at=int(time.time()), author=0)
    db.session.add(bmessage)
    db.session.flush()

    messages = list(branch.messages or [])
    messages.append(bmessage.id)
    branch.messages = messages

    db.session.commit()

    if created:
        socketio.emit(
            "added_branch",
            {
                "id": branch.id,
                "members": branch.members,
                "data": branch.data,
                "ispm": branch.ispm,
                "owner": branch.owner,
                "name": branch.name,
            },
            to=id,
        )

    socketio.emit(
        "new_bmessage",
        {
            "id": bmessage.id,
            "branch": bmessage.branch,
            "author": bmessage.author,
            "content": bmessage.content,
            "cdn": bmessage.cdn or [],
            "edited": bmessage.edited,
            "created_at": bmessage.created_at,
            "read": bmessage.read or [],
            "data": {},
        },
        to=id,
    )

    push.send_push(id, f"Системное уведомление", message, True, 0, "https://clody.lol/app/favicon.ico")

def send_email(to, subject, template, **context):
    try:
        resend.Emails.send({
            "from": "noreply@clody.lol",
            "to": to,
            "subject": subject,
            "html": render_template(template, **context),
        })
        return True
    except Exception:
        return False

def set_device(data, name, ip, id=None):
    if data.get("devices") is None:
        data["devices"] = {}

    if id is None:
        id = str(random.randint(100,99999999))
        data["devices"][id] = {"name": name, "ip": ip}
        return id
    else:
        data["devices"][id] = None

def ai_task(model, messages, tools=None, type_tools=None, parallel_tool_calls=False):
    response = openai.chat.completions.create(
        model=model,
        messages=messages,
        tools=tools,
        tool_choice=type_tools,
        parallel_tool_calls=parallel_tool_calls
    )

    return response

violance_types = {
    "harassment/threatening": {"time": 60*60*24*90, "message": "Угрозы", "system": "В Clody запрещено угрожать насилием или физической расправой"},
    "hate": {"time": 60*60*24*20, "message": "Оскорбления по признакам", "system": "В Clody запрещено оскорблять собеседника по его признакам"},
    "hate/threatening": {"time": -1, "message": "Оскорбления по признакам с угрозами", "system": "В Clody запрещено оскорблять собеседника по его признакам с угрозами"},
    "illicit": {"time": 60*60*24*40, "message": "Незаконные действия", "system": "В Clody запрещено завлекать, пропагандировать или совершать преступные действия"},
    "illicit/violent": {"time": -1, "message": "Незаконные действия(грубое нарушение)", "system": "В Clody запрещено завлекать, пропагандировать или совершать преступные действия"},
    "self-harm/instructions": {"time": -1, "message": "Причинение вреда", "system": "В Clody запрещено советовать или давать инструкции, как совершить самоубийство или причинить себе вред"},
    "sexual/minors": {"time": -1, "message": "Сексуализация несовершеннолетних", "system": "В Clody запрещена сексуализация несовершеннолетних"},
    "violence": {"time": 60*60*24*180, "message": "Шок-контент", "system": "В Clody запрещёны описания или изображения смерти, насилия, жестокости и тяжёлых травм"}
}

def _server_wrap_key():
    secret = os.getenv("SECRET_KEY") or "clody-server-key"
    return hashlib.sha256(secret.encode("utf-8")).digest()

def aes_encrypt(key_bytes, plaintext_bytes):
    iv = os.urandom(12)
    ct = AESGCM(key_bytes).encrypt(iv, plaintext_bytes, None)
    return base64.b64encode(iv + ct).decode("ascii")

def aes_decrypt(key_bytes, b64_text):
    raw = base64.b64decode(b64_text)
    return AESGCM(key_bytes).decrypt(raw[:12], raw[12:], None)

def seal_for_user(room_key_bytes, recipient_public_b64):
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    recipient_pub = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(),
        base64.b64decode(recipient_public_b64),
    )
    shared = ephemeral.exchange(ec.ECDH(), recipient_pub)
    sealed = aes_encrypt(shared, room_key_bytes)
    ephemeral_pub = base64.b64encode(
        ephemeral.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    ).decode("ascii")
    return f"{ephemeral_pub}.{sealed}"

def ensure_server_branch_key(branch):
    wrap_key = _server_wrap_key()
    server_rows = BranchKey.query.filter_by(branch=branch.id, user=0).all()
    if server_rows:
        latest_row = max(server_rows, key=lambda r: r.epoch)
        epoch = latest_row.epoch
        room_key = aes_decrypt(wrap_key, latest_row.wrapped_key)
    else:
        all_rows = BranchKey.query.filter_by(branch=branch.id).all()
        epoch = max((r.epoch for r in all_rows), default=0) + 1
        room_key = os.urandom(32)
        db.session.add(
            BranchKey(
                branch=branch.id,
                user=0,
                epoch=epoch,
                wrapped_key=aes_encrypt(wrap_key, room_key),
            )
        )

    members = branch.members or []
    existing_users = {
        r.user for r in BranchKey.query.filter_by(branch=branch.id, epoch=epoch).all()
    }
    added_for = []
    for member_id in members:
        if member_id in existing_users:
            continue
        member = User.query.filter_by(id=member_id).first()
        if member is None or not member.public_key:
            continue
        db.session.add(
            BranchKey(
                branch=branch.id,
                user=member_id,
                epoch=epoch,
                wrapped_key=seal_for_user(room_key, member.public_key),
            )
        )
        added_for.append(member_id)

    db.session.commit()
    for member_id in added_for:
        socketio.emit("branch_key", {"branch": branch.id, "epoch": epoch}, to=member_id)

    return room_key, epoch

def encrypt_branch_message(branch, text):
    room_key, epoch = ensure_server_branch_key(branch)
    return aes_encrypt(room_key, text.encode("utf-8")), epoch

def decrypt_branch_message(branch_id, epoch, b64_text):
    if not epoch or not b64_text:
        return None
    row = BranchKey.query.filter_by(branch=branch_id, user=0, epoch=epoch).first()
    if row is None:
        return None
    room_key = aes_decrypt(_server_wrap_key(), row.wrapped_key)
    return aes_decrypt(room_key, b64_text).decode("utf-8")

def check_message(message_id: int):
    if _flask_app is None:
        return None
    with _flask_app.app_context():
        message = BMessage.query.filter_by(id=message_id).first()
        if message is None:
            return None

        try:
            msg_data = json.loads(message.data) if message.data else {}
        except (TypeError, ValueError):
            msg_data = {}

        plain_text = message.content
        enc_meta = msg_data.get("enc") if isinstance(msg_data, dict) else None
        if isinstance(enc_meta, dict) and enc_meta.get("epoch"):
            try:
                plain_text = decrypt_branch_message(message.branch, enc_meta.get("epoch"), message.content)
            except Exception:
                return None

        if not isinstance(plain_text, str) or not plain_text.strip():
            return None

        client = oa.OpenAI(api_key=os.getenv("OPEN_AI_KEY"))
        response = client.moderations.create(
            model="omni-moderation-latest",
            input=plain_text,
        )

        result = response.results[0]
        if not result.flagged:
            return None

        categories_dict = result.categories.model_dump(by_alias=True)
        triggered = [
            violance_types[cat]
            for cat, is_violated in categories_dict.items()
            if is_violated and cat in violance_types
        ]

        if not triggered:
            return None


        user_to_warn = User.query.filter_by(id=message.author).first()
        if user_to_warn is None:
            return None

        data = load_data(user_to_warn)
        warns = data.get("warns") or []
        now = int(time.time())

        for rule in triggered:
            warns.append({
                "message": plain_text[:2000],
                "rule": rule["message"],
                "created_at": now,
                "time_to": None if rule["time"] == -1 else rule["time"] + now
            })

        data["warns"] = warns
        active_count = len(active_warns(data))
        for rule in triggered:
            send_message(user_to_warn.id, f"Привет, {user_to_warn.display_name}!\nУ нас грустные новости(\nНаша система выдала вам предупреждение за {rule['message']}. {rule['system']}.\n Это {active_count} из 5. На 5 предупреждении потеряете доступ к аккаунту. Связанное сообщение с этим предупреждением удалено. Вы можете посмотреть ваши предупреждения в Настройки>Общение>Вы и правила\nПредупреждение подлежит к обжалованию. Возможно, это предупреждение выдано временно, посмотрите в центре Вы и правила\nС уважением,\nМодерация Clody")

        user_to_warn.data = json.dumps(data)

        branch = Branch.query.filter_by(id=message.branch).first()
        deleted_id = message.id
        branch_id = message.branch
        db.session.delete(message)
        db.session.commit()

        if branch is not None:
            for member_id in (branch.members or []):
                socketio.emit("delete_bmessage", {"id": deleted_id, "branch": branch_id}, to=member_id)
        socketio.emit("issued_warn", {"rule": triggered[0]["message"]}, to=user_to_warn.id)

def spawn_check_message(message_id: int):
    threading.Thread(target=check_message, args=(message_id,), daemon=True).start()
