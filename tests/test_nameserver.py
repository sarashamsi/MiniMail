import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def make_query(name, qtype=1, qclass=1, transaction_id=0x1234):
    header = struct.pack("!HHHHHH", transaction_id, 0x0100, 1, 0, 0, 0)
    qname = b"".join(
        bytes([len(label)]) + label.encode("ascii")
        for label in name.rstrip(".").split(".")
    ) + b"\x00"
    return header + qname + struct.pack("!HH", qtype, qclass)


def receive(sock, packet):
    sock.sendto(packet, SERVER_ADDRESS)
    return sock.recvfrom(4096)[0]


def main():
    global SERVER_ADDRESS

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    with tempfile.TemporaryDirectory() as temp_dir:
        zone_path = Path(temp_dir) / "zones.txt"
        zone_path.write_text(
            "b.test MX 30 10 mail.b.test\n"
            "mail.b.test A 30 10.0.0.3\n",
            encoding="utf-8",
        )

        env = os.environ.copy()
        env["DNS_HOST"] = "127.0.0.1"
        env["DNS_PORT"] = str(port)
        env["ZONES_PATH"] = str(zone_path)

        process = subprocess.Popen(
            [sys.executable, str(ROOT / "nameserver" / "server.py")],
            cwd=ROOT / "nameserver",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        SERVER_ADDRESS = ("127.0.0.1", port)

        try:
            client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            client.settimeout(1.0)

            for _ in range(30):
                try:
                    response = receive(client, make_query("b.test", 15))
                    break
                except (socket.timeout, OSError):
                    if process.poll() is not None:
                        raise RuntimeError("name server exited unexpectedly")
                    time.sleep(0.1)
            else:
                raise AssertionError("name server did not start")

            assert struct.unpack("!H", response[:2])[0] == 0x1234
            assert response[3] & 0x0F == 0
            assert struct.unpack("!H", response[6:8])[0] == 1

            malformed_packets = [
                b"\x12",  # ID is not complete: no response expected.
                struct.pack("!HHHHHH", 0x2001, 0x0100, 2, 0, 0, 0),
                struct.pack("!HHHHHH", 0x2002, 0x0100, 1, 0, 0, 0)
                + b"\xc0\x0c"
                + struct.pack("!HH", 1, 1),
                make_query("b.test", 28),  # Unsupported AAAA query.
                b"random packet with readable ID",
            ]

            for bad_packet in malformed_packets:
                client.sendto(bad_packet, SERVER_ADDRESS)
                try:
                    bad_response, _ = client.recvfrom(4096)
                    if len(bad_packet) >= 2:
                        assert len(bad_response) >= 12
                        assert bad_response[3] & 0x0F == 1
                except socket.timeout:
                    assert len(bad_packet) < 2

            # A valid query after malformed packets proves the server is alive.
            response = receive(client, make_query("mail.b.test", 1))
            assert response[3] & 0x0F == 0
            assert struct.unpack("!H", response[6:8])[0] == 1
            assert response.endswith(bytes([10, 0, 0, 3]))

            print("PASS: malformed packets did not stop the name server")
            print("PASS: valid A query still receives an answer")
            client.close()

        finally:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    main()
