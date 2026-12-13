
import os
import re
import uuid
import socket
import hashlib
import tempfile
import logging

import attachments
import context
import relay
from protocol import send_message

log = logging.getLogger("mailserver")


def respond(conn, response):
    send_message(conn, response)


def error(conn, command, code, message, msg_id=None):
    response = {
        "type": command,
        "code": code,
        "message": message
    }
    if isinstance(msg_id, str) and msg_id:
        response["msg_id"] = msg_id
    respond(conn, response)


def valid_string(value, allow_empty=False):
    return (
        isinstance(value, str)
        and (allow_empty or bool(value.strip()))
    )


def valid_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        uuid.UUID(value)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def valid_attachments(attachments):
    if not isinstance(attachments, list):
        return False

    for item in attachments:
        if not isinstance(item, dict):
            return False

        name = item.get("name")
        size = item.get("size")
        sha256 = item.get("sha256")

        if not valid_string(name):
            return False

        if (
            "/" in name
            or "\\" in name
            or name in (".", "..")
            or "\x00" in name
        ):
            return False

        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            return False

        if not isinstance(sha256, str) or not re.fullmatch(
            r"[0-9a-f]{64}", sha256
        ):
            return False

    return True


def handle_register(conn, state, msg):
    if state["user"] is not None or state["peer_domain"] is not None:
        error(conn, "REGISTER", 403, "Command not allowed")
        return

    username = msg.get("user")
    password = msg.get("password")

    if (
        not valid_string(username)
        or "@" in username
        or not valid_string(password)
    ):
        error(conn, "REGISTER", 400, "Invalid registration fields")
        return

    if not context.store.create_user(username, password):
        log.warning("REGISTER failed: username already exists user=%s", username)
        error(conn, "REGISTER", 409, "Username already exists")
        return

    log.info("REGISTER ok user=%s", username)

    respond(conn, {"type": "REGISTER", "code": 200})


def handle_login(conn, state, msg):
    if state["user"] is not None or state["peer_domain"] is not None:
        error(conn, "LOGIN", 403, "Command not allowed")
        return

    username = msg.get("user")
    password = msg.get("password")

    if not valid_string(username) or not valid_string(password):
        error(conn, "LOGIN", 400, "Invalid login fields")
        return

    if not context.store.check_login(username, password):
        log.warning("LOGIN failed: bad credentials user=%s", username)
        error(conn, "LOGIN", 401, "Invalid username or password")
        return

    state["user"] = username
    log.info("LOGIN ok user=%s", username)
    respond(conn, {"type": "LOGIN", "code": 200})


def _remove_temp_paths(paths):
    for path in paths or []:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _send_external_mail(conn, mail, recipient_domain, attachment_infos):
    temp_paths = []

    if attachment_infos:
        # Ask the client to start uploading before receiving raw bytes.
        try:
            respond(conn, {
                "type": "SEND",
                "code": 202,
                "msg_id": mail["msg_id"]
            })
        except OSError:
            return False

        old_timeout = conn.gettimeout()
        try:
            conn.settimeout(10)
            ok, reason, temp_paths = attachments.receive_attachments(
                conn, attachment_infos, context.TEMP_DIR
            )
        except Exception as exc:
            _remove_temp_paths(temp_paths)
            log.error("SEND msg_id=%s external attachment receive error: %s",
                      mail["msg_id"], exc)
            return False
        finally:
            try:
                conn.settimeout(old_timeout)
            except OSError:
                pass

        if not ok:
            _remove_temp_paths(temp_paths)
            log.error("SEND msg_id=%s sender=%s external attachment transfer failed reason=%s",
                      mail["msg_id"], mail["from"], reason)
            if reason == "hash":
                error(conn, "SEND", 451, "Attachment hash mismatch", msg_id=mail["msg_id"])
                return None
            return False

    try:
        code, reason = relay.send_relay(mail, recipient_domain, temp_paths)
    except Exception as exc:
        code, reason = 451, "External relay failed: {}".format(exc)
    finally:
        _remove_temp_paths(temp_paths)

    if code == 250:
        log.info("SEND msg_id=%s from=%s to=%s relayed to %s ok",
                 mail["msg_id"], mail["from"], mail["to"], recipient_domain)
        respond(conn, {
            "type": "SEND",
            "code": 200,
            "msg_id": mail["msg_id"]
        })
    else:
        log.error("SEND msg_id=%s from=%s to=%s relay failed code=%s reason=%s",
                  mail["msg_id"], mail["from"], mail["to"], code, reason)
        error(conn, "SEND", code, reason or "External delivery failed", msg_id=mail["msg_id"])

    return None

def handle_send(conn, state, msg):
    if state["user"] is None:
        error(conn, "SEND", 403, "Login required")
        return

    msg_id = msg.get("msg_id")
    recipient = msg.get("to")
    subject = msg.get("subject")
    body = msg.get("body")
    attachment_infos = msg.get("attachments", [])

    if (
        not valid_string(msg_id)
        or not valid_string(recipient)
        or not isinstance(subject, str)
        or not isinstance(body, str)
        or not valid_attachments(attachment_infos)
    ):
        error(conn, "SEND", 400, "Invalid email fields", msg_id=msg_id)
        return

    try:
        uuid.UUID(msg_id)
        attachments.validate_infos(attachment_infos)
    except (ValueError, AttributeError) as exc:
        error(conn, "SEND", 400, "Invalid message or attachment metadata: {}".format(exc), msg_id=msg_id)
        return

    if recipient.count("@") != 1:
        error(conn, "SEND", 400, "Invalid recipient address", msg_id=msg_id)
        return

    recipient_user, recipient_domain = recipient.rsplit("@", 1)

    if not recipient_user or not recipient_domain:
        error(conn, "SEND", 400, "Invalid recipient address", msg_id=msg_id)
        return

    mail = {
        "msg_id": msg_id,
        "from": state["user"] + "@" + context.DOMAIN,
        "to": recipient,
        "subject": subject,
        "body": body,
        "attachments": attachment_infos
    }

    if recipient_domain.lower().rstrip(".") != context.DOMAIN.lower().rstrip("."):
        return _send_external_mail(
            conn, mail, recipient_domain, attachment_infos
        )

    if not context.store.user_exists(recipient_user):
        error(conn, "SEND", 550, "Recipient does not exist", msg_id=msg_id)
        return

    result = context.store.save_mail(
        mail,
        complete=(len(attachment_infos) == 0)
    )

    if result == "conflict":
        log.warning("SEND msg_id=%s rejected: id conflict", msg_id)
        error(conn, "SEND", 409, "Message ID conflict", msg_id=msg_id)
        return

    if result == "duplicate":
        respond(conn, {
            "type": "SEND",
            "code": 200,
            "msg_id": msg_id
        })
        return

    if result != "ok":
        error(conn, "SEND", 451, "Storage error", msg_id=msg_id)
        return

    if not attachment_infos:
        log.info("SEND msg_id=%s from=%s to=%s stored", msg_id, mail["from"], recipient)
        respond(conn, {
            "type": "SEND",
            "code": 200,
            "msg_id": msg_id
        })
        return

    # Tell the sender to start transferring raw attachment bytes.
    try:
        respond(conn, {
            "type": "SEND",
            "code": 202,
            "msg_id": msg_id
        })
    except OSError:
        context.store.discard_mail(msg_id)
        return False

    temp_paths = []
    hash_error = False
    old_timeout = conn.gettimeout()

    try:
        conn.settimeout(10)

        for attachment in attachment_infos:
            fd, temp_path = tempfile.mkstemp(
                prefix="upload_",
                dir=context.TEMP_DIR
            )
            os.close(fd)
            temp_paths.append(temp_path)

            digest = hashlib.sha256()
            remaining = attachment["size"]

            with open(temp_path, "wb") as file:
                while remaining > 0:
                    chunk = conn.recv(min(65536, remaining))

                    if not chunk:
                        raise ConnectionError(
                            "Connection closed during attachment transfer"
                        )

                    file.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)

            if digest.hexdigest() != attachment["sha256"]:
                hash_error = True

    except (socket.timeout, ConnectionError, OSError) as exc:
        _remove_temp_paths(temp_paths)
        context.store.discard_mail(msg_id)
        log.error("SEND msg_id=%s attachment transfer failed (%s: %s); temp files removed",
                  msg_id, type(exc).__name__, exc)
        return False

    finally:
        try:
            conn.settimeout(old_timeout)
        except OSError:
            pass

    if hash_error:
        log.error("SEND msg_id=%s attachment sha256 mismatch; temp files removed", msg_id)
        _remove_temp_paths(temp_paths)
        context.store.discard_mail(msg_id)
        error(conn, "SEND", 451, "Attachment hash mismatch", msg_id=msg_id)
        return

    saved_attachments = []

    try:
        saved_attachments = context.store.persist_attachments(
            msg_id,
            attachment_infos,
            temp_paths
        )

        if not context.store.update_mail_attachments(
            msg_id,
            recipient_user,
            saved_attachments
        ):
            raise RuntimeError("Could not save attachment metadata")

        if not context.store.mark_complete(msg_id):
            raise RuntimeError("Could not complete email")

    except Exception:
        for attachment in saved_attachments:
            path = attachment.get("path")
            if path and os.path.isfile(path):
                os.remove(path)

        context.store.discard_mail(msg_id)
        log.exception("SEND msg_id=%s attachment storage failed", msg_id)
        error(conn, "SEND", 451, "Attachment storage failed", msg_id=msg_id)
        return

    log.info("SEND msg_id=%s from=%s to=%s stored with %d attachment(s)",
             msg_id, mail["from"], recipient, len(attachment_infos))
    respond(conn, {
        "type": "SEND",
        "code": 200,
        "msg_id": msg_id
    })


def handle_list(conn, state, msg):
    if state["user"] is None:
        error(conn, "LIST", 403, "Login required")
        return

    messages = context.store.list_mails(state["user"])

    respond(conn, {
        "type": "LIST",
        "code": 200,
        "messages": messages
    })


def handle_fetch(conn, state, msg):
    if state["user"] is None:
        error(conn, "FETCH", 403, "Login required")
        return

    msg_id = msg.get("msg_id")

    if not valid_uuid(msg_id):
        error(conn, "FETCH", 400, "Invalid message ID")
        return

    mail = context.store.get_mail(state["user"], msg_id)

    if mail is None:
        error(conn, "FETCH", 404, "Email not found")
        return

    attachments = mail.get("attachments", [])
    opened_files = []

    try:
        # Open and validate all files before sending the JSON response.
        for attachment in attachments:
            path = attachment.get("path")
            file = open(path, "rb")

            if os.fstat(file.fileno()).st_size != attachment["size"]:
                file.close()
                raise OSError("Attachment size mismatch")

            opened_files.append(file)

    except (OSError, KeyError, TypeError):
        for file in opened_files:
            file.close()

        error(conn, "FETCH", 451, "Attachment unavailable")
        return

    context.store.mark_read(state["user"], msg_id)
    mail["read"] = True
    log.info("FETCH user=%s msg_id=%s attachments=%d", state["user"], msg_id, len(attachments))

    # Never expose internal filesystem paths to the client.
    mail["attachments"] = [
        {
            "name": item["name"],
            "size": item["size"],
            "sha256": item["sha256"]
        }
        for item in attachments
    ]

    try:
        respond(conn, {
            "type": "FETCH",
            "code": 200,
            "mail": mail
        })

        # Send raw attachment bytes after the JSON response.
        for file in opened_files:
            while True:
                chunk = file.read(65536)

                if not chunk:
                    break

                conn.sendall(chunk)

    except (ConnectionError, OSError) as exc:
        log.error("FETCH user=%s msg_id=%s transfer to client failed: %s",
                  state["user"], msg_id, exc)
        return False

    finally:
        for file in opened_files:
            file.close()


def handle_delete(conn, state, msg):
    if state["user"] is None:
        error(conn, "DELETE", 403, "Login required")
        return

    msg_id = msg.get("msg_id")

    if not valid_uuid(msg_id):
        error(conn, "DELETE", 400, "Invalid message ID")
        return

    if not context.store.delete_mail(state["user"], msg_id):
        error(conn, "DELETE", 404, "Email not found")
        return

    log.info("DELETE user=%s msg_id=%s", state["user"], msg_id)
    respond(conn, {"type": "DELETE", "code": 200})


def handle_hello(conn, state, msg):
    return relay.handle_hello(conn, state, msg)


def handle_relay(conn, state, msg):
    return relay.handle_relay(conn, state, msg)


def handle_quit(conn, state, msg):
    respond(conn, {"type": "QUIT", "code": 200})
    return False


HANDLERS = {
    "REGISTER": handle_register,
    "LOGIN": handle_login,
    "SEND": handle_send,
    "LIST": handle_list,
    "FETCH": handle_fetch,
    "DELETE": handle_delete,
    "HELLO": handle_hello,
    "RELAY": handle_relay,
    "QUIT": handle_quit
}


def handle_command(conn, state, msg):
    command = msg.get("type")

    if not isinstance(command, str) or not command:
        error(conn, "ERROR", 400, "Invalid command type")
        return

    if command != command.upper():
        error(conn, "ERROR", 400, "Command must be uppercase")
        return

    handler = HANDLERS.get(command)

    if handler is None:
        error(conn, "ERROR", 400, "Unknown command")
        return

    if state["user"] is None and state["peer_domain"] is None:
        allowed = {"REGISTER", "LOGIN", "HELLO", "QUIT"}
    elif state["user"] is not None:
        allowed = {"SEND", "LIST", "FETCH", "DELETE", "QUIT"}
    else:
        allowed = {"RELAY", "QUIT"}

    if command not in allowed:
        error(conn, command, 403, "Command not allowed in this state")
        return

    return handler(conn, state, msg)
