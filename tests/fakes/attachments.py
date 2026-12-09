"""Small test double based on the attachment contract in CONTRACT.pdf."""
import hashlib
import os
import re
import socket
import tempfile


def validate_infos(infos):
    if not isinstance(infos, list):
        raise ValueError("attachments must be a list")
    if len(infos) > 10:
        raise ValueError("too many attachments")
    for info in infos:
        if not isinstance(info, dict) or set(info) != {"name", "size", "sha256"}:
            raise ValueError("invalid attachment fields")
        name = info["name"]
        size = info["size"]
        digest = info["sha256"]
        if not isinstance(name, str) or not name or "/" in name or "\\" in name:
            raise ValueError("invalid filename")
        if name in (".", "..") or len(name) > 255:
            raise ValueError("invalid filename")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > 64 * 1024 * 1024:
            raise ValueError("invalid size")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid sha256")


def _recv_exact(sock, size):
    chunks = []
    remaining = size
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def receive_attachments(sock, infos, temp_dir):
    paths = []
    hash_failed = False
    try:
        os.makedirs(temp_dir, exist_ok=True)
        for info in infos:
            data = _recv_exact(sock, info["size"])
            digest = hashlib.sha256(data).hexdigest()
            fd, path = tempfile.mkstemp(dir=temp_dir, prefix="relay-")
            with os.fdopen(fd, "wb") as target:
                target.write(data)
            paths.append(path)
            if digest != info["sha256"]:
                hash_failed = True
        if hash_failed:
            for path in paths:
                try:
                    os.remove(path)
                except OSError:
                    pass
            return False, "hash", []
        return True, "", paths
    except socket.timeout:
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass
        return False, "timeout", []
    except (ConnectionError, OSError):
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass
        return False, "closed", []


def send_attachments(sock, paths):
    for path in paths:
        with open(path, "rb") as source:
            while True:
                chunk = source.read(65536)
                if not chunk:
                    break
                sock.sendall(chunk)
