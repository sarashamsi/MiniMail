"""Streaming attachment helpers for MiniMail's framed TCP protocol."""
import hashlib
import os
import re
import socket
import tempfile

MAX_ATTACHMENTS = 10
MAX_ATTACHMENT_SIZE = 64 * 1024 * 1024
CHUNK_SIZE = 64 * 1024


def validate_infos(infos):
    if not isinstance(infos, list):
        raise ValueError("attachments must be a list")
    if len(infos) > MAX_ATTACHMENTS:
        raise ValueError("too many attachments")
    for info in infos:
        if not isinstance(info, dict) or set(info) != {"name", "size", "sha256"}:
            raise ValueError("invalid attachment fields")
        name = info["name"]
        size = info["size"]
        digest = info["sha256"]
        if (not isinstance(name, str) or not name or name in (".", "..")
                or len(name) > 255 or "/" in name or "\\" in name
                or "\x00" in name):
            raise ValueError("invalid filename")
        if (isinstance(size, bool) or not isinstance(size, int)
                or size < 0 or size > MAX_ATTACHMENT_SIZE):
            raise ValueError("invalid size")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid sha256")
    return None


def _recv_exact_to_file(sock, target, size, digest):
    remaining = size
    while remaining:
        chunk = sock.recv(min(CHUNK_SIZE, remaining))
        if not chunk:
            raise ConnectionError("connection closed during attachment transfer")
        target.write(chunk)
        digest.update(chunk)
        remaining -= len(chunk)


def receive_attachments(sock, infos, temp_dir):
    """Receive exactly the declared bytes; return (ok, reason, temp_paths)."""
    validate_infos(infos)
    paths = []
    hash_failed = False
    try:
        os.makedirs(temp_dir, exist_ok=True)
        for info in infos:
            fd, path = tempfile.mkstemp(prefix="relay-", dir=temp_dir)
            paths.append(path)
            digest = hashlib.sha256()
            try:
                with os.fdopen(fd, "wb") as target:
                    _recv_exact_to_file(sock, target, info["size"], digest)
            except Exception:
                # fdopen owns and closes fd once entered; if setup failed, close it.
                raise
            if digest.hexdigest() != info["sha256"]:
                hash_failed = True
        if hash_failed:
            _cleanup(paths)
            return False, "hash", []
        return True, "", paths
    except socket.timeout:
        _cleanup(paths)
        return False, "timeout", []
    except (ConnectionError, OSError):
        _cleanup(paths)
        return False, "closed", []
    except Exception:
        _cleanup(paths)
        raise


def send_attachments(sock, paths):
    """Send file bytes in order, without adding framing between files."""
    for path in paths:
        with open(path, "rb") as source:
            while True:
                chunk = source.read(CHUNK_SIZE)
                if not chunk:
                    break
                sock.sendall(chunk)


def _cleanup(paths):
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            pass
