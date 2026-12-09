import ipaddress
import os
import socket
import struct

from zone import load_zone


TYPE_A = 1
TYPE_MX = 15
CLASS_IN = 1
RCODE_NOERROR = 0
RCODE_FORMERR = 1
RCODE_NXDOMAIN = 3


def encode_name(name):
    name = name.rstrip(".")
    if not name:
        return b"\x00"

    result = bytearray()
    for label in name.split("."):
        encoded = label.encode("ascii")
        if not encoded or len(encoded) > 63:
            raise ValueError("invalid DNS label")
        result.append(len(encoded))
        result.extend(encoded)
    result.append(0)

    if len(result) > 255:
        raise ValueError("DNS name is too long")
    return bytes(result)


def parse_question(packet):
    if len(packet) < 12:
        raise ValueError("short DNS header")

    transaction_id, flags, qdcount, ancount, nscount, arcount = struct.unpack(
        "!HHHHHH", packet[:12]
    )

    if flags & 0x8000:
        raise ValueError("packet is not a query")
    if qdcount != 1:
        raise ValueError("query must contain exactly one question")

    offset = 12
    labels = []

    while True:
        if offset >= len(packet):
            raise ValueError("incomplete QNAME")

        length = packet[offset]
        offset += 1

        # Compression pointers and reserved label encodings are rejected in queries.
        if length & 0xC0:
            raise ValueError("compressed or reserved QNAME label")
        if length == 0:
            break
        if length > 63 or offset + length > len(packet):
            raise ValueError("invalid QNAME label")

        try:
            label = packet[offset:offset + length].decode("ascii")
        except UnicodeDecodeError:
            raise ValueError("non-ASCII QNAME")

        labels.append(label)
        offset += length

    if offset + 4 > len(packet):
        raise ValueError("incomplete question fields")

    qtype, qclass = struct.unpack("!HH", packet[offset:offset + 4])
    question_end = offset + 4
    question = packet[12:question_end]
    name = ".".join(labels).lower().rstrip(".")

    return transaction_id, flags, name, qtype, qclass, question


def make_response(transaction_id, query_flags, question, answers, rcode):
    flags = 0x8000 | 0x0400 | (query_flags & 0x0100) | rcode
    header = struct.pack(
        "!HHHHHH",
        transaction_id,
        flags,
        1 if question else 0,
        len(answers),
        0,
        0,
    )
    return header + (question or b"") + b"".join(answers)


def make_answer(name, record_type, record):
    owner = encode_name(name)
    ttl = record["ttl"]
    values = record["value"]

    if record_type == TYPE_A:
        rdata = ipaddress.IPv4Address(values[0]).packed
    else:
        preference = int(values[0])
        rdata = struct.pack("!H", preference) + encode_name(values[1])

    return (
        owner
        + struct.pack("!HHIH", record_type, CLASS_IN, ttl, len(rdata))
        + rdata
    )


def answer_query(packet, records):
    if len(packet) < 2:
        print("DNS query ignored reason=transaction ID is incomplete", flush=True)
        return None

    transaction_id = struct.unpack("!H", packet[:2])[0]

    try:
        transaction_id, query_flags, name, qtype, qclass, question = parse_question(packet)
        if qtype not in (TYPE_A, TYPE_MX) or qclass != CLASS_IN:
            response = make_response(
                transaction_id, query_flags, question, [], RCODE_FORMERR
            )
            print("DNS query malformed reason=unsupported type or class", flush=True)
            return response

        record_type = "A" if qtype == TYPE_A else "MX"
        name_exists = any(record_name == name for record_name, _ in records)
        if not name_exists:
            response = make_response(
                transaction_id, query_flags, question, [], RCODE_NXDOMAIN
            )
        else:
            matching_records = records.get((name, record_type), [])
            answers = [
                make_answer(name, qtype, record)
                for record in matching_records
            ]
            response = make_response(
                transaction_id, query_flags, question, answers, RCODE_NOERROR
            )

        print(
            f"DNS query name={name} type={record_type} "
            f"answers={len(answers) if name_exists else 0} "
            f"rcode={response[3] & 0x0F}",
            flush=True,
        )
        return response

    except (ValueError, struct.error, UnicodeError) as error:
        response = make_response(
            transaction_id,
            struct.unpack("!H", packet[2:4])[0] if len(packet) >= 4 else 0,
            None,
            [],
            RCODE_FORMERR,
        )
        print(f"DNS query malformed reason={error}", flush=True)
        return response


def main():
    host = os.environ.get("DNS_HOST", "0.0.0.0")
    port = int(os.environ.get("DNS_PORT", "53"))
    zones_path = os.environ.get("ZONES_PATH", "/app/zones.txt")

    records = load_zone(zones_path)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, port))

    print(f"DNS server listening on {host}:{port}", flush=True)

    while True:
        try:
            packet, address = sock.recvfrom(4096)
            try:
                response = answer_query(packet, records)
                if response is not None:
                    sock.sendto(response, address)
            except Exception as error:
                # A malformed datagram must not stop the DNS service.
                print(f"DNS packet error reason={error}", flush=True)
        except Exception as error:
            print(f"DNS socket error reason={error}", flush=True)


if __name__ == "__main__":
    main()
