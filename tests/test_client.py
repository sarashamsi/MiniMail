import contextlib
import csv
import hashlib
import io
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "client"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import measure_transfer
from client import MiniMailClient, MiniMailError, main as client_main, recv_message, send_message


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        env = dict(os.environ, DOMAIN="a.test", LISTEN_PORT=str(cls.port),
                   DATA_DIR=os.path.join(cls.tmp.name, "data"))
        cls.server = subprocess.Popen(
            [sys.executable, "server.py"], cwd=os.path.join(ROOT, "mailserver"),
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(timeout=5)
        cls.tmp.cleanup()

    def connect(self):
        c = MiniMailClient("127.0.0.1", self.port)
        self.addCleanup(c.quit)
        return c

    def account(self, name):
        c = self.connect()
        c.register(name, "pw-" + name)
        c.login(name, "pw-" + name)
        return c

    def test_register_login_errors(self):
        c = self.connect()
        c.register("dup", "pw")
        with self.assertRaises(MiniMailError) as cm:
            c.register("dup", "pw")
        self.assertEqual(cm.exception.code, 409)
        with self.assertRaises(MiniMailError) as cm:
            c.login("dup", "wrong")
        self.assertEqual(cm.exception.code, 401)
        with self.assertRaises(MiniMailError) as cm:
            c.login("nobody", "pw")
        self.assertEqual(cm.exception.code, 401)

    def test_commands_need_login(self):
        c = self.connect()
        with self.assertRaises(MiniMailError) as cm:
            c.list_mails()
        self.assertEqual(cm.exception.code, 403)

    def test_send_list_fetch_delete(self):
        alice, bob = self.account("alice1"), self.account("bob1")
        msg_id = alice.send("bob1@a.test", "Hello", "first mail")
        inbox = bob.list_mails()
        self.assertEqual([m["msg_id"] for m in inbox], [msg_id])
        self.assertFalse(inbox[0]["read"])
        self.assertEqual(inbox[0]["from"], "alice1@a.test")

        mail, saved = bob.fetch(msg_id, self.tmp.name)
        self.assertEqual((mail["subject"], mail["body"], saved), ("Hello", "first mail", []))
        self.assertTrue(bob.list_mails()[0]["read"])

        with self.assertRaises(MiniMailError) as cm:
            alice.fetch(msg_id, self.tmp.name)
        self.assertEqual(cm.exception.code, 404)

        bob.delete(msg_id)
        self.assertEqual(bob.list_mails(), [])
        with self.assertRaises(MiniMailError) as cm:
            bob.delete(msg_id)
        self.assertEqual(cm.exception.code, 404)

    def test_send_to_unknown_user(self):
        alice = self.account("alice2")
        with self.assertRaises(MiniMailError) as cm:
            alice.send("ghost@a.test", "s", "b")
        self.assertEqual(cm.exception.code, 550)

    def test_attachments_roundtrip(self):
        alice, bob = self.account("alice3"), self.account("bob3")
        files = []
        for name, data in (("a.txt", b"hello"), ("big.bin", os.urandom(300_000)), ("empty", b"")):
            path = os.path.join(self.tmp.name, name)
            with open(path, "wb") as f:
                f.write(data)
            files.append((path, data))
        msg_id = alice.send("bob3@a.test", "files", "see attached", [p for p, _ in files])
        out = os.path.join(self.tmp.name, "recv")
        mail, saved = bob.fetch(msg_id, out)
        self.assertEqual(len(saved), 3)
        for (_, data), item in zip(files, saved):
            self.assertTrue(item["sha256_ok"])
            with open(item["path"], "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), hashlib.sha256(data).hexdigest())
        self.assertEqual(len(bob.list_mails()), 1)

    def test_wrong_hash_is_rejected_and_connection_survives(self):
        alice, bob = self.account("alice4"), self.account("bob4")
        path = os.path.join(self.tmp.name, "h.txt")
        with open(path, "wb") as f:
            f.write(b"data")
        import client as client_module
        real = client_module.file_info
        client_module.file_info = lambda p: dict(real(p), sha256="0" * 64)
        try:
            with self.assertRaises(MiniMailError) as cm:
                alice.send("bob4@a.test", "bad", "hash", [path])
        finally:
            client_module.file_info = real
        self.assertEqual(cm.exception.code, 451)
        self.assertEqual(bob.list_mails(), [])
        alice.send("bob4@a.test", "ok", "same connection still works")
        self.assertEqual(len(bob.list_mails()), 1)

    def test_five_clients_at_once(self):
        clients = [self.account("multi%d" % i) for i in range(5)]
        for i, c in enumerate(clients):
            c.send("multi%d@a.test" % ((i + 1) % 5), "s", "b")
        for c in clients:
            self.assertEqual(len(c.list_mails()), 1)

    def test_malformed_json_gets_400_and_server_stays_up(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        payload = b"not json"
        s.sendall(len(payload).to_bytes(4, "big") + payload)
        self.assertEqual(recv_message(s)["code"], 400)
        s.close()
        self.account("after_bad")


    def make_file(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_retry_after_failure_reuses_msg_id_and_never_duplicates(self):
        import client as client_module
        alice, bob = self.account("alice5"), self.account("bob5")
        path = self.make_file("r.bin", os.urandom(5000))
        real = client_module.file_info
        client_module.file_info = lambda p: dict(real(p), sha256="0" * 64)
        try:
            with self.assertRaises(MiniMailError):
                alice.send("bob5@a.test", "retry", "body", [path])
        finally:
            client_module.file_info = real
        failed_id = alice.last_failed["msg_id"]
        self.assertEqual(bob.list_mails(), [])

        self.assertEqual(alice.retry_last(), failed_id)
        self.assertIsNone(alice.last_failed)
        self.assertEqual([m["msg_id"] for m in bob.list_mails()], [failed_id])

        alice.send("bob5@a.test", "retry", "body", [path], msg_id=failed_id)
        self.assertEqual(len(bob.list_mails()), 1)

    def test_same_msg_id_with_different_content_is_conflict(self):
        alice, bob = self.account("alice6"), self.account("bob6")
        msg_id = alice.send("bob6@a.test", "one", "first")
        with self.assertRaises(MiniMailError) as cm:
            alice.send("bob6@a.test", "two", "different", msg_id=msg_id)
        self.assertEqual(cm.exception.code, 409)
        self.assertEqual(len(bob.list_mails()), 1)

    def test_retry_without_failed_send(self):
        alice = self.account("alice7")
        with self.assertRaises(MiniMailError):
            alice.retry_last()

    def test_cli_send_with_msg_id_twice_delivers_once(self):
        self.account("bob8")
        self.account("alice8")
        base = ["--host", "127.0.0.1", "--port", str(self.port), "send", "--user", "alice8",
                "--password", "pw-alice8", "--to", "bob8@a.test", "--subject", "s",
                "--body", "b", "--msg-id", "11111111-2222-4333-8444-555555555555"]
        for _ in range(2):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(client_main(base), 0)
        bob = MiniMailClient("127.0.0.1", self.port)
        self.addCleanup(bob.quit)
        bob.login("bob8", "pw-bob8")
        self.assertEqual(len(bob.list_mails()), 1)

    def test_measure_transfer_records_success_and_failure(self):
        self.account("bob9")
        out = os.path.join(self.tmp.name, "results", "results.csv")
        common = ["--out", out, "--scenario", "unit", "--size", "20000", "--sender", "alice9",
                  "--sender-password", "pw", "--to", "bob9@a.test", "--receiver", "bob9",
                  "--receiver-password", "pw-bob9", "--recv-port", str(self.port)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(measure_transfer.main(common + ["--send-port", str(self.port)]), 0)
            self.assertEqual(measure_transfer.main(common + ["--send-port", str(free_port())]), 1)
        with open(out, newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["result"], rows[0]["sha256_match"], rows[0]["file_bytes"]),
                         ("success", "yes", "20000"))
        self.assertTrue(rows[1]["result"].startswith("fail"))


if __name__ == "__main__":
    unittest.main()
