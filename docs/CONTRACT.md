# MiniMail - Shared Technical Contract

## 1. Project Structure
- mailserver/: email server implementation
- docs/: project documentation
- tests/: automated tests
- data/: persistent application data (not tracked by Git)

## 2. Network Protocol
- Transport: TCP
- Server port: 2525 (configurable)
- Frame header: 4-byte unsigned integer, big-endian
- Payload: UTF-8 encoded JSON
- Maximum JSON payload: 1,048,576 bytes
- Each request must receive its response before the next request.
- The receiver must support fragmented and consecutive frames.
- Each JSON request must be a JSON object.

## 3. Server Handler Interface
All command handlers use this signature:

    handler(conn, state, msg)

The handler is responsible for sending its response.

Initial connection state:

    state = {
        "user": None,
        "peer_domain": None
    }

## 4. Allowed Commands
Before login:
- REGISTER
- LOGIN
- HELLO
- QUIT

After local login:
- SEND
- LIST
- FETCH
- DELETE
- QUIT

After successful HELLO:
- RELAY
- QUIT

A command not allowed in the current state receives code 403.

## 5. Environment Variables
- DOMAIN: local email domain (required)
- NAME_SERVER: name server address
- DATA_DIR: persistent data directory
- LISTEN_PORT: TCP listening port (default 2525)
- TEMP_DIR: temporary files directory
- DB_PATH: SQLite database path
- ATTACHMENTS_DIR: permanent attachment directory
- NAME_SERVER_PORT: DNS server port
- RELAY_PORT: server-to-server communication port

## 6. Database
SQLite is used for persistent storage.

Tables:
- users(name PRIMARY KEY, salt, password_hash)
- mails(msg_id, owner, sender, recipient, subject, body, attachments_json, is_read, complete)
- delivered_ids(msg_id PRIMARY KEY, fingerprint)

The mail table uses the composite primary key (msg_id, owner).

Only complete emails are visible through LIST and FETCH.

Delivered message IDs must remain recorded even after an email is deleted.

## 7. Attachment Storage
Final attachment path:

    DATA_DIR/attachments/<msg_id>/<index>_<name>

Temporary files:

    DATA_DIR/tmp/

Temporary files must not be treated as completed attachments.

## 8. Response Rules
- Responses contain type and code.
- Error responses use the same type as the request.
- Unknown commands and invalid requests receive code 400.
- Unauthorized commands receive code 403.
- Responses must follow the project specification.

## 9. Handler Registration

The server maintains a HANDLERS dictionary:

    HANDLERS = {}

Each command is registered by its uppercase type.

Example:

    HANDLERS["LOGIN"] = handle_login

## 10. Team Responsibilities
- Person 1: server core, database, authentication and local mail commands.
- Person 2: server-to-server communication and relay.
- Person 3: client and attachment transfer.

This contract reflects the current server implementation and should be reviewed during final team integration.
