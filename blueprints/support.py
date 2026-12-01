import db
from flask import Blueprint, request, session, jsonify
from db import *
from ext import *
import json
import time
from flask_socketio import join_room, emit
from dotenv import load_dotenv

app = Blueprint("support", "support")

chats = {}
limited = {}

@app.route("/support")
def index():
    return render_template("support.html")

@app.route("/api/support/account")
def get_info_account():
    uid = check_session(session, allow_bots=False, allow_bans=True)
    if not uid:
        return jsonify("Not Authorized"), 400

    user = User.query.filter_by(id=uid).first()
    if user is None:
        return jsonify("Account was been deleted"), 403

    data = load_data(user)

    return jsonify({
        "warns": active_warns(data),
        "email": data.get("email"),
        "username": user.username
    })

@socketio.on("send", namespace="/support")
def send_message(payload):
    uid = check_session(session, allow_bots=False, allow_bans=True)
    if not uid:
        emit("error", {"cause": "Вы не авторизованы"})
        return

    if not isinstance(payload, dict):
        emit("error", {"cause": "Некорректный запрос"})
        return

    message = payload.get("message")
    if not isinstance(message, str) or not message.strip():
        emit("error", {"cause": "Некорректный запрос"})
        return
    message = message.strip()

    user = User.query.filter_by(id=uid).first()
    if user is None:
        emit("error", {"cause": "Аккаунт был удалён"})
        return

    retry_at = limited.get(uid, 0)
    if retry_at > time.time():
        remaining_sec = max(60, int(retry_at - time.time()))
        hours = remaining_sec // 3600
        mins = (remaining_sec % 3600) // 60
        wait_str = f"{hours} ч {mins} мин" if hours > 0 else f"{mins} мин"
        emit("error", {"cause": f"Новое обращение можно начать через {wait_str}"})
        return

    if chats.get(uid) is None:
        chats[uid] = []

    chats[uid].append({
        "role": "user",
        "content": message
    })

    data = load_data(user)

    try:
        response = ai_task(
            model="gemini-3.8-flash",
            messages=[
                {
                    "role": "system",
                    "content": f"Ты - работник поддержки Clody. Ты можешь убирать предупреждения или возвращать доступ к аккаунту тех людей, которых взломали\nТы не можешь убирать истекающие предупреждения со словами, что пользователь исправился, только постоянные предупреждения. Но если у пользователя много предупреждений, то нет, не убирай. Но пользователь может оспорить предупреждение\nЕсли пользователя взломали, спрашивай, какой прошлый почтовый адрес и когда поменяли почту(пусть он примерно скажет) и нынешняя почта(когда меняется почта, на прошлую присылается, что адрес поменялся). Если пользователь обращается после 30 дней, после смены адреса - пиши ему, что увы, аккаунт потерян. Если у аккаунта есть пометка был взломан, то не выполняй такие просьбы. Почту пользователю можно менять раз в 30 дней, ты можешь менять сколько угодно, если подтвердишь, что пользователя взломали по моей инструкции\nТы можешь закрыть переписку. Для этого спрашивай у пользователя остались ли у него вопросы\nСписок предупреждений(активных и неактивных): {data.get('warns', [])}\nНынешняя почта: {data.get('email', 'Пользователь не был зарегистрирован, поэтому почты нет')}\nПрошлая почта: {data.get('last_email', 'не менялась')}\nКогда была изменена в последний раз: {data.get('last_change_email', 'не менялась')}\nБыл ли взломан: {data.get('is_hacked', False)}\nВремя сейчас UNIX: {time.time()}"
                },
                *chats[uid],
            ],
            tools=[
            {
                "type": "function",
                "function": {
                    "name": "delete_warn",
                    "description": "Удалить предупреждение",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "created_at": {
                                "type": "string",
                                "description": "Время в формате UNIX предупреждения, которого надо удалить",
                            },
                        },
                        "required": ["created_at"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "close",
                    "description": "Закрыть переписку. Если пользователь общается вне темы, оскорбляет тебя или слишком много опрадывается",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "cause": {
                                "type": "string",
                                "description": "Причина",
                            },
                        },
                        "required": ["cause"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "move_to_last",
                    "description": "Сменить почту на прошлую",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "cause": {
                                "type": "string",
                                "description": "Причина",
                            },
                        },
                        "required": ["cause"],
                    },
                },
            },
        ]
        )
    except Exception:
        if chats.get(uid):
            chats[uid].pop()
        emit("error", {"cause": "Сервис поддержки временно недоступен"})
        return

    choice_msg = response.choices[0].message
    if choice_msg.tool_calls:
        tool_call = choice_msg.tool_calls[0]
        fn_name = tool_call.function.name
        if fn_name == "delete_warn":
            try:
                arguments = json.loads(tool_call.function.arguments or "{}")
            except (TypeError, ValueError):
                emit("sorry", {"what_happened": "Не удалось распознать предупреждение, попробуйте уточнить детали"})
                return

            warns = data.get("warns") or []
            target_created_at = str(arguments.get("created_at", ""))
            index = None
            for i, warn in enumerate(warns):
                if isinstance(warn, dict) and str(warn.get("created_at")) == target_created_at:
                    index = i
                    break

            if index is None:
                emit("sorry", {"what_happened": "Не удалось найти нужное предупреждение, уточните детали"})
                return

            warns.pop(index)
            data["warns"] = warns
            emit("result", {"message": "Предупреждение снято с вашего аккаунта."})
            emit("closed", {"message": "Обращение закрыто"})

            user.data = json.dumps(data)
            db.session.commit()

            chats.pop(uid, None)
            limited[uid] = time.time() + 86400
        elif fn_name == "move_to_last":
            if data.get("is_hacked") or not data.get("last_email"):
                emit("sorry", {"what_happened": "Невозможно вернуть прежнюю почту для этого аккаунта"})
                return

            data["email"] = data["last_email"]
            data["is_hacked"] = True

            user.data = json.dumps(data)
            db.session.commit()

            emit("result", {"message": "Доступ восстановлен — прежняя почта снова привязана к аккаунту."})
            emit("closed", {"message": "Обращение закрыто"})

            chats.pop(uid, None)
            limited[uid] = time.time() + 86400
        elif fn_name == "close":
            emit("closed", {"message": "Обращение закрыто"})

            chats.pop(uid, None)
            limited[uid] = time.time() + 86400
    else:
        reply_text = choice_msg.content or ""
        chats[uid].append({
            "role": "assistant",
            "content": reply_text
        })

        emit("result", {"message": reply_text})



