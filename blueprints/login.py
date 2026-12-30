from flask import Blueprint, request, session, jsonify, render_template
from werkzeug.security import generate_password_hash, check_password_hash
from threading import Lock
from db import *
from ext import *
from flask_socketio import emit, join_room
import json
import time
from dotenv import load_dotenv
import os
import requests
import random
import re
from ua_parser import user_agent_parser
import secrets

load_dotenv()

app = Blueprint("login", "login")

logins = {}
email_codes = {}

CODE_TTL = 600
RESEND_COOLDOWN = 60
MAX_ATTEMPTS = 5

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")

def new_code():
    return f"{random.randint(0, 9999):04d}"

def codes_match(stored, given):
    return str(stored) == str(given).strip()

def entry_valid(entry):
    return entry is not None and entry["expires_at"] >= time.time()

def describe_device(user_agent):
    if not user_agent:
        return "Неизвестное устройство"
    parsed = user_agent_parser.Parse(user_agent)
    browser = parsed["user_agent"]["family"]
    system = parsed["os"]["family"]
    if browser == "Other" and system == "Other":
        return "Неизвестное устройство"
    return f"{browser} · {system}"

@app.route("/api/verification/set_email", methods=["POST"])
def set_email():
    uid = check_session(session, allow_unverified=True, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    email = (request.json.get("email") or "").strip().lower()
    if not email or not EMAIL_RE.match(email) or len(email) > 254:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    if data.get("email"):
        return jsonify("Email is linked"), 403

    for other in User.query.all():
        if other.id != user.id and load_data(other).get("email") == email:
            return jsonify("This email is taken"), 403

    pending = email_codes.get(user.id)
    if pending and time.time() - pending["sent_at"] < RESEND_COOLDOWN:
        wait = int(RESEND_COOLDOWN - (time.time() - pending["sent_at"]))
        return jsonify(f"You can generate a new code in {wait} sec."), 429

    code = new_code()
    email_codes[user.id] = {
        "code": code,
        "email": email,
        "expires_at": time.time() + CODE_TTL,
        "attempts": 0,
        "sent_at": time.time(),
    }

    if not send_email(email, "Код для подтверждения аккаунта", "verificate_email.html",
                      code=code, minutes=CODE_TTL // 60):
        del email_codes[user.id]
        return jsonify("Не удалось отправить письмо"), 503

    return jsonify({"email": email, "expires_in": CODE_TTL}), 200

@app.route("/api/verification", methods=["POST"])
def confirm_email():
    uid = check_session(session, allow_unverified=True, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    code = request.json.get("code")
    if code is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)
    entry = email_codes.get(user.id)

    if entry is None:
        return jsonify("Forbidden"), 403
    elif not entry_valid(entry):
        del email_codes[user.id]
        return jsonify("Time is up"), 403

    if not codes_match(entry["code"], code):
        entry["attempts"] += 1
        if entry["attempts"] >= MAX_ATTEMPTS:
            del email_codes[user.id]
            return jsonify("Too many requests"), 403
        return jsonify("Неверный код"), 403

    data["email"] = entry["email"]
    data["logout_devices_at"] = int(time.time())

    id = set_device(data, describe_device(request.headers.get("User-Agent")), request.remote_addr)

    user.data = json.dumps(data)
    db.session.commit()
    del email_codes[user.id]

    session["user"] = {"id": user.id, "login_at": time.time() + 1, "device_id": id}
    session.permanent = True

    return jsonify("Success"), 200

@app.route("/api/auth/params", methods=["POST"])
def auth_params():
    username = (request.json.get("username") or "").strip()
    if not username:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(username=username).first()
    if user is None:
        return jsonify({"auth_v": 2}), 200

    return jsonify({"auth_v": load_data(user).get("auth_v") or 1}), 200

@app.route("/api/auth/upgrade", methods=["POST"])
def upgrade_auth():
    uid = check_session(session, allow_unverified=True, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    auth_password = request.json.get("auth_password")
    if not auth_password:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None:
        return jsonify("Not Found"), 404

    data = load_data(user)
    if data.get("auth_v") == 2:
        return jsonify("Already upgraded"), 403

    user.password = generate_password_hash(auth_password)
    data["auth_v"] = 2
    user.data = json.dumps(data)
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/verification/login", methods=["POST"])
def send_login_code():
    username = (request.json.get("username") or "").strip()
    password = request.json.get("password")

    if not username or password is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(username=username).first()

    if user is None or not check_password_hash(user.password, password):
        return jsonify("Incorrect username or password"), 403

    if user.isbot:
        return jsonify("Incorrect username or password"), 403

    data = load_data(user)
    email = data.get("email")
    if not email:
        session.permanent = True
        session["user"] = {"id": user.id, "login_at": time.time()}
        return jsonify({"logged_in": True, "needs_email": True}), 200

    pending = logins.get(username)
    if pending and time.time() - pending.get("sent_at", 0) < RESEND_COOLDOWN:
        wait = int(RESEND_COOLDOWN - (time.time() - pending["sent_at"]))
        return jsonify(f"You can generate a new code in {wait} sec."), 429

    code = new_code()
    logins[username] = {
        "id": user.id,
        "code": code,
        "expires_at": time.time() + CODE_TTL,
        "attempts": 0,
        "sent_at": time.time(),
    }

    if not send_email(email, "Код для входа в аккаунт", "login_to.html",
                      code=code, minutes=CODE_TTL // 60, username=username,
                      device=describe_device(request.headers.get("User-Agent")),
                      ip=request.remote_addr):
        del logins[username]
        return jsonify("Не удалось отправить письмо"), 503

    name, _, domain = email.partition("@")
    hint = f"{name[0]}{'*' * max(1, len(name) - 2)}{name[-1] if len(name) > 1 else ''}@{domain}"

    return jsonify({"email_hint": hint, "expires_in": CODE_TTL}), 200

@app.route("/api/login", methods=["POST"])
def login():
    username = (request.json.get("username") or "").strip()
    code = request.json.get("code")

    if not username or code is None:
        return jsonify("Bad Request"), 400

    entry = logins.get(username)

    if entry is None:
        return jsonify("Сначала запросите код"), 403
    elif not entry_valid(entry):
        del logins[username]
        return jsonify("Срок действия кода истёк"), 403

    if not codes_match(entry["code"], code):
        entry["attempts"] += 1
        if entry["attempts"] >= MAX_ATTEMPTS:
            del logins[username]
            return jsonify("Слишком много попыток — запросите новый код"), 403
        return jsonify("Неверный код"), 403

    user = User.query.filter_by(id=entry["id"]).first()
    if user is None:
        del logins[username]
        return jsonify("Not Found"), 404

    del logins[username]

    _establish_session(user)
    return jsonify("Success"), 200


def _establish_session(user, quick=False):
    data = load_data(user)

    dev_name = describe_device(request.headers.get("User-Agent"))
    known_device = False
    id_d = None
    for id, device in (data.get("devices") or {}).items():
        if not quick and isinstance(device, dict) and device.get("name") == dev_name and device.get("ip") == request.remote_addr:
            known_device = True
            id_d = id
            break

    if not known_device:
        id_d = set_device(data, dev_name, request.remote_addr)
        user.data = json.dumps(data)
        db.session.commit()

        send_email(data.get("email"), "Обнаружены подозрительные действия", "danger_actions.html", username=user.username, actions=f"Вход с нового устройства: {request.remote_addr}")

    session.permanent = True
    session["user"] = {"id": user.id, "login_at": time.time(), "device_id": id_d}

@app.route("/api/register", methods=["POST"])
def register():
    username = request.json.get("username")
    password = request.json.get("password")
    token = request.json.get("token")

    if username is None or password is None or token is None:
        return jsonify("Bad Request"), 400
    elif username == "clody" or username == "Clody":
        return jsonify("Username is taken"), 403

    username = username.strip()

    if not username or not password:
        return jsonify("Bad Request"), 400

    request_r = requests.post("https://www.google.com/recaptcha/api/siteverify", data={"secret": os.getenv("RECAPTCHA_TOKEN"), "response": token, "remoteip": request.remote_addr})

    if request_r.status_code == 200:
        if not request_r.json()["success"]:
            return jsonify("You are bot"), 403
    else:
        return jsonify("Recaptcha doesn't work"), 503

    if User.query.filter_by(username=username).first():
        return jsonify("Username is taken"), 403

    user = User(username=username, display_name=username, password=generate_password_hash(password),
                data=json.dumps({"auth_v": 2}))

    db.session.add(user)
    db.session.commit()

    session.permanent = True
    session["user"] = {"id": user.id, "login_at": time.time()}

    return jsonify("Success"), 200

devices_online = {}

@socketio.on("connect")
def connect(data):
    id = None

    if data is None:
        if session.get("user") is None:
            raise ConnectionRefusedError("Not Authorized")

        user = User.query.filter_by(id=session["user"]["id"]).first()

        if user is None:
            raise ConnectionRefusedError("Not Authorized")

        data = load_data(user)

        if data.get("logout_devices_at") is not None and data.get("logout_devices_at") >= session["user"]["login_at"]:
            raise ConnectionRefusedError("Logged out of all sessions")
        elif data.get("warns") is None:
            data["warns"] = []

        if data.get("email") is None:
            emit("verification_required")
            return

        active = active_warns(data)
        if len(active) >= 5:
            emit("banned", active)
            return

        if devices_online.get(user.id) is None:
            devices_online[user.id] = []

        if session["user"]["device_id"] in devices_online[user.id]:
            raise ConnectionRefusedError("This device is online")

        devices_online[user.id].append(session["user"]["device_id"])

        data["online"] = True

        user.data = json.dumps(data)
        db.session.commit()

        id = user.id
    else:
        id = data.get('id')
        token = data.get("token")

        if token is None or id is None:
            raise ConnectionRefusedError("Bad Request")

        bot = Bot.query.filter_by(user=id).first()
        if bot is None:
            raise ConnectionRefusedError("Incorrect UID")
        elif not check_password_hash(bot.token, token):
            raise ConnectionRefusedError("Incorrect token. If you forget a token, you can regenerate it")

        user = User.query.filter_by(id=id).first()
        if user is None:
            raise ConnectionRefusedError("Not Authorized")

        data = load_data(user)
        data["online"] = True
        user.data = json.dumps(data)
        db.session.commit()

    emit("success")
    join_room(id)

@socketio.on("disconnect")
def disconnect():
    if session.get("user") is None:
        return

    user = User.query.filter_by(id=session["user"]["id"]).first()

    if user is None:
        return

    data = load_data(user)

    devices = devices_online.get(user.id)
    device_id = session["user"].get("device_id")
    if not devices or device_id not in devices:
        return
    devices.remove(device_id)
    if devices:
        return
    devices_online.pop(user.id, None)
    data["online"] = False
    data["last_online"] = time.time()

    user.data = json.dumps(data)
    db.session.commit()

@app.route("/api/version")
def get_version():
    return os.getenv("VERSION")

@app.route("/api/session")
def session_state():
    anonymous = {"authenticated": False, "verified": False, "banned": False}

    if session.get("user") is None:
        return jsonify(anonymous), 200

    user = User.query.filter_by(id=session["user"]["id"]).first()
    if user is None:
        return jsonify(anonymous), 200

    data = load_data(user)
    logged_out_at = data.get("logout_devices_at")
    if logged_out_at is not None and logged_out_at >= session["user"]["login_at"]:
        return jsonify(anonymous), 200
    elif len(active_warns(data)) >= 5:
        anonymous["banned"] = True
        return jsonify(anonymous), 200

    return jsonify({
        "authenticated": True,
        "verified": data.get("email") is not None,
        "username": user.username,
        "id": user.id,
        "has_keys": bool(user.public_key),
    }), 200

@app.route("/api")
def api_request():
    if not check_session(session):
        return jsonify("Not Authorized"), 400

    return jsonify("Success"), 200

_QUICK_TTL = 120
_quick_rooms = {}
_quick_lock = Lock()

@app.route("/api/quick-login/<action>", methods=["POST"])
def quick_login(action):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify("Bad Request"), 400
    code, token, pin = (body.get(k, "") for k in ("code", "token", "pin"))
    if not all(isinstance(v, str) and v.isascii() for v in (code, token, pin)):
        return jsonify("Bad Request"), 400
    code = code.upper()
    if action == "approve" and not check_session(session, allow_bots=False):
        return jsonify("Login"), 401
    if action in ("create", "verify") and check_session(session, allow_bots=False):
        return jsonify("You are already logined"), 409

    with _quick_lock:
        now = time.monotonic()
        while _quick_rooms:
            first = next(iter(_quick_rooms))
            if _quick_rooms[first]["expires"] > now:
                break
            del _quick_rooms[first]

        if action == "create":
            if len(_quick_rooms) >= 4096:
                return jsonify("Try again"), 429
            code = secrets.token_hex(5).upper()
            while code in _quick_rooms:
                code = secrets.token_hex(5).upper()
            receiver = secrets.token_urlsafe(32)
            _quick_rooms[code] = dict(receiver=receiver, expires=now + _QUICK_TTL,
                                      sender=None, attempts=0)
            return jsonify(code=code, token=receiver, ttl=_QUICK_TTL)

        room = _quick_rooms.get(code)
        if action == "approve":
            if not room or room["sender"]:
                return jsonify("Not Found"), 400
            room.update(sender=secrets.token_urlsafe(32), user=dict(session["user"]),
                        pin=str(10 + secrets.randbelow(90)))
            return jsonify(code=code, token=room["sender"], pin=room["pin"],
                           ttl=int(room["expires"] - now) + 1)

        receiver = room and secrets.compare_digest(room["receiver"], token)
        sender = room and room["sender"] and secrets.compare_digest(room["sender"], token)
        if not (receiver or sender):
            return jsonify(closed=True)
        if action == "cancel":
            del _quick_rooms[code]
            return jsonify(closed=True)
        if action == "status":
            return jsonify(paired=bool(room["sender"]))
        if action != "verify" or not receiver or not room["sender"]:
            return jsonify("Forbidden"), 403
        if not secrets.compare_digest(room["pin"], pin):
            room["attempts"] += 1
            if room["attempts"] >= 3:
                del _quick_rooms[code]
                return jsonify(closed=True)
            return jsonify("Incorrect code"), 400
        del _quick_rooms[code]

    uid = check_session({"user": room["user"]}, allow_bots=False)
    if not uid:
        return jsonify(closed=True)
    user = User.query.filter_by(id=uid).first()
    if not user:
        return jsonify(closed=True)
    _establish_session(user, quick=True)
    return jsonify(username=user.username)
