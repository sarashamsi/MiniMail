from pathlib import Path
import os
import sys
import json
import time
import uuid
import socket
import struct
import threading
import subprocess

ROOT = Path.cwd()
BASE = ROOT / "integration_data"
BASE.mkdir(exist_ok=True)

def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

PORT_A = free_port()
PORT_B = free_port()
DNS_PORT = free_port(socket.SOCK_DGRAM)

while len({PORT_A, PORT_B, DNS_PORT}) != 3:
    PORT_B = free_port()
    DNS_PORT = free_port(socket.SOCK_DGRAM)

def encode_name(name):
    return b"".join(bytes([len(part)]) + part.encode() for part in name.split(".")) + b"\0"

def decode_question(packet):
    pos = 12
    labels = []
    while packet[pos] != 0:
        length = packet[pos]
        pos += 1
        labels.append(packet[pos:pos+length].decode().lower())
        pos += length
    end = pos + 1
    qtype, qclass = struct.unpack("!HH", packet[end:end+4])
    return ".".join(labels), qtype, end + 4

dns_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
dns_socket.bind(("127.0.0.1", DNS_PORT))
dns_socket.settimeout(0.5)

def dns_loop():
    while not getattr(dns_loop, "stop", False):
        try:
            packet, address = dns_socket.recvfrom(2048)
            name, qtype, question_end = decode_question(packet)
            question = packet[12:question_end]
            answer = b""
            count = 0

            if name == "beta.test" and qtype == 15:
                data = struct.pack("!H", 10) + encode_name("mail.beta.test")
                answer = b"\xc0\x0c" + struct.pack("!HHIH", 15, 1, 60, len(data)) + data
                count = 1
            elif name in ("mail.beta.test", "beta.test") and qtype == 1:
                data = socket.inet_aton("127.0.0.1")
                answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, len(data)) + data
                count = 1

            flags = 0x8180 if count else 0x8183
            header = packet[:2] + struct.pack("!HHHHH", flags, 1, count, 0, 0)
            dns_socket.sendto(header + question + answer, address)
        except socket.timeout:
            continue
        except Exception as exc:
            print("DNS MOCK ERROR:", exc)

thread = threading.Thread(target=dns_loop, daemon=True)
thread.start()

processes = []
log_files = []

def start_server(domain, port, relay_port, folder):
    data = BASE / folder
    data.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    env.update({
        "DOMAIN": domain,
        "LISTEN_PORT": str(port),
        "RELAY_PORT": str(relay_port),
        "NAME_SERVER": "127.0.0.1",
        "NAME_SERVER_PORT": str(DNS_PORT),
        "DATA_DIR": str(data),
        "DB_PATH": str(data / "minimail.db"),
        "ATTACHMENTS_DIR": str(data / "attachments"),
        "TEMP_DIR": str(data / "tmp"),
    })

    log = open(data / "server.log", "w", encoding="utf-8")
    log_files.append(log)
    proc = subprocess.Popen(
        [sys.executable, "-u", "mailserver/server.py"],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT
    )
    processes.append(proc)
    return proc

def wait_server(port, proc):
    deadline = time.time() + 12
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Server exited. Check log for port {port}.")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Server did not start on port {port}.")

def send_json(sock, obj):
    payload = json.dumps(obj).encode("utf-8")
    sock.sendall(struct.pack("!I", len(payload)) + payload)

def recv_exact(sock, size):
    result = bytearray()
    while len(result) < size:
        chunk = sock.recv(size - len(result))
        if not chunk:
            raise ConnectionError("Server closed connection unexpectedly")
        result.extend(chunk)
    return bytes(result)

def recv_json(sock):
    size = struct.unpack("!I", recv_exact(sock, 4))[0]
    if size < 1 or size > 1024 * 1024:
        raise ValueError(f"Invalid response frame size: {size}")
    return json.loads(recv_exact(sock, size).decode("utf-8"))

def request(sock, obj):
    send_json(sock, obj)
    return recv_json(sock)

def check_ok(response, operation, accepted=(200,)):
    code = response.get("code")
    if code not in accepted:
        raise AssertionError(f"{operation} failed: {response}")
    print(f"{operation}: PASSED ({code})")

def login_user(port, username):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.settimeout(15)
    check_ok(request(sock, {
        "type": "REGISTER",
        "user": username,
        "password": "TestPassword123"
    }), f"{username} REGISTER", (200, 201, 409))
    check_ok(request(sock, {
        "type": "LOGIN",
        "user": username,
        "password": "TestPassword123"
    }), f"{username} LOGIN")
    return sock

try:
    print("Starting DNS mock...")
    proc_a = start_server("alpha.test", PORT_A, PORT_B, "alpha")
    proc_b = start_server("beta.test", PORT_B, PORT_B, "beta")

    wait_server(PORT_A, proc_a)
    wait_server(PORT_B, proc_b)
    print("Both servers started.")

    receiver = login_user(PORT_B, "bob")
    sender = login_user(PORT_A, "alice")

    msg_id = str(uuid.uuid4())
    sent = request(sender, {
        "type": "SEND",
        "msg_id": msg_id,
        "to": "bob@beta.test",
        "subject": "Live relay integration test",
        "body": "This message travelled from alpha.test to beta.test.",
        "attachments": []
    })
    check_ok(sent, "EXTERNAL SEND")


    # Re-sending the exact same message must not create a duplicate.
    duplicate = request(sender, {
        "type": "SEND",
        "msg_id": msg_id,
        "to": "bob@beta.test",
        "subject": "Live relay integration test",
        "body": "This message travelled from alpha.test to beta.test.",
        "attachments": []
    })
    check_ok(duplicate, "DUPLICATE SEND")
    print("DUPLICATE MESSAGE TEST: PASSED")

    # Reusing the same ID with different content must be rejected.
    conflict = request(sender, {
        "type": "SEND",
        "msg_id": msg_id,
        "to": "bob@beta.test",
        "subject": "Changed subject",
        "body": "Different content with the same message ID.",
        "attachments": []
    })
    if conflict.get("code") != 409:
        raise AssertionError(f"Expected 409 for conflicting msg_id, got: {conflict}")
    print("MESSAGE ID CONFLICT TEST: PASSED (409)")

    listed = request(receiver, {"type": "LIST"})
    check_ok(listed, "RECEIVER LIST")
    if msg_id not in json.dumps(listed):
        raise AssertionError(f"Relayed message not found in LIST: {listed}")
    print("RELAYED MESSAGE FOUND: PASSED")

    fetched = request(receiver, {"type": "FETCH", "msg_id": msg_id})
    check_ok(fetched, "RECEIVER FETCH")
    fetched_text = json.dumps(fetched)
    if "Live relay integration test" not in fetched_text:
        raise AssertionError(f"Subject missing from FETCH response: {fetched}")
    if "alpha.test" not in fetched_text:
        raise AssertionError(f"Sender domain missing from FETCH response: {fetched}")
    print("FETCH CONTENT: PASSED")


    # Test external email with an attachment.
    attachment_data = b"MiniMail live attachment integration test."
    import hashlib

    attachment_id = str(uuid.uuid4())
    attachment_info = {
        "name": "integration.txt",
        "size": len(attachment_data),
        "sha256": hashlib.sha256(attachment_data).hexdigest()
    }

    send_json(sender, {
        "type": "SEND",
        "msg_id": attachment_id,
        "to": "bob@beta.test",
        "subject": "Attachment integration test",
        "body": "Testing attachment transfer between servers.",
        "attachments": [attachment_info]
    })

    attachment_ack = recv_json(sender)
    check_ok(attachment_ack, "ATTACHMENT SEND ACCEPTED", (202,))

    sender.sendall(attachment_data)
    attachment_final = recv_json(sender)
    check_ok(attachment_final, "ATTACHMENT SEND COMPLETED")

    attachment_fetch = request(receiver, {
        "type": "FETCH",
        "msg_id": attachment_id
    })
    check_ok(attachment_fetch, "ATTACHMENT FETCH")

    received_metadata = attachment_fetch["mail"]["attachments"]
    if len(received_metadata) != 1:
        raise AssertionError(f"Unexpected attachment metadata: {received_metadata}")

    received_bytes = recv_exact(receiver, received_metadata[0]["size"])
    if received_bytes != attachment_data:
        raise AssertionError("Attachment content mismatch")

    if hashlib.sha256(received_bytes).hexdigest() != received_metadata[0]["sha256"]:
        raise AssertionError("Attachment SHA256 mismatch")

    print("ATTACHMENT RELAY: PASSED")

    # Missing recipient on a valid remote domain.
    missing_recipient = request(sender, {
        "type": "SEND",
        "msg_id": str(uuid.uuid4()),
        "to": "nobody@beta.test",
        "subject": "Missing recipient test",
        "body": "This recipient does not exist.",
        "attachments": []
    })
    if missing_recipient.get("code") != 550:
        raise AssertionError(
            f"Expected 550 for missing recipient, got: {missing_recipient}"
        )
    print("MISSING RECIPIENT TEST: PASSED (550)")

    # Domain not present in the DNS mock.
    missing_domain = request(sender, {
        "type": "SEND",
        "msg_id": str(uuid.uuid4()),
        "to": "user@missing.test",
        "subject": "Missing domain test",
        "body": "This domain does not exist.",
        "attachments": []
    })
    if missing_domain.get("code") != 550:
        raise AssertionError(
            f"Expected 550 for missing domain, got: {missing_domain}"
        )
    print("MISSING DOMAIN TEST: PASSED (550)")

    # A remote server must reject a malformed RELAY UUID.
    invalid_relay_sock = socket.create_connection(
        ("127.0.0.1", PORT_B), timeout=5
    )
    invalid_relay_sock.settimeout(10)
    hello = request(invalid_relay_sock, {
        "type": "HELLO",
        "domain": "alpha.test"
    })
    check_ok(hello, "INVALID RELAY TEST HELLO")

    invalid_relay = request(invalid_relay_sock, {
        "type": "RELAY",
        "msg_id": "not-a-uuid",
        "from": "alice@alpha.test",
        "to": "bob@beta.test",
        "subject": "Invalid ID test",
        "body": "This message must be rejected.",
        "attachments": []
    })
    if invalid_relay.get("code") != 400:
        raise AssertionError(
            f"Expected 400 for invalid RELAY UUID, got: {invalid_relay}"
        )
    print("INVALID RELAY UUID TEST: PASSED (400)")
    invalid_relay_sock.close()

    request(sender, {"type": "QUIT"})
    request(receiver, {"type": "QUIT"})
    sender.close()
    receiver.close()

    print("\nLIVE TWO-SERVER RELAY TEST: PASSED")
    print(f"alpha.test port: {PORT_A}")
    print(f"beta.test port:  {PORT_B}")
    print(f"DNS mock port:   {DNS_PORT}")

except Exception as exc:
    print("\nLIVE INTEGRATION TEST: FAILED")
    print(type(exc).__name__ + ":", exc)
    print("\n--- SERVER LOGS ---")
    for folder in ("alpha", "beta"):
        log_path = BASE / folder / "server.log"
        if log_path.exists():
            print(f"\n[{folder}]")
            print(log_path.read_text(encoding="utf-8", errors="replace")[-5000:])
    raise

finally:
    dns_loop.stop = True
    thread.join(timeout=2)
    dns_socket.close()
    for proc in processes:
        if proc.poll() is None:
            proc.terminate()
    for proc in processes:
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
    for log in log_files:
        log.close()
