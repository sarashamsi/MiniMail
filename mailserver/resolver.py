import os
import random
import socket
import struct
import threading
import time


TYPE_A = 1
TYPE_MX = 15
CLASS_IN = 1
RCODE_NOERROR = 0
RCODE_NXDOMAIN = 3

CACHE_LOCK = threading.Lock()
CACHE = {}


class ResolveError(Exception):
    def __init__(self, code, reason):
        self.code = code
        self.reason = reason
        super().__init__(reason)


def _normalize_name(name):
    if not isinstance(name, str):
        raise ValueError("domain must be a string")
    name = name.rstrip(".").lower()
    if not name or len(name) > 253:
        raise ValueError("invalid domain name")
    labels = name.split(".")
    if any(not label or len(label) > 63 for label in labels):
        raise ValueError("invalid domain name")
    return name


def _encode_name(name):
    name = _normalize_name(name)
    result = bytearray()
    for label in name.split("."):
        encoded = label.encode("ascii")
        result.append(len(encoded))
        result.extend(encoded)
    result.append(0)
    return bytes(result)


def _decode_name(packet, offset):
    labels = []
    position = offset
    next_offset = None
    visited = set()

    while True:
        if position >= len(packet):
            raise ValueError("name extends past packet")

        length = packet[position]
        if length & 0xC0 == 0xC0:
            if position + 1 >= len(packet):
                raise ValueError("short compression pointer")
            pointer = ((length & 0x3F) << 8) | packet[position + 1]
            if pointer >= len(packet) or pointer in visited:
                raise ValueError("invalid compression pointer")
            visited.add(pointer)
            if len(visited) > 32:
                raise ValueError("too many compression pointers")
            if next_offset is None:
                next_offset = position + 2
            position = pointer
            continue

        if length & 0xC0:
            raise ValueError("unsupported label encoding")
        position += 1
        if length == 0:
            break
        if length > 63 or position + length > len(packet):
            raise ValueError("invalid label length")
        label = packet[position:position + length].decode("ascii")
        labels.append(label.lower())
        position += length
        if sum(len(part) + 1 for part in labels) > 254:
            raise ValueError("name is too long")

    name = ".".join(labels)
    return name, (next_offset if next_offset is not None else position)


def _build_query(name, qtype, transaction_id):
    question = _encode_name(name) + struct.pack("!HH", qtype, CLASS_IN)
    header = struct.pack("!HHHHHH", transaction_id, 0x0100, 1, 0, 0, 0)
    return header + question, question


def _parse_response(packet):
    if len(packet) < 12:
        raise ValueError("short DNS header")

    transaction_id, flags, qdcount, ancount, nscount, arcount = struct.unpack(
        "!HHHHHH", packet[:12]
    )
    if not flags & 0x8000 or qdcount != 1:
        raise ValueError("not a valid DNS response")

    name, offset = _decode_name(packet, 12)
    if offset + 4 > len(packet):
        raise ValueError("short DNS question")
    qtype, qclass = struct.unpack("!HH", packet[offset:offset + 4])
    offset += 4

    answers = []
    for _ in range(ancount):
        owner, offset = _decode_name(packet, offset)
        if offset + 10 > len(packet):
            raise ValueError("short resource record")
        record_type, record_class, ttl, rdlength = struct.unpack(
            "!HHIH", packet[offset:offset + 10]
        )
        offset += 10
        end = offset + rdlength
        if end > len(packet):
            raise ValueError("short resource data")

        if record_class == CLASS_IN and record_type == TYPE_A:
            if rdlength != 4:
                raise ValueError("invalid A record")
            value = socket.inet_ntoa(packet[offset:end])
            answers.append({"name": owner, "type": TYPE_A, "ttl": ttl, "value": value})
        elif record_class == CLASS_IN and record_type == TYPE_MX:
            if rdlength < 3:
                raise ValueError("invalid MX record")
            preference = struct.unpack("!H", packet[offset:offset + 2])[0]
            exchange, consumed = _decode_name(packet, offset + 2)
            if consumed != end:
                raise ValueError("invalid MX exchange name")
            answers.append({
                "name": owner, "type": TYPE_MX, "ttl": ttl,
                "preference": preference, "value": exchange,
            })
        offset = end

    return {
        "id": transaction_id,
        "flags": flags,
        "name": name,
        "qtype": qtype,
        "qclass": qclass,
        "rcode": flags & 0x000F,
        "answers": answers,
    }


def _cached(name, qtype):
    key = (name, qtype)
    now = time.monotonic()
    with CACHE_LOCK:
        item = CACHE.get(key)
        if item is None:
            return None
        expires_at, records = item
        if now >= expires_at:
            del CACHE[key]
            return None
        print("DNS cache hit name={} type={}".format(name, qtype), flush=True)
        return [record.copy() for record in records]


def _store_cache(name, qtype, records):
    if not records:
        return
    ttl = min(record["ttl"] for record in records)
    if ttl <= 0:
        return
    with CACHE_LOCK:
        CACHE[(name, qtype)] = (
            time.monotonic() + ttl,
            [record.copy() for record in records],
        )


def _query(name, qtype):
    cached = _cached(name, qtype)
    if cached is not None:
        return cached

    server_host = os.environ.get("NAME_SERVER", "127.0.0.1")
    try:
        server_port = int(os.environ.get("NAME_SERVER_PORT", "53"))
        server_address = (server_host, server_port)
        transaction_id = random.randrange(0, 65536)
        query_packet, expected_question = _build_query(name, qtype, transaction_id)
    except (ValueError, OSError) as exc:
        raise ResolveError(451, "invalid name server configuration: {}".format(exc))

    print("DNS query name={} type={}".format(name, qtype), flush=True)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(1.0)
            for attempt in range(4):
                if attempt:
                    print("DNS retry name={} type={} attempt={}".format(
                        name, qtype, attempt + 1
                    ), flush=True)
                try:
                    sock.sendto(query_packet, server_address)
                    deadline = time.monotonic() + 1.0
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise socket.timeout
                        sock.settimeout(remaining)
                        response, _ = sock.recvfrom(65535)
                        if len(response) < 2:
                            continue
                        response_id = struct.unpack("!H", response[:2])[0]
                        if response_id != transaction_id:
                            continue
                        try:
                            parsed = _parse_response(response)
                        except (ValueError, UnicodeError, struct.error, IndexError):
                            continue
                        if parsed["id"] != transaction_id:
                            continue
                        if parsed["name"] != name or parsed["qtype"] != qtype or parsed["qclass"] != CLASS_IN:
                            continue
                        if parsed["rcode"] == RCODE_NXDOMAIN:
                            raise ResolveError(550, "domain does not exist: {}".format(name))
                        if parsed["rcode"] != RCODE_NOERROR:
                            raise ResolveError(451, "name server returned DNS error {}".format(parsed["rcode"]))

                        records = [
                            record for record in parsed["answers"]
                            if record["name"] == name and record["type"] == qtype
                        ]
                        _store_cache(name, qtype, records)
                        return records
                except socket.timeout:
                    continue
                except ResolveError:
                    raise
                except OSError:
                    continue
    except OSError as exc:
        raise ResolveError(451, "DNS query failed: {}".format(exc))

    raise ResolveError(451, "name server did not respond for {}".format(name))


def resolve(domain):
    try:
        domain = _normalize_name(domain)
    except (ValueError, UnicodeError) as exc:
        raise ResolveError(550, "invalid domain: {}".format(exc))

    mx_records = _query(domain, TYPE_MX)
    if not mx_records:
        raise ResolveError(550, "MX record not found for {}".format(domain))

    mx_record = min(mx_records, key=lambda record: record["preference"])
    mail_host = mx_record["value"]

    a_records = _query(mail_host, TYPE_A)
    if not a_records:
        raise ResolveError(550, "A record not found for {}".format(mail_host))

    return a_records[0]["value"]
