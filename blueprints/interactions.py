import time
import json
from flask import Blueprint, request, session, jsonify
from flask_socketio import emit
from ext import *
from db import *

app = Blueprint("interactions", "interactions")
slash_commands = {}
requests = {}


def _to_int(val):
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


@app.route("/api/interaction/slash_commands/set_list", methods=["POST"])
def set_scs():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"), only_bots=True)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    scs = body.get("slash_commands")
    if not isinstance(scs, list):
        return jsonify("Bad Request. slash_commands must be a list"), 400
    elif len(scs) > 20:
        return jsonify("Bad Request. slash_commands must be less 20. Use bot's app"), 400

    cleaned = []
    for i, sc in enumerate(scs):
        if not isinstance(sc, dict) or not sc.get("name") or sc.get("description") is None:
            return jsonify(f"Bad Request. sc[{i}]: name and description must be filled"), 400
        cleaned.append({
            "name": str(sc["name"]).strip().lstrip("/")[:32],
            "description": str(sc["description"]).strip()[:120],
        })

    slash_commands[int(uid)] = cleaned
    socketio.emit("slash_commands_updated", {"uid": int(uid), "commands": cleaned})
    return jsonify("Success"), 200


@app.route("/api/interaction/slash_commands/get", methods=["POST"])
def get_scs():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    user_id = _to_int(body.get("user_id"))
    if user_id is None:
        return jsonify("Bad Request"), 400

    return jsonify(slash_commands.get(user_id, [])), 200


@socketio.on("on_slash_command")
def on_slash_command(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    if not isinstance(data, dict):
        emit("error", {"cause": "Bad Request"})
        return

    existing = requests.get(uid)
    if existing is not None:
        if existing["created_at"] + 20 > time.time():
            emit("error", {"cause": "You have another request"})
            return
        requests.pop(uid, None)

    name = data.get("name")
    bot_uid = _to_int(data.get("uid"))
    bench_id = _to_int(data.get("bench_id"))
    if not name or bot_uid is None or bench_id is None:
        emit("error", {"cause": "Bad Request"})
        return

    name = str(name).strip().lstrip("/")
    bot_cmds = slash_commands.get(bot_uid)
    if not bot_cmds:
        emit("error", {"cause": "Interaction Error: Not Found"})
        return

    if not any(sc.get("name") == name for sc in bot_cmds):
        emit("error", {"cause": "Interaction Error: Not Found"})
        return

    bench = Branch.query.filter_by(id=bench_id).first()
    if bench is None:
        emit("error", {"cause": "Bench: Not Found"})
        return
    members = bench.members or []
    if uid not in members or bot_uid not in members:
        emit("error", {"cause": "Bench: Forbidden"})
        return

    requests[uid] = {
        "name": name,
        "to": bot_uid,
        "bench_id": bench_id,
        "created_at": int(time.time()),
    }

    socketio.emit(
        "on_slash_command",
        {
            "sender": uid,
            "sc_name": name,
            "bench_id": bench_id,
        },
        to=bot_uid,
    )

    emit("wait_for_bot", {"uid": bot_uid, "bench_id": bench_id, "name": name})


@socketio.on("answer_slash_command")
def answer_slash_command(data):
    uid = check_session(session, header_authorization=request.headers.get("Authorization"), only_bots=True)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    if not isinstance(data, dict):
        emit("error", {"cause": "Bad Request"})
        return

    user_id = _to_int(data.get("uid"))
    inter_data = data.get("interaction_data")
    if not isinstance(inter_data, dict) or user_id is None:
        emit("error", {"cause": "Bad Request"})
        return

    r = requests.get(user_id)
    if r is None:
        emit("error", {"cause": "Request did not found"})
        return
    elif r["to"] != uid:
        emit("error", {"cause": "This request hasn't sent to this bot"})
        return
    elif r["created_at"] + 20 < time.time():
        requests.pop(user_id, None)
        emit("error", {"cause": "Timeout"})
        return

    action_name = inter_data.get("name")
    if not action_name:
        emit("error", {"cause": "Bad Request"})
        return

    if action_name == "open_app":
        json_iface = inter_data.get("json_interface")
        if json_iface is None:
            emit("error", {"cause": "Bad Request"})
            return
        if isinstance(json_iface, str):
            try:
                json_iface = json.loads(json_iface)
            except ValueError:
                emit("error", {"cause": "Invalid json_interface"})
                return

        socketio.emit(
            "open_app",
            {
                "uid": uid,
                "bench": r["bench_id"],
                "interface": json_iface,
            },
            to=user_id,
        )
    elif action_name == "send_message":
        content = inter_data.get("content")
        if content is None:
            emit("error", {"cause": "Bad Request"})
            return

        bench = Branch.query.filter_by(id=r["bench_id"]).first()
        if bench is None:
            requests.pop(user_id, None)
            emit("error", {"cause": "Bench: Not Found"})
            return

        if uid not in bench.members or not User.query.filter_by(id=uid, isbot=True).first():
            emit("error", {"cause": "Forbidden"})
            return
        msg_data = {"inter_cs": r["name"]}
        now = int(time.time())
        message = BMessage(
            content=str(content),
            branch=r["bench_id"],
            created_at=now,
            author=uid,
            data=json.dumps(msg_data),
        )
        db.session.add(message)
        db.session.flush()

        msgs = list(bench.messages or [])
        msgs.append(message.id)
        bench.messages = msgs
        db.session.commit()

        payload = {
            "id": message.id,
            "branch": message.branch,
            "cdn": message.cdn or [],
            "content": message.content,
            "read": message.read or [],
            "data": msg_data,
            "created_at": message.created_at,
            "edited": False,
            "author": message.author,
        }
        for member_id in (bench.members or []):
            socketio.emit("new_bmessage", payload, to=member_id)

        socketio.emit(
            "app_answered",
            {"uid": uid, "bench_id": r["bench_id"]},
            to=user_id,
        )
    else:
        emit("error", {"cause": "Bad Request"})
        return

    requests.pop(user_id, None)
    emit("success")


@socketio.on("inter_app")
def on_inter_app(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    if not isinstance(data, dict):
        emit("error", {"cause": "Bad Request"})
        return

    bot_uid = _to_int(data.get("uid"))
    bench_id = _to_int(data.get("bench_id"))
    if bot_uid is None or bench_id is None:
        emit("error", {"cause": "Bad Request"})
        return

    bench = Branch.query.filter_by(id=bench_id).first()
    if bench is None:
        emit("error", {"cause": "Bench: Not Found"})
        return
    members = bench.members or []
    if uid not in members or bot_uid not in members:
        emit("error", {"cause": "Bench: Forbidden"})
        return

    payload = data.get("payload") if "payload" in data else data.get("data")
    socketio.emit(
        "user_inter_app",
        {"uid": uid, "bench_id": bench_id, "payload": payload},
        to=bot_uid,
    )
    emit("success")


@socketio.on("answer_interaction_app")
def answer_interaction_app(data):
    uid = check_session(session, header_authorization=request.headers.get("Authorization"), only_bots=True)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    if not isinstance(data, dict):
        emit("error", {"cause": "Bad Request"})
        return

    user_id = _to_int(data.get("uid"))
    bench_id = _to_int(data.get("bench_id"))
    r_data = data.get("answer_data")
    if user_id is None or bench_id is None or r_data is None:
        emit("error", {"cause": "Bad Request"})
        return

    bench = Branch.query.filter_by(id=bench_id).first()
    if bench is None:
        emit("error", {"cause": "Bench: Not Found"})
        return
    members = bench.members or []
    if uid not in members or user_id not in members:
        emit("error", {"cause": "Bench: Forbidden"})
        return

    socketio.emit(
        "answered_interaction_app",
        {
            "uid": uid,
            "bench_id": bench_id,
            "data": r_data,
        },
        to=user_id,
    )
    emit("success")
