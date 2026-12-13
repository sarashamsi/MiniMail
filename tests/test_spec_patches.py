"""Tests for: SEND errors carry msg_id, client retry reuses msg_id, server logs transfer failures."""
import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "client"))

from client import MiniMailClient, MiniMailError, send_message, recv_message  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class SpecPatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        cls.logfile = os.path.join(cls.tmp.name, "server.log")
        env = dict(os.environ, DOMAIN="a.test", LISTEN_PORT=str(cls.port),
                   DATA_DIR=os.path.join(cls.tmp.name, "data"))
        cls.log = open(cls.logfile, "w")
        cls.server = subprocess.Popen(
            [sys.executable, "server.py"], cwd=os.path.join(ROOT, "mailserver"),
            env=env, stdout=cls.log, stderr=subprocess.STDOUT)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")
        c = MiniMailClient("127.0.0.1", cls.port)
        c.register("alice", "pw")
        c.register("bob", "pw")
        c.quit()

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(timeout=5)
        cls.log.close()
        cls.tmp.cleanup()

    def login(self, name="alice"):
        c = MiniMailClient("127.0.0.1", self.port)
        self.addCleanup(c.quit)
        c.login(name, "pw")
        return c

    def read_log(self):
        time.sleep(0.2)
        with open(self.logfile) as f:
            return f.read()

    def test_send_error_contains_msg_id(self):
        c = self.login()
        mid = str(uuid.uuid4())
        send_message(c.sock, {"type": "SEND", "msg_id": mid, "to": "ghost@a.test",
                              "subject": "s", "body": "b"})
        reply = recv_message(c.sock)
        self.assertEqual((reply["type"], reply["code"], reply.get("msg_id")), ("SEND", 550, mid))

    def test_retry_reuses_msg_id_and_creates_no_duplicate(self):
        c = self.login()
        with self.assertRaises(MiniMailError):
            c.send("ghost@a.test", "s", "b")
        failed_id = c.last_failed["msg_id"]
        # the same mail now to an existing user, re-using the failed id
        c.send("bob@a.test", "s", "b", msg_id=failed_id)
        self.assertIsNone(c.last_failed)
        c.send("bob@a.test", "s", "b", msg_id=failed_id)      # duplicate => still 200
        bob = self.login("bob")
        ids = [m["msg_id"] for m in bob.list_mails()]
        self.assertEqual(ids.count(failed_id), 1)

    def test_retry_last_uses_original_id(self):
        c = self.login()
        with self.assertRaises(MiniMailError):
            c.send("ghost@a.test", "retry-test", "b")
        original = c.last_failed["msg_id"]
        self.assertEqual(c.last_failed["msg_id"], original)
        with self.assertRaises(MiniMailError):
            c.retry_last()
        self.assertEqual(c.last_failed["msg_id"], original)

    def test_hash_mismatch_is_logged_with_msg_id(self):
        c = self.login()
        mid = str(uuid.uuid4())
        send_message(c.sock, {"type": "SEND", "msg_id": mid, "to": "bob@a.test",
                              "subject": "s", "body": "b",
                              "attachments": [{"name": "x.txt", "size": 3, "sha256": "0" * 64}]})
        self.assertEqual(recv_message(c.sock)["code"], 202)
        c.sock.sendall(b"abc")
        reply = recv_message(c.sock)
        self.assertEqual((reply["code"], reply.get("msg_id")), (451, mid))
        log = self.read_log()
        self.assertIn(mid, log)
        self.assertIn("sha256 mismatch", log)

    def test_successful_operations_are_logged(self):
        c = self.login()
        mid = c.send("bob@a.test", "logged", "b")
        log = self.read_log()
        self.assertIn("LOGIN ok user=alice", log)
        self.assertIn("SEND msg_id=%s" % mid, log)


if __name__ == "__main__":
    unittest.main()
