import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
import json
import time
import push
import requests
from datetime import datetime as dt
from deep_translator import GoogleTranslator

app = Blueprint("pmessages", "pmessages")

def message_data(message):
    if not message.data:
        return {}
    try:
        return json.loads(message.data)
    except (TypeError, ValueError):
        return {}

def message_summary(message, viewer_id=None, viewer_is_admin=False):
    now = dt.now()
    mdata = message_data(message)
    views_map = (mdata.get("analytics") or {}).get("views") or {}
    today_key = now.strftime("%Y %m %d")
    if today_key in views_map:
        views_count = views_map[today_key]
    elif views_map:
        views_count = views_map[sorted(views_map.keys())[-1]]
    else:
        views_count = len(message.read or [])
    return {
        "id": message.id,
        "picnic": message.picnic,
        "author": message.author if viewer_is_admin else None,
        "content": message.content,
        "cdn": message.cdn or [],
        "edited": message.edited,
        "created_at": message.created_at,
        "views": views_count,
        "read_by_me": viewer_id is not None and viewer_id in (message.read or []),
        "data": mdata,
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

    body = request.get_json(silent=True) or {}
    picnic = body.get("picnic")
    before_id = body.get("before_id")
    limit = min(int(body.get("limit") or 30), 100)
    if picnic is None:
        return jsonify("Bad Request"), 400

    picnic_row = Picnic.query.filter_by(id=picnic).first()
    if picnic_row is None:
        return jsonify("Not Found"), 404

    pdata = json.loads(picnic_row.data) if picnic_row.data else {}
    if pdata.get("is_adult", False):
        if not uid:
            return jsonify("You must be at group Adults before join to picnic"), 403
        user = User.query.filter_by(id=uid).first()
        if not user or not load_data(user).get("is_adult", False):
            return jsonify("You must be at group Adults before join to picnic"), 403

    query = PMessage.query.filter_by(picnic=picnic)
    if before_id is not None:
        query = query.filter(PMessage.id < before_id)

    rows = query.order_by(PMessage.id.desc()).limit(limit + 1).all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    rows.reverse()

    viewer_is_admin = bool(uid and is_admin_of(picnic_row, uid))
    return jsonify({
        "messages": [message_summary(m, uid, viewer_is_admin) for m in rows],
        "has_more": has_more,
    }), 200

@app.route("/api/pm/get", methods=["POST"])
def get_pm():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))

    body = request.get_json(silent=True) or {}
    id = body.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    message = PMessage.query.filter_by(id=id).first()
    if message is None:
        return jsonify("Not Found"), 404

    picnic = Picnic.query.filter_by(id=message.picnic).first()
    if picnic is None:
        return jsonify("Not Found"), 404

    data = json.loads(picnic.data) if picnic.data else {}
    if data.get("is_adult", False):
        if not uid:
            return jsonify("You must be at group Adults before join to picnic"), 403
        user = User.query.filter_by(id=uid).first()
        if not user or not load_data(user).get("is_adult", False):
            return jsonify("You must be at group Adults before join to picnic"), 403

    return jsonify(message_summary(message, uid, bool(uid and is_admin_of(picnic, uid)))), 200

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

@app.route("/api/pm/resend", methods=["POST"])
def resend_pm():
    uid = check_session(session, header_authorization=request.headers.get("Authorization"))
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    id = body.get("id")
    b_ids = body.get("b_ids")
    content = body.get("content", "")
    if id is None or not isinstance(b_ids, list) or len(b_ids) == 0 or content is None:
        return jsonify("Bad Request"), 400
    if len(b_ids) > 10:
        return jsonify("Too Much"), 400
    if not isinstance(content, str) or len(content) > 5000:
        return jsonify("Bad Request"), 400

    pm = PMessage.query.filter_by(id=id).first()
    if pm is None:
        return jsonify("Not Found"), 404

    user = User.query.filter_by(id=uid).first()
    benches = []
    seen_ids = set()
    for b_id in b_ids:
        if b_id in seen_ids:
            continue
        seen_ids.add(b_id)
        bench = Branch.query.filter_by(id=b_id).first()
        if bench is None:
            return jsonify(f"Bench {b_id} didn't find"), 404
        if uid not in (bench.members or []) or bench.owner == 0:
            return jsonify(f"You aren't member of bench {b_id}"), 403
        benches.append(bench)

    from blueprints.bmessages import message_summary as bm_summary

    room_keys = body.get("room_keys") or {}
    if not isinstance(room_keys, dict):
        return jsonify("Bad Request"), 400
    prepared = {}
    if content:
        for bench in benches:
            if bench.picnic is None:
                prepared[bench.id] = incoming_room_key(bench, room_keys.get(str(bench.id)))
    created_pairs = []
    now_ts = int(time.time())
    for bench in benches:
        mdata = {"post_resend": pm.id}
        msg_content = content
        if bench.picnic is None and isinstance(msg_content, str) and msg_content:
            key, epoch = prepared[bench.id]
            db.session.refresh(bench)
            row = current_server_key(bench)
            if uid not in bench.members or not row or row.epoch != epoch:
                return jsonify("Refresh room key"), 409
            msg_content = aes_encrypt(key, content.encode("utf-8"))
            mdata["enc"] = {"v": 1, "epoch": epoch}

        bmsg = BMessage(
            content=msg_content,
            branch=bench.id,
            created_at=now_ts,
            author=uid,
            data=json.dumps(mdata),
        )
        db.session.add(bmsg)
        created_pairs.append((bench, bmsg, msg_content))

    db.session.commit()

    revisions = []
    for bench, bmsg, ciphertext in created_pairs:
        if bench.id in prepared:
            revisions.append((bmsg.id, bench.id, ciphertext))
        bot_members = {
            m.id
            for m in User.query.filter(User.id.in_(bench.members or []), User.isbot == True).all()
        }
        plain_summary = bm_summary(bmsg, viewer_is_bot=True) if bot_members else None
        enc_summary = bm_summary(bmsg)
        push_title = f"{bench.name}, {user.display_name}" if (bench.name and user) else (user.display_name if user else "Clody")
        push_body = "Пересланный пост"
        for member_id in (bench.members or []):
            payload = plain_summary if member_id in bot_members else enc_summary
            socketio.emit("new_bmessage", payload, to=member_id)
            if member_id != uid and user:
                push.send_push(member_id, push_title, push_body, True, bench.id, user.avatar)

    spawn_check_message(content, uid, revisions)
    return jsonify("Success"), 200

def _normalize_translate_lang(lang):
    if not isinstance(lang, str):
        return "en"
    raw = lang.strip()
    if not raw:
        return "en"
    low = raw.lower()
    if low in ("runglish-us", "runglish", "ru-don", "don"):
        return "ru"
    if low.startswith("zh"):
        return "zh-CN"
    if low.startswith("nb"):
        return "no"
    return low.split("-")[0]


def _chunk_text(text, max_len):
    if len(text) <= max_len:
        return [text]
    chunks = []
    cur = []
    cur_len = 0
    for part in text.splitlines(keepends=True):
        if cur_len + len(part) > max_len and cur:
            chunks.append("".join(cur))
            cur = []
            cur_len = 0
        while len(part) > max_len:
            chunks.append(part[:max_len])
            part = part[max_len:]
        if part:
            cur.append(part)
            cur_len += len(part)
    if cur:
        chunks.append("".join(cur))
    return chunks


def _translate_via_clients5(text, target_lang):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    }
    out = []
    for chunk in _chunk_text(text, 3500):
        resp = requests.post(
            "https://clients5.google.com/translate_a/t",
            params={"client": "dict-chrome-ex", "sl": "auto", "tl": target_lang},
            data={"q": chunk},
            headers=headers,
            timeout=10,
        )
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list) and payload:
            first = payload[0]
            if isinstance(first, list) and first and isinstance(first[0], str):
                out.append(first[0])
            elif isinstance(first, str):
                out.append(first)
            else:
                raise ValueError("Unexpected clients5 payload")
        elif isinstance(payload, dict) and isinstance(payload.get("sentences"), list):
            out.append("".join(s.get("trans", "") for s in payload["sentences"] if isinstance(s, dict)))
        else:
            raise ValueError("Unexpected clients5 response")
    return "".join(out)


def _translate_via_gtx(text, target_lang):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    }
    out = []
    for chunk in _chunk_text(text, 3500):
        resp = requests.post(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t"},
            data={"q": chunk},
            headers=headers,
            timeout=10,
        )
        resp.raise_for_status()
        payload = resp.json()
        if isinstance(payload, list) and payload and isinstance(payload[0], list):
            out.append("".join(seg[0] for seg in payload[0] if isinstance(seg, list) and seg and isinstance(seg[0], str)))
        else:
            raise ValueError("Unexpected gtx response")
    return "".join(out)


def _translate_via_mymemory(text, target_lang):
    mm_lang = "zh-CN" if target_lang == "zh-CN" else target_lang
    out = []
    for chunk in _chunk_text(text, 450):
        resp = requests.get(
            "https://api.mymemory.translated.net/get",
            params={"q": chunk, "langpair": f"autodetect|{mm_lang}"},
            timeout=10,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("responseStatus") != 200:
            raise ValueError(payload.get("responseDetails") or "MyMemory error")
        translated = (payload.get("responseData") or {}).get("translatedText")
        if not isinstance(translated, str):
            raise ValueError("Missing translatedText")
        out.append(translated)
    return "".join(out)


def _translate_via_deep_translator(text, target_lang):
    dt_lang = "iw" if target_lang == "he" else target_lang
    return GoogleTranslator(source="auto", target=dt_lang).translate(text)


def _translate_text(text, target_lang):
    errors = []
    for provider in (
        _translate_via_clients5,
        _translate_via_gtx,
        _translate_via_mymemory,
        _translate_via_deep_translator,
    ):
        try:
            res = provider(text, target_lang)
            if isinstance(res, str) and res.strip():
                return res
        except Exception as e:
            errors.append(f"{provider.__name__}: {e}")
    raise RuntimeError("; ".join(errors) or "All translation providers failed")


@app.route("/api/pm/translate", methods=["POST"])
def pm_translate():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    body = request.get_json(silent=True) or {}
    id = body.get("id")
    lang = body.get("lang")
    if id is None or not lang:
        return jsonify("Bad Request"), 400

    target_lang = _normalize_translate_lang(lang)
    post = PMessage.query.filter_by(id=id).first()
    if post is None:
        return jsonify("Not Found"), 404

    content = (post.content or "").strip() if isinstance(post.content, str) else ""
    if not content:
        return jsonify(""), 200

    data = message_data(post)
    translates = data.get("translates")
    if not isinstance(translates, dict):
        translates = {}
        data["translates"] = translates

    if translates.get(target_lang) is not None:
        return jsonify(translates[target_lang]), 200

    try:
        translated = _translate_text(content, target_lang)
    except Exception as e:
        return jsonify(f"Translation failed: {e}"), 502

    translates[target_lang] = translated
    post.data = json.dumps(data)
    db.session.commit()

    return jsonify(translated), 200