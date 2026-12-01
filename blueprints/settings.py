import time
import re
from werkzeug.security import generate_password_hash, check_password_hash
from flask import Blueprint, request, session, jsonify
from ext import *
from db import *
import json

app = Blueprint("settings", "settings")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]+$")

@app.route("/api/settings/get")
def get_settings():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    return jsonify({
        "settings": data.get("settings") or {},
        "username": user.username,
        "display_name": user.display_name,
        "avatar": user.avatar,
        "email": data.get("email") or "",
        "last_change_email": data.get("last_change_email") or 0,
        "description": data.get("description") or "",
        "color": data.get("color") or "",
        "thought": data.get("thought") or "",
        "devices": data.get("devices")
    }), 200

DESCRIPTION_MAX = 300
THOUGHT_MAX = 100

def clean_color(value):
    if not value:
        return ""
    value = str(value).strip()
    if re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", value):
        return value
    return None

@app.route("/api/settings/set", methods=["POST"])
def set_settings():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.json or {}
    settings = body.get("settings")
    display_name = body.get("display_name")

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    if settings is not None:
        data["settings"] = settings

    if "description" in body:
        text = (body.get("description") or "").strip()
        if len(text) > DESCRIPTION_MAX:
            return jsonify("Too Long"), 400
        data["description"] = text
    if "thought" in body:
        text = (body.get("thought") or "").strip()
        if len(text) > THOUGHT_MAX:
            return jsonify("Too Long"), 400
        data["thought"] = text
    if "color" in body:
        color = clean_color(body.get("color"))
        if color is None:
            return jsonify("Bad Color"), 400
        data["color"] = color

    user.data = json.dumps(data)

    if display_name:
        user.display_name = display_name

    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/settings/set_email", methods=["POST"])
@app.route("/app/settings/set_email", methods=["POST"])
def change_email():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.json or {}
    email = (body.get("new_email") or "").strip().lower()
    password = body.get("password")
    if not password or not email or not EMAIL_RE.match(email) or len(email) > 254:
        return jsonify("Incorrect email"), 400

    user = User.query.filter_by(id=uid).first()
    if not check_password_hash(user.password, password):
        return jsonify("Incorrect password"), 403

    data = load_data(user)
    old_email = (data.get("email") or "").strip().lower()
    if email == old_email:
        return jsonify("Enter a new email"), 400

    if time.time() - data.get("last_change_email", 0) < 60 * 60 * 24 * 30:
        return jsonify("Email can be changed once month"), 403

    for other in User.query.all():
        if other.id != user.id and (load_data(other).get("email") or "").strip().lower() == email:
            return jsonify("This email has been already used"), 403

    if data.get("email"):
        send_email(
            data.get("email"),
            "Обнаружены подозрительные действия",
            "danger_actions.html",
            username=user.username,
            actions=f"Изменена почта на {email}",
        )

    data["last_email"] = data.get("email")
    data["email"] = email
    data["last_change_email"] = int(time.time())
    user.data = json.dumps(data)
    db.session.commit()

    return jsonify("Success"), 200



@app.route("/api/settings/logout_all_devices", methods=["POST"])
def logout_devices():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()

    data = load_data(user)
    data["logout_devices_at"] = int(time.time())
    data["devices"] = {}
    user.data = json.dumps(data)

    db.session.commit()

    socketio.emit("logout", to=uid)

    send_email(data.get("email"), "Обнаружены подозрительные действия", "danger_actions.html", username=user.username,
               actions=f"Выход из всех устройств(включая устройство, которое выполнило это действие)")

    return jsonify("Success"), 200

@app.route("/api/logout", methods=["POST"])
def logout():
    session["user"] = None

    return jsonify("Success"), 200
