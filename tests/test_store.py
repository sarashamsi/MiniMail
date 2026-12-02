
import os
import sys
import unittest

sys.path.insert(
    0,
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "mailserver")
    )
)

from store import (
    init_db,
    create_user,
    check_login,
    save_mail,
    list_mails,
    get_mail,
    mark_read,
    delete_mail,
    mark_complete,
    discard_mail
)


class StoreTests(unittest.TestCase):

    def setUp(self):
        self.db_path = "data/test_store.db"

        if os.path.exists(self.db_path):
            os.remove(self.db_path)

        init_db(self.db_path)
        create_user(self.db_path, "sara", "pass123")

    def tearDown(self):
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    def sample_mail(self, msg_id="mail-001"):
        return {
            "msg_id": msg_id,
            "from": "ali@example.com",
            "to": "sara@example.com",
            "subject": "Test Email",
            "body": "Hello Sara",
            "attachments": []
        }

    def test_user_registration_and_login(self):
        self.assertTrue(check_login(self.db_path, "sara", "pass123"))
        self.assertFalse(check_login(self.db_path, "sara", "wrong"))
        self.assertFalse(create_user(self.db_path, "sara", "another"))

    def test_save_and_duplicate_mail(self):
        mail = self.sample_mail()

        self.assertEqual(save_mail(self.db_path, mail), "ok")
        self.assertEqual(save_mail(self.db_path, mail), "duplicate")

        changed = mail.copy()
        changed["body"] = "Different content"

        self.assertEqual(save_mail(self.db_path, changed), "conflict")

    def test_list_and_get_mail(self):
        mail = self.sample_mail()
        self.assertEqual(save_mail(self.db_path, mail), "ok")

        inbox = list_mails(self.db_path, "sara")

        self.assertEqual(len(inbox), 1)
        self.assertFalse(inbox[0]["read"])

        fetched = get_mail(self.db_path, "sara", "mail-001")

        self.assertEqual(fetched["body"], "Hello Sara")
        self.assertIsNone(get_mail(self.db_path, "other", "mail-001"))

    def test_mark_read_and_delete(self):
        mail = self.sample_mail()
        save_mail(self.db_path, mail)

        self.assertTrue(mark_read(self.db_path, "sara", "mail-001"))
        self.assertTrue(get_mail(self.db_path, "sara", "mail-001")["read"])

        self.assertTrue(delete_mail(self.db_path, "sara", "mail-001"))
        self.assertIsNone(get_mail(self.db_path, "sara", "mail-001"))

    def test_incomplete_mail(self):
        mail = self.sample_mail("mail-002")

        self.assertEqual(
            save_mail(self.db_path, mail, complete=False),
            "ok"
        )

        self.assertIsNone(get_mail(self.db_path, "sara", "mail-002"))

        self.assertTrue(mark_complete(self.db_path, "mail-002", "sara"))
        self.assertIsNotNone(get_mail(self.db_path, "sara", "mail-002"))

    def test_discard_incomplete_mail(self):
        mail = self.sample_mail("mail-003")

        self.assertEqual(
            save_mail(self.db_path, mail, complete=False),
            "ok"
        )

        self.assertTrue(discard_mail(self.db_path, "mail-003", "sara"))
        self.assertIsNone(get_mail(self.db_path, "sara", "mail-003"))

        self.assertEqual(
            save_mail(self.db_path, mail, complete=False),
            "ok"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
