from flask import Blueprint, request, session, jsonify
from ext import *
from db import *
import secrets
import time

app = Blueprint("oauth", "oauth")
sessions = {}
active_sessions = {}
possible_data = [
    "user_profile",
    "email",
    "picnics",
    "age_group",
    "join_user_picnics"
]


def _bot_public_info(bot_uid):
    bot_user = User.query.filter_by(id=bot_uid).first()
    if bot_user is None:
        return {
            "id": bot_uid,
            "username": f"bot_{bot_uid}",
            "display_name": f"Bot #{bot_uid}",
            "avatar": None,
        }
    return {
        "id": bot_user.id,
        "username": bot_user.username,
        "display_name": bot_user.display_name or bot_user.username,
        "avatar": bot_user.avatar,
    }


def _remove_active_token(token, owner_uid=None):
    if owner_uid is not None:
        lst = active_sessions.get(owner_uid)
        if lst and token in lst:
            active_sessions[owner_uid] = [t for t in lst if t != token]
        return
    for uid, lst in list(active_sessions.items()):
        if token in lst:
            active_sessions[uid] = [t for t in lst if t != token]


@app.route("/api/oauth/create", methods=["POST"])
def session_create():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"), only_bots=True)
    if not uid:
        return jsonify("Not Authorized"), 400

    bot = Bot.query.filter_by(user=uid).first()
    if bot is None or not load_data(bot).get("is_oauth"):
        return jsonify("OAuth API is not enabled for this bot"), 403

    body = request.get_json(silent=True) or {}
    datas = body.get("datas")
    redirect_url = body.get("redirect_url")
    if not isinstance(datas, list) or len(datas) == 0:
        return jsonify("Bad Request. You need to fill datas"), 400

    normalized_datas = []
    seen_names = set()
    for i, item in enumerate(datas):
        if not isinstance(item, dict) or item.get("name") is None or item.get("is_need") is None:
            return jsonify(f"Bad Request. Datas[{i}] needs name and is_need"), 400
        name = item.get("name")
        if name not in possible_data:
            return jsonify(f"Bad Request. Datas[{i}][name] cannot be {name}. Learn more at apidocs.clody.lol"), 406
        if name not in seen_names:
            seen_names.add(name)
            normalized_datas.append({"name": name, "is_need": bool(item.get("is_need"))})

    token = secrets.token_hex(16)
    sessions[token] = {
        "datas": normalized_datas,
        "status": 0,  # 0 = not answered, 3 = declined, 4 = allowed, 5 = revoked
        "creator": uid,
        "redirect_url": redirect_url if isinstance(redirect_url, str) and redirect_url.strip() else None,
        "created_at": int(time.time()),
    }

    base_url = request.host_url.rstrip("/")
    return jsonify({
        "token": token,
        "url": f"{base_url}/app/oauth/{token}",
    }), 200


@app.route("/api/oauth/check", methods=["POST"])
def oauth_check_session():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"), only_bots=True)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    token = body.get("token")
    if token is None:
        return jsonify("Bad Request. You need to fill token"), 400

    data_s = sessions.get(token)
    if data_s is None:
        return jsonify("Session did not found"), 404
    elif data_s["creator"] != uid:
        return jsonify("Forbidden"), 403

    return jsonify(data_s), 200


@app.route("/api/oauth/delete", methods=["POST"])
def session_delete():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"), only_bots=True)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    token = body.get("token")
    if token is None:
        return jsonify("Bad Request. You need to fill token"), 400

    data_s = sessions.get(token)
    if data_s is None:
        return jsonify("Session did not found"), 404
    elif data_s["creator"] != uid:
        return jsonify("Forbidden"), 403

    _remove_active_token(token, data_s.get("user"))
    sessions.pop(token, None)

    return jsonify("Success"), 200


@app.route("/api/oauth/user_action", methods=["POST"])
def oauth_action():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    token = body.get("token")
    allow = body.get("allow")
    if token is None or allow is None:
        return jsonify("Bad Request"), 400

    data_s = sessions.get(token)
    if data_s is None:
        return jsonify("Session did not found"), 404
    elif data_s["status"] in (3, 5):
        return jsonify("Already decided"), 406

    if not allow:
        if data_s["status"] == 4:
            if data_s.get("user") != uid:
                return jsonify("Forbidden"), 403
            data_s["status"] = 5  # Revoked
            _remove_active_token(token, uid)
        else:
            data_s["status"] = 3  # Not Allowed
    else:
        if data_s["status"] == 4:
            return jsonify("Already decided"), 406
        data_s["status"] = 4
        data_s["user"] = uid
        data_s["approved_at"] = int(time.time())
        if active_sessions.get(uid) is None:
            active_sessions[uid] = []
        if token not in active_sessions[uid]:
            active_sessions[uid].append(token)

    return jsonify("Success"), 200


@app.route("/api/oauth/get_info", methods=["POST"])
def session_get_info():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    token = body.get("token")
    if token is None:
        return jsonify("Bad Request"), 400

    data_s = sessions.get(token)
    if data_s is None:
        return jsonify("Session did not found"), 404

    payload = dict(data_s)
    payload["bot"] = _bot_public_info(data_s["creator"])
    return jsonify(payload), 200


@app.route("/api/oauth/get_active_sessions", methods=["POST"])
def get_active_sessions():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    tokens = list(active_sessions.get(uid, []))
    result = []
    valid_tokens = []
    for token in tokens:
        data_s = sessions.get(token)
        if data_s is None or data_s.get("status") != 4 or data_s.get("user") != uid:
            continue
        valid_tokens.append(token)
        result.append({
            "token": token,
            "creator": data_s["creator"],
            "bot": _bot_public_info(data_s["creator"]),
            "datas": data_s["datas"],
            "status": data_s["status"],
            "created_at": data_s.get("approved_at") or data_s.get("created_at"),
        })
    active_sessions[uid] = valid_tokens
    return jsonify(result), 200


@app.route("/api/oauth/get_data", methods=["POST"])
def get_data():
    buid = check_session(session, header_authorization=request.headers.get("Authorization"), only_bots=True)
    if not buid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    token = body.get("token")
    data = body.get("data")
    if token is None or data is None:
        return jsonify("Bad Request. You need to fill token and data"), 400

    data_s = sessions.get(token)
    if data_s is None:
        return jsonify("Session did not found"), 404
    elif data_s["creator"] != buid:
        return jsonify("Forbidden"), 403
    elif data_s["status"] != 4:
        return jsonify("User hasn't allowed to use this session"), 403

    allowed_names = {d.get("name") for d in (data_s.get("datas") or []) if isinstance(d, dict)}
    if data not in allowed_names:
        return jsonify("User hasn't allowed to use this data"), 403

    uid = data_s.get("user")
    if uid is None:
        for u_id, s in active_sessions.items():
            if token in s:
                uid = u_id
                break

    if uid is None:
        return jsonify("Cannot find this session"), 500

    bot_user = User.query.filter_by(id=buid).first()
    bot_name = (bot_user.display_name or bot_user.username) if bot_user else f"Bot #{buid}"

    if data == "user_profile":
        return jsonify({"uid": uid}), 200
    elif data == "email":
        send_message(
            uid,
            f"Привет!\nСпешим сообщить, что бот **{bot_name}** решил узнать ваш email. Пока сессия активна, вы можете убрать доступ у бота к вашему аккаунту в Настройках>Безопасность",
        )
        user = User.query.filter_by(id=uid).first()
        u_data = load_data(user) if user else {}
        return jsonify({"email": u_data.get("email") or ""}), 200
    elif data == "picnics":
        user = User.query.filter_by(id=uid).first()
        u_data = load_data(user) if user else {}
        return jsonify({"picnics": u_data.get("picnics") or []}), 200
    elif data == "age_group":
        send_message(
            uid,
            f"Привет!\nСпешим сообщить, что бот **{bot_name}** решил узнать вашу возрастную группу. Пока сессия активна, вы можете убрать доступ у бота к вашему аккаунту в Настройках>Безопасность",
        )
        user = User.query.filter_by(id=uid).first()
        u_data = load_data(user) if user else {}
        return jsonify({"age_group": bool(u_data.get("is_adult") or u_data.get("adult"))}), 200
    elif data == "join_user_picnics":
        send_message(
            uid,
            f"Привет!\nСпешим сообщить, что бот **{bot_name}** решил узнать вашу возрастную группу. Пока сессия активна, вы можете убрать доступ у бота к вашему аккаунту в Настройках>Безопасность",
        )

    return jsonify("Bad Request"), 400
