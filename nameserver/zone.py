import ipaddress


def _valid_name(name):
    if name.endswith("."):
        name = name[:-1]
    if not name or len(name) > 253:
        return False

    for label in name.split("."):
        if not label or len(label) > 63:
            return False
        if label[0] == "-" or label[-1] == "-":
            return False
        if not all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in label):
            return False
    return True


def load_zone(path):
    records = {}

    with open(path, encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue

            parts = line.split()
            if len(parts) < 4:
                raise ValueError(f"line {line_number}: incomplete record")

            name, kind, ttl_text = parts[:3]
            values = parts[3:]
            name = name.lower()
            if name.endswith("."):
                name = name[:-1]
            kind = kind.upper()

            if not _valid_name(name):
                raise ValueError(f"line {line_number}: invalid hostname")

            if not ttl_text.isdecimal():
                raise ValueError(f"line {line_number}: TTL must be an integer")
            ttl = int(ttl_text)
            if ttl > 0xFFFFFFFF:
                raise ValueError(f"line {line_number}: TTL is out of range")

            if kind == "MX":
                if len(values) != 2:
                    raise ValueError(
                        f"line {line_number}: MX requires preference and hostname"
                    )
                if not values[0].isdecimal():
                    raise ValueError(f"line {line_number}: invalid MX preference")
                preference = int(values[0])
                if preference > 65535:
                    raise ValueError(f"line {line_number}: MX preference is out of range")
                if not _valid_name(values[1]):
                    raise ValueError(f"line {line_number}: invalid MX hostname")
                values[1] = values[1].lower()
                if values[1].endswith("."):
                    values[1] = values[1][:-1]

            elif kind == "A":
                if len(values) != 1:
                    raise ValueError(f"line {line_number}: A requires one IPv4 address")
                try:
                    address = ipaddress.IPv4Address(values[0])
                except ipaddress.AddressValueError:
                    raise ValueError(f"line {line_number}: invalid IPv4 address")
                values[0] = str(address)

            else:
                raise ValueError(f"line {line_number}: unsupported record type {kind}")

            key = (name, kind)
            records.setdefault(key, []).append({
                "ttl": ttl,
                "value": values,
            })

    return records
