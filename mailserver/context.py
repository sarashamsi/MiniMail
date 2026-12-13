import os

from store import Store


DOMAIN = os.getenv("DOMAIN", "").strip().lower().rstrip(".")
if not DOMAIN:
    raise RuntimeError("DOMAIN environment variable is required")

DATA_DIR = os.getenv("DATA_DIR", "data")
TEMP_DIR = os.getenv("TEMP_DIR", os.path.join(DATA_DIR, "tmp"))
DB_PATH = os.getenv("DB_PATH", os.path.join(DATA_DIR, "minimail.db"))

ATTACHMENTS_DIR = os.getenv(
    "ATTACHMENTS_DIR",
    os.path.join(DATA_DIR, "attachments")
)


os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(TEMP_DIR, exist_ok=True)
os.makedirs(ATTACHMENTS_DIR, exist_ok=True)


# Remove temporary upload files left behind by a previous crash.
for _name in os.listdir(TEMP_DIR):
    if _name.startswith(("upload_", "relay-")):
        try:
            os.remove(os.path.join(TEMP_DIR, _name))
        except OSError:
            pass


store = Store(DB_PATH, ATTACHMENTS_DIR)