from flask_sqlalchemy import SQLAlchemy
import json

db = SQLAlchemy()

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(), unique=True, nullable=False)
    password = db.Column(db.String(), nullable=True)
    data = db.Column(db.String(), nullable=False, default="{}")
    display_name = db.Column(db.String(), nullable=False)
    avatar = db.Column(db.String(), nullable=True)
    isadmin = db.Column(db.Boolean(), nullable=False, default=False)
    isbot = db.Column(db.Boolean(), nullable=False, default=False)
    public_key = db.Column(db.String(), nullable=True)
    wrapped_private_key = db.Column(db.String(), nullable=True)
    key_salt = db.Column(db.String(), nullable=True)
    recovery_private_key = db.Column(db.String(), nullable=True)
    recovery_salt = db.Column(db.String(), nullable=True)
    recovery_auth = db.Column(db.String(), nullable=True)

class BranchKey(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    branch = db.Column(db.Integer(), nullable=False)
    user = db.Column(db.Integer(), nullable=False)
    epoch = db.Column(db.Integer(), nullable=False, default=1)
    wrapped_key = db.Column(db.String(), nullable=False)

class Branch(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(), nullable=True)
    members = db.Column(db.PickleType(), nullable=False, default=list)
    messages = db.Column(db.PickleType(), nullable=False, default=list)
    data = db.Column(db.String(), nullable=False, default="{}")
    ispm = db.Column(db.Boolean(), nullable=False)
    owner = db.Column(db.Integer(), nullable=False)
    picnic = db.Column(db.Integer(), nullable=True)

class BMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    branch = db.Column(db.Integer(), nullable=False)
    cdn = db.Column(db.PickleType(), nullable=False, default=list)
    content = db.Column(db.PickleType(), nullable=False, default=str)
    read = db.Column(db.PickleType(), nullable=False, default=list)
    data = db.Column(db.String(), nullable=False, default="{}")
    created_at = db.Column(db.Integer(), nullable=False)
    edited = db.Column(db.Boolean(), nullable=False, default=False)
    author = db.Column(db.Integer(), nullable=False)

class Picnic(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(), nullable=False)
    avatar = db.Column(db.String(), nullable=True)
    members = db.Column(db.PickleType(), nullable=False, default=list)
    bans = db.Column(db.PickleType(), nullable=False, default=list)
    messages = db.Column(db.PickleType(), nullable=False, default=list)
    comments = db.Column(db.PickleType(), nullable=True)
    admins = db.Column(db.PickleType(), nullable=False, default=list)
    data = db.Column(db.String(), nullable=False, default="{}")
    link = db.Column(db.String(), nullable=True)
    branch = db.Column(db.Integer(), nullable=True)
    owner = db.Column(db.Integer(), nullable=False)

class PMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    picnic = db.Column(db.Integer(), nullable=False)
    cdn = db.Column(db.PickleType(), nullable=False, default=list)
    content = db.Column(db.PickleType(), nullable=False, default=list)
    read = db.Column(db.PickleType(), nullable=False, default=list)
    data = db.Column(db.String(), nullable=False, default="{}")
    created_at = db.Column(db.Integer(), nullable=False)
    edited = db.Column(db.Boolean(), nullable=False, default=False)
    author = db.Column(db.Integer(), nullable=False)

class Comment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    picnic = db.Column(db.Integer(), nullable=False)
    message = db.Column(db.Integer(), nullable=False)
    content = db.Column(db.String(), nullable=False)
    likes = db.Column(db.PickleType(), nullable=False, default=list)
    answer_to = db.Column(db.Integer(), nullable=True)
    created_at = db.Column(db.Integer(), nullable=False)
    edited = db.Column(db.Boolean(), nullable=False, default=False)
    author = db.Column(db.Integer(), nullable=False)

class Report(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    message = db.Column(db.Integer, nullable=False)
    is_picnic = db.Column(db.Boolean(), nullable=False, default=False)
    data = db.Column(db.String(), nullable=False, default="{}")
    author = db.Column(db.Integer(), nullable=False)

class PicnicReport(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    picnic_id = db.Column(db.Integer, nullable=False)
    author = db.Column(db.Integer(), nullable=True)
    created_at = db.Column(db.Integer(), nullable=True)

class Reaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ispicnic = db.Column(db.Boolean(), nullable=False, default=False)
    message = db.Column(db.Integer(), nullable=False)
    emoji = db.Column(db.String(), nullable=False)
    author = db.Column(db.Integer(), nullable=False)

class Bot(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    owner = db.Column(db.Integer, nullable=False)
    token = db.Column(db.String(), nullable=False)
    user = db.Column(db.Integer, nullable=False)
    data = db.Column(db.String(), nullable=False, default="{}")

class Polls(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(), nullable=False)
    ending_at = db.Column(db.Integer(), nullable=False)
    options = db.Column(db.String(), nullable=False)
    allowed_vote_multiple_options = db.Column(db.Boolean(), nullable=False)
    is_picnic = db.Column(db.Boolean(), nullable=False)
    message = db.Column(db.Integer, nullable=False)

class PlannedConf(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    author = db.Column(db.Integer(), nullable=False)
    settings = db.Column(db.String(), nullable=False)
    interesting = db.Column(db.String(), nullable=False, default="[]")
    starts_at = db.Column(db.Integer(), nullable=True)

class Device(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    account = db.Column(db.Integer(), nullable=True)
    ip = db.Column(db.String(), nullable=False)

class Rewind(db.Model):
    uid = db.Column(db.Integer, primary_key=True)
    year = db.Column(db.Integer, primary_key=True)
    data = db.Column(db.String(), nullable=False, default="{}")
    read = db.Column(db.Boolean, nullable=False, default=False)

class EmojiPack(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(), nullable=False)
    author = db.Column(db.Integer, nullable=False)
    using = db.Column(db.Integer, nullable=False, default=0)
    emojies = db.Column(db.String(), nullable=False, default="[]")

class Chat(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(), nullable=True)
    link = db.Column(db.String(), nullable=True)
    data = db.Column(db.String(), nullable=False, default="{}")
    owner = db.Column(db.Integer(), nullable=False)
    picnic = db.Column(db.Integer(), nullable=True)
    members = db.Column(db.PickleType(), nullable=False, default=list)
    admin = db.Column(db.PickleType(), nullable=False, default=list)

class CMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    chat = db.Column(db.Integer(), nullable=False)
    theme = db.Column(db.String(), nullable=False)
    cdn = db.Column(db.PickleType(), nullable=False, default=list)
    content = db.Column(db.PickleType(), nullable=False, default=str)
    data = db.Column(db.String(), nullable=False, default="{}")
    created_at = db.Column(db.Integer(), nullable=False)
    edited = db.Column(db.Boolean(), nullable=False, default=False)
    author = db.Column(db.Integer(), nullable=False)

def reset_online_status():
    changed = False
    for user in User.query.all():
        try:
            data = json.loads(user.data) if user.data else {}
        except ValueError:
            data = {}

        if data.get("online"):
            data["online"] = False
            user.data = json.dumps(data)
            changed = True

    if changed:
        db.session.commit()

def migrate_columns():
    from sqlalchemy import text, inspect

    inspector = inspect(db.engine)
    existing = {c["name"] for c in inspector.get_columns("user")}

    for column in ("public_key", "wrapped_private_key", "key_salt", "recovery_private_key",
                   "recovery_salt", "recovery_auth"):
        if column not in existing:
            db.session.execute(text(f'ALTER TABLE "user" ADD COLUMN {column} VARCHAR'))

    picnic_cols = {c["name"] for c in inspector.get_columns("picnic")}
    if "branch" not in picnic_cols:
        db.session.execute(text('ALTER TABLE picnic ADD COLUMN branch INTEGER'))

    branch_cols = {c["name"] for c in inspector.get_columns("branch")}
    if "picnic" not in branch_cols:
        db.session.execute(text('ALTER TABLE branch ADD COLUMN picnic INTEGER'))

    report_cols = {c["name"] for c in inspector.get_columns("report")}
    if "is_picnic" not in report_cols:
        db.session.execute(text('ALTER TABLE report ADD COLUMN is_picnic BOOLEAN NOT NULL DEFAULT 0'))

    bot_cols = {c["name"] for c in inspector.get_columns("bot")}
    if "data" not in bot_cols:
        db.session.execute(text("ALTER TABLE bot ADD COLUMN data VARCHAR NOT NULL DEFAULT '{}'"))

    db.session.commit()


def init_app(app):
    db.init_app(app)
    with app.app_context():
        db.create_all()
        migrate_columns()
        reset_online_status()

