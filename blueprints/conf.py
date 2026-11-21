from flask import Blueprint, request, session, jsonify, redirect
from ext import check_session, load_data, socketio
from db import *
from ratelimit import limit_event
from voice_token import make_token
from flask_socketio import emit, join_room, leave_room, close_room
import random
import requests
import os

app = Blueprint("conf", "conf")

confs = {}
sid_to_conf = {}
user_sids = {}


def _server_url(server, path):
    is_local = server.startswith("localhost") or server.startswith("127.0.0.1") or ":" in server
    scheme = "http" if is_local else "https"
    return f"{scheme}://{server}{path}"


def _secret_key():
    return os.getenv("VOICE_TOKEN_SECRET") or os.getenv("SECRET_KEY") or ""


def set_list_to_server(server, data, id):
    if not server:
        return
    try:
        requests.post(
            _server_url(server, "/conf"),
            json={"key": _secret_key(), "id": id, "data": data},
            timeout=2,
        )
    except Exception:
        pass


def set_key_to_screen_share(server, id, key):
    if not server:
        return
    try:
        requests.post(
            _server_url(server, "/conf/set_key_ss"),
            json={"key": _secret_key(), "id": id, "key_ss": key},
            timeout=2,
        )
    except Exception:
        pass


def _conf_payload(cid):
    c = confs.get(cid)
    if c is None:
        return None
    return {"id": cid, **c}


def _emit_update(cid):
    payload = _conf_payload(cid)
    if payload is not None:
        socketio.emit("update", payload, to=cid, namespace="/confs")


def _parse_id(raw):
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _remove_user_from_conf(cid, uid, sid=None):
    c = confs.get(cid)
    if c is None:
        return
    if uid in c["members"]:
        c["members"].remove(uid)
    if uid in c["speakers"]:
        c["speakers"].remove(uid)
    if uid in c["speakers_mic_off"]:
        c["speakers_mic_off"].remove(uid)
    if uid in c["hands"]:
        c["hands"].remove(uid)
    if c["screen_share"] == uid:
        c["screen_share"] = None

    if sid is not None:
        sid_to_conf.pop(sid, None)
        if user_sids.get((cid, uid)) == sid:
            user_sids.pop((cid, uid), None)
        leave_room(cid, sid=sid, namespace="/confs")

    if not c["members"]:
        server = c["server"]
        confs.pop(cid, None)
        set_list_to_server(server, None, cid)
    else:
        set_list_to_server(c["server"], c, cid)
        _emit_update(cid)


@socketio.on("start_conf", namespace="/confs")
@limit_event(10, burst=3)
def start_conf(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    settings = (data or {}).get("settings")
    if not isinstance(settings, dict):
        emit("error", {"cause": "Bad Request"})
        return

    name = (settings.get("name") or "").strip()
    description = (settings.get("description") or "").strip()
    server = settings.get("server")
    is_meeting = bool(settings.get("is_meeting"))
    raw_admins = settings.get("admins") or []
    admins = list(dict.fromkeys([uid] + [int(a) for a in raw_admins if isinstance(a, int) or (isinstance(a, str) and a.isdigit())]))

    if not name or not server:
        emit("error", {"cause": "Bad Request"})
        return

    for existing_cid, existing in list(confs.items()):
        if uid in existing["members"]:
            old_sid = user_sids.get((existing_cid, uid))
            _remove_user_from_conf(existing_cid, uid, old_sid)

    cid = random.randint(10000, 99999)
    while cid in confs:
        cid = random.randint(10000, 99999)

    confs[cid] = {
        "name": name[:60],
        "description": description[:300],
        "admins": admins,
        "creator": uid,
        "members": [uid],
        "speakers": [uid],
        "speakers_mic_off": [],
        "hands": [],
        "screen_share": None,
        "bans": [],
        "is_meeting": is_meeting,
        "server": server,
    }

    sid_to_conf[request.sid] = (uid, cid)
    user_sids[(cid, uid)] = request.sid
    join_room(cid, sid=request.sid, namespace="/confs")
    set_list_to_server(server, confs[cid], cid)

    emit("created_conf", _conf_payload(cid))
    _emit_update(cid)


@socketio.on("join", namespace="/confs")
def join(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    if cid is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid in c["bans"]:
        emit("error", {"cause": "You was banned by admins"})
        return

    for existing_cid, existing in confs.items():
        if existing_cid != cid and uid in existing["members"]:
            emit("error", {"cause": "You are at another conf"})
            return

    if uid not in c["members"]:
        c["members"].append(uid)
    if c["is_meeting"] and uid not in c["speakers"]:
        c["speakers"].append(uid)

    sid_to_conf[request.sid] = (uid, cid)
    user_sids[(cid, uid)] = request.sid
    join_room(cid, sid=request.sid, namespace="/confs")
    set_list_to_server(c["server"], c, cid)

    emit("joined", _conf_payload(cid))
    _emit_update(cid)


@socketio.on("leave", namespace="/confs")
def leave(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    if cid is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid not in c["members"]:
        emit("error", {"cause": "You've already left"})
        return

    _remove_user_from_conf(cid, uid, request.sid)
    emit("left", {"id": cid})


@socketio.on("disconnect", namespace="/confs")
def on_disconnect():
    info = sid_to_conf.pop(request.sid, None)
    if info is None:
        return
    uid, cid = info
    _remove_user_from_conf(cid, uid, request.sid)


@socketio.on("mic_toggle", namespace="/confs")
def mic_toggle(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    off = (data or {}).get("off")
    if cid is None or off is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None or uid not in c["members"] or uid not in c["speakers"]:
        return

    if off:
        if uid not in c["speakers_mic_off"]:
            c["speakers_mic_off"].append(uid)
    else:
        if uid in c["speakers_mic_off"]:
            c["speakers_mic_off"].remove(uid)

    set_list_to_server(c["server"], c, cid)
    _emit_update(cid)


@socketio.on("hand_status", namespace="/confs")
def hand_set(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    hand_status = (data or {}).get("hand_status")
    if cid is None or hand_status is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid not in c["members"]:
        emit("error", {"cause": "You haven't joined"})
        return
    if uid in c["speakers"]:
        emit("error", {"cause": "You are already at the stage"})
        return
    if c["is_meeting"]:
        emit("error", {"cause": "That's meeting"})
        return

    if hand_status:
        if uid not in c["hands"]:
            c["hands"].append(uid)
    else:
        if uid in c["hands"]:
            c["hands"].remove(uid)

    set_list_to_server(c["server"], c, cid)
    _emit_update(cid)


@socketio.on("on_stage", namespace="/confs")
def on_stage_status(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    on_stage = (data or {}).get("on_stage")
    if cid is None or on_stage is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid not in c["members"]:
        emit("error", {"cause": "You haven't joined"})
        return
    if c["is_meeting"]:
        emit("error", {"cause": "That's meeting"})
        return

    if on_stage:
        if uid not in c["admins"]:
            emit("error", {"cause": "You aren't admin"})
            return
        if uid not in c["speakers"]:
            c["speakers"].append(uid)
        if uid in c["hands"]:
            c["hands"].remove(uid)
    else:
        if uid in c["speakers"]:
            c["speakers"].remove(uid)
        if uid in c["speakers_mic_off"]:
            c["speakers_mic_off"].remove(uid)
        if c["screen_share"] == uid:
            c["screen_share"] = None

    set_list_to_server(c["server"], c, cid)
    _emit_update(cid)


@socketio.on("another_on_stage", namespace="/confs")
def another_on_stage(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    user_id = _parse_id((data or {}).get("user_id"))
    on_stage = (data or {}).get("on_stage")
    if cid is None or on_stage is None or user_id is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid not in c["members"]:
        emit("error", {"cause": "You haven't joined"})
        return
    if c["is_meeting"]:
        emit("error", {"cause": "That's meeting"})
        return
    if uid not in c["admins"]:
        emit("error", {"cause": "You aren't admin"})
        return
    if user_id not in c["members"]:
        emit("error", {"cause": "User not in conf"})
        return

    if on_stage:
        if user_id not in c["hands"] and user_id not in c["admins"]:
            emit("error", {"cause": "User didn't raise hand"})
            return
        if user_id not in c["speakers"]:
            c["speakers"].append(user_id)
        if user_id in c["hands"]:
            c["hands"].remove(user_id)
    else:
        if user_id in c["speakers"]:
            c["speakers"].remove(user_id)
        if user_id in c["speakers_mic_off"]:
            c["speakers_mic_off"].remove(user_id)
        if c["screen_share"] == user_id:
            c["screen_share"] = None

    set_list_to_server(c["server"], c, cid)
    _emit_update(cid)


@socketio.on("ban", namespace="/confs")
def ban(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    user_id = _parse_id((data or {}).get("user_id"))
    if cid is None or user_id is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid not in c["members"]:
        emit("error", {"cause": "You haven't joined"})
        return
    if uid not in c["admins"]:
        emit("error", {"cause": "You aren't admin"})
        return
    if user_id == c["creator"]:
        emit("error", {"cause": "Can't ban creator"})
        return
    if user_id in c["bans"]:
        emit("error", {"cause": "User has been already banned"})
        return

    if user_id in c["speakers"]:
        c["speakers"].remove(user_id)
    if user_id in c["speakers_mic_off"]:
        c["speakers_mic_off"].remove(user_id)
    if user_id in c["hands"]:
        c["hands"].remove(user_id)
    if c["screen_share"] == user_id:
        c["screen_share"] = None
    if user_id in c["members"]:
        c["members"].remove(user_id)

    c["bans"].append(user_id)
    target_sid = user_sids.pop((cid, user_id), None)
    if target_sid is not None:
        sid_to_conf.pop(target_sid, None)
        socketio.emit("banned_from_conf", {"id": cid}, to=target_sid, namespace="/confs")
        leave_room(cid, sid=target_sid, namespace="/confs")

    set_list_to_server(c["server"], c, cid)
    _emit_update(cid)


@socketio.on("screen_share", namespace="/confs")
def screen_share(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    sharing = (data or {}).get("sharing")
    if sharing is None:
        sharing = (data or {}).get("mic")
    if cid is None or sharing is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid not in c["members"]:
        emit("error", {"cause": "You haven't joined"})
        return
    if uid not in c["speakers"]:
        emit("error", {"cause": "You aren't at the stage"})
        return

    if sharing:
        if c["screen_share"] is not None and c["screen_share"] != uid:
            emit("error", {"cause": "Someone is sharing its screen"})
            return
        c["screen_share"] = uid
    else:
        if c["screen_share"] != uid:
            emit("error", {"cause": "You aren't sharing your screen"})
            return
        c["screen_share"] = None

    set_list_to_server(c["server"], c, cid)
    _emit_update(cid)

@socketio.on("end_conf", namespace="/confs")
def end_conf(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        emit("error", {"cause": "Not Authorized"})
        return

    cid = _parse_id((data or {}).get("id"))
    if cid is None:
        emit("error", {"cause": "Bad Request"})
        return

    c = confs.get(cid)
    if c is None:
        emit("error", {"cause": "That conf doesn't exist"})
        return
    if uid not in c["members"]:
        emit("error", {"cause": "You haven't joined"})
        return
    if uid != c["creator"]:
        emit("error", {"cause": "Must be creator"})
        return

    members = list(c["members"])
    server = c["server"]
    confs.pop(cid, None)
    for m in members:
        s = user_sids.pop((cid, m), None)
        if s is not None:
            sid_to_conf.pop(s, None)
    socketio.emit("ended", {"id": cid}, to=cid, namespace="/confs")
    close_room(cid, namespace="/confs")
    set_list_to_server(server, None, cid)

@app.route("/api/conf/get", methods=["POST"])
def get_conf():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    cid = _parse_id((request.json or {}).get("id"))
    if cid is None:
        return jsonify("Bad Request"), 400
    if confs.get(cid) is None:
        return jsonify("Not Found"), 404

    return jsonify(_conf_payload(cid)), 200


@app.route("/api/conf/token", methods=["POST"])
def get_conf_token():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    cid = _parse_id((request.json or {}).get("id"))
    if cid is None:
        return jsonify("Bad Request"), 400

    c = confs.get(cid)
    if c is None:
        return jsonify("Not Found"), 404
    if uid in c["bans"] or uid not in c["members"]:
        return jsonify("Forbidden"), 403

    return jsonify({"token": make_token(uid, f"conf:{cid}")}), 200


@app.route("/confs/<id>", methods=["GET"])
def to_conf(id):
    cid = _parse_id(id)
    if not request.headers.get("CLIENT", False):
        return redirect(f"/app/invite_conf/{id}")
    if cid is None or confs.get(cid) is None:
        return jsonify("Not Found"), 404
    return jsonify(_conf_payload(cid)), 200
