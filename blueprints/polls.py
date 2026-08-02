import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
import json
import time
import emoji as emoji_lib
import requests
import os
from dotenv import load_dotenv

load_dotenv()

def is_hex(value):
    try:
        int(value, 16)
        return True
    except ValueError:
        return False

app = Blueprint("polls", "polls")
@app.route("/api/poll/create", methods=["POST"])
def create_poll():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    name = request.json.get("name")
    ending_at = request.json.get("ending_at")
    options: list = request.json.get("options")
    id = request.json.get("id")
    is_picnic = request.json.get("is_picnic")
    avmo = bool(request.json.get("allowed_vote_multiple_options"))
    if name is None or ending_at is None or options is None or id is None:
        return jsonify("Bad Request"), 400

    if ending_at-time.time() > 604800:
        return jsonify("Poll must last no more than 604800 seconds"), 400
    elif len(options) < 2:
        return jsonify("Poll cannot have 1 or no options"), 400
    elif avmo and len(options) < 3:
        return jsonify("If parameter allowed_vote_multiple_options is True the poll must have 3 or more options"), 400
    elif len(options) > 10:
        return jsonify("Poll cannot have 10 or more options"), 400

    for i, option in enumerate(options):
        if not is_hex(option.get("color", "fcba03").lstrip("#")):
            return jsonify(f"Option:{i} must have a correct color in format HEX(hexadecimal numeral system)"), 400
        elif option.get("name") is None:
            return jsonify(f"Option:{i} must have a name"), 400
        elif option.get("emoji", "😀") not in emoji_lib.EMOJI_DATA:
            return jsonify(f"Option:{i}'s emoji doesn't exist"), 400

        option["votes"] = []

    poll = Polls(name=name, ending_at=int(ending_at), options=json.dumps(options), allowed_vote_multiple_options=avmo, is_picnic=bool(is_picnic), message=0)

    if is_picnic is None:
        branch = Branch.query.filter_by(id=id).first()
        if branch is None:
            return jsonify("Not Found"), 404
        elif uid not in (branch.members or []):
            return jsonify("Forbidden"), 403

        db.session.add(poll)
        db.session.flush()

        message = BMessage(branch=id, cdn=[], content="", data=json.dumps({"poll_id": poll.id}), created_at=int(time.time()), author=uid)
        db.session.add(message)
        db.session.flush()

        poll.message = message.id
        messages = branch.messages
        messages.append(message.id)
        branch.messages = messages

        db.session.commit()

        payload = {
            "id": message.id,
            "branch": message.branch,
            "author": message.author,
            "content": message.content,
            "cdn": message.cdn,
            "edited": message.edited,
            "created_at": message.created_at,
            "read": message.read,
            "data": {"poll_id": poll.id},
        }
        for member_id in (branch.members or []):
            socketio.emit("new_bmessage", payload, to=member_id)

        return jsonify(poll.id), 200

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404
    elif uid not in (picnic.admins or []):
        return jsonify("Forbidden"), 403

    db.session.add(poll)
    db.session.flush()

    message = PMessage(picnic=id, cdn=[], content="", read=[], data=json.dumps({"poll_id": poll.id}), created_at=int(time.time()), author=uid)
    db.session.add(message)
    db.session.flush()

    poll.message = message.id
    messages = picnic.messages
    messages.append(message.id)
    picnic.messages = messages

    db.session.commit()

    admins = picnic.admins or []
    for member_id in (picnic.members or []):
        socketio.emit("new_pmessage", {
            "id": message.id,
            "picnic": message.picnic,
            "author": message.author if member_id in admins else None,
            "content": "",
            "cdn": [],
            "edited": message.edited,
            "created_at": message.created_at,
            "views": len(message.read or []),
            "read_by_me": member_id in (message.read or []),
            "data": {"poll_id": poll.id},
        }, to=member_id)

    return jsonify(poll.id), 200

@app.route("/api/poll/get", methods=["POST"])
def get_poll():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    is_picnic = bool(request.json.get("is_picnic"))
    if id is None:
        return jsonify("Bad Request"), 400

    if not is_picnic:
        message = BMessage.query.filter_by(id=id).first()
        if message is None:
            return jsonify("That message doesn't exist"), 400

        branch = Branch.query.filter_by(id=message.branch).first()
        if uid not in branch.members:
            return jsonify("Forbidden"), 403

    poll = Polls.query.filter_by(message=id, is_picnic=is_picnic).first()
    if poll is None:
        return jsonify("Poll doesn't exist"), 404

    data = {
        "name": poll.name,
        "ending_at": poll.ending_at,
        "options": [],
        "allowed_vote_multiple_options": poll.allowed_vote_multiple_options
    }

    options = json.loads(poll.options)
    for option in options:
        data["options"].append({
            "name": option["name"],
            "color": option.get("color"),
            "emoji": option.get("emoji"),
            "votes": len(option.get("votes") or [])
        })

    return jsonify(data), 200

@app.route("/api/poll/vote", methods=["POST"])
def vote():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    is_picnic = bool(request.json.get("is_picnic"))
    vote = request.json.get("vote")
    index = request.json.get("index")
    token = request.json.get("token")
    if id is None or vote is None or index is None:
        return jsonify("Bad Request"), 400

    if not is_picnic:
        message = BMessage.query.filter_by(id=id).first()
        if message is None:
            return jsonify("That message doesn't exist"), 400

        branch = Branch.query.filter_by(id=message.branch).first()
        if uid not in branch.members:
            return jsonify("Forbidden"), 403
    elif is_picnic and vote and token is None:
        return jsonify("Bad Request"), 400
    elif is_picnic and vote :
        request_r = requests.post("https://www.google.com/recaptcha/api/siteverify",
                                  data={"secret": os.getenv("RECAPTCHA_TOKEN"), "response": token,
                                        "remoteip": request.remote_addr})

        if request_r.status_code == 200:
            if not request_r.json()["success"]:
                return jsonify("You are bot"), 403
        else:
            return jsonify("Recaptcha doesn't work"), 503

    poll = Polls.query.filter_by(message=id, is_picnic=is_picnic).first()
    if poll is None:
        return jsonify("Poll doesn't exist"), 404
    elif poll.ending_at < time.time():
        return jsonify("Poll is closed"), 403

    options = json.loads(poll.options)

    if not poll.allowed_vote_multiple_options and vote:
        for option in options:
            if uid in option["votes"]:
                return jsonify("You have voted"), 200

    if vote:
        if uid in options[index]["votes"]:
            return jsonify("You have voted for this option"), 400

        options[index]["votes"].append(uid)
    else:
        if uid not in options[index]["votes"]:
            return jsonify("You haven't voted for this option"), 400

        options[index]["votes"].remove(uid)

    poll.options = json.dumps(options)
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/poll/get_my_votes", methods=["POST"])
def get_my_votes():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    is_picnic = bool(request.json.get("is_picnic"))
    if id is None:
        return jsonify("Bad Request"), 400

    if not is_picnic:
        message = BMessage.query.filter_by(id=id).first()
        if message is None:
            return jsonify("That message doesn't exist"), 400

        branch = Branch.query.filter_by(id=message.branch).first()
        if uid not in branch.members:
            return jsonify("Forbidden"), 403

    poll = Polls.query.filter_by(message=id, is_picnic=is_picnic).first()
    if poll is None:
        return jsonify("Poll doesn't exist"), 404

    votes = []

    for i ,option in enumerate(json.loads(poll.options)):
        if uid in option["votes"]:
            votes.append(i)

    return jsonify(votes), 200