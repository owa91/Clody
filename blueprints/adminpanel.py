import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
from blueprints.bmessages import message_data
import json
import time

app = Blueprint("admin", "admin")
cooldown = {}

@app.route("/api/user/check_admin")
def check_admin():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()

    return jsonify(user.isadmin), 200

@app.route("/api/user/warns")
def check_warns():
    uid = check_session(session, allow_bots=False, allow_bans=True)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()

    return jsonify(load_data(user).get("warns") or []), 200

@app.route("/api/admin/issue", methods=["POST"])
def issue():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user_to_warn = request.json.get("user_to_warn")
    message = request.json.get("message")
    rule = request.json.get("rule")
    report_id = request.json.get("report_id")
    is_picnic = request.json.get("is_picnic")
    type = request.json.get("type")
    time_to = request.json.get("time_to")

    if user_to_warn is None or message is None or rule is None or report_id is None or type is None or is_picnic is None:
        return jsonify("Bad Request"), 400

    user = User.query.filter_by(id=uid).first()

    if not user.isadmin:
        return jsonify("Forbidden"), 403

    active_report = Report.query.filter_by(id=report_id).first()
    if not active_report or active_report.message != message or bool(active_report.is_picnic) != bool(is_picnic):
        return jsonify("Report unavailable"), 404
    if type == 2:
        report = active_report
        if report is not None:
            db.session.delete(report)
            db.session.commit()
    else:
        user_to_warn = User.query.filter_by(id=user_to_warn).first()

        msg_obj = PMessage.query.filter_by(id=message).first() if is_picnic else BMessage.query.filter_by(id=message).first()

        if user_to_warn is None:
            return jsonify("This user doesn't exit"), 400
        elif msg_obj is None:
            return jsonify("This message doesn't exit"), 400

        parsed_time_to = None
        if time_to is not None and time_to != "":
            try:
                parsed_time_to = int(time_to)
            except (TypeError, ValueError):
                return jsonify("Bad Request"), 400

        data = load_data(user_to_warn)
        warns = data.get("warns") or []
        text = request.json.get("message_text") if is_picnic else None
        if not isinstance(text, str) or not text.strip():
            if is_picnic:
                text = msg_obj.content or ""
            else:
                text = msg_obj.content if not (message_data(msg_obj) or {}).get("enc") else "[зашифрованное сообщение]"

        warns.append({
            "message": text[:2000],
            "rule": rule,
            "created_at": int(time.time()),
            "time_to": parsed_time_to
        })
        data["warns"] = warns
        user_to_warn.data = json.dumps(data)

        report = Report.query.filter_by(id=report_id).first()
        if report is None:
            return jsonify("This report doesn't exist"), 404

        send_message(report.author, f"Привет\nВаша жалоба на сообщение от {user_to_warn.display_name} успешно обработана и выполнена\nСпасибо, что помогаете нам быть безопаснее")

        deleted_picnic_msg_id = None
        picnic_members = []
        if is_picnic:
            deleted_picnic_msg_id = msg_obj.id
            picnic = Picnic.query.filter_by(id=msg_obj.picnic).first()
            if picnic is not None:
                picnic_members = list(picnic.members or [])
            Comment.query.filter_by(message=msg_obj.id).delete()

        db.session.delete(report)
        db.session.delete(msg_obj)

        db.session.commit()

        if deleted_picnic_msg_id is not None:
            for member_id in picnic_members:
                socketio.emit("delete_pmessage", {"id": deleted_picnic_msg_id}, to=member_id)

        active_count = len(active_warns(data))
        socketio.emit("issued_warn", {"rule": rule}, to=user_to_warn.id)
        send_message(user_to_warn.id, f"Привет, {user_to_warn.display_name}!\nУ нас грустные новости(\nВам выдали предупреждение за {rule}. Это {active_count} из 5. На 5 предупреждении потеряете доступ к аккаунту. Связанное сообщение с этим предупреждением удалено. Вы можете посмотреть ваши предупреждения в Настройки>Общение>Вы и правила\nПредупреждение подлежит к обжалованию. Возможно, это предупреждение выдано временно, посмотрите в центре Вы и правила\nС уважением,\nМодерация Clody")

    return jsonify("Success"), 200

@app.route("/api/admin/issue_picnic", methods=["POST"])
def issue_picnic():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    moderator = User.query.filter_by(id=uid).first()
    if moderator is None or not moderator.isadmin:
        return jsonify("Forbidden"), 403

    id = request.json.get("id")
    rule = request.json.get("rule")
    type = request.json.get("type")

    if id is None or type is None:
        return jsonify("Bad Request"), 400

    report = PicnicReport.query.filter_by(id=id).first()
    if report is None:
        return jsonify("Not Found"), 404

    if type == 1:
        picnic = Picnic.query.filter_by(id=report.picnic_id).first()
        if picnic is None:
            db.session.delete(report)
            db.session.commit()
            return jsonify("Success"), 200

        picnic_id = picnic.id
        picnic_name = picnic.name
        members = list(picnic.members or [])
        users_to_warn = list(picnic.admins or [])
        for user_to_warn in users_to_warn:
            user_to_warn = User.query.filter_by(id=user_to_warn).first()
            if user_to_warn is None:
                continue
            data = load_data(user_to_warn)
            warns = data.get("warns") or []
            warns.append({
                "message": picnic.name,
                "rule": rule,
                "created_at": int(time.time()),
            })

            data["warns"] = warns
            user_to_warn.data = json.dumps(data)

            active_count = len(active_warns(data))
            socketio.emit("issued_warn", {"rule": rule}, to=user_to_warn.id)
            send_message(user_to_warn.id,f"Привет, {user_to_warn.display_name}!\nУ нас грустные новости(\nВы были админом на пикнике **{picnic.name}**. Этот пикник был удалён, а вы получили предупреждение по причине **{rule}**\nПикник не подлежит к восстановлению. Это ваше {active_count} из 5 предупреждение. На 5 предупреждении вы потеряете доступ к аккаунту. Вы можете отозвать это предупреждение, если вы были добавлены в админы не по своему желанию\nС уважением,\nМодерация Clody")

        for member in members:
            if member in users_to_warn:
                continue

            send_message(member, f"Привет\nПикник **{picnic_name}**, на котором вы находились, был удалён в связи с нарушениями правил. Мы понимаем, что вы не участвовали в его ведении, поэтому мы не даём вам предупреждение")

        for member_id in members:
            member = User.query.filter_by(id=member_id).first()
            if member is None:
                continue
            member_data = load_data(member)
            member_data["picnics"] = [p for p in (member_data.get("picnics") or []) if p != picnic_id]
            member.data = json.dumps(member_data)

        Comment.query.filter_by(picnic=picnic_id).delete()
        PMessage.query.filter_by(picnic=picnic_id).delete()
        PicnicReport.query.filter_by(picnic_id=picnic_id).delete()
        db.session.delete(picnic)
        db.session.commit()

        for member_id in members:
            socketio.emit("deleted_picnic", {"id": picnic_id}, to=member_id)
    else:
        db.session.delete(report)
        db.session.commit()

    return jsonify("Success"), 200

@app.route("/api/moderators/keys")
def moderator_keys():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    admins = User.query.filter_by(isadmin=True, isbot=False).all()

    return jsonify({str(a.id): a.public_key for a in admins if a.public_key}), 200

@app.route("/api/admin/report_context", methods=["POST"])
def report_context():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    if not user.isadmin:
        return jsonify("Forbidden"), 403

    report_id = request.json.get("report")
    if report_id is None:
        return jsonify("Bad Request"), 400

    report = Report.query.filter_by(id=report_id).first()
    if report is None:
        return jsonify("Not Found"), 404

    reported = BMessage.query.filter_by(id=report.message).first()
    if reported is None:
        return jsonify("Not Found"), 404

    if report.is_picnic:
        return jsonify("Not Found"), 404
    data = json.loads(report.data or "{}")
    if data.get("branch", reported.branch) != reported.branch:
        return jsonify("Not Found"), 404
    keys = (data.get("epoch_keys") or {}).get(str(uid), {})
    legacy = (data.get("keys") or {}).get(str(uid))
    if legacy and data.get("epoch"):
        keys[str(data["epoch"])] = legacy
    response = jsonify(branch=reported.branch, reported_id=reported.id, keys=keys)
    response.headers["Cache-Control"] = "no-store"
    return response, 200


@app.route("/api/message/report", methods=["POST"])
def send_report():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    if cooldown.get(uid) is not None:
        if cooldown.get(uid) > time.time():
            return jsonify("Cooldown"), 403

    message = request.json.get("message")
    ispicnic = bool(request.json.get("is_picnic"))
    keys = request.json.get("keys") or []
    epoch = request.json.get("epoch")

    if message is None:
        return jsonify("Bad Request"), 400

    if not ispicnic:
        message = BMessage.query.filter_by(id=message).first()
        if message is None:
            return jsonify("Not Found"), 404

        user = User.query.filter_by(id=uid).first()
        if message.branch not in json.loads(user.data)["branches"]:
            return jsonify("You aren't in this branch"), 403

        branch = db.session.get(Branch, message.branch)
        if not branch or uid not in branch.members:
            return jsonify("Forbidden"), 403
        if not isinstance(keys, list) or len(keys) > 4096:
            return jsonify("Invalid keys"), 400
        admin_ids = {a.id for a in User.query.filter_by(isadmin=True, isbot=False).all() if a.public_key}
        epochs = {r.epoch for r in BranchKey.query.filter_by(branch=branch.id, user=uid).all()}
        wrapped = {}
        for entry in keys:
            if not isinstance(entry, dict):
                return jsonify("Invalid key"), 400
            recipient = entry.get("user")
            version = entry.get("epoch", epoch)
            sealed = entry.get("wrapped_key")
            if (type(recipient) is not int or recipient not in admin_ids
                    or type(version) is not int or version not in epochs):
                continue
            if not isinstance(sealed, str) or not 0 < len(sealed) <= 4096 or sealed.count(".") != 1:
                return jsonify("Invalid wrapped key"), 400
            wrapped.setdefault(str(recipient), {})[str(version)] = sealed
        report_data = {"branch": branch.id, "epoch_keys": wrapped}
        if wrapped:
            rotate_after_epoch(branch)

        report = Report(message=message.id, author=uid, data=json.dumps(report_data))
        db.session.add(report)
        db.session.commit()

        cooldown[uid] = time.time()+3600
    else:
        message = PMessage.query.filter_by(id=message).first()
        if message is None:
            return jsonify("Not Found"), 404

        report_data = {
            "author": message.author,
            "picnic": message.picnic,
        }

        report = Report(message=message.id, author=uid, data=json.dumps(report_data), is_picnic=True)
        db.session.add(report)
        db.session.commit()

        cooldown[uid] = time.time() + 3600

    return jsonify("Success"), 200

@app.route("/api/picnic/report", methods=["POST"])
def send_picnic_report():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    if cooldown.get(uid) is not None:
        if cooldown.get(uid) > time.time():
            return jsonify("Cooldown"), 403

    id = request.json.get("id")
    if id is None:
        return jsonify("Bad Request"), 400

    picnic = Picnic.query.filter_by(id=id).first()
    if picnic is None:
        return jsonify("Not Found"), 404

    if PicnicReport.query.filter_by(picnic_id=id, author=uid).first():
        return jsonify("Вы уже жаловались на этот пикник"), 403

    report = PicnicReport(picnic_id=id, author=uid, created_at=int(time.time()))
    db.session.add(report)
    db.session.commit()

    cooldown[uid] = time.time()+3600
    return jsonify("Success"), 200

@app.route("/api/admin/check_reports")
def get_reports():
    uid = check_session(session, allow_bots=False)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()

    if not user.isadmin:
        return jsonify("Forbidden"), 403

    data = {"branches": [], "picnics": []}

    reports = Report.query.all()
    preports = PicnicReport.query.all()

    for report in reports:
        report_data = json.loads(report.data) if report.data else {}
        if report.is_picnic:
            message = PMessage.query.filter_by(id=report.message).first()
            picnic_id = message.picnic if message else report_data.get("picnic")
            picnic = Picnic.query.filter_by(id=picnic_id).first() if picnic_id is not None else None
            data["branches"].append({
                "id": report.id,
                "author": report.author,
                "message": report.message,
                "is_picnic": True,
                "picnic": picnic_id,
                "picnic_name": picnic.name if picnic else None,
                "message_author": message.author if message else report_data.get("author"),
                "content": message.content if message else None,
                "created_at": message.created_at if message else None,
                "cdn": (message.cdn or []) if message else [],
                "data": report_data,
            })
        else:
            message = BMessage.query.filter_by(id=report.message).first()
            data["branches"].append({
                "id": report.id,
                "author": report.author,
                "message": report.message,
                "is_picnic": False,
                "branch": message.branch if message else None,
                "has_keys": bool((report_data.get("epoch_keys") or {}).get(str(uid)) or (report_data.get("keys") or {}).get(str(uid))),
            })

    for report in preports:
        picnic = Picnic.query.filter_by(id=report.picnic_id).first()
        data["picnics"].append({
            "id": report.id,
            "picnic": report.picnic_id,
            "author": report.author,
            "created_at": report.created_at,
            "name": picnic.name if picnic else None,
            "avatar": picnic.avatar if picnic else None,
            "members_count": len(picnic.members or []) if picnic else 0,
            "exists": picnic is not None,
        })

    return jsonify(data), 200