"""Convert Spamhaus DROP JSON Lines to UniFi network lists."""

import argparse
import json
import os
import sys
import time
from contextlib import ExitStack
from http.client import HTTPException, HTTPSConnection
from ipaddress import ip_network
from pathlib import Path
from tempfile import NamedTemporaryFile

MAX_BYTES = 5 * 1024 * 1024
MIN_RECORDS = {4: 500, 6: 20}
MIN_PREFIX = {4: 8, 6: 19}
DAY = 86400
# Restrict IPv6 to global unicast and exclude special allocations within it.
GLOBAL_V6 = ip_network("2000::/3")
SPECIAL = {
    4: tuple(map(ip_network, """
        0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8
        169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 192.0.2.0/24
        192.88.99.0/24 192.168.0.0/16 198.18.0.0/15 198.51.100.0/24
        203.0.113.0/24 224.0.0.0/4 240.0.0.0/4
    """.split())),
    6: tuple(map(ip_network, """
        2001::/23 2001:db8::/32 2002::/16 3fff::/20
    """.split())),
}


def download(version):
    path = f"/drop/drop_v{version}.json"
    conn = HTTPSConnection("www.spamhaus.org", timeout=30)
    try:
        conn.request("GET", path, headers={"User-Agent": "UniFi-DROP-Converter/1.0"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"{path}: HTTP {response.status}")
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError(f"{path}: download exceeds {MAX_BYTES} bytes")
            if response.length:
                raise ValueError(f"{path}: incomplete download")
            return data
    finally:
        conn.close()


def check_network(cidr, version):
    if not isinstance(cidr, str) or "%" in cidr or not cidr.partition("/")[2].isdigit():
        raise ValueError(f"invalid CIDR: {cidr!r}")
    network = ip_network(cidr, strict=True)
    if network.version != version:
        raise ValueError(f"expected IPv{version}: {cidr}")
    if network.prefixlen < MIN_PREFIX[version]:
        raise ValueError(f"prefix too broad: {cidr}")
    if (version == 6 and not network.subnet_of(GLOBAL_V6)) or any(
        network.overlaps(block) for block in SPECIAL[version]
    ):
        raise ValueError(f"special-use address space: {cidr}")
    return str(network)


def reject_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def validate(data, version):
    entries = {}
    record_count = 0
    metadata = None
    for number, line in enumerate(data.decode("utf-8").split("\n"), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line, parse_constant=reject_constant)
            if not isinstance(record, dict):
                raise ValueError("expected a JSON object")
            if metadata is not None:
                raise ValueError("metadata must occur once, at the end")
            if record.get("type") == "metadata":
                metadata = record
                continue
            cidr = check_network(record.get("cidr"), version)
            record_count += 1
            entries[cidr] = None
        except ValueError as exc:
            raise ValueError(f"IPv{version} line {number}: {exc}") from exc

    if metadata is None:
        raise ValueError(f"IPv{version}: missing metadata")
    count = metadata.get("records")
    if type(count) is not int or count < 0:
        raise ValueError(f"IPv{version}: invalid metadata records")
    if count != record_count:
        raise ValueError(f"IPv{version}: expected {count} records, got {record_count}")
    if count < MIN_RECORDS[version]:
        raise ValueError(f"IPv{version}: too few records ({count})")
    timestamp = metadata.get("timestamp")
    now = time.time()
    if type(timestamp) is not int or not now - 60 * DAY <= timestamp <= now + DAY:
        raise ValueError(f"IPv{version}: invalid or out-of-range timestamp {timestamp!r}")
    repeated = record_count - len(entries)
    if repeated:
        print(f"Note: IPv{version}: collapsed {repeated} repeated CIDR(s)")
    return list(entries)


def publish(directory, v4, v6):
    directory.mkdir(parents=True, exist_ok=True)
    first, second = directory / "drop.txt", directory / "dropv6.txt"
    with ExitStack() as cleanup:
        def stage(data):
            with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as file:
                path = Path(file.name)
                cleanup.callback(path.unlink, missing_ok=True)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            return path

        new4 = stage(("\n".join(v4) + "\n").encode("ascii"))
        new6 = stage(("\n".join(v6) + "\n").encode("ascii"))
        # Only the first replacement needs rollback if the second fails.
        backup = stage(first.read_bytes()) if first.exists() else None
        os.replace(new4, first)
        try:
            os.replace(new6, second)
        except BaseException:
            if backup is None:
                first.unlink()
            else:
                os.replace(backup, first)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--input-v4", type=Path)
    parser.add_argument("--input-v6", type=Path)
    args = parser.parse_args(argv)
    if bool(args.input_v4) != bool(args.input_v6):
        parser.error("--input-v4 and --input-v6 must be given together")
    try:
        v4 = validate(args.input_v4.read_bytes() if args.input_v4 else download(4), 4)
        v6 = validate(args.input_v6.read_bytes() if args.input_v6 else download(6), 6)
        publish(args.output_dir, v4, v6)
    except (OSError, HTTPException, ValueError, RecursionError) as exc:
        print(f"DROP conversion failed: {exc}", file=sys.stderr)
        return 1
    print(f"IPv4: {len(v4)} unique CIDRs, IPv6: {len(v6)} unique CIDRs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
