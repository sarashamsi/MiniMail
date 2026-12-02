
import json
import socket
import struct


MAX_MESSAGE_SIZE = 1024 * 1024


def recv_exact(conn, size):
    """Receive exactly size bytes from the socket."""
    data = bytearray()

    while len(data) < size:
        chunk = conn.recv(size - len(data))

        if not chunk:
            raise ConnectionError("Connection closed unexpectedly")

        data.extend(chunk)

    return bytes(data)


def send_message(conn, message):
    """Send a JSON message with a 4-byte length header."""
    payload = json.dumps(message).encode("utf-8")

    if len(payload) > MAX_MESSAGE_SIZE:
        raise ValueError("Message is too large")

    header = struct.pack("!I", len(payload))
    conn.sendall(header + payload)


def recv_message(conn):
    """Receive one framed JSON message."""
    header = recv_exact(conn, 4)
    message_size = struct.unpack("!I", header)[0]

    if message_size == 0 or message_size > MAX_MESSAGE_SIZE:
        raise ValueError("Invalid message size")

    payload = recv_exact(conn, message_size)
    message = json.loads(payload.decode("utf-8"))

    if not isinstance(message, dict):
        raise ValueError("Message must be a JSON object")

    return message
