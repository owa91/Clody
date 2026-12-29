import base64
import unittest
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from flask import Flask
from db import db, Branch, BranchKey, User, BMessage
from blueprints import keys, bmessages
import ext


class BranchKeyRotationTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI="sqlite://", SECRET_KEY="first-test-key")
        db.init_app(app)
        for module in (keys, bmessages):
            app.register_blueprint(module.app)
            self.enterContext(patch.object(module, "check_session", return_value=1))
        self.enterContext(app.app_context())
        self.enterContext(patch.object(ext.socketio, "emit"))
        self.enterContext(patch.object(bmessages, "spawn_check_message"))
        self.client = app.test_client()
        self.app = app
        db.create_all()
        self.private = ec.generate_private_key(ec.SECP256R1())
        public = self.private.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        db.session.add(User(id=1, username="user", display_name="User", data='{"branches":[1]}',
                            public_key=base64.b64encode(public).decode()))
        db.session.add(Branch(id=1, members=[1], owner=1, ispm=True))
        db.session.commit()

    def prepare(self):
        response = self.client.post("/api/keys/branch/send", json={"branch": 1})
        self.assertEqual(response.status_code, 200)
        info = response.json
        pub, sealed = info["wrapped_key"].split(".")
        peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.b64decode(pub))
        raw = ext.aes_decrypt(self.private.exchange(ec.ECDH(), peer), sealed)
        return {"key": base64.b64encode(raw).decode(), "epoch": info["epoch"]}

    def send(self, key, content):
        return self.client.post("/api/bm/create", json={"branch": 1, "room_key": key, "content": content})

    def test_new_secret_keeps_prior_messages_and_envelopes(self):
        first = self.prepare()
        self.assertEqual(self.send(first, "before").status_code, 200)
        old = {r.id: r.wrapped_key for r in BranchKey.query.all()}
        self.app.secret_key = "second-test-key"
        self.assertEqual(self.send(first, "stale").status_code, 409)
        second = self.prepare()
        self.assertGreater(second["epoch"], first["epoch"])
        self.assertEqual(second, self.prepare())
        self.assertEqual(self.send(second, "after").status_code, 200)
        for rid, value in old.items():
            self.assertEqual(db.session.get(BranchKey, rid).wrapped_key, value)
        before, after = BMessage.query.order_by(BMessage.id).all()
        self.assertEqual(ext.aes_decrypt(base64.b64decode(first["key"]), before.content), b"before")
        self.assertEqual(ext.aes_decrypt(base64.b64decode(second["key"]), after.content), b"after")

    def test_read_does_not_rotate_unavailable_key(self):
        self.prepare()
        BranchKey.query.filter_by(user=1).delete()
        db.session.commit()
        self.app.secret_key = "different-test-key"
        response = self.client.post("/api/keys/branch", json={"branch": 1})
        self.assertEqual(response.json, {"keys": []})
        self.assertEqual(BranchKey.query.count(), 1)
