import time
from werkzeug.security import check_password_hash
from flask_socketio import SocketIO
from db import *
import json
import resend
from dotenv import load_dotenv
import os
from flask import render_template
import random
import openai as oa

load_dotenv()

socketio = SocketIO()

token_p_avatars = {}
token_b_cdn = {}

resend.api_key = os.getenv("EMAIL_API_KEY")
openai = oa.OpenAI(api_key=os.getenv("API_KEY_AI"), base_url=os.getenv("BASE_URL_AI"))

def init_app(app):
    socketio.init_app(app)

def load_data(user):
    if not user.data:
        return {}
    try:
        return json.loads(user.data)
    except (TypeError, ValueError):
        return {}

def is_warn_active(warn, now=None):
    if now is None:
        now = time.time()
    time_to = warn.get("time_to") if isinstance(warn, dict) else None
    if time_to is None:
        return True
    return time_to > now

def active_warns(data, now=None):
    if now is None:
        now = time.time()
    return [w for w in (data.get("warns") or []) if is_warn_active(w, now)]

def check_session(session, allow_unverified=False, header_authorization: str=None, allow_bots=True, allow_bans=False):
    if header_authorization and allow_bots:
        if len(header_authorization.split()) != 2:
            return False

        id = int(header_authorization.split()[0])
        token = header_authorization.split()[1]

        bot = Bot.query.filter_by(user=id).first()
        if bot is None:
            return False
        elif not check_password_hash(bot.token, token):
            return False
        else:
            return id

    if session.get("user") is None:
        return False

    user = User.query.filter_by(id=session["user"]["id"]).first()

    if user is None:
        return False

    data = load_data(user)

    if data.get("logout_devices_at") is not None and data.get("logout_devices_at") >= session["user"]["login_at"]:
        return False

    if not allow_unverified and data.get("email") is None:
        return False
    elif len(active_warns(data)) >= 5 and not allow_bans:
        return False

    return session["user"]["id"]

def is_anonymous(user_id):
    user = User.query.filter_by(id=user_id).first()
    if user is None:
        return False
    return not (load_data(user).get("settings") or {}).get("accepts_friend_requests", True)

def are_friends(a_id, b_id):
    user = User.query.filter_by(id=a_id).first()
    if user is None:
        return False
    return b_id in (load_data(user).get("friends") or [])

def visible_author(author_id, viewer_id):
    if author_id == viewer_id:
        return author_id
    if not is_anonymous(author_id):
        return author_id
    if are_friends(author_id, viewer_id):
        return author_id
    return None

def send_message(id, message):
    user = User.query.filter_by(id=id).first()
    if user is None:
        return

    data = load_data(user)

    branch = None
    if data.get("system_branch") is not None:
        branch = Branch.query.filter_by(id=data["system_branch"]).first()

    created = branch is None
    if created:
        branch = Branch(members=[id, 0], owner=0, ispm=True, messages=[])
        db.session.add(branch)
        db.session.flush()

        branches = [b for b in (data.get("branches") or []) if b is not None]
        if branch.id not in branches:
            branches.append(branch.id)

        data["branches"] = branches
        data["system_branch"] = branch.id
        user.data = json.dumps(data)

    bmessage = BMessage(branch=branch.id, content=message, created_at=int(time.time()), author=0)
    db.session.add(bmessage)
    db.session.flush()

    messages = list(branch.messages or [])
    messages.append(bmessage.id)
    branch.messages = messages

    db.session.commit()

    if created:
        socketio.emit(
            "added_branch",
            {
                "id": branch.id,
                "members": branch.members,
                "data": branch.data,
                "ispm": branch.ispm,
                "owner": branch.owner,
                "name": branch.name,
            },
            to=id,
        )

    socketio.emit(
        "new_bmessage",
        {
            "id": bmessage.id,
            "branch": bmessage.branch,
            "author": bmessage.author,
            "content": bmessage.content,
            "cdn": bmessage.cdn or [],
            "edited": bmessage.edited,
            "created_at": bmessage.created_at,
            "read": bmessage.read or [],
            "data": {},
        },
        to=id,
    )

def send_email(to, subject, template, **context):
    try:
        resend.Emails.send({
            "from": "noreply@clody.lol",
            "to": to,
            "subject": subject,
            "html": render_template(template, **context),
        })
        return True
    except Exception:
        return False

def set_device(data, name, ip, id=None):
    if data.get("devices") is None:
        data["devices"] = {}

    if id is None:
        id = str(random.randint(100,99999999))
        data["devices"][id] = {"name": name, "ip": ip}
        return id
    else:
        data["devices"][id] = None

def ai_task(model, messages, tools=None, type_tools=None, parallel_tool_calls=False):
    response = openai.chat.completions.create(
        model=model,
        messages=messages,
        tools=tools,
        tool_choice=type_tools,
        parallel_tool_calls=parallel_tool_calls
    )

    return response