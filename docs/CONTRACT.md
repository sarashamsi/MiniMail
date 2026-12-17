# MiniMail - Technical Contract

Reference for the protocol, the shared interfaces and the configuration of the final
implementation. For how to run and test the project see `README.md`.

## 1. Repository structure

| Path | Content |
|------|---------|
| `mailserver/` | Mail server: `server.py`, `handlers.py`, `protocol.py`, `context.py`, `store.py`, `attachments.py`, `resolver.py`, `relay.py` |
| `nameserver/` | UDP DNS server (`A` and `MX` records from `zones.txt`) |
| `client/` | Command-line client with an interactive shell |
| `tools/` | `measure_transfer.py`, `protocol_probe.py` |
| `tests/` | Unit tests, DNS test, live two-server integration test |
| `results/`, `report/` | Experiment evidence (csv, pcap, logs) and the traffic report |
| `docs/` | This file |

Runtime data (`data/`, `*.db`, temporary files) is never committed.

## 2. Network protocol

- Transport: TCP, default port 2525.
- Frame: 4-byte unsigned big-endian length, then a UTF-8 JSON object (1 to 1,048,576 bytes).
- One request, one response. The receiver must handle fragmented and consecutive frames.
- Every request is a JSON object with an uppercase `type`.
- Attachment bytes are sent raw (no framing, no JSON) on the same connection: after the server's
  `202` for an upload, and right after the `FETCH` response for a download. Their sizes and
  SHA-256 hashes come from the `attachments` list in the JSON message.

### Response codes

| Code | Meaning |
|------|---------|
| 200 | Success |
| 202 | Server accepted the message and waits for the attachment bytes |
| 250 | `RELAY` accepted by the destination server |
| 400 | Invalid request or field, unknown command |
| 401 | Wrong user name or password |
| 403 | Command not allowed in the current connection state |
| 404 | Email not found in this user's mailbox |
| 409 | Duplicate registration, or same `msg_id` with different content |
| 451 | Temporary failure (DNS or destination unreachable, storage error, attachment hash mismatch) |
| 550 | Unknown recipient or domain |

Error responses use the same `type` as the request (`ERROR` if the command is unknown).
`SEND` responses always carry `msg_id`. A request with invalid JSON gets `400` and the server
then closes that connection.

## 3. Connection state and allowed commands

Handlers have the signature `handler(conn, state, msg)`, send their own response and return
`False` to close the connection. Initial state: `{"user": None, "peer_domain": None}`.

| State | Allowed commands |
|-------|------------------|
| Before login | `REGISTER`, `LOGIN`, `HELLO`, `QUIT` |
| After `LOGIN` | `SEND`, `LIST`, `FETCH`, `DELETE`, `QUIT` |
| After `HELLO` (server to server) | `RELAY`, `QUIT` |

Anything else gets `403`. Handlers are registered in the `HANDLERS` dictionary by command name.

## 4. Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `DOMAIN` | required | Mail domain of this server (the server refuses to start without it) |
| `LISTEN_PORT` | 2525 | TCP port the server listens on |
| `RELAY_PORT` | 2525 | Port used to reach other mail servers |
| `NAME_SERVER` | - | Address of the DNS server |
| `NAME_SERVER_PORT` | 53 | DNS port |
| `DATA_DIR` | `data` | Base directory for all runtime data |
| `DB_PATH` | `DATA_DIR/minimail.db` | SQLite database |
| `TEMP_DIR` | `DATA_DIR/tmp` | Temporary upload files |
| `ATTACHMENTS_DIR` | `DATA_DIR/attachments` | Verified attachments |

Name server: `DNS_HOST`, `DNS_PORT`, `ZONES_PATH`. Client: `MINIMAIL_HOST`, `MINIMAIL_PORT`,
`MINIMAIL_DOWNLOAD_DIR`, `MINIMAIL_PASSWORD`. In Docker the data directory is `/app/data`,
backed by a named volume per server.

## 5. Storage

SQLite tables:

- `users(name PRIMARY KEY, salt, password_hash)`: PBKDF2-HMAC-SHA256, 100,000 iterations,
  random salt per user.
- `mails(msg_id, owner, sender, recipient, subject, body, attachments_json, is_read, complete)`
  with primary key `(msg_id, owner)`. Only `complete = 1` mails are visible to `LIST` and `FETCH`.
- `delivered_ids(msg_id PRIMARY KEY, fingerprint)`: every accepted `msg_id` with a hash of its
  content, kept after the mail is deleted. Same id and same content is a duplicate (`200`);
  same id and different content is `409`.

Attachments: temporary files in `TEMP_DIR`, then moved to
`ATTACHMENTS_DIR/<msg_id>/<index>_<name>` once every hash matches. Incomplete mails and their
temporary files are removed when the server starts. Internal file paths are never sent to clients.

## 6. Attachment transfer rules

- At most 10 attachments per message; each is a JSON object with `name` (a plain file name),
  `size` (0 to 64 MiB) and `sha256` (64 lowercase hex characters).
- Receiving waits at most 10 seconds for data. On a hash mismatch the server replies `451` and keeps
  the connection open (all bytes were read). On timeout or a lost connection it closes the
  connection without a reply, and removes the temporary files and the unfinished mail.
- A failed `SEND` can be repeated with the same `msg_id`; the destination never stores it twice.

## 7. Server to server delivery

1. Resolve the destination domain: `MX` record first, then the `A` record of that host
   (answers are cached until their TTL expires; each query waits 1 second and is repeated up to
   3 more times).
2. Open a TCP connection to `RELAY_PORT`, send `HELLO {"domain": <own domain>}`, then `RELAY`
   with `msg_id`, `from`, `to`, `subject`, `body`, `attachments` (and the raw bytes after `202`).
3. The destination checks that the `from` domain matches the `HELLO` domain (`403` otherwise),
   that the recipient exists (`550`), and answers `250`, `409` or `451`.
4. The origin server turns `250` into `200` for its client and passes other codes and reasons on.
   Nothing is stored locally for mail destined to another domain.

## 8. Name server

`zones.txt` lines have the form `name TYPE ttl value...`:

    a.test       MX  30  10 mail.a.test
    mail.a.test  A   30  10.0.0.2

Only `A` and `MX` queries with one question are answered, in binary RFC 1035 format.
Unknown names get `NXDOMAIN`. Fixed Docker addresses: name server 10.0.0.10, `mail-a` 10.0.0.2,
`mail-b` 10.0.0.3, `reference` 10.0.0.4, `client` 10.0.0.5.

## 9. Responsibilities

| Person | Scope |
|--------|-------|
| Sara | Server core, SQLite store, authentication, local commands, relay, resolver, attachment streaming, logging |
| Yekta | `nameserver/`, `zones.txt`, Docker Compose, relay and DNS tests, packet-loss experiment, pcap and traffic report |
| Bahar | `client/`, client tests, `tools/`, store conflict handling, reference-server interoperability runs, `results.csv` |
