# MiniMail - Server Handoff

## 1. Current implementation

The `mailserver/` directory contains the server implementation:

- `server.py`: TCP listener, client threads and connection lifecycle.
- `protocol.py`: length-prefixed JSON framing.
- `context.py`: required domain, storage paths and shared Store instance.
- `store.py`: SQLite persistence, users, messages and attachment metadata.
- `handlers.py`: REGISTER, LOGIN, SEND, LIST, FETCH, DELETE, HELLO, RELAY and QUIT dispatch.
- `attachments.py`: attachment metadata validation and byte transfer.
- `resolver.py`: DNS MX/A resolution.
- `relay.py`: server-to-server delivery.

## 2. Connection state

Each client connection has this state:

    {
        "user": None,
        "peer_domain": None
    }

Local user commands require a successful LOGIN.
RELAY requires a successful HELLO.
QUIT closes the connection.

## 3. Store interface

The shared Store object is created in `context.py`.

Main methods:

- `user_exists(username)`
- `create_user(username, password)`
- `check_login(username, password)`
- `save_mail(mail, complete=True)`
- `list_mails(username)`
- `get_mail(username, msg_id)`
- `mark_read(username, msg_id)`
- `persist_attachments(msg_id, attachments, temp_paths)`
- `update_mail_attachments(msg_id, owner, attachments)`
- `delete_mail(username, msg_id)`
- `mark_complete(msg_id)`
- `discard_mail(msg_id)`

`save_mail` returns `ok`, `duplicate` or `conflict`.
Delivered message IDs remain recorded after deletion.

## 4. Attachment paths

Temporary files are stored under:

    DATA_DIR/tmp/

Verified attachments are moved to:

    DATA_DIR/attachments/<msg_id>/<index>_<name>

Only completed messages should be visible through LIST and FETCH.
FETCH returns attachment metadata in JSON followed by the raw bytes.
Internal filesystem paths must not be exposed to clients.

## 5. Environment variables

- `DOMAIN`: required local mail domain.
- `DATA_DIR`: data directory (default `data`).
- `TEMP_DIR`: temporary directory (default `DATA_DIR/tmp`).
- `DB_PATH`: SQLite database path.
- `ATTACHMENTS_DIR`: permanent attachment directory.
- `LISTEN_PORT`: TCP port (default `2525`).
- `NAME_SERVER`: DNS server address.
- `NAME_SERVER_PORT`: DNS server port, if configured by the resolver.
- `RELAY_PORT`: relay port (default `2525`).

The server intentionally fails at startup if DOMAIN is missing.

## 6. Run locally

From the project root, set the domain and start the server:

    $env:DOMAIN = "alpha.test"
    python mailserver/server.py

Run unit tests:

    python -m unittest discover -s tests -v

Run the two-server integration test:

    python tests/live_integration.py

## 7. Docker

Build:

    docker build -t minimail-server .

Run (replace the domain with the server's configured domain):

    docker run --rm -p 2525:2525 -e DOMAIN=alpha.test minimail-server

Persistent data should be mounted to a volume in deployment.

## 8. Integration and handoff notes

The relay and resolver modules are present and integrated with the server handlers.
The two-process integration test uses a local DNS mock; it verifies relay delivery and
attachment transfer between two test server processes. This is not a substitute for
testing against the team's final DNS service and deployment environment.

Confirm module ownership and any additional changes made by other team members
before the final team merge. The shared interface contract is in `docs/CONTRACT.md`.

## 9. Known deployment checks

- Configure a unique DOMAIN for each server.
- Configure NAME_SERVER and the corresponding DNS service.
- Ensure the relay port is reachable between servers.
- Mount persistent storage for the database and attachments.
- Run the unit and integration tests after merging changes.
