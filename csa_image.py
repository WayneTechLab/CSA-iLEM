"""Bounded, read-only raw image inspection. No device, mount or filesystem APIs."""
import hashlib
import struct
import zlib
from typing import NamedTuple


class Invalid(ValueError):
    """An explanation suitable for the reviewer. Never echo image data."""


def check(condition, reason):
    if not condition:
        raise Invalid(reason)


class Slice(NamedTuple):
    layout: str
    slot: int
    offset: int
    length: int
    signature: str
    table: str


def _signature(data):
    # Identification hints only. Never decide that a filesystem is healthy.
    marks = [(32, b"NXSB", "APFS container"), (3, b"NTFS    ", "NTFS"),
             (3, b"EXFAT   ", "exFAT"), (82, b"FAT32   ", "FAT32"),
             (54, b"FAT16   ", "FAT16"), (54, b"FAT12   ", "FAT12"),
             (1024, b"H+", "HFS+"), (1024, b"HX", "HFSX"),
             (1080, b"\x53\xef", "ext family"), (3, b"-FVE-FS-", "BitLocker"),
             (0, b"LUKS\xba\xbe", "LUKS"), (0, b"XFSB", "XFS")]
    found = [label for offset, magic, label in marks if data.startswith(magic, offset)]
    return found[0] if len(found) == 1 else ("Ambiguous" if found else "Unknown")


def _mbr(sector, blocks):
    check(sector[510:512] == b"\x55\xaa", "Missing MBR signature.")
    found = {}
    for i in range(4):
        entry = sector[446 + i * 16:462 + i * 16]
        if not any(entry):
            continue
        kind = entry[4]
        start, count = struct.unpack_from("<II", entry, 8)
        check(entry[0] in (0, 128) and kind not in (0, 0x05, 0x0f, 0x85)
              and start > 0 and count > 0 and start + count <= blocks,
              "Invalid or extended MBR entry. Only primary partitions are supported.")
        found[i + 1] = (start, start + count, kind)
    check(found and sum(sector[446 + i * 16] == 128 for i in range(4)) <= 1,
          "Empty or ambiguous partition map.")
    return found


def _gpt(read, blocks, sector, evidence):
    def header(lba, other):
        block = read(lba * sector, sector)
        sig, rev, size, crc, pad, here, mirror, low, high, guid, table, count, width, entries_crc = \
            struct.unpack_from("<8s4I4Q16sQ3I", block)
        check(sig == b"EFI PART" and rev == 0x10000 and size == 92 and pad == 0
              and not any(block[size:]) and (here, mirror) == (lba, other) and any(guid)
              and 2 < low <= high < blocks - 2 and 0 < count <= 32768
              and width in (128, 256, 512, 1024) and count * width <= 4 * 1024 * 1024,
              "Invalid or unsupported GPT header or table size.")
        check(zlib.crc32(block[:16] + bytes(4) + block[20:size]) == crc,
              "GPT header checksum failed.")
        length = count * width
        occupied = (max(16384, length) + sector - 1) // sector
        check((2 <= table and table + occupied <= low) if here == 1 else
              (high < table and table + occupied <= here), "GPT table outside its reserved space.")
        array = read(table * sector, length)
        check(zlib.crc32(array) == entries_crc, "GPT array checksum failed.")
        evidence.update(block)
        evidence.update(array)
        return low, high, guid, width, array

    primary = header(1, blocks - 1)
    check(primary == header(blocks - 1, 1), "Primary and backup GPT copies disagree.")
    low, high, guid, width, array = primary
    ids = {guid}
    entries = {}
    for i in range(0, len(array), width):
        row = array[i:i + width]
        if not any(row):
            continue
        key = bytes(row[16:32])
        first, last = struct.unpack_from("<QQ", row, 32)
        check(any(row[:16]) and any(key) and key not in ids and low <= first <= last <= high
              and not any(row[128:]), "Invalid GPT partition identity, reserved data or extent.")
        ids.add(key)
        entries[1 + i // width] = (first, last + 1, None)
    return entries


def inspect(reader, size, scope, slot=0, sector=512):
    """reader(offset, length) reads from one regular file or an in-memory fixture."""
    check(type(sector) is int and sector in (512, 4096) and type(size) is int and
          0 < size <= (1 << 63) - 1 and size % sector == 0, "Image size and logical sectors disagree.")
    check(type(slot) is int and ((scope == "partition" and 1 <= slot <= 32768) or
          (scope in ("disk", "volume") and slot == 0)), "Choose a valid image scope and partition slot.")

    def read(offset, length):
        check(0 <= offset and 0 < length <= 4 * 1024 * 1024 and offset + length <= size,
              "Image range is out of bounds.")
        data = reader(offset, length)
        check(len(data) == length, "Short read from image.")
        return data

    sample = read(0, min(size, 4096))
    check(not sample.startswith((b"QFI\xfb", b"vhdxfile", b"KDMV", b"conectix"))
          and not read(size - 512, 8).startswith((b"koly", b"conectix")),
          "Container images require conversion outside the app. Select offline raw bytes.")
    hint = _signature(sample)
    # An ordinary volume boot sector can also end with 55 AA. Never interpret its
    # bootstrap bytes as partition entries solely because the marker is present.
    blocks = size // sector
    gpt = any(offset + 8 <= size and read(offset, 8) == b"EFI PART"
              for offset in {512, 4096, size - 512, size - 4096} if offset >= 512)
    has_table = sample[510:512] == b"\x55\xaa" and any(sample[446:510])
    if scope == "volume":
        check(not gpt and not (has_table and hint == "Unknown") and hint != "Ambiguous",
              "Possible disk map or conflicting signatures. Review as a full raw image.")
        return Slice("Volume image", 0, 0, size, hint, "")
    if scope == "disk" and not gpt and not has_table:
        return Slice("Full raw image · no recognized partition map", 0, 0, size, hint, "")
    check(hint == "Unknown", "Volume header conflicts with disk layout. Review the source format.")
    entries = _mbr(sample, blocks)
    evidence = hashlib.sha256(sample[:sector])
    layout = "MBR"
    if gpt or any(extent[2] == 0xee for extent in entries.values()):
        check(entries == {1: (1, min(blocks, 1 << 32), 0xee)} and sample[446] == 0,
              "Expected a single protective MBR. Check sector size. Hybrid maps are unsupported.")
        layout = "GPT"
        entries = _gpt(read, blocks, sector, evidence)
    end = 1
    for first, limit, _ in sorted(entries.values()):
        check(first >= end, "Overlapping partition extents.")
        end = limit
    if scope == "disk":
        return Slice(layout + " · full raw image", 0, 0, size, f"{len(entries)} partitions", evidence.hexdigest())
    check(slot in entries, "Selected partition is missing.")
    start, stop, _ = entries[slot]
    offset, length = start * sector, (stop - start) * sector
    return Slice(layout, slot, offset, length, _signature(read(offset, min(length, 4096))), evidence.hexdigest())


def stream(reader, selection, progress, writer=None):
    """Hash exactly the approved range. Any short read/write invalidates this pass."""
    result = hashlib.sha256()
    done = 0
    while done < selection.length:
        progress(done)
        n = min(1024 * 1024, selection.length - done)
        chunk = reader(selection.offset + done, n)
        check(len(chunk) == n, "Image read interrupted or truncated.")
        if writer is not None:
            check(writer(chunk) == n, "Short image write. Preserve the incomplete output.")
        result.update(chunk)
        done += n
    progress(done)
    return result.hexdigest()
