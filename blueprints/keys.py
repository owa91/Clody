import db
from flask import Blueprint, request, session, jsonify
from werkzeug.security import generate_password_hash
from db import *
from ext import *
import json

app = Blueprint("keys", "keys")

MAX_KEY_LEN = 4096

def valid_blob(value, required=True):
    if value is None:
        return not required
    return isinstance(value, str) and 0 < len(value) <= MAX_KEY_LEN

@app.route("/api/keys/init", methods=["POST"])
def init_keys():
    uid = check_session(session, allow_unverified=True, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    public_key = request.json.get("public_key")
    wrapped = request.json.get("wrapped_private_key")
    salt = request.json.get("key_salt")
    recovery = request.json.get("recovery_private_key")
    recovery_salt = request.json.get("recovery_salt")
    recovery_auth = request.json.get("recovery_auth")

    if not valid_blob(public_key) or not valid_blob(wrapped) or not valid_blob(salt):
        return jsonify("Bad Request"), 400
    if not valid_blob(recovery, required=False) or not valid_blob(recovery_salt, required=False):
        return jsonify("Bad Request"), 400
    if not valid_blob(recovery_auth, required=False):
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None:
        return jsonify("Not Found"), 404
    if user.public_key:
        return jsonify("Keys already exist"), 403

    user.public_key = public_key
    user.wrapped_private_key = wrapped
    user.key_salt = salt
    user.recovery_private_key = recovery
    user.recovery_salt = recovery_salt
    user.recovery_auth = generate_password_hash(recovery_auth) if recovery_auth else None
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/keys/me")
def my_keys():
    uid = check_session(session, allow_unverified=True, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None:
        return jsonify("Not Found"), 404

    return jsonify({
        "has_keys": bool(user.public_key),
        "public_key": user.public_key,
        "wrapped_private_key": user.wrapped_private_key,
        "key_salt": user.key_salt,
        "has_recovery": bool(user.recovery_private_key),
        "recovery_private_key": user.recovery_private_key,
        "recovery_salt": user.recovery_salt,
    }), 200

@app.route("/api/keys/rewrap", methods=["POST"])
def rewrap_keys():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    wrapped = request.json.get("wrapped_private_key")
    salt = request.json.get("key_salt")

    if not valid_blob(wrapped) or not valid_blob(salt):
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None or not user.public_key:
        return jsonify("Not Found"), 404

    user.wrapped_private_key = wrapped
    user.key_salt = salt
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/keys/public", methods=["POST"])
def public_keys():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    ids = request.json.get("ids")
    if not isinstance(ids, list) or len(ids) > 200:
        return jsonify("Bad Request"), 400

    out = {}
    for member_id in ids:
        member = User.query.filter_by(id=member_id).first()
        if member is not None and member.public_key:
            out[str(member.id)] = member.public_key

    return jsonify(out), 200

@app.post("/api/keys/branch/send")
def prepare_send():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400
    bid = request.json.get("branch")
    branch = Branch.query.filter_by(id=bid).first()
    if not branch or not branch.owner or uid not in (branch.members or []):
        return jsonify("Forbidden"), 403
    if branch.picnic is not None or has_bot(branch):
        return jsonify(None)
    if not db.session.get(User, uid).public_key:
        return jsonify("Разблокируйте ключи в настройках"), 409

    _, epoch = ensure_server_branch_key(branch, requester=uid)
    row = BranchKey.query.filter_by(branch=bid, user=uid, epoch=epoch).first()
    if not row:
        return jsonify("Key unavailable"), 409
    return jsonify(epoch=epoch, wrapped_key=row.wrapped_key)


@app.route("/api/keys/branch", methods=["POST"])
def branch_keys():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    branch_id = request.json.get("branch")
    if branch_id is None:
        return jsonify("Bad Request"), 400

    branch = Branch.query.filter_by(id=branch_id).first()
    if branch is None:
        return jsonify("Not Found"), 404
    if uid not in (branch.members or []):
        return jsonify("Forbidden"), 403

    # A recipient may first initialise account keys after a message arrived.
    # Only the active epoch can be provisioned here, never retired history.
    if branch.owner and branch.picnic is None:
        active = current_server_key(branch)
        if active and not BranchKey.query.filter_by(branch=branch_id, user=uid, epoch=active.epoch).first():
            recipient = db.session.get(User, uid)
            if recipient.public_key:
                ensure_server_branch_key(branch, existing_only=True, requester=uid)
    rows = BranchKey.query.filter_by(branch=branch_id, user=uid).all()

    return jsonify({
        "keys": [{"epoch": r.epoch, "wrapped_key": r.wrapped_key} for r in rows],
    }), 200

@app.route("/api/keys/branch/share", methods=["POST"])
def share_branch_key():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    branch_id = request.json.get("branch")
    epoch = request.json.get("epoch")
    entries = request.json.get("entries")

    if branch_id is None or not isinstance(entries, list) or not entries:
        return jsonify("Bad Request"), 400
    if not isinstance(epoch, int) or epoch < 1:
        return jsonify("Bad Request"), 400

    branch = Branch.query.filter_by(id=branch_id).first()
    if branch is None:
        return jsonify("Not Found"), 404
    if uid not in (branch.members or []):
        return jsonify("Forbidden"), 403

    members = branch.members or []

    for entry in entries:
        if not isinstance(entry, dict):
            return jsonify("Bad Request"), 400

        member_id = entry.get("user")
        wrapped = entry.get("wrapped_key")

        if member_id not in members or not valid_blob(wrapped):
            continue

        existing = BranchKey.query.filter_by(branch=branch_id, user=member_id, epoch=epoch).first()
        if existing is not None:
            continue

        db.session.add(BranchKey(branch=branch_id, user=member_id, epoch=epoch, wrapped_key=wrapped))

    db.session.commit()

    for member_id in members:
        socketio.emit("branch_key", {"branch": branch_id, "epoch": epoch}, to=member_id)

    return jsonify("Success"), 200

@app.route("/api/keys/branch/epoch", methods=["POST"])
def branch_epoch():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    branch_id = request.json.get("branch")
    if branch_id is None:
        return jsonify("Bad Request"), 400

    branch = Branch.query.filter_by(id=branch_id).first()
    if branch is None:
        return jsonify("Not Found"), 404
    if uid not in (branch.members or []):
        return jsonify("Forbidden"), 403

    rows = BranchKey.query.filter_by(branch=branch_id).all()
    latest = max((r.epoch for r in rows), default=0)

    covered = {r.user for r in rows if r.epoch == latest}
    missing = [m for m in (branch.members or []) if m not in covered]

    return jsonify({"epoch": latest, "missing": missing}), 200
