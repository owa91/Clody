import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
import json
import time

app = Blueprint("bmessages", "bmessages")

def message_data(message):
    if not message.data:
        return {}
    try:
        return json.loads(message.data)
    except (TypeError, ValueError):
        return {}

def message_summary(message):
    return {
        "id": message.id,
        "branch": message.branch,
        "author": message.author,
        "content": message.content,
        "cdn": message.cdn,
        "edited": message.edited,
        "created_at": message.created_at,
        "read": message.read,
        "data": message_data(message),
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
        "messages": [message_summary(m) for m in rows],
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

    return jsonify(message_summary(message)), 200

@app.route("/api/bm/create", methods=["POST"])
def create_message():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    branch = request.json.get("branch")
    content = request.json.get("content")
    cdn = request.json.get("cdn") or []
    answer_to = request.json.get("answer_to")

    if branch is None or content is None or len(cdn) > 10 or len(content) > 5000:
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

    branch_row = Branch.query.filter_by(id=branch).first()

    if branch_row.owner == 0:
        return jsonify("Forbidden"), 403

    message = BMessage(content=content, branch=branch, cdn=cdn, created_at=int(time.time()), author=user.id, data=json.dumps(data))

    db.session.add(message)
    db.session.commit()

    for member_id in (branch_row.members or []):
        socketio.emit("new_bmessage", message_summary(message), to=member_id)

    return jsonify(message_summary(message)), 200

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

    if id is None or new_content is None or len(new_content) > 5000:
        return jsonify("Bad Request"), 400

    message = BMessage.query.filter_by(id=id).first()

    if message is None:
        return jsonify("Not Found"), 404
    elif message.author != uid:
        return jsonify("Forbidden"), 403

    message.content = new_content
    message.edited = True
    db.session.commit()

    branch = Branch.query.filter_by(id=message.branch).first()

    for member_id in (branch.members or []):
        socketio.emit("update_bmessage", message_summary(message), to=member_id)

    return jsonify(message_summary(message)), 200

@app.route("/api/bm/delete", methods=["POST"])
def delete_message():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")

    if id is None:
        return jsonify("Bad Request"), 400

    message = BMessage.query.filter_by(id=id).first()

    if message is None:
        return jsonify("Not Found"), 404
    elif message.author != uid:
        return jsonify("Forbidden"), 403

    branch = Branch.query.filter_by(id=message.branch).first()
    message_id = message.id
    branch_id = message.branch

    db.session.delete(message)
    db.session.commit()

    for member_id in (branch.members or []):
        socketio.emit("delete_bmessage", {"id": message_id, "branch_id": branch_id}, to=member_id)

    return jsonify("Success"), 200
