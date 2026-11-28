import db
from flask import Blueprint, request, session, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from db import *
from ext import *
import json
import time

from blueprints.login import (
    new_code,
    codes_match,
    entry_valid,
    send_email,
    describe_device,
    CODE_TTL,
    RESEND_COOLDOWN,
    MAX_ATTEMPTS,
)

app = Blueprint("recovery", "recovery")

recoveries = {}

def active(username):
    entry = recoveries.get(username)
    if entry is None:
        return None
    if entry["expires_at"] < time.time():
        del recoveries[username]
        return None
    return entry

@app.route("/api/recovery/start", methods=["POST"])
def start_recovery():
    username = (request.json.get("username") or "").strip()
    email = (request.json.get("email") or "").strip().lower()

    if not username or not email:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(username=username).first()
    matched = user is not None and not user.isbot and load_data(user).get("email") == email

    if not matched:
        return jsonify({"has_recovery": True}), 200

    recoveries[username] = {
        "id": user.id,
        "email": email,
        "expires_at": time.time() + CODE_TTL,
        "verified": None,
        "attempts": 0,
        "code": None,
        "sent_at": 0,
    }

    return jsonify({"has_recovery": bool(user.recovery_private_key)}), 200

@app.route("/api/recovery/code", methods=["POST"])
def check_recovery_code():
    username = (request.json.get("username") or "").strip()
    recovery_auth = request.json.get("recovery_auth")

    entry = active(username)
    if entry is None or not recovery_auth:
        return jsonify("Начните сначала"), 403

    user = User.query.filter_by(id=entry["id"]).first()
    if user is None or not user.recovery_auth:
        return jsonify("Код не подошёл"), 403

    if not check_password_hash(user.recovery_auth, recovery_auth):
        entry["attempts"] += 1
        if entry["attempts"] >= MAX_ATTEMPTS:
            del recoveries[username]
            return jsonify("Слишком много попыток"), 403
        return jsonify("Код не подошёл"), 403

    entry["verified"] = "recovery"
    return jsonify({
        "recovery_private_key": user.recovery_private_key,
        "recovery_salt": user.recovery_salt,
        "key_salt": user.key_salt,
    }), 200

@app.route("/api/recovery/email", methods=["POST"])
def send_recovery_email():
    username = (request.json.get("username") or "").strip()

    entry = active(username)
    if entry is None:
        return jsonify("Начните сначала"), 403

    if entry["sent_at"] and time.time() - entry["sent_at"] < RESEND_COOLDOWN:
        wait = int(RESEND_COOLDOWN - (time.time() - entry["sent_at"]))
        return jsonify(f"You can generate a new code in {wait} sec."), 429

    code = new_code()
    entry["code"] = code
    entry["sent_at"] = time.time()
    entry["attempts"] = 0

    if not send_email(entry["email"], "Код для сброса пароля", "login_to.html",
                      code=code, minutes=CODE_TTL // 60, username=username,
                      device=describe_device(request.headers.get("User-Agent")),
                      ip=request.remote_addr):
        return jsonify("Не удалось отправить письмо"), 503

    return jsonify({"expires_in": CODE_TTL}), 200

@app.route("/api/recovery/email_verify", methods=["POST"])
def verify_recovery_email():
    username = (request.json.get("username") or "").strip()
    code = request.json.get("code")

    entry = active(username)
    if entry is None or code is None or entry["code"] is None:
        return jsonify("Начните сначала"), 403

    if not codes_match(entry["code"], code):
        entry["attempts"] += 1
        if entry["attempts"] >= MAX_ATTEMPTS:
            del recoveries[username]
            return jsonify("Слишком много попыток — начните сначала"), 403
        return jsonify("Неверный код"), 403

    entry["verified"] = "email"
    return jsonify("Success"), 200

@app.route("/api/recovery/reset", methods=["POST"])
def reset_password():
    username = (request.json.get("username") or "").strip()
    auth_password = request.json.get("auth_password")
    keys = request.json.get("keys") or {}

    entry = active(username)
    if entry is None or entry["verified"] is None or not auth_password:
        return jsonify("Начните сначала"), 403

    user = User.query.filter_by(id=entry["id"]).first()
    if user is None:
        return jsonify("Not Found"), 404

    wrapped = keys.get("wrapped_private_key")
    salt = keys.get("key_salt")

    if entry["verified"] == "recovery":
        if not wrapped or not salt:
            return jsonify("Bad Request"), 400
        user.wrapped_private_key = wrapped
        user.key_salt = salt
    else:
        public_key = keys.get("public_key")
        if public_key:
            if not wrapped or not salt:
                return jsonify("Bad Request"), 400
            user.public_key = public_key
            user.wrapped_private_key = wrapped
            user.key_salt = salt
            user.recovery_private_key = keys.get("recovery_private_key")
            user.recovery_salt = keys.get("recovery_salt")
            user.recovery_auth = (
                generate_password_hash(keys["recovery_auth"]) if keys.get("recovery_auth") else None
            )
            BranchKey.query.filter_by(user=user.id).delete()

    user.password = generate_password_hash(auth_password)

    data = load_data(user)
    data["auth_v"] = 2
    data["logout_devices_at"] = int(time.time())
    dev_name = describe_device(request.headers.get("User-Agent"))
    not_new_device = False
    id_d = None
    for id, device in (data.get("devices") or {}).items():
        if isinstance(device, dict) and device.get("name") == dev_name and device.get("ip") == request.remote_addr:
            not_new_device = True
            id_d = id
            break

    if not not_new_device:
        id_d = set_device(data, dev_name, request.remote_addr)
        user.data = json.dumps(data)
        db.session.commit()

        send_email(data.get("email"), "Обнаружены подозрительные действия", "danger_actions.html", username=username,
                   actions=f"Вход с нового устройства: {request.remote_addr}\nСмена пароля")

    user.data = json.dumps(data)

    db.session.commit()
    del recoveries[username]

    session.permanent = True
    session["user"] = {"id": user.id, "login_at": time.time() + 1, "device_id": id_d}

    return jsonify({"lost_history": entry["verified"] == "email"}), 200
