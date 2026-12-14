import time

from flask import Blueprint, request, session, jsonify
from ext import *
from db import *
import json
from dotenv import load_dotenv
import os
from didit import Didit

load_dotenv()

app = Blueprint("verification", "verification")
client = Didit(api_key=os.getenv("DIDIT_KEY"))
verifications = {}


def _create_didit_session(uid):
    s = client.sessions.create(
        workflow_id="1314c2a4-0f0d-45e7-a33c-893c6d2bbf4d",
        vendor_data=str(uid),
        callback="https://clody.lol/api/age_verification",
    )
    verifications[s.session_id] = uid
    return s.url, s.session_id


@app.route("/api/age_verification")
def check():
    sid = request.args.get("verificationSessionId")
    if not sid:
        return "Error", 400

    expected_uid = verifications.get(sid)
    if expected_uid is None:
        return "Not Found", 404

    try:
        decision = client.sessions.retrieve_decision(sid)
    except Exception:
        return "Verification check failed", 502

    raw_uid = getattr(decision, "vendor_data", None)
    try:
        uid = int(raw_uid) if raw_uid is not None else expected_uid
    except (TypeError, ValueError):
        uid = expected_uid

    user = User.query.filter_by(id=uid).first()
    if user is None:
        return "User cannot be found", 404

    data = load_data(user)

    status = getattr(decision, "status", None)
    if status == "Declined":
        verifications.pop(sid, None)
        try:
            client.sessions.delete(sid)
        except Exception:
            pass
        send_message(
            uid,
            "Привет!\nК сожалению, вы не подтвердили, что вам больше 18. Следующая попытка верификации возраста будет через 1 день",
        )

        socketio.emit("error_verification", to=uid)
        return "Your verification is declined", 403
    if status != "Approved":
        return "Verification is not approved yet", 403

    data["is_adult"] = True
    user.data = json.dumps(data)
    db.session.commit()

    verifications.pop(sid, None)

    try:
        client.sessions.delete(sid)
    except Exception:
        pass

    send_message(
        uid,
        "Привет!\nТеперь вы находитесь в группе Взрослые. Вы можете заходить в пикники, доступ к которым разрешён для лиц старше 18 лет\n\nРекомендуем зайти в Настройки>Общение>Возраст, чтобы настроить доступ к деликатному контенту",
    )
    socketio.emit("changed_age_group", to=uid)

    return "You can close this page", 200


@app.route("/api/verification/create", methods=["POST"])
def create_verification_route():
    uid = check_session(session, allow_bots=False, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None:
        return jsonify("Not Found"), 404

    data = load_data(user)
    if data.get("is_adult") or data.get("adult"):
        return jsonify("You are an adult"), 403

    if (data.get("nv") or 0) > time.time():
        return jsonify("Следующая попытка верификации будет доступна через день"), 429

    try:
        url, _sid = _create_didit_session(uid)
    except Exception as err:
        return jsonify(str(err) or "Failed to create verification session"), 502

    data["nv"] = int(time.time()) + 86400
    user.data = json.dumps(data)
    db.session.commit()

    return jsonify({"url": url}), 200
