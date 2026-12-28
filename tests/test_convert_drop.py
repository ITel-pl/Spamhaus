import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import convert_drop as drop


def feed(*cidrs, **fields):
    metadata = dict(type="metadata", records=len(cidrs), timestamp=int(time.time()))
    metadata.update(fields)
    rows = [{"cidr": cidr} for cidr in cidrs] + [metadata]
    return b"\n".join(json.dumps(row).encode() for row in rows) + b"\n"


V4 = feed("8.8.8.0/24", "8.8.0.0/16")
V6 = feed("2606:4700:0000::/32")


@patch.dict(drop.MIN_RECORDS, {4: 1, 6: 1})
class ValidationTests(unittest.TestCase):
    def test_nested_and_order(self):
        self.assertEqual(drop.validate(V4, 4), ["8.8.8.0/24", "8.8.0.0/16"])

    def test_structure(self):
        for data in (b'{bad\n' + V4, b'[]\n' + V4, b'{}\n' + V4,
                     V4.splitlines()[0], V4 + V4, V4 + feed(), b'{"x":NaN}\n' + V4):
            with self.subTest(data=data), self.assertRaises(ValueError):
                drop.validate(data, 4)

    def test_counts(self):
        for count in (0, 2, -1, True, 1.0, "1", None):
            with self.subTest(count=count), self.assertRaises(ValueError):
                drop.validate(feed("8.8.8.0/24", records=count), 4)

    def test_timestamps(self):
        now = int(time.time())
        for stamp in (now - 61 * drop.DAY, now + 2 * drop.DAY, None, "today"):
            with self.subTest(stamp=stamp), self.assertRaisesRegex(ValueError, "timestamp"):
                drop.validate(feed("8.8.8.0/24", timestamp=stamp), 4)

    def test_invalid_networks(self):
        for cidr in (None, 42, "bad/24", "8.8.8.1/24", "2606:4700::/32", "8.8.8.8"):
            with self.subTest(cidr=cidr), self.assertRaises(ValueError):
                drop.validate(feed(cidr), 4)
        with self.assertRaisesRegex(ValueError, "expected IPv6"):
            drop.validate(V4, 6)

    def test_special_space(self):
        for cidr in """
            0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.1/32 169.254.0.0/16
            172.0.0.0/8 192.168.0.0/16 192.0.2.0/24 198.18.0.0/15
            198.51.100.0/24 203.0.113.0/24 224.0.0.0/8 240.0.0.0/8
            ::/128 ::1/128 fc00::/32 fe80::/64 ff00::/32 2001:db8::/32
            2001:db0::/28 3fff::/20 2002::/32
        """.split():
            with self.subTest(cidr=cidr), self.assertRaisesRegex(ValueError, "special-use"):
                drop.validate(feed(cidr), 6 if ":" in cidr else 4)

    def test_prefix_limits(self):
        for version, cidr in [(4, "8.0.0.0/7"), (6, "2600::/18")]:
            with self.assertRaisesRegex(ValueError, "too broad"):
                drop.validate(feed(cidr), version)

    def test_repeated_cidrs_count_and_keep_first_order(self):
        data = feed("8.8.8.0/24", "1.1.1.0/24", "8.8.8.0/24")
        with patch.dict(drop.MIN_RECORDS, {4: 3}), redirect_stdout(io.StringIO()) as log:
            self.assertEqual(drop.validate(data, 4), ["8.8.8.0/24", "1.1.1.0/24"])
        self.assertIn("collapsed 1 repeated CIDR", log.getvalue())

    def test_truncated_feed_with_repeat(self):
        with self.assertRaisesRegex(ValueError, "expected 3 records, got 2"):
            drop.validate(feed("8.8.8.0/24", "8.8.8.0/24", records=3), 4)


class ConversionTests(unittest.TestCase):
    def test_production_minimums(self):
        self.assertEqual(drop.MIN_RECORDS, {4: 500, 6: 20})
        for version, data in [(4, V4), (6, V6)]:
            with self.assertRaisesRegex(ValueError, "too few"):
                drop.validate(data, version)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.out = root / "output"
        self.out.mkdir()
        self.a, self.b = root / "v4", root / "v6"
        self.a.write_bytes(V4)
        self.b.write_bytes(V6)
        self.original = {"drop.txt": b"old\r\n", "dropv6.txt": b"old6\xff"}
        for name, data in self.original.items():
            (self.out / name).write_bytes(data)

    def files(self):
        return {p.name: p.read_bytes() for p in self.out.iterdir()}

    @patch.dict(drop.MIN_RECORDS, {4: 1, 6: 1})
    def convert(self):
        args = ["--input-v4", str(self.a), "--input-v6", str(self.b),
                "--output-dir", str(self.out)]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return drop.main(args)

    def test_conversion(self):
        self.a.write_bytes(feed("8.8.8.0/24", "8.8.0.0/16", "8.8.8.0/24"))
        self.assertEqual(self.convert(), 0)
        self.assertEqual(self.files(), {"drop.txt": b"8.8.8.0/24\n8.8.0.0/16\n",
                                        "dropv6.txt": b"2606:4700::/32\n"})

    def test_invalid_second_list(self):
        self.b.write_bytes(b"bad")
        with patch.object(drop, "publish") as publish:
            self.assertEqual(self.convert(), 1)
            publish.assert_not_called()
        self.assertEqual(self.files(), self.original)

    def test_second_replace_failure(self):
        replace = os.replace

        def fail_second(src, dst):
            if dst.name == "dropv6.txt":
                raise OSError("replacement failed")
            replace(src, dst)

        with patch.object(os, "replace", side_effect=fail_second):
            self.assertEqual(self.convert(), 1)
        self.assertEqual(self.files(), self.original)

    def test_sync_failure(self):
        with patch.object(os, "fsync", side_effect=OSError("sync failed")):
            self.assertEqual(self.convert(), 1)
        self.assertEqual(self.files(), self.original)
