import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
import json
import time
from flask_socketio import join_room, emit
import push

app = Blueprint("bmessages", "bmessages")

def message_data(message):
    if not message.data:
        return {}
    try:
        return json.loads(message.data)
    except (TypeError, ValueError):
        return {}

def message_summary(message, viewer_is_bot=False):
    mdata = message_data(message)
    content = message.content
    if viewer_is_bot and isinstance(content, str) and content:
        enc_meta = mdata.get("enc")
        if isinstance(enc_meta, dict) and enc_meta.get("epoch"):
            try:
                plain = decrypt_branch_message(message.branch, enc_meta.get("epoch"), content)
                if plain is not None:
                    content = plain
                    mdata = {k: v for k, v in mdata.items() if k != "enc"}
            except Exception:
                pass
    return {
        "id": message.id,
        "branch": message.branch,
        "author": message.author,
        "content": content,
        "cdn": message.cdn,
        "edited": message.edited,
        "created_at": message.created_at,
        "read": message.read,
        "data": mdata,
    }

def user_branches(uid):
    user = User.query.filter_by(id=uid).first()
    return load_data(user).get("branches") or []

@app.route("/api/bm/list", methods=["POST"])
def list_messages():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    branch = request.json.get("branch")
    before_id = request.json.get("before_id")
    limit = min(int(request.json.get("limit") or 30), 100)
    user = User.query.filter_by(id=uid).first()

    if branch is None:
        return jsonify("Bad Request"), 400

    if branch not in user_branches(uid) and not user.isadmin:
        return jsonify("Forbidden"), 403

    query = BMessage.query.filter_by(branch=branch)
    if before_id is not None:
        query = query.filter(BMessage.id < before_id)

    rows = query.order_by(BMessage.id.desc()).limit(limit + 1).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    rows.reverse()

    return jsonify({
        "messages": [message_summary(m, viewer_is_bot=bool(user and user.isbot)) for m in rows],
        "has_more": has_more,
    }), 200

@app.route("/api/bm/get", methods=["POST"])
def get_message():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")

    if id is None:
        return jsonify("Bad Request"), 400

    message = BMessage.query.filter_by(id=id).first()
    user = User.query.filter_by(id=uid).first()

    if message is None:
        return jsonify("Not Found"), 404

    if message.branch not in user_branches(uid) and not user.isadmin:
        return jsonify("Forbidden"), 403

    branch = Branch.query.filter_by(id=message.branch).first()
    if branch is not None and branch.picnic is not None:
        picnic = Picnic.query.filter_by(id=branch.picnic).first()
        data_u = load_data(user)
        data = json.loads(picnic.data)

        if data.get("is_adult", False):
            if not data_u.get("is_adult", False):
                return jsonify("You must be at group Adults before join to picnic"), 403

    return jsonify(message_summary(message, viewer_is_bot=bool(user and user.isbot))), 200

@app.route("/api/bm/create", methods=["POST"])
def create_message():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    branch = request.json.get("branch")
    content = request.json.get("content")
    cdn = request.json.get("cdn") or []
    answer_to = request.json.get("answer_to")
    enc = request.json.get("enc")

    limit = 12000 if enc else 5000

    if branch is None or content is None or len(cdn) > 10 or len(content) > limit:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()

    if branch not in user_branches(uid):
        return jsonify("Forbidden"), 403

    if answer_to is not None:
        answered = BMessage.query.filter_by(id=answer_to).first()
        if answered is None or answered.branch != branch:
            return jsonify("Not Found"), 404

    data = {
        "answer_to": answer_to
    }

    if isinstance(enc, dict) and isinstance(enc.get("epoch"), int):
        data["enc"] = {"v": 1, "epoch": enc["epoch"]}

    branch_row = Branch.query.filter_by(id=branch).first()

    if branch_row.owner == 0:
        return jsonify("Forbidden"), 403

    plain_content = content
    client_encrypted = isinstance(enc, dict) and isinstance(enc.get("epoch"), int)

    if branch_row.picnic is not None:
        picnic = Picnic.query.filter_by(id=branch_row.picnic).first()
        if picnic is not None:
            picnic_data = json.loads(picnic.data)
            muted_map = picnic_data.get("muted") or {}
            muted_until = muted_map.get(str(uid))
            if muted_until is None:
                muted_until = muted_map.get(uid)
            if (muted_until or 0) > time.time():
                return jsonify("You are muted"), 403
    elif isinstance(content, str) and content and "enc" not in data:
        content, epoch = encrypt_branch_message(branch_row, content)
        data["enc"] = {"v": 1, "epoch": epoch}

    message = BMessage(content=content, branch=branch, cdn=cdn, created_at=int(time.time()), author=user.id, data=json.dumps(data))

    db.session.add(message)
    db.session.commit()

    if branch_row.picnic is None and content:
        spawn_check_message(message.id)

    push_title = f"{branch_row.name}, {user.display_name}" if branch_row.name else user.display_name
    if client_encrypted:
        push_body = "Вложение" if (cdn and not plain_content) else "Новое сообщение"
    else:
        push_body = plain_content or ("Вложение" if cdn else "")

    bot_members = {
        m.id
        for m in User.query.filter(User.id.in_(branch_row.members or []), User.isbot == True).all()
    }
    plain_summary = message_summary(message, viewer_is_bot=True) if bot_members else None
    enc_summary = message_summary(message)

    for member_id in (branch_row.members or []):
        payload = plain_summary if member_id in bot_members else enc_summary
        socketio.emit("new_bmessage", payload, to=member_id)
        if member_id != user.id:
            push.send_push(member_id, push_title, push_body, True, branch, user.avatar)

    return jsonify(message_summary(message, viewer_is_bot=bool(user and user.isbot))), 200

@app.route("/api/bm/mark_read", methods=["POST"])
def mark_read():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    message = BMessage.query.filter_by(id=id).first()
    user = User.query.filter_by(id=uid).first()

    if message is None:
        return jsonify("Not Found"), 404
    elif message.branch not in (load_data(user).get("branches") or []):
        return jsonify("Forbidden"), 403

    if user.id not in (message.read or []):
        message.read = (message.read or []) + [user.id]
        db.session.commit()

        branch = Branch.query.filter_by(id=message.branch).first()
        for member_id in (branch.members or []):
            socketio.emit("update_bmessage", message_summary(message), to=member_id)

    return jsonify("Success"), 200

@app.route("/api/bm/edit", methods=["POST"])
def edit_message():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    new_content = request.json.get("new_content")
    enc = request.json.get("enc")

    limit = 12000 if enc else 5000

    if id is None or new_content is None or len(new_content) > limit:
        return jsonify("Bad Request"), 400

    message = BMessage.query.filter_by(id=id).first()

    if message is None:
        return jsonify("Not Found"), 404
    elif message.author != uid:
        return jsonify("Forbidden"), 403

    branch = Branch.query.filter_by(id=message.branch).first()
    data = message_data(message)
    if branch is not None and branch.picnic is None and branch.owner != 0 and isinstance(new_content, str) and new_content and not (isinstance(enc, dict) and isinstance(enc.get("epoch"), int)):
        new_content, epoch = encrypt_branch_message(branch, new_content)
        data["enc"] = {"v": 1, "epoch": epoch}
    elif isinstance(enc, dict) and isinstance(enc.get("epoch"), int):
        data["enc"] = {"v": 1, "epoch": enc["epoch"]}
    else:
        data.pop("enc", None)

    message.content = new_content
    message.edited = True
    message.data = json.dumps(data)

    db.session.commit()

    if branch is not None and branch.picnic is None and new_content:
        spawn_check_message(message.id)

    bot_members = {
        m.id
        for m in User.query.filter(User.id.in_(branch.members or []), User.isbot == True).all()
    }
    plain_summary = message_summary(message, viewer_is_bot=True) if bot_members else None
    enc_summary = message_summary(message)

    for member_id in (branch.members or []):
        payload = plain_summary if member_id in bot_members else enc_summary
        socketio.emit("update_bmessage", payload, to=member_id)

    author_user = User.query.filter_by(id=uid).first()
    return jsonify(message_summary(message, viewer_is_bot=bool(author_user and author_user.isbot))), 200

@app.route("/api/bm/delete", methods=["POST"])
def delete_message():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")

    if id is None:
        return jsonify("Bad Request"), 400

    message = BMessage.query.filter_by(id=id).first()

    branch = Branch.query.filter_by(id=message.branch).first()
    message_id = message.id
    branch_id = message.branch

    if message is None:
        return jsonify("Not Found"), 404

    if branch.picnic is None:
        if message.author != uid:
            return jsonify("Forbidden"), 403
    else:
        picnic = Picnic.query.filter_by(id=branch.picnic).first()

        if message.author != uid or uid not in picnic.admins:
            return jsonify("Forbidden"), 403

    db.session.delete(message)
    db.session.commit()

    for member_id in (branch.members or []):
        socketio.emit("delete_bmessage", {"id": message_id, "branch_id": branch_id}, to=member_id)

    return jsonify("Success"), 200

browsing = {}
bench_peers = {}

def _user_settings(uid):
    user = User.query.filter_by(id=uid).first()
    if user is None:
        return {}
    return load_data(user).get("settings", {}) or {}

def visible_browsers(branch_id):
    out = []
    for uid in dict.fromkeys(browsing.get(branch_id, [])):
        if _user_settings(uid).get("ForbidNotifyAboutBrowsing", False):
            continue
        out.append(uid)
    return out

def _emit_browsing_state(branch_id):
    emit(
        "browsing_state",
        {"branch": branch_id, "users": visible_browsers(branch_id)},
        namespace="/benches",
        to=branch_id,
    )

@socketio.on("connect", namespace="/benches")
def bench_connect(auth):
    uid = check_session(session, allow_bots=False)
    if not uid:
        raise ConnectionRefusedError("Bad Request")

    branch_id = (auth or {}).get("id")
    if branch_id is None:
        raise ConnectionRefusedError("Bad Request")

    branch = Branch.query.filter_by(id=branch_id).first()
    if branch is None:
        raise ConnectionRefusedError("Not Found")
    elif uid not in (branch.members or []):
        raise ConnectionRefusedError("Forbidden")

    browsing.setdefault(branch_id, []).append(uid)
    bench_peers[request.sid] = (uid, branch_id)

    join_room(branch_id, namespace="/benches")
    _emit_browsing_state(branch_id)

@socketio.on("writing", namespace="/benches")
def bench_writing(data):
    uid = check_session(session, allow_bots=False)
    if not uid:
        return

    branch_id = data.get("id")
    iswriting = bool(data.get("iswriting"))
    ispaused = bool(data.get("ispaused"))
    if branch_id is None:
        return

    branch = Branch.query.filter_by(id=branch_id).first()
    if branch is None or uid not in (branch.members or []):
        return

    settings = _user_settings(uid)
    if iswriting and settings.get("ForbidNotifyAboutWriting", False):
        return
    if ispaused and settings.get("ForbidNotifyAboutPausing", False):
        ispaused = False

    emit(
        "writing",
        {"uid": uid, "iswriting": iswriting, "ispaused": ispaused},
        namespace="/benches",
        to=branch_id,
        include_self=False,
    )

@socketio.on("disconnect", namespace="/benches")
def bench_disconnect(reason=None):
    peer = bench_peers.pop(request.sid, None)
    if not peer:
        return

    uid, branch_id = peer
    lst = browsing.get(branch_id)
    if lst and uid in lst:
        lst.remove(uid)

    _emit_browsing_state(branch_id)
    emit(
        "writing",
        {"uid": uid, "iswriting": False, "ispaused": False},
        namespace="/benches",
        to=branch_id,
    )

