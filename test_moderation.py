import base64
import threading
import unittest
from unittest.mock import Mock, patch

from flask import Flask
from blueprints import bmessages, pmessages
from db import db, BMessage, Branch, PMessage, User
import ext


class ModerationTests(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__)
        app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI="sqlite://", SECRET_KEY="test")
        db.init_app(app)
        for module in (bmessages, pmessages):
            app.register_blueprint(module.app)
            self.enterContext(patch.object(module, "check_session", return_value=1))
        self.enterContext(app.app_context())
        self.client = app.test_client()
        self.emit = self.enterContext(patch.object(ext.socketio, "emit"))
        self.enterContext(patch.object(ext, "send_message"))
        self.enterContext(patch.dict("os.environ", OPEN_AI_KEY="test"))
        ai = self.enterContext(patch.object(ext.oa, "OpenAI"))
        self.create = ai.return_value.__enter__.return_value.moderations.create
        self.verdict = Mock(flagged=True)
        self.verdict.categories.model_dump.return_value = {"illicit": True}
        self.entered = threading.Event()
        self.release = threading.Event()
        self.workers = []

        def delayed(**kwargs):
            self.workers.append(threading.current_thread())
            self.entered.set()
            if not self.release.wait(5):
                raise TimeoutError()
            return Mock(results=[self.verdict])

        self.create.side_effect = delayed
        db.create_all()
        db.session.add(User(id=1, username="a", display_name="A", data='{"branches":[1,2]}'))
        self.keys = {}
        for bid in (1, 2):
            branch = Branch(id=bid, members=[1], owner=1, ispm=True)
            db.session.add(branch)
            db.session.commit()
            key, epoch = ext.ensure_server_branch_key(branch)
            self.keys[bid] = dict(key=base64.b64encode(key).decode(), epoch=epoch)

    def finish(self):
        self.assertTrue(self.entered.wait(3))
        self.release.set()
        for worker in self.workers:
            self.assertIsNot(worker, threading.current_thread())
            worker.join(3)
            self.assertFalse(worker.is_alive())
        db.session.remove()

    def send(self):
        response = self.client.post("/api/bm/create", json=dict(branch=1, content="original", room_key=self.keys[1]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.entered.wait(3))
        self.assertTrue(self.workers[0].is_alive())
        self.assertNotEqual(response.json["content"], "original")
        return response.json["id"]

    def test_late_violation(self):
        mid = self.send()
        self.assertIsNotNone(db.session.get(BMessage, mid))
        self.finish()
        self.assertIsNone(db.session.get(BMessage, mid))
        self.assertEqual([c.args[0] for c in self.emit.call_args_list],
                         ["new_bmessage", "delete_bmessage", "issued_warn"])

    def test_edit_wins(self):
        mid = self.send()
        with patch.object(bmessages, "spawn_check_message") as scheduled:
            response = self.client.post("/api/bm/edit", json=dict(id=mid, new_content="edited", room_key=self.keys[1]))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(scheduled.call_args.args[0], "edited")
        self.finish()
        row = db.session.get(BMessage, mid)
        self.assertEqual(ext.decrypt_branch_message(1, 1, row.content), "edited")
        self.assertNotIn("warns", ext.load_data(db.session.get(User, 1)))

    def test_unavailable(self):
        self.verdict.flagged = False
        original = self.create.side_effect

        def offline(**kwargs):
            original(**kwargs)
            raise ext.oa.OpenAIError("offline")

        self.create.side_effect = offline
        with self.assertLogs(level="ERROR"):
            mid = self.send()
            self.finish()
        self.assertIsNotNone(db.session.get(BMessage, mid))

    def test_forward_checked_once(self):
        db.session.add(PMessage(id=1, picnic=1, author=1, created_at=1))
        db.session.commit()
        response = self.client.post("/api/pm/resend", json=dict(id=1, b_ids=[1,2], content="note", room_keys=self.keys))
        self.assertEqual(response.status_code, 200)
        self.finish()
        self.create.assert_called_once()
        self.assertEqual(BMessage.query.count(), 0)
        self.assertEqual(len(ext.load_data(db.session.get(User, 1))["warns"]), 1)
