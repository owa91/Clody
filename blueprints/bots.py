from flask import Blueprint, request, session, jsonify, render_template, redirect
from werkzeug.security import generate_password_hash
from ext import *
from db import *
import secrets
import json

app = Blueprint("bots", "bots")

MAX_BOTS = 20

def bot_summary(bot):
    user = User.query.filter_by(id=bot.user).first()
    data = load_data(user) if user else {}
    bot_data = load_data(bot) if bot else {}
    return {
        "id": bot.id,
        "user": bot.user,
        "username": user.username if user else None,
        "display_name": user.display_name if user else None,
        "avatar": user.avatar if user else None,
        "description": data.get("description") or "",
        "is_oauth": bool(bot_data.get("is_oauth", False)),
    }

@app.route("/bots_panel")
def bots_panel():
    if check_session(session, allow_bots=False):
        return render_template("bots_panel.html")
    return redirect("/app/login")

@app.route("/api/bot/create", methods=["POST"])
def create_bot():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    username = (request.json.get("name") or "").strip()
    if not username or len(username) > 32:
        return jsonify("Bad Request"), 400
    elif "bot" not in username.lower():
        return jsonify("In name must be word <bot>"), 403
    elif User.query.filter_by(username=username).first() is not None:
        return jsonify("Name is taken"), 403

    if Bot.query.filter_by(owner=uid).count() >= MAX_BOTS:
        return jsonify(f"You have {MAX_BOTS} bots"), 403

    token = secrets.token_hex(16)

    user = User(
        username=username,
        display_name=username,
        isbot=True,
        password=generate_password_hash(secrets.token_urlsafe(64)),
    )

    db.session.add(user)
    db.session.flush()

    bot = Bot(owner=uid, token=generate_password_hash(token), user=user.id)
    db.session.add(bot)
    db.session.commit()

    summary = bot_summary(bot)
    summary["token"] = token
    return jsonify(summary), 200

@app.route("/api/bot/edit", methods=["POST"])
def edit_bot():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    display_name = request.json.get("display_name")
    description = request.json.get("description")
    oauth = request.json.get("oauth")

    if id is None or display_name is None or oauth is None:
        return jsonify("Bad Request"), 400

    display_name = display_name.strip()
    if not display_name or len(display_name) > 64:
        return jsonify("Bad Request"), 400

    bot = Bot.query.filter_by(id=id).first()
    if bot is None:
        return jsonify("Not Found"), 404
    elif bot.owner != uid:
        return jsonify("Forbidden"), 403

    user = User.query.filter_by(id=bot.user).first()
    if user is None:
        return jsonify("Not Found"), 404

    data = load_data(user)
    data["description"] = (description or "").strip()[:300]
    user.display_name = display_name
    user.data = json.dumps(data)

    data_b = load_data(bot)
    data_b["is_oauth"] = bool(oauth)
    bot.data = json.dumps(data_b)

    db.session.commit()
    return jsonify(bot_summary(bot)), 200

@app.route("/api/bot/regenerate", methods=["POST"])
def regenerate_token():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    bot = Bot.query.filter_by(id=id).first()
    if bot is None:
        return jsonify("Not Found"), 404
    elif bot.owner != uid:
        return jsonify("Forbidden"), 403

    token = secrets.token_hex(16)
    bot.token = generate_password_hash(token)
    db.session.commit()

    return jsonify({"token": token}), 200

@app.route("/api/bot/delete", methods=["POST"])
def delete_bot():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    bot = Bot.query.filter_by(id=id).first()
    if bot is None:
        return jsonify("Not Found"), 404
    elif bot.owner != uid:
        return jsonify("Forbidden"), 403

    user = User.query.filter_by(id=bot.user).first()

    if user is not None:
        for branch in Branch.query.all():
            members = list(branch.members or [])
            if user.id in members:
                branch.members = [m for m in members if m != user.id]
        db.session.delete(user)

    db.session.delete(bot)
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/bots/get")
def get_bots():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    bots = Bot.query.filter_by(owner=uid).order_by(Bot.id.desc()).all()
    return jsonify([bot_summary(bot) for bot in bots]), 200


@app.route("/api/bot/get", methods=["POST"])
def get_bot():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    bot = Bot.query.filter_by(id=id).first()
    if bot is None:
        return jsonify("Not Found"), 404
    elif bot.owner != uid:
        return jsonify("Forbidden"), 403

    summary = bot_summary(bot)
    return jsonify(summary), 200
