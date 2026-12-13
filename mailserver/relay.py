import os
import re
import socket
import uuid
import logging

import attachments
import context
import protocol
import resolver


log = logging.getLogger("mailserver")

RELAY_PORT = 2525
RELAY_TIMEOUT = 10

# Change this mapping in one place if attachments.py uses different reason values.
# hash: reply 451 and keep the connection open; timeout/closed: close silently.
ATTACHMENT_REASON_BEHAVIOR = {
    "hash": "reply_451_keep_open",
    "timeout": "close_without_reply",
    "closed": "close_without_reply",
}


def _valid_domain(domain):
    if not isinstance(domain, str):
        return False
    domain = domain.rstrip(".")
    if not domain or len(domain) > 253:
        return False
    labels = domain.split(".")
    for label in labels:
        if not label or len(label) > 63:
            return False
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label):
            return False
    return True


def _email_parts(address):
    if not isinstance(address, str) or address.count("@") != 1:
        return None
    user, domain = address.rsplit("@", 1)
    if not user or len(user) > 64 or not _valid_domain(domain):
        return None
    if any(ch.isspace() for ch in user):
        return None
    return user, domain.rstrip(".").lower()


def _response_code(response):
    if not isinstance(response, dict):
        raise ValueError("invalid response")
    code = response.get("code")
    if isinstance(code, bool) or not isinstance(code, int):
        raise ValueError("response has no valid code")
    reason = response.get("message", response.get("reason", ""))
    if not isinstance(reason, str):
        reason = str(reason)
    return code, reason


def _validate_attachment_infos(infos):
    try:
        result = attachments.validate_infos(infos)
    except Exception as exc:
        return str(exc) or "invalid attachment metadata"
    # The agreed API may either raise on invalid data or return a reason string.
    if result:
        return str(result)
    return ""


def _send_relay_response(conn, code, msg_id=None, reason=""):
    response = {"type": "RELAY", "code": code}
    if msg_id is not None:
        response["msg_id"] = msg_id
    if reason:
        response["message"] = reason
    protocol.send_message(conn, response)


def _cleanup_paths(paths):
    for path in paths or []:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            pass


def send_relay(mail, domain, attachment_paths):
    """Send one RELAY request, including any attachment bytes."""
    if not isinstance(mail, dict):
        return 400, "invalid mail"

    required = ("msg_id", "from", "to", "subject", "body")
    if any(key not in mail for key in required):
        return 400, "missing mail field"
    if any(not isinstance(mail[key], str) for key in required):
        return 400, "mail fields must be strings"

    infos = mail.get("attachments", [])
    paths = attachment_paths or []
    if not isinstance(infos, list):
        return 400, "attachments must be a list"
    validation_error = _validate_attachment_infos(infos)
    if validation_error:
        return 400, "invalid attachment metadata: {}".format(validation_error)
    if len(infos) != len(paths):
        return 400, "attachment metadata and paths do not match"

    from_parts = _email_parts(mail["from"])
    to_parts = _email_parts(mail["to"])
    if from_parts is None or to_parts is None:
        return 400, "invalid email address"
    if from_parts[1] != str(context.DOMAIN).rstrip(".").lower():
        return 403, "sender domain does not match local domain"
    if to_parts[1] != str(domain).rstrip(".").lower():
        return 550, "recipient domain does not match relay destination"

    try:
        ip = resolver.resolve(domain)
    except resolver.ResolveError as exc:
        return exc.code, exc.reason
    except Exception as exc:
        return 451, "DNS resolution failed: {}".format(exc)

    conn = None
    waiting_for = "HELLO"
    try:
        port = int(os.environ.get("RELAY_PORT", str(RELAY_PORT)))
        conn = socket.create_connection((ip, port), timeout=RELAY_TIMEOUT)
        conn.settimeout(RELAY_TIMEOUT)

        protocol.send_message(conn, {
            "type": "HELLO",
            "domain": context.DOMAIN,
        })
        hello_code, hello_reason = _response_code(protocol.recv_message(conn))
        if hello_code != 200:
            return hello_code, hello_reason

        relay_message = {
            "type": "RELAY",
            "msg_id": mail["msg_id"],
            "from": mail["from"],
            "to": mail["to"],
            "subject": mail["subject"],
            "body": mail["body"],
            "attachments": infos,
        }
        protocol.send_message(conn, relay_message)
        waiting_for = "RELAY"
        code, reason = _response_code(protocol.recv_message(conn))

        if code != 202:
            if code == 250:
                return 250, ""
            return code, reason

        # 202 means the receiver is ready; only now may file bytes be sent.
        waiting_for = "attachment transfer"
        conn.settimeout(RELAY_TIMEOUT)
        attachments.send_attachments(conn, paths)

        waiting_for = "final RELAY"
        conn.settimeout(RELAY_TIMEOUT)
        code, reason = _response_code(protocol.recv_message(conn))
        if code == 250:
            return 250, ""
        return code, reason
    except (socket.timeout, TimeoutError):
        return 451, "{} timed out".format(waiting_for)
    except (ConnectionError, OSError) as exc:
        return 451, "{} failed: {}".format(waiting_for, exc)
    except (ValueError, UnicodeError) as exc:
        return 451, "invalid relay response: {}".format(exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def handle_hello(conn, state, msg):
    if state.get("user") or state.get("peer_domain"):
        protocol.send_message(conn, {
            "type": "HELLO", "code": 403,
            "message": "HELLO is only allowed on a new connection",
        })
        return None

    domain = msg.get("domain") if isinstance(msg, dict) else None
    if not _valid_domain(domain):
        protocol.send_message(conn, {
            "type": "HELLO", "code": 400,
            "message": "invalid domain",
        })
        return None

    state["peer_domain"] = domain.rstrip(".").lower()
    protocol.send_message(conn, {"type": "HELLO", "code": 200})
    return None


def handle_relay(conn, state, msg):
    if not state.get("peer_domain"):
        protocol.send_message(conn, {
            "type": "RELAY", "code": 403,
            "message": "HELLO required before RELAY",
        })
        return None

    required = ("msg_id", "from", "to", "subject", "body", "attachments")
    if not isinstance(msg, dict) or any(key not in msg for key in required):
        protocol.send_message(conn, {
            "type": "RELAY", "code": 400,
            "message": "missing RELAY field",
        })
        return None

    if any(not isinstance(msg[key], str) for key in required[:-1]):
        protocol.send_message(conn, {
            "type": "RELAY", "code": 400,
            "message": "RELAY text fields must be strings",
        })
        return None
    try:
        uuid.UUID(msg["msg_id"])
    except (ValueError, AttributeError):
        protocol.send_message(conn, {
            "type": "RELAY", "code": 400,
            "message": "invalid msg_id",
        })
        return None

    if not isinstance(msg["attachments"], list):
        protocol.send_message(conn, {
            "type": "RELAY", "code": 400,
            "message": "invalid RELAY fields",
        })
        return None

    # Validate all attachment metadata before storage or accepting file bytes.
    validation_error = _validate_attachment_infos(msg["attachments"])
    if validation_error:
        protocol.send_message(conn, {
            "type": "RELAY", "code": 400,
            "message": "invalid attachment metadata: {}".format(validation_error),
        })
        return None

    from_parts = _email_parts(msg["from"])
    to_parts = _email_parts(msg["to"])
    if from_parts is None or to_parts is None:
        protocol.send_message(conn, {
            "type": "RELAY", "code": 400,
            "message": "invalid email address",
        })
        return None

    if from_parts[1] != str(state["peer_domain"]).rstrip(".").lower():
        protocol.send_message(conn, {
            "type": "RELAY", "code": 403,
            "message": "sender domain does not match HELLO domain",
        })
        return None

    local_domain = str(context.DOMAIN).rstrip(".").lower()
    if to_parts[1] != local_domain:
        protocol.send_message(conn, {
            "type": "RELAY", "code": 550,
            "message": "recipient domain is not served here",
        })
        return None

    msg_id = msg["msg_id"]
    mail = {
        "msg_id": msg_id,
        "from": msg["from"],
        "to": msg["to"],
        "subject": msg["subject"],
        "body": msg["body"],
        "attachments": msg["attachments"],
    }

    try:
        if not context.store.user_exists(to_parts[0]):
            _send_relay_response(conn, 550, reason="recipient does not exist")
            return None

        if not msg["attachments"]:
            result = context.store.save_mail(mail)
            if result in ("ok", "duplicate"):
                _send_relay_response(conn, 250, msg_id=msg_id)
            elif result == "conflict":
                _send_relay_response(conn, 409, reason="msg_id already exists with different content")
            else:
                _send_relay_response(conn, 451, reason="mail storage returned an unknown result")
            return None

        result = context.store.save_mail(mail, complete=False)
        if result == "conflict":
            _send_relay_response(conn, 409, reason="msg_id already exists with different content")
            return None
        if result == "duplicate":
            # A completed duplicate already exists; do not request or consume its bytes.
            _send_relay_response(conn, 250, msg_id=msg_id)
            return None
        if result != "ok":
            try:
                context.store.discard_mail(msg_id)
            except Exception:
                pass
            _send_relay_response(conn, 451, reason="mail storage returned an unknown result")
            return None
    except Exception as exc:
        if msg["attachments"]:
            try:
                context.store.discard_mail(msg_id)
            except Exception:
                pass
        _send_relay_response(conn, 451, reason="mail storage failed: {}".format(exc))
        return None

    try:
        _send_relay_response(conn, 202, msg_id=msg_id)
        ok, reason, paths = attachments.receive_attachments(
            conn, msg["attachments"], context.TEMP_DIR
        )
    except Exception as exc:
        try:
            context.store.discard_mail(msg_id)
        except Exception:
            pass
        log.error("RELAY attachment receive failed msg_id={}: {}".format(msg_id, exc))
        return False

    if ok:
        persisted_attachments = []
        try:
            # The main MiniMail Store persists temporary files in its own
            # attachment directory and returns metadata containing final paths.
            if (hasattr(context.store, "persist_attachments")
                    and hasattr(context.store, "update_mail_attachments")):
                persisted_attachments = context.store.persist_attachments(
                    msg_id, msg["attachments"], paths
                )
                updated = context.store.update_mail_attachments(
                    msg_id, to_parts[0], persisted_attachments
                )
                if updated is False:
                    raise RuntimeError("storage rejected attachment metadata")
                completed = context.store.mark_complete(msg_id)
            else:
                # Compatibility with the isolated handoff FakeStore tests only.
                completed = context.store.mark_complete(msg_id, paths)
            if completed is False:
                raise RuntimeError("storage rejected mail completion")
        except Exception as exc:
            _cleanup_paths(paths)
            _cleanup_paths([item.get("path") for item in persisted_attachments
                            if isinstance(item, dict) and item.get("path")])
            try:
                context.store.discard_mail(msg_id)
            except Exception:
                pass
            _send_relay_response(conn, 451, reason="mail completion failed: {}".format(exc))
            return None

        _send_relay_response(conn, 250, msg_id=msg_id)
        return None

    # Ensure temporary paths returned by a nonconforming implementation are removed too.
    _cleanup_paths(paths)
    try:
        context.store.discard_mail(msg_id)
    except Exception as exc:
        log.error("RELAY discard failed msg_id={}: {}".format(msg_id, exc))

    behavior = ATTACHMENT_REASON_BEHAVIOR.get(reason, "close_without_reply")
    if behavior == "reply_451_keep_open":
        _send_relay_response(conn, 451, msg_id=msg_id, reason="attachment hash mismatch")
        return None

    log.error("RELAY attachment {} msg_id={}".format(reason or "failure", msg_id))
    return False
