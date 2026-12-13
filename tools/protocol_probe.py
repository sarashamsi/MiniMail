"""Protocol checks from section 5 of the assignment, printed as PASS/FAIL (save the output as evidence).

  python tools/protocol_probe.py --port-a 2525 [--port-b 2526]

Covers: fragmented frame, two frames in one write, oversize frame, invalid JSON, unknown command,
command before login, wrong password, duplicate username, 403/404/400 cases, duplicate and
conflicting msg_id. With --port-b (a second server for domain b.test) it also checks HELLO/RELAY rules.
"""
import argparse
import json
import socket
import struct
import sys
import time
import uuid

RESULTS = []


def conn(host, port):
    return socket.create_connection((host, port), timeout=5)


def send(s, m, split=False):
    b = json.dumps(m).encode()
    d = struct.pack("!I", len(b)) + b
    if split:
        for i in range(0, len(d), 3):
            s.sendall(d[i:i + 3])
            time.sleep(0.002)
    else:
        s.sendall(d)


def rx(s):
    h = b""
    while len(h) < 4:
        c = s.recv(4 - len(h))
        if not c:
            return None
        h += c
    n = struct.unpack("!I", h)[0]
    b = b""
    while len(b) < n:
        b += s.recv(n - len(b))
    return json.loads(b)


def rq(s, m, **k):
    send(s, m, **k)
    return rx(s)


def check(name, reply, code, typ=None):
    ok = reply is not None and reply.get("code") == code and (typ is None or reply.get("type") == typ)
    RESULTS.append(ok)
    print("%s  %-45s expected %s got %s" % ("PASS" if ok else "FAIL", name, code,
                                          None if reply is None else reply.get("code")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port-a", type=int, default=2525)
    ap.add_argument("--port-b", type=int)
    a = ap.parse_args()
    H, A = a.host, a.port_a

    s = conn(H, A)
    rq(s, {"type": "REGISTER", "user": "alice", "password": "pw"})   # may already exist
    check("duplicate REGISTER", rq(s, {"type": "REGISTER", "user": "alice", "password": "pw"}), 409, "REGISTER")
    check("REGISTER with @ in name", rq(s, {"type": "REGISTER", "user": "a@b", "password": "pw"}), 400)
    check("REGISTER empty password", rq(s, {"type": "REGISTER", "user": "x", "password": ""}), 400)
    check("SEND before login", rq(s, {"type": "SEND"}), 403, "SEND")
    check("LIST before login", rq(s, {"type": "LIST"}), 403, "LIST")
    check("unknown command", rq(s, {"type": "FOO"}), 400, "ERROR")
    check("lowercase command", rq(s, {"type": "login"}), 400)
    check("wrong password", rq(s, {"type": "LOGIN", "user": "alice", "password": "bad"}), 401, "LOGIN")
    check("LOGIN (fragmented frame)", rq(s, {"type": "LOGIN", "user": "alice", "password": "pw"}, split=True), 200, "LOGIN")
    check("LOGIN again", rq(s, {"type": "LOGIN", "user": "alice", "password": "pw"}), 403)
    check("REGISTER after login", rq(s, {"type": "REGISTER", "user": "z", "password": "z"}), 403)
    b1 = json.dumps({"type": "LIST"}).encode()
    s.sendall(struct.pack("!I", len(b1)) + b1 + struct.pack("!I", len(b1)) + b1)
    check("two frames in one write (1st)", rx(s), 200, "LIST")
    check("two frames in one write (2nd)", rx(s), 200, "LIST")
    mid = str(uuid.uuid4())
    m = {"type": "SEND", "msg_id": mid, "to": "alice@a.test", "subject": "s", "body": "b", "attachments": []}
    r = rq(s, m)
    if r and r.get("code") == 550:       # server domain is not a.test: use its own domain from a self-send
        print("note: server domain is not a.test; edit the address in this script")
    check("SEND to self", r, 200, "SEND")
    check("SEND same id same content", rq(s, m), 200)
    check("SEND same id other content", rq(s, dict(m, body="other")), 409)
    check("SEND unknown recipient", rq(s, dict(m, msg_id=str(uuid.uuid4()), to="ghost@a.test")), 550)
    check("SEND bad recipient", rq(s, dict(m, msg_id=str(uuid.uuid4()), to="nodomain")), 400)
    check("FETCH bad id", rq(s, {"type": "FETCH", "msg_id": "nope"}), 400)
    check("FETCH unknown id", rq(s, {"type": "FETCH", "msg_id": str(uuid.uuid4())}), 404)
    check("FETCH ok", rq(s, {"type": "FETCH", "msg_id": mid}), 200, "FETCH")
    check("DELETE ok", rq(s, {"type": "DELETE", "msg_id": mid}), 200, "DELETE")
    check("DELETE again", rq(s, {"type": "DELETE", "msg_id": mid}), 404)
    check("FETCH after delete", rq(s, {"type": "FETCH", "msg_id": mid}), 404)
    check("resend after delete (still duplicate)", rq(s, m), 200)
    check("QUIT", rq(s, {"type": "QUIT"}), 200, "QUIT")
    s.close()

    s = conn(H, A)
    s.sendall(struct.pack("!I", 5) + b"{bad}")
    check("invalid JSON", rx(s), 400, "ERROR")
    s.close()
    s = conn(H, A)
    s.sendall(struct.pack("!I", 2_000_000))
    check("oversize frame", rx(s), 400)
    s.close()
    s = conn(H, A)
    check("server still alive after bad clients", rq(s, {"type": "QUIT"}), 200)

    if a.port_b:
        r = conn(H, a.port_b)
        check("RELAY without HELLO", rq(r, {"type": "RELAY"}), 403, "RELAY")
        check("HELLO", rq(r, {"type": "HELLO", "domain": "a.test"}), 200, "HELLO")
        check("LOGIN after HELLO", rq(r, {"type": "LOGIN", "user": "x", "password": "y"}), 403)
        spoof = {"type": "RELAY", "msg_id": str(uuid.uuid4()), "from": "eve@c.test",
                 "to": "bob@b.test", "subject": "s", "body": "b", "attachments": []}
        check("RELAY with wrong sender domain", rq(r, spoof), 403, "RELAY")
        ok = dict(spoof, **{"from": "alice@a.test"})
        rq(conn(H, a.port_b), {"type": "REGISTER", "user": "bob", "password": "pw"})
        check("RELAY ok", rq(r, ok), 250)
        check("RELAY duplicate", rq(r, ok), 250)
        check("RELAY same id other content", rq(r, dict(ok, subject="other")), 409)

    print("\n%d/%d checks passed" % (sum(RESULTS), len(RESULTS)))
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
