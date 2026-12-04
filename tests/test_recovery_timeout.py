import os
import sys
import socket
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(
    0,
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "mailserver")
    )
)

import attachments

from store import (
    init_db,
    create_user,
    save_mail,
    list_mails
)


class RecoveryTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(
            self.temp_dir.name,
            "test_recovery.db"
        )

        init_db(self.db_path)
        create_user(self.db_path, "sara", "pass123")

    def tearDown(self):
        self.temp_dir.cleanup()

    def sample_mail(self, msg_id):
        return {
            "msg_id": msg_id,
            "from": "ali@example.com",
            "to": "sara@example.com",
            "subject": "Test Email",
            "body": "Recovery Test",
            "attachments": []
        }

    def test_incomplete_mail_recovery_after_restart(self):
        incomplete = self.sample_mail("incomplete-001")
        complete = self.sample_mail("complete-001")

        self.assertEqual(
            save_mail(self.db_path, incomplete, complete=False),
            "ok"
        )

        self.assertEqual(
            save_mail(self.db_path, complete),
            "ok"
        )

        # Simulate server restart.
        init_db(self.db_path)

        inbox = list_mails(self.db_path, "sara")
        message_ids = [mail["msg_id"] for mail in inbox]

        self.assertNotIn("incomplete-001", message_ids)
        self.assertIn("complete-001", message_ids)

        # The same ID can be used again after recovery.
        self.assertEqual(
            save_mail(self.db_path, incomplete),
            "ok"
        )

    def test_attachment_timeout_and_socket_restore(self):
        class FakeSocket:
            def __init__(self):
                self.timeout = 37
                self.timeout_history = []

            def gettimeout(self):
                return self.timeout

            def settimeout(self, value):
                self.timeout = value
                self.timeout_history.append(value)

        fake_socket = FakeSocket()

        attachment_info = [{
            "name": "test.txt",
            "size": 1,
            "sha256": "a" * 64
        }]

        with patch(
            "attachments._recv_exact_to_file",
            side_effect=socket.timeout
        ):
            result = attachments.receive_attachments(
                fake_socket,
                attachment_info,
                self.temp_dir.name
            )

        self.assertEqual(result, (False, "timeout", []))
        self.assertEqual(fake_socket.timeout_history, [10, 37])
        self.assertEqual(fake_socket.gettimeout(), 37)


if __name__ == "__main__":
    unittest.main(verbosity=2)