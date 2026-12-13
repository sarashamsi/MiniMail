import os
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mailserver import resolver


def encode_name(name):
    result = bytearray()
    for label in name.rstrip(".").lower().split("."):
        raw = label.encode("ascii")
        result.append(len(raw))
        result.extend(raw)
    result.append(0)
    return bytes(result)


def make_response(query, records, rcode=0):
    transaction_id, flags, qdcount, _, _, _ = struct.unpack("!HHHHHH", query[:12])
    offset = 12
    while query[offset] != 0:
        offset += query[offset] + 1
    offset += 1
    qtype, qclass = struct.unpack("!HH", query[offset:offset + 4])
    question = query[12:offset + 4]

    answers = bytearray()
    for record in records:
        owner = b"\xc0\x0c"
        if record["type"] == resolver.TYPE_MX:
            rdata = struct.pack("!H", record["preference"]) + encode_name(record["value"])
        else:
            rdata = socket.inet_aton(record["value"])
        answers.extend(owner)
        answers.extend(struct.pack("!HHIH", record["type"], 1, record.get("ttl", 2), len(rdata)))
        answers.extend(rdata)

    response_flags = 0x8000 | 0x0400 | (flags & 0x0100) | rcode
    header = struct.pack("!HHHHHH", transaction_id, response_flags, 1, len(records), 0, 0)
    return header + question + answers


class FakeNameServer:
    def __init__(self, records, drop_first=0, wrong_id_first=False):
        self.records = records
        self.drop_first = drop_first
        self.wrong_id_first = wrong_id_first
        self.received = 0
        self.counts = {}
        self.running = True
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.address = self.sock.getsockname()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while self.running:
            try:
                packet, client = self.sock.recvfrom(4096)
            except OSError:
                break
            self.received += 1
            try:
                name, offset = resolver._decode_name(packet, 12)
                qtype, _ = struct.unpack("!HH", packet[offset:offset + 4])
            except Exception:
                continue
            key = (name, qtype)
            self.counts[key] = self.counts.get(key, 0) + 1
            if self.received <= self.drop_first:
                continue

            answer_records = self.records.get(key, [])
            rcode = 3 if key in self.records and self.records[key] is None else 0
            if rcode == 3:
                answer_records = []
            response = make_response(packet, answer_records, rcode)
            if self.wrong_id_first and self.received == self.drop_first + 1:
                wrong = bytearray(response)
                wrong[0] ^= 0xFF
                self.sock.sendto(wrong, client)
            self.sock.sendto(response, client)

    def close(self):
        self.running = False
        self.sock.close()
        self.thread.join(timeout=1)


class ResolverTests(unittest.TestCase):
    def setUp(self):
        with resolver.CACHE_LOCK:
            resolver.CACHE.clear()

    def use_server(self, server):
        os.environ["NAME_SERVER"] = server.address[0]
        os.environ["NAME_SERVER_PORT"] = str(server.address[1])

    def test_retry_and_wrong_id_are_ignored(self):
        records = {
            ("b.test", resolver.TYPE_MX): [
                {"type": resolver.TYPE_MX, "preference": 30, "value": "unused.b.test", "ttl": 10},
                {"type": resolver.TYPE_MX, "preference": 10, "value": "mail.b.test", "ttl": 10},
            ],
            ("mail.b.test", resolver.TYPE_A): [
                {"type": resolver.TYPE_A, "value": "10.0.0.3", "ttl": 10}
            ],
        }
        server = FakeNameServer(records, drop_first=2, wrong_id_first=True)
        try:
            self.use_server(server)
            self.assertEqual(resolver.resolve("B.TEST."), "10.0.0.3")
            self.assertGreaterEqual(server.received, 4)
        finally:
            server.close()
        print("PASS: retries and wrong transaction IDs")

    def test_cache_hit_and_ttl_expiration(self):
        records = {
            ("b.test", resolver.TYPE_MX): [
                {"type": resolver.TYPE_MX, "preference": 10, "value": "mail.b.test", "ttl": 2}
            ],
            ("mail.b.test", resolver.TYPE_A): [
                {"type": resolver.TYPE_A, "value": "10.0.0.3", "ttl": 2}
            ],
        }
        server = FakeNameServer(records)
        try:
            self.use_server(server)
            self.assertEqual(resolver.resolve("b.test"), "10.0.0.3")
            first_count = server.received
            self.assertEqual(first_count, 2)
            self.assertEqual(resolver.resolve("b.test"), "10.0.0.3")
            self.assertEqual(server.received, first_count)
            time.sleep(2.1)
            self.assertEqual(resolver.resolve("b.test"), "10.0.0.3")
            self.assertEqual(server.received, first_count + 2)
        finally:
            server.close()
        print("PASS: cache hit and TTL expiration")

    def test_timeout_is_451(self):
        # The server receives DNS queries but deliberately sends no response.
        server = FakeNameServer({}, drop_first=100)
        try:
            self.use_server(server)
            start = time.monotonic()

            with self.assertRaises(resolver.ResolveError) as caught:
                resolver.resolve("offline.test")

            elapsed = time.monotonic() - start

            self.assertEqual(caught.exception.code, 451)
            self.assertGreaterEqual(elapsed, 3.8)
            self.assertGreaterEqual(server.received, 4)
        finally:
            server.close()

        print("PASS: unresponsive name server returns 451")

    def test_nxdomain_is_550(self):
        server = FakeNameServer({("missing.test", resolver.TYPE_MX): None})
        try:
            self.use_server(server)
            with self.assertRaises(resolver.ResolveError) as caught:
                resolver.resolve("missing.test")
            self.assertEqual(caught.exception.code, 550)
        finally:
            server.close()
        print("PASS: NXDOMAIN returns 550")

    def test_missing_a_is_550(self):
        records = {
            ("no-a.test", resolver.TYPE_MX): [
                {"type": resolver.TYPE_MX, "preference": 5, "value": "mail.no-a.test", "ttl": 10}
            ],
            ("mail.no-a.test", resolver.TYPE_A): [],
        }
        server = FakeNameServer(records)
        try:
            self.use_server(server)
            with self.assertRaises(resolver.ResolveError) as caught:
                resolver.resolve("no-a.test")
            self.assertEqual(caught.exception.code, 550)
        finally:
            server.close()
        print("PASS: missing A record returns 550")


if __name__ == "__main__":
    unittest.main(verbosity=2)
