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
| `results/` | Experiment evidence: `results.csv`, `transfer_normal.pcap`, `transfer_loss.pcap`, `logs/` (unit tests, protocol probe, compose logs, interop run) |
| `report/` | `MiniMail_Wireshark_Report.pdf`: traffic analysis (normal vs. 1 % loss) |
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

Global options (`--host`, `--port`, `--download-dir`) go *before* the command; `--user` and
`--password` go after it.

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
docker load -i minimail-reference-1.0.tar.gz   # once; the image tarball is not in the repo
docker compose up --build -d
docker compose ps                              # nameserver, mail-a, mail-b, reference: Up
```

Starts `nameserver` (10.0.0.10), `mail-a` (`a.test`, 10.0.0.2), `mail-b` (`b.test`, 10.0.0.3)
and the course `reference` server (`c.test`, 10.0.0.4, accounts `carol:carol-pass` and
`dave:dave-pass`). Ports are only reachable inside the Docker network, so the client runs as a
container (service `client`, profile `tools`, `./results` mounted at `/results`):

```sh
mm() { docker compose run --rm client "$@"; }
mm --host mail-a register --user alice --password pw
mm --host mail-b register --user bob   --password pw
mm --host mail-a send --user alice --password pw --to bob@b.test --subject t1 --body hi --attach /results/test.bin
mm --host mail-b list --user bob --password pw
mm --host mail-b --download-dir /results/received fetch <msg_id> --user bob --password pw
mm --host reference list --user carol --password carol-pass
```

Stop everything with `docker compose down` (add `-v` to also delete the mail data volumes).

## Experiments (part 4)

Transfer of a 1 MiB file `alice@a.test` -> `bob@b.test`, five runs per scenario, run inside Docker:

```sh
# normal network
docker compose run --rm --entrypoint python client /app/tools/measure_transfer.py \
  --scenario normal --out /results/results.csv --send-host mail-a --sender alice \
  --to bob@b.test --recv-host mail-b --receiver bob

# 10 ms delay and 1 % loss on both mail servers
docker compose exec mail-a tc qdisc add dev eth0 root netem delay 10ms loss 1%
docker compose exec mail-b tc qdisc add dev eth0 root netem delay 10ms loss 1%
#   ... same measure_transfer command with --scenario loss1pct ...
docker compose exec mail-a tc qdisc del dev eth0 root
docker compose exec mail-b tc qdisc del dev eth0 root

# packet capture on the mail-a network namespace
docker run -d --name tcpcap --net container:minimail-mail-a -v "$(pwd)/results:/out" \
  nicolaka/netshoot tcpdump -i eth0 -w /out/transfer_loss.pcap "tcp port 2525 or udp port 53"
```

Each run appends `file_bytes,duration_seconds,result,...` to `results/results.csv` (failures are
recorded too, with the msg_id to retry). Locally (without Docker) use `--send-port`/`--recv-port`
instead of `--send-host`/`--recv-host`. `tools/protocol_probe.py` prints PASS/FAIL for the protocol
rules of section 5 of the assignment.

| Scenario | Runs | Mean time | Min / max | TCP retransmissions | Duplicate ACKs |
|----------|------|-----------|-----------|---------------------|----------------|
| `normal` | 5, all `sha256_match=yes` | 0.059 s | 0.022 / 0.105 s | 0 | 0 |
| `loss1pct` | 5, all `sha256_match=yes` | 0.638 s | 0.361 / 1.087 s | 10 (all fast retransmit) | 35 |

Retransmissions and duplicate ACKs were counted with `tshark -Y tcp.analysis.retransmission` /
`tcp.analysis.duplicate_ack`. `transfer_normal.pcap` holds one run, `transfer_loss.pcap` all five.
Details and screenshots: `report/MiniMail_Wireshark_Report.pdf`.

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

Implemented and checked:

- Parts 1-3 (accounts, SEND/LIST/FETCH/DELETE, DNS-based relay, attachments with SHA-256):
  44 unit tests, DNS robustness test and the live two-server test pass
  (`results/logs/unit_tests.txt`); `tools/protocol_probe.py` passes 36/36
  (`results/logs/protocol_probe.txt`).
- Interoperability with `minimail-reference:1.0` (`c.test`): text and a 1 MiB attachment with
  hash verification in both directions (a.test -> c.test, c.test -> a.test, b.test -> c.test).
  Evidence: `results/logs/interop.txt` and the server logs in `results/logs/compose_logs.txt`.
- Part 4: five runs each of `normal` and `loss1pct` in `results/results.csv`, packet captures
  `results/transfer_normal.pcap` and `results/transfer_loss.pcap`, and the traffic report in
  `report/`.
- Destination unreachable during an attachment transfer: the sender gets `451` with a reason,
  no incomplete mail appears and no temporary files remain (`results/logs/disconnect_test.txt`).

Known limitations (not implemented or not covered):

- The interoperability runs were done by hand with the CLI client; they are not part of the
  automated tests.
- The experiments cover one direction (`a.test` -> `b.test`) and one file size (1 MiB). Delay and
  loss were applied on `mail-a` and `mail-b` only, and the capture was taken on `mail-a`.
  They ran on Docker Desktop (macOS), i.e. a virtual network, so absolute times are not
  representative of a real network.
- No encryption: user names, passwords and mail bodies cross the network in clear text
  (visible in the report). `SHA-256` only protects file integrity.
- A request with invalid JSON gets `400` and the server then closes that connection.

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
