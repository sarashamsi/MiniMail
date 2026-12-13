import hashlib
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKES = Path(__file__).resolve().parent / "fakes"
sys.path.insert(0, str(FAKES))
sys.path.insert(0, str(ROOT))

import attachments
import protocol


class FakeStore:
    def __init__(self):
        self.saved = {}
        self.completed = {}
        self.discarded = []

    def user_exists(self, user):
        return user == "bob"

    def save_mail(self, mail, complete=True):
        msg_id = mail["msg_id"]
        if msg_id in self.saved:
            return "duplicate" if self.saved[msg_id] == mail else "conflict"
        self.saved[msg_id] = dict(mail)
        return "ok"

    def mark_complete(self, msg_id, paths):
        self.completed[msg_id] = list(paths)

    def discard_mail(self, msg_id):
        self.discarded.append(msg_id)
        self.saved.pop(msg_id, None)


class Context:
    DOMAIN = "b.test"
    TEMP_DIR = tempfile.mkdtemp(prefix="relay-test-")
    store = FakeStore()


class ResolverError(Exception):
    pass


class Resolver:
    ResolveError = ResolverError

    @staticmethod
    def resolve(domain):
        return "127.0.0.1"


sys.modules["context"] = Context
sys.modules["protocol"] = protocol
sys.modules["resolver"] = Resolver

import mailserver.relay as relay


class RelayAttachmentTests(unittest.TestCase):
    def setUp(self):
        Context.store = FakeStore()
        self.temp_dir = tempfile.mkdtemp(prefix="relay-case-")
        Context.TEMP_DIR = self.temp_dir

    def make_request(self, data, declared_size=None, digest=None):
        declared_size = len(data) if declared_size is None else declared_size
        digest = hashlib.sha256(data).hexdigest() if digest is None else digest
        return {
            "type": "RELAY",
            "msg_id": "00000000-0000-4000-8000-000000000001",
            "from": "alice@a.test",
            "to": "bob@b.test",
            "subject": "test",
            "body": "body",
            "attachments": [{"name": "sample.bin", "size": declared_size, "sha256": digest}],
        }

    def run_handler(self, request, payload=None, close_midway=False):
        server_sock, client_sock = socket.socketpair()
        state = {"user": None, "peer_domain": "a.test"}
        errors = []

        def worker():
            try:
                relay.handle_relay(server_sock, state, request)
            except Exception as exc:
                errors.append(exc)
            finally:
                server_sock.close()

        thread = threading.Thread(target=worker)
        thread.start()
        first = protocol.recv_message(client_sock)
        if first.get("code") == 202:
            if close_midway:
                if payload:
                    client_sock.sendall(payload[:max(1, len(payload) // 2)])
                client_sock.close()
            else:
                try:
                    client_sock.sendall(payload or b"")
                except (BrokenPipeError, ConnectionResetError):
                    pass
        second = None
        if not close_midway:
            try:
                second = protocol.recv_message(client_sock)
            except (ConnectionError, OSError):
                pass
            client_sock.close()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive(), "handler thread did not finish")
        self.assertEqual(errors, [])
        return first, second

    def test_empty_file(self):
        request = self.make_request(b"")
        first, second = self.run_handler(request, b"")
        self.assertEqual(first["code"], 202)
        self.assertEqual(second["code"], 250)
        self.assertIn("00000000-0000-4000-8000-000000000001", Context.store.completed)
        self.assertEqual(os.path.getsize(Context.store.completed["00000000-0000-4000-8000-000000000001"][0]), 0)

    def test_one_mib_file(self):
        data = b"x" * (1024 * 1024)
        request = self.make_request(data)
        first, second = self.run_handler(request, data)
        self.assertEqual(first["code"], 202)
        self.assertEqual(second["code"], 250)
        path = Context.store.completed["00000000-0000-4000-8000-000000000001"][0]
        self.assertEqual(os.path.getsize(path), 1024 * 1024)
        with open(path, "rb") as source:
            self.assertEqual(hashlib.sha256(source.read()).hexdigest(), request["attachments"][0]["sha256"])

    def test_wrong_hash_returns_451_and_keeps_connection(self):
        data = b"not-the-declared-content"
        request = self.make_request(data, digest="0" * 64)
        first, second = self.run_handler(request, data)
        self.assertEqual(first["code"], 202)
        self.assertEqual(second["code"], 451)
        self.assertEqual(Context.store.discarded, ["00000000-0000-4000-8000-000000000001"])
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_declared_size_smaller_than_real_content_causes_hash_failure(self):
        data = b"abcdefghi"
        request = self.make_request(data, declared_size=4)
        first, second = self.run_handler(request, data)
        self.assertEqual(first["code"], 202)
        self.assertEqual(second["code"], 451)
        self.assertEqual(Context.store.discarded, ["00000000-0000-4000-8000-000000000001"])
        self.assertEqual(os.listdir(self.temp_dir), [])

    def test_disconnect_mid_transfer_discards_and_closes_without_reply(self):
        data = b"z" * 100
        request = self.make_request(data)
        first, second = self.run_handler(request, data, close_midway=True)
        self.assertEqual(first["code"], 202)
        self.assertIsNone(second)
        self.assertEqual(Context.store.discarded, ["00000000-0000-4000-8000-000000000001"])
        self.assertEqual(os.listdir(self.temp_dir), [])


    def test_sender_waits_for_202_sends_files_then_waits_for_250(self):
        data = b"sender-side attachment"
        fd, path = tempfile.mkstemp(prefix="relay-send-")
        with os.fdopen(fd, "wb") as target:
            target.write(data)
        local_sock, remote_sock = socket.socketpair()
        received = {}

        def remote_server():
            hello = protocol.recv_message(remote_sock)
            received["hello"] = hello
            protocol.send_message(remote_sock, {"type": "HELLO", "code": 200})
            relay_message = protocol.recv_message(remote_sock)
            received["relay"] = relay_message
            protocol.send_message(remote_sock, {"type": "RELAY", "code": 202})
            received["bytes"] = protocol.recv_exact(remote_sock, len(data))
            protocol.send_message(remote_sock, {"type": "RELAY", "code": 250, "msg_id": "send-1"})
            remote_sock.close()

        thread = threading.Thread(target=remote_server)
        thread.start()
        original_create = relay.socket.create_connection
        original_resolve = relay.resolver.resolve
        original_domain = Context.DOMAIN
        Context.DOMAIN = "a.test"
        relay.socket.create_connection = lambda address, timeout=10: local_sock
        relay.resolver.resolve = lambda domain: "127.0.0.1"
        try:
            mail = {
                "msg_id": "send-1", "from": "alice@a.test", "to": "bob@b.test",
                "subject": "subject", "body": "body",
                "attachments": [{"name": "sample.bin", "size": len(data),
                                 "sha256": hashlib.sha256(data).hexdigest()}],
            }
            result = relay.send_relay(mail, "b.test", [path])
        finally:
            relay.socket.create_connection = original_create
            relay.resolver.resolve = original_resolve
            Context.DOMAIN = original_domain
            try:
                os.remove(path)
            except OSError:
                pass
        thread.join(timeout=3)
        self.assertEqual(result, (250, ""))
        self.assertEqual(received["bytes"], data)
        self.assertEqual(received["relay"]["attachments"], mail["attachments"])


    def test_sender_does_not_send_file_bytes_when_receiver_returns_final_error(self):
        data = b"must-not-be-sent"
        fd, path = tempfile.mkstemp(prefix="relay-no-send-")
        with os.fdopen(fd, "wb") as target:
            target.write(data)
        local_sock, remote_sock = socket.socketpair()
        received = {}

        def remote_server():
            protocol.recv_message(remote_sock)  # HELLO
            protocol.send_message(remote_sock, {"type": "HELLO", "code": 200})
            received["relay"] = protocol.recv_message(remote_sock)
            protocol.send_message(remote_sock, {"type": "RELAY", "code": 550, "message": "no recipient"})
            remote_sock.settimeout(0.2)
            try:
                received["unexpected"] = remote_sock.recv(1)
            except socket.timeout:
                received["unexpected"] = b""
            remote_sock.close()

        thread = threading.Thread(target=remote_server)
        thread.start()
        original_create = relay.socket.create_connection
        original_resolve = relay.resolver.resolve
        original_domain = Context.DOMAIN
        Context.DOMAIN = "a.test"
        relay.socket.create_connection = lambda address, timeout=10: local_sock
        relay.resolver.resolve = lambda domain: "127.0.0.1"
        try:
            mail = {
                "msg_id": "send-2", "from": "alice@a.test", "to": "bob@b.test",
                "subject": "subject", "body": "body",
                "attachments": [{"name": "sample.bin", "size": len(data),
                                 "sha256": hashlib.sha256(data).hexdigest()}],
            }
            result = relay.send_relay(mail, "b.test", [path])
        finally:
            relay.socket.create_connection = original_create
            relay.resolver.resolve = original_resolve
            Context.DOMAIN = original_domain
            try:
                os.remove(path)
            except OSError:
                pass
        thread.join(timeout=3)
        self.assertEqual(result, (550, "no recipient"))
        self.assertEqual(received["unexpected"], b"")

    def test_duplicate_returns_250_without_202(self):
        request = self.make_request(b"abc")
        Context.store.saved["00000000-0000-4000-8000-000000000001"] = {key: request[key] for key in (
            "msg_id", "from", "to", "subject", "body", "attachments"
        )}
        response_pair = self.run_handler(request, b"abc")
        self.assertEqual(response_pair[0]["code"], 250)
        self.assertIsNone(response_pair[1])


if __name__ == "__main__":
    unittest.main()
