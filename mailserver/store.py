
import os
import sqlite3
import json
import hashlib
import hmac


def get_connection(db_path):
    """Create a connection to the SQLite database."""
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    return conn


def init_db(db_path):
    """Create database tables if they do not exist."""
    conn = get_connection(db_path)

    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                name TEXT PRIMARY KEY,
                salt BLOB NOT NULL,
                password_hash BLOB NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mails (
                msg_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                sender TEXT NOT NULL,
                recipient TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                attachments_json TEXT NOT NULL DEFAULT '[]',
                is_read INTEGER NOT NULL DEFAULT 0,
                complete INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (msg_id, owner),
                FOREIGN KEY (owner) REFERENCES users(name)
            );

            CREATE TABLE IF NOT EXISTS delivered_ids (
                msg_id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL
            );
        """)

        conn.commit()

    finally:
        conn.close()



def create_user(db_path, username, password):
    """Create a user with a securely hashed password."""
    if not isinstance(username, str) or not username.strip():
        return False

    if not isinstance(password, str) or not password:
        return False

    salt = os.urandom(16)

    password_hash = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        100_000
    )

    conn = get_connection(db_path)

    try:
        conn.execute(
            """
            INSERT INTO users (name, salt, password_hash)
            VALUES (?, ?, ?)
            """,
            (username, salt, password_hash)
        )

        conn.commit()
        return True

    except sqlite3.IntegrityError:
        return False

    finally:
        conn.close()


def check_login(db_path, username, password):
    """Verify a user's password."""
    conn = get_connection(db_path)

    try:
        user = conn.execute(
            "SELECT salt, password_hash FROM users WHERE name = ?",
            (username,)
        ).fetchone()

        if user is None:
            return False

        password_hash = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            user["salt"],
            100_000
        )

        return hmac.compare_digest(
            password_hash,
            user["password_hash"]
        )

    finally:
        conn.close()




def calculate_fingerprint(mail):
    """Create a unique fingerprint for an email's content."""
    attachments = mail.get("attachments", [])

    attachment_info = []

    for attachment in attachments:
        attachment_info.append({
            "name": attachment.get("name"),
            "size": attachment.get("size"),
            "sha256": attachment.get("sha256")
        })

    content = {
        "from": mail["from"],
        "to": mail["to"],
        "subject": mail["subject"],
        "body": mail["body"],
        "attachments": attachment_info
    }

    serialized = json.dumps(
        content,
        sort_keys=True,
        ensure_ascii=False
    )

    return hashlib.sha256(
        serialized.encode("utf-8")
    ).hexdigest()


def save_mail(db_path, mail, complete=True):
    """Save an email and prevent duplicate delivery."""
    msg_id = mail["msg_id"]
    fingerprint = calculate_fingerprint(mail)

    conn = get_connection(db_path)

    try:
        existing = conn.execute(
            "SELECT fingerprint FROM delivered_ids WHERE msg_id = ?",
            (msg_id,)
        ).fetchone()

        if existing is not None:
            if existing["fingerprint"] == fingerprint:
                return "duplicate"
            return "conflict"

        owner = mail["to"].split("@")[0]

        conn.execute(
            """
            INSERT INTO mails (
                msg_id, owner, sender, recipient,
                subject, body, attachments_json,
                is_read, complete
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                msg_id,
                owner,
                mail["from"],
                mail["to"],
                mail["subject"],
                mail["body"],
                json.dumps(mail.get("attachments", [])),
                int(complete)
            )
        )

        conn.execute(
            """
            INSERT INTO delivered_ids (msg_id, fingerprint)
            VALUES (?, ?)
            """,
            (msg_id, fingerprint)
        )

        conn.commit()
        return "ok"

    except sqlite3.IntegrityError:
        conn.rollback()
        return "conflict"

    finally:
        conn.close()




def list_mails(db_path, username):
    """Return complete emails belonging to a user."""
    conn = get_connection(db_path)

    try:
        rows = conn.execute(
            """
            SELECT msg_id, sender, recipient, subject, is_read
            FROM mails
            WHERE owner = ? AND complete = 1
            ORDER BY rowid DESC
            """,
            (username,)
        ).fetchall()

        return [
            {
                "msg_id": row["msg_id"],
                "from": row["sender"],
                "to": row["recipient"],
                "subject": row["subject"],
                "read": bool(row["is_read"])
            }
            for row in rows
        ]

    finally:
        conn.close()


def get_mail(db_path, username, msg_id):
    """Get a complete email belonging to a user."""
    conn = get_connection(db_path)

    try:
        row = conn.execute(
            """
            SELECT msg_id, sender, recipient, subject,
                   body, attachments_json, is_read
            FROM mails
            WHERE msg_id = ? AND owner = ? AND complete = 1
            """,
            (msg_id, username)
        ).fetchone()

        if row is None:
            return None

        return {
            "msg_id": row["msg_id"],
            "from": row["sender"],
            "to": row["recipient"],
            "subject": row["subject"],
            "body": row["body"],
            "attachments": json.loads(row["attachments_json"]),
            "read": bool(row["is_read"])
        }

    finally:
        conn.close()


def mark_read(db_path, username, msg_id):
    """Mark an email as read."""
    conn = get_connection(db_path)

    try:
        cursor = conn.execute(
            """
            UPDATE mails
            SET is_read = 1
            WHERE msg_id = ? AND owner = ? AND complete = 1
            """,
            (msg_id, username)
        )

        conn.commit()
        return cursor.rowcount > 0

    finally:
        conn.close()


def delete_mail(db_path, username, msg_id):
    """Delete an email belonging to a user."""
    conn = get_connection(db_path)

    try:
        cursor = conn.execute(
            """
            DELETE FROM mails
            WHERE msg_id = ? AND owner = ?
            """,
            (msg_id, username)
        )

        conn.commit()
        return cursor.rowcount > 0

    finally:
        conn.close()



def mark_complete(db_path, msg_id, owner):
    """Mark an email as completely received."""
    conn = get_connection(db_path)

    try:
        cursor = conn.execute(
            """
            UPDATE mails
            SET complete = 1
            WHERE msg_id = ? AND owner = ?
            """,
            (msg_id, owner)
        )

        conn.commit()
        return cursor.rowcount > 0

    finally:
        conn.close()



def discard_mail(db_path, msg_id, owner):
    """Remove an incomplete email and its delivery record."""
    conn = get_connection(db_path)

    try:
        cursor = conn.execute(
            """
            DELETE FROM mails
            WHERE msg_id = ? AND owner = ? AND complete = 0
            """,
            (msg_id, owner)
        )

        if cursor.rowcount > 0:
            conn.execute(
                "DELETE FROM delivered_ids WHERE msg_id = ?",
                (msg_id,)
            )

        conn.commit()
        return cursor.rowcount > 0

    finally:
        conn.close()

