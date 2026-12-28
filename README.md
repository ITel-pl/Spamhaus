# Spamhaus DROP for UniFi

Run `python3 convert_drop.py` to download both official Spamhaus DROP JSON Lines
feeds. The converter uses only the Python standard library. It writes IPv4 to
`drop.txt` and IPv6 to `dropv6.txt` beside the script, in source order, with
one canonical CIDR per LF-terminated line and no comments or headers.

In UniFi, create a dynamic list for each address family and point it at the

- `https://raw.githubusercontent.com/ITel-pl/Spamhaus/main/drop.txt`
- `https://raw.githubusercontent.com/ITel-pl/Spamhaus/main/dropv6.txt`

GitHub Actions runs at 03:23 and 15:23 UTC and on manual dispatch. It runs
the tests before committing changed lists.

## Validation

Each nonblank line must be a JSON object. One final metadata object must
give the exact nonnegative integer record count and a Unix timestamp no
older than 60 days or more than one day ahead. IPv4 requires at least 500
entries and prefixes of /8 or longer. IPv6 requires 20 and /19 or longer.
The converter rejects malformed CIDRs, host bits, wrong address families,
and special-use overlaps. Nested ranges are allowed.

Every entry counts toward the metadata total and the minimum, including
repeated CIDRs with different SBL IDs. The converter writes each CIDR once
in first-seen order and reports how many repeats it collapsed.

Both feeds must pass before any output is staged. Each file is synced and
replaced atomically. If the second replacement fails, the first is rolled
back. A crash between replacements can still leave a mixed pair.

## Offline use and tests

```sh
python3 convert_drop.py --input-v4 drop_v4.json --input-v6 drop_v6.json --output-dir out
python3 -m unittest discover -s tests
```

## Credits

[Spamhaus DROP](https://www.spamhaus.org/blocklists/do-not-route-or-peer/)
data (c) The Spamhaus Project SLU. See the [DROP terms](https://www.spamhaus.org/drop/terms/).

The [Planedrop video and repository](https://github.com/planedrop/spamhaus_drop_converted)
inspired the idea of converting the JSON for UniFi. This implementation was written independently.
