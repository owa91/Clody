import time
import base64
import hashlib
import hmac
from flask import abort, current_app
import threading
from cryptography.exceptions import InvalidTag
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

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"), encoding="utf-8-sig")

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
    secret = current_app.secret_key
    if not secret:
        raise RuntimeError("Missing Flask SECRET_KEY")
    return hashlib.sha256(secret.encode("utf-8") if isinstance(secret, str) else secret).digest()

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

def rotate_after_epoch(branch):
    state = json.loads(branch.data or "{}")
    latest = db.session.query(db.func.max(BranchKey.epoch)).filter_by(branch=branch.id).scalar()
    state["retired_epoch"] = latest or 0
    branch.data = json.dumps(state)


def current_server_key(branch):
    retired = json.loads(branch.data or "{}").get("retired_epoch", 0)
    return (BranchKey.query.filter_by(branch=branch.id, user=0)
            .filter(BranchKey.epoch > retired).order_by(BranchKey.epoch.desc()).first())


def has_bot(branch):
    return User.query.filter(User.id.in_(branch.members or []), User.isbot.is_(True)).first() is not None


def _open_server_key(row):
    try:
        return aes_decrypt(_server_wrap_key(), row.wrapped_key)
    except InvalidTag:
        # Never use unauthenticated key material or overwrite historical envelopes.
        return None


def ensure_server_branch_key(branch, *, existing_only=False, requester=None):
    # Serialize key provisioning on SQLite, including concurrent bot sends.
    Branch.query.filter_by(id=branch.id).update({Branch.data: Branch.data}, synchronize_session=False)
    db.session.refresh(branch)
    if requester is not None and requester not in (branch.members or []):
        abort(403)
    latest_row = current_server_key(branch)
    room_key = _open_server_key(latest_row) if latest_row else None
    if room_key is not None:
        epoch = latest_row.epoch
    else:
        if existing_only:
            return None
        if latest_row:
            current_app.logger.warning(
                "Cannot authenticate stored room key for epoch %s. Starting a new epoch. "
                "Check that all workers have the same persistent SECRET_KEY.", latest_row.epoch)
        highest = db.session.query(db.func.max(BranchKey.epoch)).filter_by(branch=branch.id).scalar()
        retired = json.loads(branch.data or "{}").get("retired_epoch", 0)
        epoch = max(highest or 0, retired) + 1
        room_key = os.urandom(32)
        db.session.add(
            BranchKey(
                branch=branch.id,
                user=0,
                epoch=epoch,
                wrapped_key=aes_encrypt(_server_wrap_key(), room_key),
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

def incoming_room_key(branch, supplied):
    if has_bot(branch):
        return ensure_server_branch_key(branch)
    if not isinstance(supplied, dict) or not isinstance(supplied.get("key"), str):
        abort(400, description="Room key required")
    try:
        key = base64.b64decode(supplied["key"], validate=True)
    except ValueError:
        abort(400, description="Invalid key encoding")
    row = current_server_key(branch)
    if len(key) != 32 or not row or row.epoch != supplied.get("epoch"):
        abort(409, description="Refresh room key")
    expected = _open_server_key(row)
    if expected is None or not hmac.compare_digest(key, expected):
        abort(409, description="Refresh room key")
    return key, row.epoch


def encrypt_submission(branch, text, supplied, uid):
    key, epoch = incoming_room_key(branch, supplied)
    # Recheck the active epoch before encryption.
    db.session.refresh(branch)
    row = current_server_key(branch)
    if uid not in branch.members or row is None or row.epoch != epoch:
        abort(409, description="Refresh room key")
    return aes_encrypt(key, text.encode("utf-8")), epoch


def decrypt_branch_message(branch_id, epoch, b64_text):
    if not epoch or not b64_text:
        return None
    row = BranchKey.query.filter_by(branch=branch_id, user=0, epoch=epoch).first()
    if row is None:
        return None
    room_key = _open_server_key(row)
    if room_key is None:
        return None
    return aes_decrypt(room_key, b64_text).decode("utf-8")

def spawn_check_message(plain_text, author, revisions):
    """Schedule one check per submission, including multi-branch forwards."""
    if not revisions or not plain_text.strip():
        return
    app = current_app._get_current_object()

    def run():
        with app.app_context():
            try:
                check_message(plain_text, author, revisions)
            except Exception as exc:
                db.session.rollback()
                # Provider errors may contain submitted text. Never log the body.
                app.logger.error("Background moderation failed (%s)", type(exc).__name__)

    try:
        threading.Thread(target=run, name="message-moderation", daemon=True).start()
    except RuntimeError:
        app.logger.error("Cannot start background moderation")


def check_message(plain_text, author, revisions):
    with oa.OpenAI(api_key=os.environ["OPEN_AI_KEY"], timeout=12, max_retries=1) as client:
        result = client.moderations.create(
            model="omni-moderation-latest", input=plain_text,
        ).results[0]
    if not result.flagged:
        return

    categories_dict = result.categories.model_dump(by_alias=True)
    triggered = [
        violance_types[cat]
        for cat, is_violated in categories_dict.items()
        if is_violated and cat in violance_types
    ]

    if not triggered:
        return

    # The ciphertext changes on every edit. Match it in the DELETE itself so
    # a delayed result cannot remove a newer edit or punish a deleted message.
    removed = []
    for message_id, branch_id, ciphertext in revisions:
        deleted = BMessage.query.filter_by(
            id=message_id, branch=branch_id, author=author, content=ciphertext,
        ).delete(synchronize_session=False)
        if deleted:
            branch = db.session.get(Branch, branch_id)
            removed.append((message_id, branch_id, tuple(branch.members or ()) if branch else ()))
    if not removed:
        db.session.rollback()
        return

    user_to_warn = db.session.get(User, author)
    if user_to_warn is None:
        db.session.rollback()
        return

    data = load_data(user_to_warn)
    warns = data.get("warns") or []
    now = int(time.time())

    for rule in triggered:
        warns.append({
            "message": "Сообщение удалено после проверки",
            "rule": rule["message"],
            "created_at": now,
            "time_to": None if rule["time"] == -1 else rule["time"] + now
        })

    data["warns"] = warns
    active_count = len(active_warns(data))
    user_to_warn.data = json.dumps(data)
    db.session.commit()
    for message_id, branch_id, members in removed:
        for member_id in members:
            socketio.emit("delete_bmessage", {"id": message_id, "branch_id": branch_id}, to=member_id)
    for rule in triggered:
        send_message(user_to_warn.id, f"Привет, {user_to_warn.display_name}!\nУ нас грустные новости(\nНаша система выдала вам предупреждение за {rule['message']}. {rule['system']}.\n Это {active_count} из 5. На 5 предупреждении потеряете доступ к аккаунту. Сообщение удалено. Вы можете посмотреть ваши предупреждения в Настройки>Общение>Вы и правила\nПредупреждение подлежит к обжалованию. Возможно, это предупреждение выдано временно, посмотрите в центре Вы и правила\nС уважением,\nМодерация Clody")

    socketio.emit("issued_warn", {"rule": triggered[0]["message"]}, to=user_to_warn.id)
