import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
import json
import time
import push

app = Blueprint("pmessages", "pmessages")

def message_data(message):
    if not message.data:
        return {}
    try:
        return json.loads(message.data)
    except (TypeError, ValueError):
        return {}

def message_summary(message, viewer_id=None, viewer_is_admin=False):
    return {
        "id": message.id,
        "picnic": message.picnic,
        "author": message.author if viewer_is_admin else None,
        "content": message.content,
        "cdn": message.cdn or [],
        "edited": message.edited,
        "created_at": message.created_at,
        "views": len(message.read or []),
        "read_by_me": viewer_id is not None and viewer_id in (message.read or []),
        "data": message_data(message),
    }

def is_admin_of(picnic, uid):
    return uid in (picnic.admins or [])

def broadcast(picnic, event, message):
    admins = picnic.admins or []
    push_body = (message.content or "").strip() or ("Вложение" if (message.cdn or []) else "Новый пост")
    for member_id in (picnic.members or []):
        socketio.emit(event, message_summary(message, viewer_is_admin=member_id in admins), to=member_id)

        if event == "new_pmessage" and member_id != message.author:
            push.send_push(member_id, f"{picnic.name}", push_body, False, picnic.id, picnic.avatar)

@app.route("/api/pm/list", methods=["POST"])
def list_pm():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    picnic = request.json.get("picnic")
    before_id = request.json.get("before_id")
    limit = min(int(request.json.get("limit") or 30), 100)
    if picnic is None:
        return jsonify("Bad Request"), 400

    picnic_row = Picnic.query.filter_by(id=picnic).first()
    if picnic_row is None:
        return jsonify("Not Found"), 404

    query = PMessage.query.filter_by(picnic=picnic)
    if before_id is not None:
        query = query.filter(PMessage.id < before_id)

    rows = query.order_by(PMessage.id.desc()).limit(limit + 1).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    rows.reverse()

    viewer_is_admin = is_admin_of(picnic_row, uid)
    return jsonify({
        "messages": [message_summary(m, uid, viewer_is_admin) for m in rows],
        "has_more": has_more,
    }), 200

@app.route("/api/pm/get", methods=["POST"])
def get_pm():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    picnic = Picnic.query.filter_by(id=message.picnic).first()
    if picnic is None:
        return jsonify("Not Found"), 404

    user = User.query.filter_by(id=uid).first()
    data_u = load_data(user)
    data = json.loads(picnic.data)

    if data.get("is_adult", False):
        if not data_u.get("is_adult", False):
            return jsonify("You must be at group Adults before join to picnic"), 403

    return jsonify(message_summary(message, uid, is_admin_of(picnic, uid))), 200

@app.route("/api/pm/get_author", methods=["POST"])
def get_author():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    picnic = Picnic.query.filter_by(id=message.picnic).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403

    return jsonify(message.author), 200

@app.route("/api/pm/create", methods=["POST"])
def create_pm():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    picnic_id = request.json.get("picnic")
    content = request.json.get("content")
    cdn = request.json.get("cdn") or []

    if picnic_id is None or content is None or len(cdn) > 10 or len(content) > 5000:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=picnic_id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403

    message = PMessage(
        content=content,
        picnic=picnic.id,
        cdn=cdn,
        read=[],
        created_at=int(time.time()),
        author=uid,
    )

    db.session.add(message)
    db.session.commit()

    picnic.messages = (picnic.messages or []) + [message.id]
    db.session.commit()

    broadcast(picnic, "new_pmessage", message)

    return jsonify(message_summary(message, uid, True)), 200

@app.route("/api/pm/edit", methods=["POST"])
def edit_pm():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    content = request.json.get("content")

    if id is None or content is None or len(content) > 5000:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    picnic = Picnic.query.filter_by(id=message.picnic).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403

    message.content = content
    message.edited = True
    db.session.commit()

    broadcast(picnic, "update_pmessage", message)

    return jsonify(message_summary(message, uid, True)), 200

@app.route("/api/pm/mark_read", methods=["POST"])
def mark_read():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    if uid not in (message.read or []):
        message.read = (message.read or []) + [uid]
        db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/pm/pin_message", methods=["POST"])
def pin_message():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    pin = request.json.get("pin")
    if id is None or pin is None:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    picnic = Picnic.query.filter_by(id=message.picnic).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403

    data = json.loads(picnic.data)
    data["pinned"] = message.id if pin else None

    picnic.data = json.dumps(data)
    db.session.commit()

    from blueprints.picnics import picnic_summary
    for member_id in (picnic.members or []):
        socketio.emit("update_picnic", picnic_summary(picnic, member_id), to=member_id)

    return jsonify("Success"), 200

@app.route("/api/pm/i_read", methods=["POST"])
def i_read():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    return jsonify(uid in (message.read or [])), 200

@app.route("/api/pm/delete", methods=["POST"])
def delete_pm():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    picnic = Picnic.query.filter_by(id=message.picnic).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []) and uid != message.author:
        return jsonify("Forbidden"), 403

    message_id = message.id
    picnic_id = message.picnic

    db.session.delete(message)
    Comment.query.filter_by(message=message_id).delete()
    picnic.messages = [m for m in (picnic.messages or []) if m != message_id]
    db.session.commit()

    for member_id in (picnic.members or []):
        socketio.emit("delete_pmessage", {"id": message_id, "picnic_id": picnic_id}, to=member_id)

    return jsonify("Success"), 200
