import db
from flask import Blueprint, request, session, jsonify, abort, url_for, redirect
from db import *
from ext import *
from blueprints.branches import branch_summary
import secrets
import json
import time

app = Blueprint("picnics", "picnics")

def add_branch_to_user(member, branch_id):
    data = load_data(member)
    branches = data.get("branches") or []
    if branch_id not in branches:
        branches.append(branch_id)
    data["branches"] = branches
    member.data = json.dumps(data)

def remove_branch_from_user(member, branch_id):
    data = load_data(member)
    branches = data.get("branches") or []
    if branch_id in branches:
        branches.remove(branch_id)
    data["branches"] = branches
    member.data = json.dumps(data)

def picnic_muted_till(picnic_data, viewer_id):
    if viewer_id is None:
        return None
    muted = (picnic_data or {}).get("muted") or {}
    val = muted.get(str(viewer_id))
    if val is None:
        val = muted.get(viewer_id)
    return val

def picnic_summary(picnic, viewer_id=None):
    pdata = json.loads(picnic.data)
    return {
        "id": picnic.id,
        "name": picnic.name,
        "avatar": picnic.avatar,
        "members_count": len(picnic.members or []),
        "link": picnic.link,
        "data": pdata,
        "supports_comments": picnic.comments is not None,
        "branch": picnic.branch,
        "is_member": viewer_id in (picnic.members or []),
        "is_admin": viewer_id in (picnic.admins or []),
        "is_owner": viewer_id == picnic.owner,
        "muted_till": picnic_muted_till(pdata, viewer_id),
        "is_adult": pdata.get("is_adult", False)
    }

def user_picnics(user):
    return load_data(user).get("picnics") or []

def set_user_picnics(user, picnics):
    data = load_data(user)
    data["picnics"] = picnics
    user.data = json.dumps(data)

@app.route("/api/picnics/get")
def get_picnics():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    if data.get("picnics") is None:
        data["picnics"] = []
        user.data = json.dumps(data)
        db.session.commit()

    return jsonify(data["picnics"]), 200

@app.route("/api/picnics/overview")
def picnics_overview():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    ids = [p for p in (load_data(user).get("picnics") or []) if p is not None]

    result = []
    for pid in ids:
        picnic = Picnic.query.filter_by(id=pid).first()
        if picnic is None:
            continue
        posts = PMessage.query.filter_by(picnic=pid).all()
        unread = sum(1 for m in posts if m.author != user.id and user.id not in (m.read or []))
        last_at = max((m.created_at or 0 for m in posts), default=0)
        result.append({**picnic_summary(picnic, user.id), "unread": unread, "last_at": last_at})

    return jsonify(result), 200

@app.route("/api/picnic/get", methods=["POST"])
def get_info_picnic():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))

    body = request.get_json(silent=True) or {}
    id = body.get("id")
    link = body.get("link")
    if id is None and not link:
        return jsonify("Bad Request"), 400

    if id is not None:
        picnic = Picnic.query.filter_by(id=id).first()
    else:
        picnic = Picnic.query.filter_by(link=link).first()
    if picnic is None:
        return jsonify("Not Found"), 404

    return jsonify(picnic_summary(picnic, uid)), 200

@app.route("/api/picnic/search", methods=["POST"])
def search_picnic():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    name = request.json.get("name")
    if name is None:
        return jsonify("Bad Request"), 400

    needle = name.strip().lower()
    if not needle:
        return jsonify([]), 200

    picnics = [p for p in Picnic.query.all() if needle in (p.name or "").lower()][:50]

    return jsonify([picnic_summary(p, uid) for p in picnics]), 200

@app.route("/api/picnic/create", methods=["POST"])
def create_picnic():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    name = request.json.get("name")
    link = request.json.get("link")
    comments = request.json.get("support_comments")
    description = request.json.get("description")

    if name is None or comments is None or len(name) > 30:
        return jsonify("Bad Request"), 400

    name = name.strip()
    if not name:
        return jsonify("Bad Request"), 400

    if description:
        if len(description) > 50:
            return jsonify("Too Long"), 400

    link = (link or "").strip() or None
    if link is not None and Picnic.query.filter_by(link=link).first() is not None:
        return jsonify("Link is taken"), 403
    if link is not None and len(link) > 30:
        return jsonify("Link is too long"), 403

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    if len(active_warns(data)) > 2:
        return jsonify("You have 3 or more warns"), 403

    picnic = Picnic(
        name=name,
        link=link,
        members=[user.id],
        bans=[],
        messages=[],
        admins=[user.id],
        owner=user.id,
        comments=[] if comments else None,
        data=json.dumps({"description": description})
    )

    db.session.add(picnic)
    db.session.commit()

    set_user_picnics(user, user_picnics(user) + [picnic.id])
    db.session.commit()

    socketio.emit("added_picnic", picnic_summary(picnic, user.id), to=user.id)

    return jsonify(picnic_summary(picnic, user.id)), 200

@app.route("/api/picnic/edit", methods=["POST"])
def edit_picnic():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    name = request.json.get("name")
    link = request.json.get("link")
    comments = request.json.get("support_comments")
    admins = request.json.get("admins")
    description = request.json.get("description")
    branch = request.json.get("branch")
    is_adult = bool(request.json.get("is_adult"))
    block_indexing = bool(request.json.get("block_indexing", False))
    index_posts = bool(request.json.get("index_posts", False))
    lang = request.json.get("lang")

    if id is None or name is None or comments is None or admins is None or len(name) > 30 or branch is None:
        return jsonify("Bad Request"), 400

    if description:
        if len(description) > 50:
            return jsonify("Too Long"), 400

    if is_adult:
        block_indexing = True
        index_posts = False
    if block_indexing:
        index_posts = False
    if index_posts and not lang:
        return jsonify("Language is required for post indexing"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif picnic.owner != uid:
        return jsonify("Forbidden"), 403

    name = name.strip()
    if not name:
        return jsonify("Bad Request"), 400

    link = (link or "").strip() or None
    if link is not None:
        taken = Picnic.query.filter_by(link=link).first()
        if taken is not None and taken.id != picnic.id:
            return jsonify("Link is taken"), 403
        elif len(link) > 30:
            return jsonify("Link is too long"), 403

    admins = [a for a in dict.fromkeys(admins) if a in (picnic.members or [])]
    if picnic.owner not in admins:
        admins = [picnic.owner] + admins

    picnic.name = name
    picnic.link = link
    data = json.loads(picnic.data)
    data["description"] = description
    data["block_indexing"] = block_indexing
    data["index_posts"] = index_posts
    data["lang"] = lang

    was_adult = bool(data.get("is_adult", False))
    if is_adult:
        for admin in admins:
            user = User.query.filter_by(id=admin).first()
            admin_data = load_data(user)

            if not (admin_data.get("is_adult", False) or admin_data.get("adult", False)):
                return jsonify("Every admin must be adult"), 403

        data["is_adult"] = True

        if not was_adult:
            for member in picnic.members:
                send_message(
                    member,
                    f"Привет! Доступ к пикнику **{name}** стал только для группы Взрослые. Если вам неприятно смотреть на деликатный контент, вы можете выйти из него"
                )
    else:
        data["is_adult"] = False

    picnic.admins = admins

    if comments and picnic.comments is None:
        picnic.comments = []
    elif not comments and picnic.comments is not None:
        picnic.comments = None

    chat_added = None
    chat_removed = None

    if branch and picnic.branch is None:
        chat = Branch(name=f"Лавочка пикника {picnic.name}", members=list(picnic.members or []), ispm=False, picnic=picnic.id, owner=uid)
        db.session.add(chat)
        db.session.flush()
        picnic.branch = chat.id
        for member_id in (picnic.members or []):
            member = User.query.filter_by(id=member_id).first()
            if member is not None:
                add_branch_to_user(member, chat.id)
        chat_added = chat
    elif not branch and picnic.branch is not None:
        chat = Branch.query.filter_by(id=picnic.branch).first()
        chat_removed = picnic.branch
        if chat is not None:
            for member_id in (chat.members or []):
                member = User.query.filter_by(id=member_id).first()
                if member is not None:
                    remove_branch_from_user(member, chat.id)
            BMessage.query.filter_by(branch=chat.id).delete()
            db.session.delete(chat)
        picnic.branch = None

    picnic.data = json.dumps(data)
    db.session.commit()

    for member_id in (picnic.members or []):
        socketio.emit("update_picnic", picnic_summary(picnic, member_id), to=member_id)

    if chat_added is not None:
        summary = branch_summary(chat_added)
        for member_id in (chat_added.members or []):
            socketio.emit("added_branch", summary, to=member_id)
    if chat_removed is not None:
        for member_id in (picnic.members or []):
            socketio.emit("kicked_from_branch", {"id": chat_removed, "name": None}, to=member_id)

    return jsonify(picnic_summary(picnic, uid)), 200

@app.route("/api/picnic/ban", methods=["POST"])
def ban_user():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    ban_id = request.json.get("ban_id")

    if id is None or ban_id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403
    elif ban_id == picnic.owner:
        return jsonify("Can't ban the owner"), 403
    elif ban_id in (picnic.admins or []):
        return jsonify("Remove role Admin"), 403
    elif ban_id in (picnic.bans or []):
        return jsonify("Already banned"), 400

    picnic.bans = (picnic.bans or []) + [ban_id]

    if ban_id in (picnic.members or []):
        picnic.members = [m for m in picnic.members if m != ban_id]

        banned = User.query.filter_by(id=ban_id).first()
        chat_id = None
        if banned is not None:
            set_user_picnics(banned, [p for p in user_picnics(banned) if p != picnic.id])
            if picnic.branch is not None:
                chat = Branch.query.filter_by(id=picnic.branch).first()
                if chat is not None:
                    chat.members = [m for m in (chat.members or []) if m != banned.id]
                    remove_branch_from_user(banned, chat.id)
                    chat_id = chat.id

        db.session.commit()

        send_message(ban_id, f"Привет!\nВы были забанеты на пикнике **{picnic.name}**. Мы не знаем почему так случилось\nВы до сих пор можете просматривать сообщения от данного пикника, но не участвовать или писать комментарии в нём")
        socketio.emit("banned_from_picnic", {"id": picnic.id, "name": picnic.name}, to=ban_id)
        if chat_id is not None:
            socketio.emit("kicked_from_branch", {"id": chat_id, "name": None}, to=ban_id)

    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/picnic/manage", methods=["POST"])
def manage_picnic():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403

    data = json.loads(picnic.data)

    return jsonify({
        "members": picnic.members or [],
        "admins": picnic.admins or [],
        "owner": picnic.owner,
        "bans": picnic.bans or [],
        "muted": data.get("muted", [])
    }), 200

@app.route("/api/picnic/unban", methods=["POST"])
def unban_user():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    unban_id = request.json.get("unban_id")

    if id is None or unban_id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403
    elif unban_id not in (picnic.bans or []):
        return jsonify("That is not banned"), 404

    picnic.bans = [b for b in picnic.bans if b != unban_id]
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/picnic/join", methods=["POST"])
def join_picnic():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid in (picnic.bans or []):
        return jsonify("You are banned"), 403
    elif uid in (picnic.members or []):
        return jsonify("You are member"), 403

    user = User.query.filter_by(id=uid).first()
    data_u = load_data(user)
    data = json.loads(picnic.data)

    if data.get("is_adult", False):
        if not data_u.get("is_adult", False):
            return jsonify("You must be at group Adults before join to picnic"), 403

    picnic.members = (picnic.members or []) + [user.id]
    set_user_picnics(user, user_picnics(user) + [picnic.id])

    chat = None
    if picnic.branch is not None:
        chat = Branch.query.filter_by(id=picnic.branch).first()
        if chat is not None:
            chat.members = list(picnic.members or [])
            add_branch_to_user(user, chat.id)

    from_post_id = request.json.get("from_post_id")
    if from_post_id is not None:
        try:
            from blueprints.analytics import record_post_event
            src_post = PMessage.query.filter_by(id=int(from_post_id)).first()
            if src_post is not None and src_post.picnic == picnic.id:
                record_post_event(src_post, "subscribe", commit=False)
        except Exception:
            pass

    db.session.commit()

    socketio.emit("added_picnic", picnic_summary(picnic, user.id), to=user.id)
    if chat is not None:
        socketio.emit("added_branch", branch_summary(chat), to=user.id)

    return jsonify(picnic_summary(picnic, user.id)), 200

@app.route("/api/picnic/leave", methods=["POST"])
def leave_picnic():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.members or []):
        return jsonify("Bad Request"), 400
    elif picnic.owner == uid:
        return jsonify("You are owner"), 400

    user = User.query.filter_by(id=uid).first()

    picnic.members = [m for m in picnic.members if m != user.id]
    picnic.admins = [a for a in (picnic.admins or []) if a != user.id]
    set_user_picnics(user, [p for p in user_picnics(user) if p != picnic.id])

    chat_id = None
    if picnic.branch is not None:
        chat = Branch.query.filter_by(id=picnic.branch).first()
        if chat is not None:
            chat.members = [m for m in (chat.members or []) if m != user.id]
            remove_branch_from_user(user, chat.id)
            chat_id = chat.id

    db.session.commit()

    if chat_id is not None:
        socketio.emit("kicked_from_branch", {"id": chat_id, "name": None}, to=user.id)

    return jsonify("Success"), 200

@app.route("/api/picnic/delete", methods=["POST"])
def delete_picnic():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif picnic.owner != uid:
        return jsonify("Forbidden"), 403

    members = list(picnic.members or [])
    chat_id = picnic.branch

    for member_id in members:
        member = User.query.filter_by(id=member_id).first()
        if member is not None:
            set_user_picnics(member, [p for p in user_picnics(member) if p != picnic.id])
            if chat_id is not None:
                remove_branch_from_user(member, chat_id)

    if chat_id is not None:
        chat = Branch.query.filter_by(id=chat_id).first()
        if chat is not None:
            BMessage.query.filter_by(branch=chat_id).delete()
            db.session.delete(chat)

    Comment.query.filter_by(picnic=picnic.id).delete()
    PMessage.query.filter_by(picnic=picnic.id).delete()
    db.session.delete(picnic)
    db.session.commit()

    for member_id in members:
        socketio.emit("deleted_picnic", {"id": id}, to=member_id)
        if chat_id is not None:
            socketio.emit("kicked_from_branch", {"id": chat_id, "name": None}, to=member_id)

    return jsonify("Success"), 200

@app.route("/api/picnic/comments", methods=["POST"])
def get_comments():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid in (picnic.bans or []):
        return jsonify("Forbidden"), 403

    user = User.query.filter_by(id=uid).first()
    data_u = load_data(user)
    data = json.loads(picnic.data)

    if data.get("is_adult", False):
        if not data_u.get("is_adult", False):
            return jsonify("You must be at group Adults before join to picnic"), 403

    return jsonify(picnic.comments), 200

@app.route("/api/picnic/set_original", methods=["POST"])
def original():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    set = request.json.get("set")
    if id is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None or not user.isadmin:
        return jsonify("Forbidden"), 403

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404

    data = json.loads(picnic.data)
    data["original"] = True if set else None

    picnic.data = json.dumps(data)
    db.session.commit()

    for member_id in (picnic.members or []):
        socketio.emit("update_picnic", picnic_summary(picnic, member_id), to=member_id)

    return jsonify("Success"), 200

@app.route("/api/picnic/mute", methods=["POST"])
def mute():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    user_id = request.json.get("user_id")
    time_unix = request.json.get("time_unix")
    if id is None or time_unix is None or user_id is None:
        return jsonify("Bad Request"), 400
    elif time.time() > time_unix:
        return jsonify("Bad Request"), 400
    elif time.time()+(60*60*24*365) < time_unix:
        return jsonify("User can be muted for less 365 days"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("You aren't admin"), 404
    elif user_id not in (picnic.members or []):
        return jsonify("That user isn't picnic's member"), 404
    elif user_id in (picnic.admins or []):
        return jsonify("You can't mute another admin"), 404

    socketio.emit("muted", {"picnic_id": id, "till_unix": time_unix}, to=user_id)

    data = json.loads(picnic.data)
    if data.get("muted") is None:
        data["muted"] = {}

    data["muted"][user_id] = time_unix
    picnic.data = json.dumps(data)
    db.session.commit()

    return jsonify("Success"), 200


@app.route("/api/picnic/unmute", methods=["POST"])
def unmute():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    user_id = request.json.get("user_id")
    if id is None or user_id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("You aren't admin"), 404
    elif user_id not in (picnic.members or []):
        return jsonify("That user isn't picnic's member"), 404

    socketio.emit("unmuted", {"picnic_id": id, "till_unix": None}, to=user_id)

    data = json.loads(picnic.data)
    if data.get("muted") is None:
        data["muted"] = {}

    data["muted"][user_id] = None
    picnic.data = json.dumps(data)
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/picnic/set_rules", methods=["POST"])
def set_rules():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    rules = request.json.get("rules")
    if id is None or rules is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid != picnic.owner:
        return jsonify("You aren't owner"), 403
    elif len(rules) > 10:
        return jsonify("You can set less or 10 rules"), 403

    for rule in rules:
        if rule.get("title") is None or rule.get("description") is None:
            return jsonify("Bad Request"), 400

    data = json.loads(picnic.data)
    data["rules"] = rules
    picnic.data = json.dumps(data)
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/picnic/get_rules", methods=["POST"])
def get_rules():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404

    data = json.loads(picnic.data)
    user = User.query.filter_by(id=uid).first()
    data_u = load_data(user)

    if data.get("is_adult", False):
        if not data_u.get("is_adult", False):
            return jsonify("You must be at group Adults before join to picnic"), 403

    return jsonify(data.get("rules") or []), 200