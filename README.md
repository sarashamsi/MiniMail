# MiniMail

A small email system written in Python (standard library only): a TCP mail server with
SQLite storage and attachments, server-to-server relay with a DNS lookup (MX then A),
a tiny authoritative name server, and a command-line client.

## Layout

| Path | What it is |
|------|------------|
| `mailserver/` | Mail server: framing (`protocol.py`), commands (`handlers.py`), SQLite store (`store.py`), attachment streaming (`attachments.py`), DNS client (`resolver.py`), server-to-server relay (`relay.py`) |
| `nameserver/` | UDP DNS server that answers `MX` and `A` queries from `zones.txt` |
| `client/` | Command-line client (`client.py`) with an interactive shell |
| `tests/` | Unit tests and a live two-server integration test |
| `tools/` | `measure_transfer.py` (1 MiB transfer timing -> `results/results.csv`), `protocol_probe.py` (spec checks, PASS/FAIL output) |
| `results/` | Experiment evidence: `results.csv`, `*.pcap`, logs, traffic report |
| `docs/` | `CONTRACT.md` (protocol and shared interfaces) and `HANDOFF.md` (server notes) |
| `docker-compose.yml`, `Dockerfile`, `zones.txt` | Multi-container deployment: `a.test`, `b.test`, name server |

## Protocol in one paragraph

TCP, default port 2525. Every message is a 4-byte big-endian length followed by a UTF-8
JSON object (max 1 MiB). One request, one response. Attachment bytes travel raw, outside
the JSON, right after the server's `202` (upload) or after the `FETCH` response (download).
Commands before login: `REGISTER`, `LOGIN`, `HELLO`, `QUIT`. After login: `SEND`, `LIST`,
`FETCH`, `DELETE`, `QUIT`. After `HELLO` (server-to-server): `RELAY`, `QUIT`. Anything else
gets `403`; unknown or malformed requests get `400`. Full details: `docs/CONTRACT.md`.

## Run locally

Requires Python 3.10+.

```sh
# Name server (use a high port when not root)
DNS_PORT=5353 DNS_HOST=127.0.0.1 ZONES_PATH=zones.txt python nameserver/server.py

# Two mail servers on one machine (zones.txt must point both domains to 127.0.0.1)
DOMAIN=a.test NAME_SERVER=127.0.0.1 NAME_SERVER_PORT=5353 LISTEN_PORT=2525 RELAY_PORT=2526 DATA_DIR=data_a python mailserver/server.py
DOMAIN=b.test NAME_SERVER=127.0.0.1 NAME_SERVER_PORT=5353 LISTEN_PORT=2526 RELAY_PORT=2525 DATA_DIR=data_b python mailserver/server.py
```

`RELAY_PORT` is the port used to reach the *other* server, so on one machine the two values
are swapped. In Docker both servers use 2525.

### Client

```sh
python client/client.py --port 2525 register --user alice --password pw
python client/client.py --port 2526 register --user bob   --password pw
python client/client.py --port 2525 send --user alice --password pw \
       --to bob@b.test --subject hi --body hello --attach report.pdf
python client/client.py --port 2526 list  --user bob --password pw
python client/client.py --port 2526 fetch --user bob --password pw <msg_id>
python client/client.py --port 2526 delete --user bob --password pw <msg_id>
python client/client.py            # interactive shell
```

**Retrying a failed send.** If `SEND` fails with a temporary error (`451`, timeout, lost
connection) the client prints the message id. Resend with the *same* id so the destination never
stores a duplicate:

```sh
python client/client.py --port 2525 send --user alice --password pw --to bob@b.test \
       --subject hi --body hello --msg-id <id-from-the-failed-attempt>
```

In the interactive shell just type `retry`.

Environment: `MINIMAIL_HOST`, `MINIMAIL_PORT`, `MINIMAIL_DOWNLOAD_DIR`, `MINIMAIL_PASSWORD`.
Downloaded attachments are checked against the SHA-256 in the message and discarded on mismatch.

### Server environment variables

`DOMAIN` (required), `LISTEN_PORT` (2525), `RELAY_PORT` (2525), `NAME_SERVER`,
`NAME_SERVER_PORT` (53), `DATA_DIR` (`data`), `DB_PATH`, `TEMP_DIR`, `ATTACHMENTS_DIR`.

## Docker

```sh
docker compose up --build
```

Starts `nameserver` (10.0.0.10), `mail-a` (`a.test`, 10.0.0.2), `mail-b` (`b.test`, 10.0.0.3)
and the course `reference` server (`c.test`, 10.0.0.4, image `minimail-reference:1.0` must
already exist locally). Ports are only exposed inside the Docker network; run the client with
`docker build -f client/Dockerfile -t minimail-client .` and attach it to `minimail_net`
(for example `docker run --rm -it --network <project>_minimail_net -e MINIMAIL_HOST=mail-a minimail-client`).

## Experiments (part 4)

```sh
# normal network, then again after `tc qdisc add dev eth0 root netem delay 10ms loss 1%` on mail-a/mail-b
python tools/measure_transfer.py --scenario normal  --send-port 2525 --sender alice --to bob@b.test --recv-port 2526 --receiver bob
python tools/measure_transfer.py --scenario loss1pct --send-port 2525 --sender alice --to bob@b.test --recv-port 2526 --receiver bob
```

Each run appends `file_bytes,duration_seconds,result,...` to `results/results.csv` (failures are
recorded too, with the msg_id to retry). Inside Docker:
`docker compose run --rm --entrypoint python client /app/tools/measure_transfer.py --scenario normal ...`.
`tools/protocol_probe.py` prints PASS/FAIL for the protocol rules of section 5 of the assignment.

## Tests

```sh
python -m unittest discover -s tests -p 'test_*.py' -v   # unit tests (44)
python tests/test_nameserver.py                           # DNS robustness
python tests/live_integration.py                          # two servers + DNS mock, relay + attachments
```

`tests/run_all.sh` runs all three.

## Logging

The server logs to stdout (`docker compose logs mail-a`). It records REGISTER/LOGIN results,
every SEND/FETCH/DELETE with `msg_id`, relay failures with code and reason, and attachment
failures (sha256 mismatch, timeout, lost connection) with `msg_id` and cause; temporary files are
removed in every failure case.

## Status / not yet done

Fill this in honestly before submitting; the course requires unimplemented parts to be listed.

- [ ] Interoperability run against `minimail-reference:1.0` (text and attachment, both directions)
- [ ] Part 4 experiment: 1 MiB transfer without and with `tc qdisc add dev eth0 root netem delay 10ms loss 1%`
- [ ] `results/results.csv`, `*.pcap` and the 3-page traffic report in `results/`
- [ ] Saved test outputs and logs for every part

## Design notes

- Passwords: PBKDF2-HMAC-SHA256, 100 000 iterations, per-user random salt.
- `delivered_ids` keeps every accepted `msg_id` with a content fingerprint, even after the
  mail is deleted. Same id + same content = duplicate (`200`); same id + different content = `409`.
- Mails with attachments are stored with `complete = 0` and only become visible to `LIST` and
  `FETCH` after all bytes are received and their hashes verified. Incomplete mails are removed
  on restart.
- Internal file paths are never sent to clients.
- Relay errors map to SMTP-style codes: `550` unknown user or domain, `451` temporary failure
  (DNS down, timeout, hash mismatch), `409` id conflict.

## Team

| Part | Scope |
|------|-------|
| Sara (person 1) | Server core, SQLite store, authentication, local commands, relay, resolver, attachment streaming, logging |
| Yekta (person 2) | `nameserver/`, `zones.txt`, Docker Compose, relay/DNS tests, packet-loss experiment, pcap and traffic report |
| Bahar (person 3) | `client/`, client tests, `tools/`, store conflict handling, reference-server interoperability runs, `results.csv` |
