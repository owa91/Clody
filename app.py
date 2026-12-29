import eventlet
eventlet.monkey_patch()

from flask import Flask, send_file
import db
import ext
import ratelimit
from ext import socketio
from blueprints import static, login, friends, branches, bmessages, cdn, settings, bcall, adminpanel, picnics, pmessages, comments, gifs, reactions, bots, keys, recovery, polls, conf, support, feed, verification, emoji, oauth, interactions, analytics
import os
import sys
import subprocess
from datetime import timedelta
from werkzeug.middleware.proxy_fix import ProxyFix

# ext loads the project .env before initializing its API clients.
secret_key = os.getenv("SECRET_KEY")
if not secret_key or not secret_key.strip():
    raise RuntimeError("SECRET_KEY is required. Restore the existing value in the environment or .env.")

DEBUG = False

def spawn_voice_server():
    if not DEBUG or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        subprocess.Popen(
            [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_server.py")]
        )


spawn_voice_server()

app = Flask(__name__)
app.json.sort_keys = False

app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///database.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)

app.secret_key = secret_key
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)
db.init_app(app)
ext.init_app(app)

app.register_blueprint(static.app)
app.register_blueprint(login.app)
app.register_blueprint(friends.app)
app.register_blueprint(branches.app)
app.register_blueprint(bmessages.app)
app.register_blueprint(cdn.app)
app.register_blueprint(settings.app)
app.register_blueprint(bcall.app)
app.register_blueprint(adminpanel.app)
app.register_blueprint(picnics.app)
app.register_blueprint(pmessages.app)
app.register_blueprint(comments.app)
app.register_blueprint(gifs.app)
app.register_blueprint(reactions.app)
app.register_blueprint(bots.app)
app.register_blueprint(keys.app)
app.register_blueprint(recovery.app)
app.register_blueprint(polls.app)
app.register_blueprint(conf.app)
app.register_blueprint(support.app)
app.register_blueprint(feed.app)
app.register_blueprint(verification.app)
app.register_blueprint(emoji.app)
app.register_blueprint(oauth.app)
app.register_blueprint(interactions.app)
app.register_blueprint(analytics.app)

(
    ratelimit.HttpLimits(default_per_minute=400, default_burst=60)
    .exempt("/socket.io")
    .route("/api/login", 10, burst=5)
    .route("/api/quick-login/create", 15, burst=5)
    .route("/api/quick-login/approve", 10, burst=5)
    .route("/api/quick-login/verify", 15, burst=6)
    .route("/api/register", 5, burst=3)
    .route("/api/auth/params", 30, burst=10)
    .route("/api/recovery/start", 5, burst=3)
    .route("/api/recovery/code", 5, burst=3)
    .route("/api/recovery/email", 5, burst=3)
    .route("/api/recovery/email_verify", 10, burst=5)
    .route("/api/recovery/reset", 5, burst=3)
    .route("/api/keys/init", 10, burst=5)
    .route("/api/keys/rewrap", 10, burst=5)
    .route("/api/verification/login", 5, burst=3)
    .route("/api/verification/set_email", 5, burst=3)
    .route("/api/settings/set_email", 5, burst=3)
    .route("/api/verification", 10, burst=5)
    .route("/api/cdn/avatars/upload", 5, burst=3)
    .route("/api/cdn/benches/upload", 30, burst=10)
    .route("/api/cdn/benches/gif", 30, burst=10)
    .route("/api/cdn/picnics/upload", 30, burst=10)
    .route("/api/gifs/search", 60, burst=20)
    .route("/api/message/report", 10, burst=5)
    .route("/api/picnic/report", 10, burst=5)
    .route("/api/bot/create", 10, burst=3)
    .route("/api/reaction/create", 60, burst=20)
    .route("/api/reaction/delete", 60, burst=20)
    .route("/api/picnic/create", 5, burst=3)
    .route("/api/picnic/search", 30, burst=10)
    .route("/api/feed/get_posts", 30, burst=10)
    .route("/api/emojipack/create", 1, burst=1)
    .route("/api/emojipack/delete", 5, burst=1)
    .route("/api/emojiespack/find", 50, burst=30)
    .route("/cdn/", 600, burst=200)
    .init_app(app)
)

app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024

@app.after_request
def add_header(response):
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '-1'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@app.route("/favicon.ico")
def get_favicon():
    return send_file("favicon.ico")

socketio.run(app, debug=DEBUG, host="0.0.0.0", port=20001)