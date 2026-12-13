import argparse
import getpass
import hashlib
import json
import os
import socket
import struct
import sys
import uuid

MAX_MESSAGE_SIZE = 1024 * 1024
CHUNK = 64 * 1024
DEFAULT_HOST = os.getenv("MINIMAIL_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.getenv("MINIMAIL_PORT", "2525"))
DEFAULT_DOWNLOAD_DIR = os.getenv("MINIMAIL_DOWNLOAD_DIR", "received")


class MiniMailError(Exception):
    def __init__(self, code, message):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message


def recv_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise ConnectionError("connection closed by the server")
        data.extend(chunk)
    return bytes(data)


def send_message(sock, message):
    payload = json.dumps(message).encode("utf-8")
    if len(payload) > MAX_MESSAGE_SIZE:
        raise ValueError("message is larger than 1 MiB")
    sock.sendall(struct.pack("!I", len(payload)) + payload)


def recv_message(sock):
    (size,) = struct.unpack("!I", recv_exact(sock, 4))
    if size == 0 or size > MAX_MESSAGE_SIZE:
        raise ValueError("invalid message size from server: %d" % size)
    message = json.loads(recv_exact(sock, size).decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("server message is not a JSON object")
    return message


def file_info(path):
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return {
        "name": os.path.basename(path),
        "size": size,
        "sha256": digest.hexdigest(),
    }


def unique_path(directory, name):
    name = os.path.basename(name) or "attachment"
    path = os.path.join(directory, name)
    base, ext = os.path.splitext(name)
    n = 1
    while os.path.exists(path):
        path = os.path.join(directory, "%s_%d%s" % (base, n, ext))
        n += 1
    return path


class MiniMailClient:
    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=30):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.user = None
        self.last_failed = None

    def _expect(self, command, success_codes=(200,)):
        reply = recv_message(self.sock)
        code = reply.get("code")
        if reply.get("type") == "ERROR" or code not in success_codes:
            raise MiniMailError(code, reply.get("message", "unknown error"))
        if reply.get("type") != command:
            raise MiniMailError(code, "unexpected reply type %r" % reply.get("type"))
        return reply

    def _request(self, message, success_codes=(200,)):
        send_message(self.sock, message)
        return self._expect(message["type"], success_codes)

    def register(self, user, password):
        self._request({"type": "REGISTER", "user": user, "password": password})

    def login(self, user, password):
        self._request({"type": "LOGIN", "user": user, "password": password})
        self.user = user

    def list_mails(self):
        return self._request({"type": "LIST"})["messages"]

    def send(self, to, subject, body, attach_paths=(), msg_id=None):
        attach_paths = list(attach_paths)
        infos = [file_info(p) for p in attach_paths]
        msg_id = msg_id or str(uuid.uuid4())
        self.last_failed = {"to": to, "subject": subject, "body": body,
                            "attach": attach_paths, "msg_id": msg_id}
        message = {
            "type": "SEND",
            "msg_id": msg_id,
            "to": to,
            "subject": subject,
            "body": body,
        }
        if infos:
            message["attachments"] = infos

        send_message(self.sock, message)
        if infos:
            reply = self._expect("SEND", success_codes=(200, 202))
            if reply.get("code") == 202:
                for path in attach_paths:
                    with open(path, "rb") as f:
                        while True:
                            chunk = f.read(CHUNK)
                            if not chunk:
                                break
                            self.sock.sendall(chunk)
                self._expect("SEND")
        else:
            self._expect("SEND")
        self.last_failed = None
        return msg_id

    def retry_last(self):
        if self.last_failed is None:
            raise MiniMailError(0, "nothing to retry")
        f = self.last_failed
        return self.send(f["to"], f["subject"], f["body"], f["attach"], msg_id=f["msg_id"])

    def fetch(self, msg_id, download_dir=DEFAULT_DOWNLOAD_DIR):
        reply = self._request({"type": "FETCH", "msg_id": msg_id})
        mail = reply["mail"]
        saved = []
        for info in mail.get("attachments") or []:
            os.makedirs(download_dir, exist_ok=True)
            path = unique_path(download_dir, info["name"])
            digest = hashlib.sha256()
            remaining = info["size"]
            with open(path, "wb") as f:
                while remaining > 0:
                    chunk = self.sock.recv(min(CHUNK, remaining))
                    if not chunk:
                        raise ConnectionError("connection closed during attachment")
                    f.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            ok = digest.hexdigest() == info["sha256"]
            if not ok:
                os.remove(path)
            saved.append({"name": info["name"], "path": path if ok else None,
                          "size": info["size"], "sha256_ok": ok})
        return mail, saved

    def delete(self, msg_id):
        self._request({"type": "DELETE", "msg_id": msg_id})

    def quit(self):
        try:
            send_message(self.sock, {"type": "QUIT"})
            recv_message(self.sock)
        except (OSError, ValueError):
            pass
        finally:
            self.sock.close()


def print_list(messages):
    if not messages:
        print("(inbox is empty)")
        return
    for i, m in enumerate(messages, 1):
        mark = " " if m.get("read") else "*"
        print("%2d. %s %-24s %-30s %s" % (
            i, mark, m.get("from", ""), (m.get("subject") or "")[:30], m.get("msg_id", "")))
    print("(* = unread)")


def print_mail(mail, saved):
    print("From:    %s" % mail.get("from"))
    print("To:      %s" % mail.get("to"))
    print("Subject: %s" % mail.get("subject"))
    print()
    print(mail.get("body", ""))
    for item in saved:
        if item["sha256_ok"]:
            print("\n[attachment saved: %s (%d bytes, sha256 OK)]" % (item["path"], item["size"]))
        else:
            print("\n[attachment %s FAILED the sha256 check and was discarded]" % item["name"])


HELP = """Commands:
  register              create an account
  login                 log in
  send                  send an email (asks for recipient, subject, body, files)
  list                  show your inbox
  fetch <n|msg_id>      read an email (n = number from the last list)
  delete <n|msg_id>     delete an email
  retry                 resend the last failed email with the same msg_id
  quit                  leave
"""


def run_shell(client, download_dir):
    ids = []

    def resolve(arg):
        if arg.isdigit() and 1 <= int(arg) <= len(ids):
            return ids[int(arg) - 1]
        return arg

    print(HELP)
    while True:
        try:
            line = input("minimail> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        cmd, _, arg = line.partition(" ")
        arg = arg.strip()
        try:
            if cmd == "register":
                client.register(input("username: ").strip(), getpass.getpass("password: "))
                print("registered; now use 'login'")
            elif cmd == "login":
                client.login(input("username: ").strip(), getpass.getpass("password: "))
                print("logged in")
            elif cmd == "send":
                to = input("to (user@domain): ").strip()
                subject = input("subject: ")
                body = input("body: ")
                files = input("attachments (paths separated by spaces, empty for none): ").split()
                msg_id = client.send(to, subject, body, files)
                print("sent (id %s)" % msg_id)
            elif cmd == "retry":
                print("sent (id %s)" % client.retry_last())
            elif cmd == "list":
                msgs = client.list_mails()
                ids[:] = [m["msg_id"] for m in msgs]
                print_list(msgs)
            elif cmd == "fetch" and arg:
                print_mail(*client.fetch(resolve(arg), download_dir))
            elif cmd == "delete" and arg:
                client.delete(resolve(arg))
                print("deleted")
            elif cmd in ("quit", "exit"):
                break
            else:
                print(HELP)
        except MiniMailError as exc:
            print("error %s" % exc)
            if client.last_failed and cmd in ("send", "retry"):
                print("(type 'retry' to resend with the same id %s)" % client.last_failed["msg_id"])
        except FileNotFoundError as exc:
            print("file not found: %s" % exc.filename)
        except (ConnectionError, OSError, ValueError) as exc:
            print("connection problem: %s" % exc)
            break


def _retry_hint(client):
    if client.last_failed:
        print("to retry without creating a duplicate, add: --msg-id %s"
              % client.last_failed["msg_id"], file=sys.stderr)


def get_password(args):
    return args.password or os.getenv("MINIMAIL_PASSWORD") or getpass.getpass("password: ")


def main(argv=None):
    parser = argparse.ArgumentParser(description="MiniMail command-line client")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--download-dir", default=DEFAULT_DOWNLOAD_DIR)
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("shell", help="interactive mode (default)")

    def add_account(p):
        p.add_argument("--user", required=True)
        p.add_argument("--password")

    add_account(sub.add_parser("register", help="create an account"))
    add_account(sub.add_parser("list", help="list the inbox"))

    p = sub.add_parser("send", help="send an email")
    add_account(p)
    p.add_argument("--to", required=True)
    p.add_argument("--subject", default="")
    p.add_argument("--body", default="")
    p.add_argument("--attach", action="append", default=[], metavar="FILE")
    p.add_argument("--msg-id", help="reuse the id of an earlier failed send (safe retry)")

    for name in ("fetch", "delete"):
        p = sub.add_parser(name, help="%s an email" % name)
        add_account(p)
        p.add_argument("msg_id")

    args = parser.parse_args(argv)
    command = args.command or "shell"

    try:
        client = MiniMailClient(args.host, args.port)
    except OSError as exc:
        print("cannot connect to %s:%d: %s" % (args.host, args.port, exc), file=sys.stderr)
        return 2

    try:
        if command == "shell":
            run_shell(client, args.download_dir)
            return 0

        password = get_password(args)
        if command == "register":
            client.register(args.user, password)
            print("registered %s" % args.user)
            return 0

        client.login(args.user, password)
        if command == "list":
            print_list(client.list_mails())
        elif command == "send":
            print("sent (id %s)" % client.send(args.to, args.subject, args.body,
                                           args.attach, msg_id=args.msg_id))
        elif command == "fetch":
            print_mail(*client.fetch(args.msg_id, args.download_dir))
        elif command == "delete":
            client.delete(args.msg_id)
            print("deleted")
        return 0
    except MiniMailError as exc:
        print("error %s" % exc, file=sys.stderr)
        _retry_hint(client)
        return 1
    except FileNotFoundError as exc:
        print("file not found: %s" % exc.filename, file=sys.stderr)
        return 1
    except (ConnectionError, OSError, ValueError) as exc:
        print("connection problem: %s" % exc, file=sys.stderr)
        _retry_hint(client)
        return 2
    finally:
        client.quit()


if __name__ == "__main__":
    sys.exit(main())
