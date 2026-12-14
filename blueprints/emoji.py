import os

import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
import json
import base64
import io
from PIL import Image
import math
import secrets

app = Blueprint("emoji", "emoji")

def get_image_info(b64_string: str) -> dict:
    if "," in b64_string:
        b64_string = b64_string.split(",", 1)[1]

    image_bytes = base64.b64decode(b64_string)

    with Image.open(io.BytesIO(image_bytes)) as img:
        width, height = img.size

        divisor = math.gcd(width, height)
        aspect_ratio = f"{width // divisor}:{height // divisor}"

        return {
            "format": img.format.lower(),
            "width": width,
            "height": height,
            "aspect_ratio": aspect_ratio,
            "ratio_float": round(width / height, 3)
        }

@app.route("/api/emojipack/create", methods=["POST"])
def create_emojipack():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    name = request.json.get("name")
    emojies = request.json.get("emojies")
    if name is None or emojies is None:
        return jsonify("Bad Request"), 400

    for emoji in emojies:
        if emoji.get("name") is None or emoji.get("base64") is None:
            return jsonify("Bad Request"), 400
        elif len(emoji["name"].split()) > 1:
            return jsonify("Name cannot has more 1 word"), 400

        info = get_image_info(emoji.get("base64"))
        type = info["format"]
        ratio = info["aspect_ratio"]
        if type != "png" and type != "jpeg" and type != "webp" and type != "gif":
            return jsonify("Clody supports only .png, .jpeg, .webp, .gif images' types of files"), 406

        if ratio != "1:1":
            return jsonify(f"Your emoji {emoji.get("name")} has ratio {ratio} but it must has ratio 1:1"), 406

    d_emojies = []
    os.makedirs("cdn/emojies", exist_ok=True)

    for emoji in emojies:
        b64_string = emoji.get("base64")
        info = get_image_info(b64_string)
        filename = secrets.token_hex(16) + "." + info["format"]

        if "," in b64_string:
            b64_string = b64_string.split(",", 1)[1]

        with open(os.path.join("cdn/emojies", filename), "wb") as f:
            f.write(base64.b64decode(b64_string))

        d_emojies.append({
            "name": emoji.get("name"),
            "is_superemoji": bool(emoji.get("superemoji")),
            "superemoji_css": emoji.get("superemoji_css") or "",
            "filename": filename
        })

    emojipack = EmojiPack(name=name, author=uid, using=1, emojies=json.dumps(d_emojies))
    db.session.add(emojipack)
    db.session.flush()

    user = User.query.filter_by(id=uid).first()
    if user is not None:
        data = load_data(user)
        if data.get("emojipacks") is None:
            data["emojipacks"] = []
        if emojipack.id not in data["emojipacks"]:
            data["emojipacks"].append(emojipack.id)
            user.data = json.dumps(data)

    db.session.commit()

    return jsonify({"id": emojipack.id}), 200

@app.route("/api/emojipack/delete", methods=["POST"])
def delete_emojipack():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    emojipack = EmojiPack.query.filter_by(id=id).first()
    if emojipack is None:
        return jsonify("Not Found"), 404
    elif emojipack.author != uid:
        return jsonify("You aren't author"), 403

    emojies = json.loads(emojipack.emojies)
    for emoji in emojies:
        filepath = os.path.join("cdn/emojies", emoji.get("filename") or "")
        if emoji.get("filename") and os.path.exists(filepath):
            os.remove(filepath)

    user = User.query.filter_by(id=uid).first()
    if user is not None:
        data = load_data(user)
        packs = data.get("emojipacks") or []
        if id in packs:
            packs.remove(id)
            data["emojipacks"] = packs
            user.data = json.dumps(data)

    db.session.delete(emojipack)
    db.session.commit()

    return jsonify("Success")

@app.route("/api/emojiespack/get_subscribed")
def get_subscribed_emojipacks():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    return jsonify(data.get("emojipacks", [])), 200

@app.route("/api/emojiespack/subscribe", methods=["POST"])
def subscribe_emojipack():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    if data.get("emojipacks") is None:
        data["emojipacks"] = []

    emojipack = EmojiPack.query.filter_by(id=id).first()

    if emojipack is None:
        return jsonify("Not Found"), 404

    if id not in data["emojipacks"]:
        data["emojipacks"].append(id)
        user.data = json.dumps(data)
        emojipack.using = emojipack.using + 1
        db.session.commit()

    return jsonify("Success"), 200


@app.route("/api/emojiespack/unsubscribe", methods=["POST"])
def unsubscribe_emojipack():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()
    data = load_data(user)

    if data.get("emojipacks") is None or id not in data.get("emojipacks", []):
        return jsonify("That emojipack wasn't subscribed"), 400

    data["emojipacks"].remove(id)
    user.data = json.dumps(data)
    emojipack = EmojiPack.query.filter_by(id=id).first()
    if emojipack is not None and emojipack.using > 0:
        emojipack.using = emojipack.using - 1
    db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/emojiespack/find", methods=["POST"])
def find_emojipack():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    name = (request.json.get("name") or "").strip()

    query = EmojiPack.query
    if name:
        query = query.filter(EmojiPack.name.ilike(f"%{name}%"))
    packs = query.order_by(EmojiPack.using.desc(), EmojiPack.id.desc()).limit(20).all()

    data = []
    for emojipack in packs:
        data.append({
            "id": emojipack.id,
            "name": emojipack.name,
            "author": emojipack.author,
            "using": emojipack.using,
            "emojies": json.loads(emojipack.emojies)
        })

    return jsonify(data), 200

@app.route("/api/emojiespack/get", methods=["POST"])
def get_emojipack():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    emojipack = EmojiPack.query.filter_by(id=id).first()
    if emojipack is None:
        return jsonify("Not Found"), 404

    return jsonify({
            "id": emojipack.id,
            "name": emojipack.name,
            "author": emojipack.author,
            "using": emojipack.using,
            "emojies": json.loads(emojipack.emojies)
        }), 200