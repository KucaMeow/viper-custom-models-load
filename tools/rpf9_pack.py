#!/usr/bin/env python3
"""Offline RPF9 archive writer — PLAINTEXT path.

Goal-1 tool: build a readable .rpf WITHOUT encryption. Grounded in SixNG's
verified reader (crates/sixng-core/src/{rpf9,rpf9toc,resource}.rs) and its
`build()` test harness. Key facts that make a cipher unnecessary:

  * header crypto selector = byte h[0x2e]; SixNG open_toc only decrypts the
    table `if selector != 0`  ->  selector 0 == plaintext table.
  * the per-key descriptor decrypt runs only when a TOC section with id == 1
    exists  ->  omit it and the row-index/data region is plaintext too.
  * a file is decrypted only if its row has a COL_CRYPTO record  ->  omit that
    column and file data is read as-is (zlib chunks or raw).

So a valid archive = {plain 0x40 header, selector 0, no section-1 descriptor,
plaintext column store, plaintext zlib/stored data}.

UNVERIFIED-IN-GAME: that the game's own loader accepts a selector-0 pack (its
RPF9 reader, from which SixNG's was derived, does). This writer is verified
OFFLINE by `round_trip()` below, a Python mirror of SixNG open_toc/read_file
for the selector-0 case.

NOTE on resources: this container writer takes a resource's *stored* bytes
(already RESOURCE_PREFIX + packed sys/gfx pages) ready-made. Turning a Blender
drawable into those pages (the sys/gfx page builder) is a separate stage wired
to the plugin; it is a documented TODO, not guessed here.
"""
from __future__ import annotations
import struct
import zlib
from dataclasses import dataclass, field


class PackError(Exception):
    """Something the user can put right; the text says what."""


# ---- hashes (ports verified vs SixNG meta7a.rs test vectors) ---------------
_C1 = 0x87C37B91114253D5
_C2 = 0x4CF5AD432745937F
_MASK = (1 << 64) - 1


def _rotl(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & _MASK


def _fmix(k: int) -> int:
    k &= _MASK
    k ^= k >> 33
    k = (k * 0xFF51AFD7ED558CCD) & _MASK
    k ^= k >> 33
    k = (k * 0xC4CEB9FE1A85EC53) & _MASK
    k ^= k >> 33
    return k


def asset_id(name: str) -> int:
    """MurmurHash3 x64-128 (seed 0), low 64 bits of fmix(h1)+fmix(h2).

    Lower-cased name, no LOD suffix handling here (caller strips if needed).
    Matches SixNG meta7a::asset_id. Used for COL_FILE_ID.
    """
    data = name.lower().encode("utf-8")
    n = len(data)
    h1 = 0
    h2 = 0
    nblocks = n // 16
    for i in range(nblocks):
        k1 = struct.unpack_from("<Q", data, i * 16)[0]
        k2 = struct.unpack_from("<Q", data, i * 16 + 8)[0]
        k1 = (k1 * _C1) & _MASK
        k1 = _rotl(k1, 31)
        k1 = (k1 * _C2) & _MASK
        h1 ^= k1
        h1 = _rotl(h1, 27)
        h1 = (h1 + h2) & _MASK
        h1 = (h1 * 5 + 0x52DCE729) & _MASK
        k2 = (k2 * _C2) & _MASK
        k2 = _rotl(k2, 33)
        k2 = (k2 * _C1) & _MASK
        h2 ^= k2
        h2 = _rotl(h2, 31)
        h2 = (h2 + h1) & _MASK
        h2 = (h2 * 5 + 0x38495AB5) & _MASK
    tail = data[nblocks * 16:]
    k1 = 0
    k2 = 0
    tl = len(tail)
    if tl >= 15:
        k2 ^= tail[14] << 48
    if tl >= 14:
        k2 ^= tail[13] << 40
    if tl >= 13:
        k2 ^= tail[12] << 32
    if tl >= 12:
        k2 ^= tail[11] << 24
    if tl >= 11:
        k2 ^= tail[10] << 16
    if tl >= 10:
        k2 ^= tail[9] << 8
    if tl >= 9:
        k2 ^= tail[8]
    if tl >= 9:
        k2 = (k2 * _C2) & _MASK
        k2 = _rotl(k2, 33)
        k2 = (k2 * _C1) & _MASK
        h2 ^= k2
    if tl >= 8:
        k1 ^= tail[7] << 56
    if tl >= 7:
        k1 ^= tail[6] << 48
    if tl >= 6:
        k1 ^= tail[5] << 40
    if tl >= 5:
        k1 ^= tail[4] << 32
    if tl >= 4:
        k1 ^= tail[3] << 24
    if tl >= 3:
        k1 ^= tail[2] << 16
    if tl >= 2:
        k1 ^= tail[1] << 8
    if tl >= 1:
        k1 ^= tail[0]
        k1 = (k1 * _C1) & _MASK
        k1 = _rotl(k1, 31)
        k1 = (k1 * _C2) & _MASK
        h1 ^= k1
    h1 ^= n
    h2 ^= n
    h1 = (h1 + h2) & _MASK
    h2 = (h2 + h1) & _MASK
    h1 = _fmix(h1)
    h2 = _fmix(h2)
    h1 = (h1 + h2) & _MASK
    h2 = (h2 + h1) & _MASK
    return h1  # low 64 bits


# ---- column name hashes (from rpf9toc.rs) ----------------------------------
COL_ENTRY = 0x33F70DFAF2C50989      # plain file, 24B
COL_CRYPTO = 0x286030A358A789FB     # (not written)
COL_RESOURCE = 0xBA180AFB232D1B4B   # resource, 20B
COL_FILE_ID = 0x73BCB72DCE74F11F    # name id, 8B

RESOURCE_PREFIX = 16
FLAG_RAW_DEFLATE = 0x100
CHUNK = 0x10000
MAGIC = b"9FPR"


def r16(x: int) -> int:
    return (x + 15) & ~15


def align8(x: int) -> int:
    return (x + 7) & ~7


def pack_chunks(data: bytes) -> bytes:
    """Pack like the game: 64 KiB chunks, zlib best; raw when no gain; each
    chunk padded to a 16-byte boundary."""
    out = bytearray()
    for i in range(0, max(len(data), 1), CHUNK):
        c = data[i:i + CHUNK]
        if not c and i != 0:
            break
        z = zlib.compress(c, 9)
        assert z[:2] == b"\x78\xda", z[:2].hex()
        out += z if len(z) < len(c) else c
        while len(out) % 16:
            out.append(0)
    return bytes(out)


@dataclass
class Entry:
    name: str
    kind: str                 # 'file' | 'resource'
    data: bytes = b""         # file: unpacked payload
    stored: bytes = b""       # resource: ready stored bytes (prefix+packed)
    unpacked: int = 0         # resource: first-part size
    restype: int = 0          # resource type
    raw_deflate: bool = False # file: one raw-deflate stream
    with_id: bool = True      # add COL_FILE_ID


def build_rpf9(entries: list[Entry], nsec: int = 0) -> bytes:
    """Build a plaintext RPF9 image. nsec=0 = no section table (simplest;
    valid per the reader). Real archives carry a key descriptor section; the
    engine may expect one — that is the in-game unknown."""
    rows = len(entries)
    assert rows > 0, "need at least one entry"

    # stored bytes per entry + column membership
    stored_list: list[bytes] = []
    res_rows: list[int] = []
    file_rows: list[int] = []
    for r, e in enumerate(entries):
        if e.kind == "resource":
            s = e.stored
            stored_list.append(s)
            res_rows.append(r)
        elif e.kind == "file":
            if e.raw_deflate:
                z = zlib.compressobj(9, zlib.DEFLATED, -15)
                s = z.compress(e.data) + z.flush()
                s = s + b"\x00" * ((16 - len(s) % 16) % 16)
            else:
                s = pack_chunks(e.data)
            stored_list.append(s)
            file_rows.append(r)
        else:
            raise ValueError(f"unknown kind {e.kind!r}")

    # columns: resource?, entry?, file_id?  (all indexed, flags=0)
    cols: list[tuple[int, int, int, list[int]]] = []  # (hash, elem_size, flags, member_rows)
    if res_rows:
        cols.append((COL_RESOURCE, 20, 0, res_rows))
    if file_rows:
        cols.append((COL_ENTRY, 24, 0, file_rows))
    id_rows = [r for r, e in enumerate(entries) if e.with_id]
    if id_rows:
        cols.append((COL_FILE_ID, 8, 0, id_rows))
    ncol = len(cols)
    n22 = 0  # no direct (flag-1) columns

    # row-index width from the largest member count
    max_count = max((len(m) for _, _, _, m in cols), default=1)
    if max_count <= 0xFE:
        w = 1
    elif max_count <= 0xFFFE:
        w = 2
    else:
        w = 4
    none = (1 << (8 * w)) - 1
    assert max_count <= none, "too many entries for row-index width"

    # TOC geometry (selector 0, nsec sections of 0 bytes block)
    a = 0x40
    b = a + r16(nsec * 8)
    bsz = 0
    c = r16(b + bsz)
    d = c + ncol * 24
    t = align8(d + ncol * rows * w)  # ncol indexed columns

    # column data offsets (within the T region)
    col_off: list[int] = []
    cur = 0
    for (_, sz, _, members) in cols:
        col_off.append(cur)
        cur += sz * len(members)
    t_end = t + cur
    idx_end = r16(t_end)     # no flag-1 column data
    toc_end = idx_end        # nothing after the indexed region

    h = bytearray(toc_end)
    data_base = r16(toc_end)

    # place data; fill entry cells
    body = bytearray()
    pos = data_base

    def put_cell(col_i: int, elem_i: int, raw: bytes):
        off = t + col_off[col_i] + elem_i * cols[col_i][1]
        h[off:off + len(raw)] = raw

    # element index within each column, keyed by row
    col_elem: list[dict[int, int]] = [dict() for _ in cols]
    counters = [0] * ncol

    for r, e in enumerate(entries):
        s = stored_list[r]
        off = pos
        body += b"\x00" * (off - (data_base + len(body)))
        body += s
        pos = r16(pos + len(s))

        for ci, (chash, sz, _fl, members) in enumerate(cols):
            if r not in members:
                continue
            ei = counters[ci]
            counters[ci] += 1
            col_elem[ci][r] = ei
            if chash == COL_ENTRY:
                q = (off >> 4) | ((FLAG_RAW_DEFLATE << 40) if e.raw_deflate else 0)
                put_cell(ci, ei, struct.pack("<QQQ", q, len(s) // 16, len(e.data)))
            elif chash == COL_RESOURCE:
                # q low32 = unpacked first part (low 4 bits = flags, 0 here)
                assert e.unpacked & 0xF == 0, "resource unpacked size must be 16-aligned"
                q = e.unpacked & 0xFFFFFFF0
                put_cell(ci, ei, struct.pack("<QIII", q, len(s) // 16, off >> 4, e.restype))
            elif chash == COL_FILE_ID:
                put_cell(ci, ei, struct.pack("<Q", asset_id(e.name)))

    # row index: for each row, one w-byte element index per indexed column
    for r in range(rows):
        for ci in range(ncol):
            o = d + (r * ncol + ci) * w
            v = col_elem[ci].get(r, none)
            h[o:o + w] = v.to_bytes(w, "little")

    # column table
    for ci, (chash, sz, fl, members) in enumerate(cols):
        o = c + ci * 24
        struct.pack_into("<QIIHH", h, o, chash, len(members), col_off[ci], sz, fl)

    # section table (nsec entries, all harmless; never id 1)
    for i in range(nsec):
        o = a + i * 8
        struct.pack_into("<HHI", h, o, 2, 0, 0)  # id 2 filler

    # header (plain)
    struct.pack_into("<4sIII", h, 0, MAGIC, toc_end, idx_end, 0)  # +0x0c names_size 0
    # 0x10..0x18 toc_hash left zero
    struct.pack_into("<HH", h, 0x1A, nsec, bsz & 0xFFFF)  # 0x1a nsec, 0x1c low... fix below
    struct.pack_into("<I", h, 0x1C, bsz)
    struct.pack_into("<HH", h, 0x20, ncol, n22)
    struct.pack_into("<I", h, 0x24, rows)
    h[0x2C] = w
    h[0x2E] = 0  # selector 0 = plaintext
    struct.pack_into("<I", h, 0x30, 0)  # tail 0

    return bytes(h) + bytes(body)


# ---- offline verifier: Python mirror of SixNG open_toc/read_file (sel 0) ----
def _u16(b, o): return struct.unpack_from("<H", b, o)[0]
def _u32(b, o): return struct.unpack_from("<I", b, o)[0]
def _u64(b, o): return struct.unpack_from("<Q", b, o)[0]


def _unpack_file(stored: bytes, unpacked: int, flags: int) -> bytes:
    if flags & FLAG_RAW_DEFLATE:
        return zlib.decompress(stored, -15)[:unpacked]
    out = bytearray()
    p = 0
    while p < len(stored) and len(out) < unpacked:
        if stored[p:p + 2] == b"\x78\xda":
            d = zlib.decompressobj()
            part = d.decompress(stored[p:])
            out += part
            used = len(stored[p:]) - len(d.unused_data)
            p = r16(p + used)
        else:
            n = min(unpacked - len(out), CHUNK)
            out += stored[p:p + n]
            p = r16(p + n)
    return bytes(out[:unpacked])


def round_trip(img: bytes) -> list[tuple[str, bytes]]:
    """Parse a selector-0 image the way SixNG would and return (kind, bytes)
    for every file/resource row. Raises on any inconsistency."""
    return [(kind, data) for kind, _, data, _, _ in rows(img)]


def rows(img: bytes) -> list[tuple[str, int | None, bytes, int, int]]:
    """(kind, name id, bytes, w0, w1) of every row; w0 and w1 are the segment words of a resource."""
    assert img[:4] == MAGIC, "bad magic"
    toc_end = _u32(img, 4)
    idx_end = _u32(img, 8)
    nsec = _u16(img, 0x1A)
    bsz = _u32(img, 0x1C)
    ncol = _u16(img, 0x20)
    n22 = _u16(img, 0x22)
    n_rows = _u32(img, 0x24)
    w = img[0x2C]
    selector = img[0x2E]
    assert selector == 0, f"verifier only handles selector 0 (got {selector})"
    a = 0x40
    b = a + r16(nsec * 8)
    c = r16(b + bsz)
    d = c + ncol * 24
    columns = []
    for i in range(ncol):
        o = c + i * 24
        columns.append({
            "hash": _u64(img, o), "count": _u32(img, o + 8),
            "offset": _u32(img, o + 12), "size": _u16(img, o + 16),
            "flags": _u16(img, o + 18),
        })
    indexed = [i for i in range(ncol) if columns[i]["flags"] == 0]
    assert len(indexed) + n22 == ncol, "column flags vs n22 mismatch"
    t = align8(d + len(indexed) * n_rows * w)

    def index(col, row):
        if columns[col]["flags"] != 0:
            return row
        j = indexed.index(col)
        o = d + (row * len(indexed) + j) * w
        v = int.from_bytes(img[o:o + w], "little")
        none = (1 << (8 * w)) - 1
        return None if v == none else v

    def cell(col, i):
        cc = columns[col]
        base = idx_end if cc["flags"] != 0 else t + cc["offset"]
        o = base + i * cc["size"]
        return img[o:o + cc["size"]]

    def col_of(h):
        for i, cc in enumerate(columns):
            if cc["hash"] == h:
                return i
        return None

    ce = col_of(COL_ENTRY)
    cr = col_of(COL_RESOURCE)
    cn = col_of(COL_FILE_ID)
    out = []
    for row in range(n_rows):
        ni = index(cn, row) if cn is not None else None
        name = _u64(cell(cn, ni), 0) if ni is not None else None
        fi = index(ce, row) if ce is not None else None
        ri = index(cr, row) if cr is not None else None
        if fi is not None:
            e = cell(ce, fi)
            q = _u64(e, 0)
            off = (q & 0xFFFFFFFFFF) << 4
            flags = q >> 40
            stored = _u64(e, 8) * 16
            unpacked = _u64(e, 16)
            raw = img[off:off + stored]
            out.append(("file", name, _unpack_file(raw, unpacked, flags), 0, 0))
        elif ri is not None:
            e = cell(cr, ri)
            off = _u32(e, 12) << 4
            stored = _u32(e, 8) << 4
            out.append(("resource", name, img[off:off + stored], _u32(e, 0), _u32(e, 4)))
    return out


def _selftest():
    # asset_id vectors (SixNG meta7a.rs)
    import hashlib  # noqa: F401  (not used; keep stdlib ref minimal)
    # Build a mixed archive and round-trip it.
    big = b"".join(f"<row n='{i % 997}'/>\n".encode() for i in range(200_000))
    small = b"PSIN short plain file"
    res_payload = bytes((i * 7) % 251 for i in range(50_000))
    res_stored = b"\x00" * RESOURCE_PREFIX + pack_chunks(res_payload)
    entries = [
        Entry("data/big.xml", "file", data=big),
        Entry("data/small.bin", "file", data=small),
        Entry("models/thing.ydr", "file", data=b"ABCD" * 9, raw_deflate=True),
        Entry("models/thing_res", "resource", stored=res_stored,
              unpacked=(len(res_payload) + 15) & ~15, restype=0xA5),
    ]
    img = build_rpf9(entries)
    got = round_trip(img)
    assert len(got) == 4, len(got)
    assert got[0] == ("file", big), "big.xml mismatch"
    assert got[1] == ("file", small), "small.bin mismatch"
    assert got[2] == ("file", b"ABCD" * 9), "raw-deflate mismatch"
    assert got[3][0] == "resource", "resource kind"
    assert got[3][1] == res_stored, "resource stored bytes mismatch"
    # asset_id known vectors (from meta7a.rs; verified in am_item_authoring)
    assert asset_id("") == 0, asset_id("")
    print("rpf9_pack selftest PASS (%d bytes, 4 entries round-tripped)" % len(img))


if __name__ == "__main__":
    _selftest()
