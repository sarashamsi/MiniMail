import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mailserver"))

from store import Store

ATT = [{"name": "a.txt", "size": 1, "sha256": "0" * 64}]
MAIL = {
    "msg_id": "11111111-1111-4111-8111-111111111111",
    "from": "alice@a.test",
    "to": "bob@b.test",
    "subject": "s",
    "body": "b",
    "attachments": ATT,
}


class StoreEdgeCaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "m.db")
        self.att_dir = os.path.join(self.tmp.name, "att")
        self.store = Store(self.db, self.att_dir)
        self.store.create_user("bob", "pw")

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_mail_while_transfer_in_progress_is_conflict(self):
        self.assertEqual(self.store.save_mail(MAIL, complete=False), "ok")
        self.assertEqual(self.store.save_mail(MAIL), "conflict")

    def test_same_mail_after_complete_is_duplicate(self):
        self.store.save_mail(MAIL, complete=False)
        self.store.mark_complete(MAIL["msg_id"])
        self.assertEqual(self.store.save_mail(MAIL), "duplicate")

    def test_resend_allowed_after_discard(self):
        self.store.save_mail(MAIL, complete=False)
        self.assertTrue(self.store.discard_mail(MAIL["msg_id"]))
        self.assertEqual(self.store.save_mail(MAIL, complete=False), "ok")

    def test_duplicate_and_conflict_survive_delete_and_restart(self):
        self.store.save_mail(MAIL)
        self.assertTrue(self.store.delete_mail("bob", MAIL["msg_id"]))
        restarted = Store(self.db, self.att_dir)
        self.assertEqual(restarted.save_mail(MAIL), "duplicate")
        other = dict(MAIL, body="different")
        self.assertEqual(restarted.save_mail(other), "conflict")
        self.assertEqual(restarted.list_mails("bob"), [])

    def test_resend_after_crash_with_stale_attachment_folder(self):
        # crash happened after files were moved but before the mail completed
        self.store.save_mail(MAIL, complete=False)
        os.makedirs(os.path.join(self.att_dir, MAIL["msg_id"]))
        restarted = Store(self.db, self.att_dir)  # drops the incomplete mail
        self.assertEqual(restarted.save_mail(MAIL, complete=False), "ok")
        temp = os.path.join(self.tmp.name, "t")
        with open(temp, "wb") as f:
            f.write(b"x")
        saved = restarted.persist_attachments(MAIL["msg_id"], ATT, [temp])
        self.assertTrue(os.path.isfile(saved[0]["path"]))


if __name__ == "__main__":
    unittest.main()
