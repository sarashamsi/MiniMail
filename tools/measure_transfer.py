import argparse
import csv
import datetime
import hashlib
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "client"))
from client import MiniMailClient, MiniMailError

FIELDS = ["file_bytes", "duration_seconds", "result",
          "scenario", "direction", "sha256_match", "msg_id", "timestamp"]


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_account(host, port, user, password):
    c = MiniMailClient(host, port)
    try:
        c.register(user, password)
    except MiniMailError as exc:
        if exc.code != 409:
            raise
    finally:
        c.quit()


def append_row(path, row):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Send a random attachment, fetch it on the receiving side, verify size and sha256 and append one row to results/results.csv")
    ap.add_argument("--scenario", required=True, help="label, e.g. normal or loss1pct")
    ap.add_argument("--size", type=int, default=1_048_576)
    ap.add_argument("--out", default="results/results.csv")
    ap.add_argument("--send-host", default="127.0.0.1")
    ap.add_argument("--send-port", type=int, default=2525)
    ap.add_argument("--sender", required=True)
    ap.add_argument("--sender-password", default="pw")
    ap.add_argument("--to", required=True, help="full recipient address, e.g. bob@b.test")
    ap.add_argument("--recv-host", default="127.0.0.1", help="server of the recipient (needed to verify the download)")
    ap.add_argument("--recv-port", type=int, default=2525)
    ap.add_argument("--receiver")
    ap.add_argument("--receiver-password", default="pw")
    ap.add_argument("--direction", default="a->b")
    ap.add_argument("--msg-id", help="retry a failed attempt with the same id")
    args = ap.parse_args(argv)

    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "payload_%d.bin" % args.size)
        with open(src, "wb") as f:
            f.write(os.urandom(args.size))
        want = sha256_of(src)

        if args.recv_host and args.receiver:
            try:
                ensure_account(args.recv_host, args.recv_port, args.receiver, args.receiver_password)
            except OSError:
                pass
        sender = None
        row = {"file_bytes": args.size, "duration_seconds": "", "result": "",
               "scenario": args.scenario, "direction": args.direction,
               "sha256_match": "", "msg_id": args.msg_id or "",
               "timestamp": datetime.datetime.now().isoformat(timespec="seconds")}
        try:
            ensure_account(args.send_host, args.send_port, args.sender, args.sender_password)
            sender = MiniMailClient(args.send_host, args.send_port, timeout=120)
            sender.login(args.sender, args.sender_password)
            t0 = time.monotonic()
            try:
                row["msg_id"] = sender.send(args.to, "transfer test", "1 MiB attachment test",
                                            [src], msg_id=args.msg_id)
            finally:
                row["duration_seconds"] = round(time.monotonic() - t0, 3)
        except (MiniMailError, OSError, ValueError) as exc:
            row["result"] = "fail: %s" % exc
            if sender is not None and sender.last_failed:
                row["msg_id"] = sender.last_failed["msg_id"]
            append_row(args.out, row)
            print("FAILED:", exc, "(retry with --msg-id %s)" % row["msg_id"])
            return 1
        finally:
            if sender is not None:
                sender.quit()

        if args.recv_host and args.receiver:
            rc = MiniMailClient(args.recv_host, args.recv_port, timeout=120)
            try:
                rc.login(args.receiver, args.receiver_password)
                _, saved = rc.fetch(row["msg_id"], os.path.join(tmp, "recv"))
                ok = bool(saved) and saved[0]["sha256_ok"] and saved[0]["size"] == args.size
                if ok:
                    ok = sha256_of(saved[0]["path"]) == want
                row["sha256_match"] = "yes" if ok else "no"
                row["result"] = "success" if ok else "fail: hash/size mismatch"
            except (MiniMailError, OSError, ValueError) as exc:
                row["sha256_match"] = "no"
                row["result"] = "fail: fetch: %s" % exc
            finally:
                rc.quit()
        else:
            row["result"] = "success"

        append_row(args.out, row)
        print("%s  %d bytes  %.3f s  %s" % (row["scenario"], args.size,
                                           row["duration_seconds"], row["result"]))
        return 0 if row["result"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
