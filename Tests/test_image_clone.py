"""In-memory image and bus fixtures. No real files, mount commands or helper processes."""
import dataclasses
import errno
import hashlib
import importlib.util
import os
from pathlib import Path
import stat
import struct
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

spec = importlib.util.spec_from_file_location("test_drive_clone", Path(__file__).with_name("test_drive_clone.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
c, SRC, DST = fixtures.c, fixtures.SRC, fixtures.DST
image = c.image


def mbr(kind=7, first=2, count=3):
    disk = bytearray(512 * 8)
    disk[510:512] = b"\x55\xaa"
    disk[450] = kind
    struct.pack_into("<II", disk, 454, first, count)
    disk[1027:1035] = b"NTFS    "
    disk[-512:] = b"Z" * 512
    return disk


def gpt(sector=512, bad_id=False, overlap=False, disagree=False):
    disk = bytearray(sector * 120)
    disk[:512] = mbr(0xee, 1, 119)[:512]
    disk[53*sector + 32:53*sector + 36] = b"NXSB"
    for here, mirror, table in ((1, 119, 2), (119, 1, 119 - 16384 // sector)):
        entries = bytearray(16384)
        for index, first in ((0, 36), (7, 38 if overlap else 53)):
            struct.pack_into("<16s16sQQ", entries, 128 * index, b"type",
                             b"one" if bad_id or index == 0 else b"two", first, first + 3)
        if disagree and here == 119:
            entries[63] = 17
        disk[sector*table:sector*table+16384] = entries
        header = bytearray(92)
        struct.pack_into("<8s4I4Q16sQ3I", header, 0, b"EFI PART", 65536, 92, 0, 0, here, mirror,
                         34, 86, b"disk", table, 128, 128, zlib.crc32(entries))
        struct.pack_into("<I", header, 16, zlib.crc32(header))
        disk[sector*here:sector*here+92] = header
    return disk


def inspect(data, scope="partition", slot=1, sector=512):
    return image.inspect(lambda pos, n: data[pos:pos + n], len(data), scope, slot, sector)


class ImageLayout(unittest.TestCase):
    def test_signature_hints_do_not_assert_health(self):
        for pos, mark, expected in [(3, b"NTFS    ", "NTFS"), (3, b"EXFAT   ", "exFAT"),
                                    (82, b"FAT32   ", "FAT32"), (1024, b"H+", "HFS+"),
                                    (32, b"NXSB", "APFS container"), (1080, b"\x53\xef", "ext family"),
                                    (3, b"-FVE-FS-", "BitLocker"), (0, b"LUKS\xba\xbe", "LUKS"),
                                    (0, b"XFSB", "XFS"), (0, b"???", "Unknown")]:
            buf = bytearray(4096)
            buf[pos:pos + len(mark)] = mark
            self.assertEqual(inspect(buf, "volume", 0).signature, expected)

    def test_mbr_partition_range(self):
        self.assertEqual(inspect(mbr())[:5], ("MBR", 1, 1024, 1536, "NTFS"))
        self.assertEqual(inspect(mbr(), "disk", 0).length, len(mbr()))

    def test_bad_mbr_or_non_primary_never_guesses(self):
        collision = mbr()
        collision[462:478] = collision[446:462]
        for bad in (mbr(5), mbr(0x0f), mbr(0xee), mbr(0), mbr(first=0), mbr(count=10), collision):
            with self.assertRaises(image.Invalid):
                inspect(bad)
        with self.assertRaises(image.Invalid):
            inspect(mbr(), "volume", 0)

    def test_gpt_with_holes_and_both_sector_sizes(self):
        for sector in (512, 4096):
            data = gpt(sector)
            part = inspect(data, slot=8, sector=sector)
            self.assertEqual(part[:5], ("GPT", 8, 53 * sector, 4 * sector, "APFS container"))
            self.assertEqual(inspect(data, "disk", 0, sector).length, len(data))
            with self.assertRaises(image.Invalid):
                inspect(data, slot=3, sector=sector)

    def test_corrupt_map_never_uses_one_good_copy(self):
        for pos in (512, 529, 1024, 87 * 512, 119 * 512, 119 * 512 + 16, 119 * 512 + 100):
            data = gpt()
            data[pos] ^= 1
            with self.assertRaises(image.Invalid):
                inspect(data)
        for bad in (gpt(bad_id=True), gpt(overlap=True), gpt(disagree=True), gpt(4096)):
            with self.assertRaises(image.Invalid):
                inspect(bad)

    def test_truncation_hybrid_and_unsupported_containers(self):
        hybrid = gpt()
        hybrid[462:478] = mbr()[446:462]
        for data in (gpt()[:-1], hybrid, b"", b"KDMV" + bytes(508), b"koly" + bytes(508)):
            with self.assertRaises(image.Invalid):
                inspect(data, "disk", 0)
        with self.assertRaises(image.Invalid):
            image.inspect(lambda pos, n: b"", 4096, "disk")
        with self.assertRaises(image.Invalid):
            inspect(gpt(), slot=True)

    def test_multichunk_stream_cancellation(self):
        part = image.Slice("raw", 0, 0, 2**21, "Unknown", "")
        writes = []
        def check(n):
            if n:
                raise c.Stopped()
        with self.assertRaises(c.Stopped):
            image.stream(lambda pos, n: bytes(n), part, check, lambda b: writes.append(len(b)) or len(b))
        self.assertEqual(writes, [2**20])

    def test_transport_is_only_an_observed_hint(self):
        for bus, label in (("USB", "USB"), ("Secure Digital", "SD"), ("NVMe", "NVMe"),
                           ("Serial ATA", "SATA"), ("Thunderbolt", "Thunderbolt"), ("Other", "Unknown")):
            self.assertEqual(c.classify_transport({"BusProtocol": bus}), label)


class Simulator(fixtures.Synthetic):
    def test_all_presets_are_pathless_and_have_distinct_outcomes(self):
        with patch.object(c, "MacBackend", side_effect=AssertionError("live backend")), \
                patch.object(c, "os", object()):
            for scenario, phase in (("normal", "selected-content-matched"),
                                    ("sector", "selected-content-matched"),
                                    ("dependent", "content-matched-review-links"),
                                    ("alias", "blocked"), ("capacity", "blocked"),
                                    ("lost", "copy-incomplete"), ("stop", "stopped"),
                                    ("stale", "copy-incomplete"), ("integrity", "filesystem-failed"),
                                    ("mismatch", "unverified")):
                r = c.simulate(scenario)
                self.assertEqual(r["phase"], phase)
                self.assertIs(r["simulated"], True)
                self.assertFalse({"source", "target", "plan", "confirmation", "output"} & r.keys())
                if scenario not in ("normal", "sector", "dependent"):
                    self.assertEqual(r["verifiedFiles"], 0)
            with self.assertRaises(c.Blocked):
                c.simulate("unknown")


class ImageFD(fixtures.MemoryFD):
    free = 4 * 1024**3
    corrupt = False
    short = False
    interrupted = False
    after_write = None

    def fstatvfs(self, fd):
        return SimpleNamespace(f_bavail=self.free, f_frsize=1)

    def fsync(self, fd):
        if self.files[fd][0] != DST.mount:
            super().fsync(fd)

    def pread(self, fd, size, offset):
        path = self.files[fd][0]
        part = self.nodes[path][2][offset:offset+size]
        if path.startswith(DST.mount):
            if self.interrupted:
                raise OSError(errno.ESTALE, "stale handle")
            if self.corrupt:
                return b"!" + part[1:]
        return part

    def write(self, fd, data):
        path = self.files[fd][0]
        assert path.startswith(DST.mount + "/")
        if self.short:
            data = data[:93]
        self.nodes[path][2] += data
        if self.after_write:
            self.after_write()
        return len(data)


class ImageJob(fixtures.Synthetic):
    def setUp(self):
        super().setUp()
        self.fs = ImageFD()
        self.src = SRC.mount + "/offline.img"
        self.raw = bytes(gpt())
        self.fs.add(self.src, self.raw)
        fake = patch.object(c, "os", self.fs)
        fake.start()
        self.addCleanup(fake.stop)
        self.configure()

    def configure(self, scope="partition", slot=8):
        self.backend = c.ImageBackend(scope, slot, 512, True)
        self.backend.inventory = Mock(side_effect=lambda p:
            (SRC if p == SRC.mount else DST, self.fs.stat(p).st_ino))

    def preview(self):
        self.job.execute(self.backend, c.IMAGE, self.src, DST.mount)
        r = self.send[-1]
        self.assertEqual(r["phase"], "review", r)
        return r

    def launch(self, r):
        self.job.execute(self.backend, c.IMAGE, self.src, DST.mount, r["plan"], r["confirmation"])
        self.assertFalse(self.fs.files)
        return self.send[-1]

    def test_partition_end_to_end_and_separate_readback(self):
        p = self.preview()
        self.assertEqual(p["signature"], "APFS container")
        self.assertEqual([s for s in self.fs.nodes if s.startswith(DST.mount + "/")], [])
        out = self.launch(p)
        self.assertEqual(out["phase"], "image-bytes-matched", out)
        selected = self.raw[53*512:57*512]
        self.assertEqual(self.fs.nodes[DST.mount + "/" + p["output"]][2], selected)
        self.assertEqual(out["contentSHA256"], hashlib.sha256(selected).hexdigest())
        self.assertEqual((out["integrity"], out["verifiedFiles"]), ("unchecked", 1))
        self.assertEqual(self.fs.nodes[self.src][2], self.raw)

    def test_whole_disk_preserves_gaps_and_both_tables(self):
        self.configure("disk", 0)
        record = self.launch(self.preview())
        self.assertEqual(self.fs.nodes[DST.mount + "/" + record["output"]][2], self.raw)

    def test_volume_exact_bytes_without_map(self):
        self.configure("volume", 0)
        self.fs.nodes[self.src][2] = bytes(mbr()[1024:2560])
        record = self.launch(self.preview())
        self.assertEqual(self.fs.nodes[DST.mount + "/" + record["output"]][2], self.fs.nodes[self.src][2])

    def test_reject_offline_unconfirmed_unknown_scope_or_invalid_slot(self):
        for args in (("disk", 0, 512, False), ("disk", 1, 512, True), ("partition", 0, 512, True),
                     ("other", 0, 512, True), ("partition", 8, 1234, True)):
            with self.assertRaises(c.Blocked):
                c.ImageBackend(*args)

    def test_swap_slot_invalidates_previous_click(self):
        p = self.preview()
        self.configure("partition", 1)
        self.assertEqual(self.launch(p)["phase"], "blocked")

    def test_source_changed_even_with_same_metadata(self):
        p = self.preview()
        altered = bytearray(self.raw)
        altered[53*512] ^= 1
        self.fs.nodes[self.src][2] = bytes(altered)
        self.assertEqual(self.launch(p)["phase"], "blocked")

    def test_changed_bus_or_replaced_target_and_system_alias(self):
        for change in ({"transport": "USB"}, {"hardware": SRC.hardware}, {"device": SRC.device},
                       {"readonly": True}, {"free": 100}):
            self.configure()
            p = self.preview()
            self.backend.inventory.side_effect = lambda path: (
                SRC if path == SRC.mount else dataclasses.replace(DST, **change), self.fs.stat(path).st_ino)
            self.assertEqual(self.launch(p)["phase"], "blocked")

    def test_directory_race_or_partial_is_preserved(self):
        p = self.preview()
        target = DST.mount + "/" + p["output"]
        self.fs.add(target, b"partial")
        self.assertEqual(self.launch(p)["phase"], "blocked")
        self.assertEqual(self.fs.nodes[target][2], b"partial")

    def test_last_moment_capacity_failure(self):
        p = self.preview()
        self.fs.free = 1
        self.assertEqual(self.launch(p)["phase"], "copy-incomplete")
        self.assertNotIn(DST.mount + "/" + p["output"], self.fs.nodes)

    def test_special_input_and_symlinks_rejected_before_open(self):
        for kind in (stat.S_IFBLK, stat.S_IFCHR, stat.S_IFLNK, stat.S_IFIFO):
            self.fs.nodes[self.src][0] = kind
            self.job.execute(self.backend, c.IMAGE, self.src, DST.mount)
            self.assertEqual(self.send[-1]["phase"], "blocked")

    def test_short_write_preserves_partial(self):
        self.fs.short = True
        p = self.preview()
        record = self.launch(p)
        self.assertEqual(record["phase"], "copy-incomplete")
        self.assertEqual(len(self.fs.nodes[DST.mount + "/" + p["output"]][2]), 93)
        self.assertEqual(record["verifiedFiles"], 0)

    def test_stale_handle_after_100_percent(self):
        self.fs.interrupted = True
        out = self.launch(self.preview())
        self.assertEqual((out["phase"], out["copyExit"], out["compareExit"], out["verifiedFiles"]),
                         ("comparison-failed", 0, errno.ESTALE, 0))

    def test_destination_checksum_mismatch(self):
        self.fs.corrupt = True
        out = self.launch(self.preview())
        self.assertFalse(out["digestMatched"])
        self.assertEqual(out["verifiedFiles"], 0)

    def test_explicit_stop_even_if_last_write_finished(self):
        self.fs.after_write = self.job.stop
        out = self.launch(self.preview())
        self.assertEqual(out["phase"], "stopped")
        self.assertEqual(out["verifiedFiles"], 0)

    def test_distinct_initial_lost_device_and_later_stop(self):
        self.fs.after_write = Mock(side_effect=OSError(errno.ENXIO, "Device not configured"))
        out = self.launch(self.preview())
        self.assertEqual(out["phase"], "copy-incomplete")
        self.assertNotIn("operatorStopped", out)
        self.assertEqual(out["verifiedFiles"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
