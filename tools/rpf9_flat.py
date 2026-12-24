#!/usr/bin/env python3
"""Multi-sibling plaintext RPF9 writer (route b, cycles 46-49).

Generalizes the game-proven single-resource `build_mask_rpf.build_mask_archive`
to N resources in ONE flat sel=0 archive -- the "one archive, resources
side-by-side" model confirmed in cycle 48 (notes/research/clothing-native-load-
decode.md): a wardrobe item's drawable is resolved by name64 against a GLOBAL
index of all mounted archives, so the 0x7a meta + drawable (+ txd) need only be
siblings in one mounted pack, not nested.

Each resource is encoded exactly like the game's own (cycle 47 codec):
  * COL_NAME     73bc.. 8B  name64 = asset_id(name)
  * COL_LOC_RSC  ba18.. 20B {w0, w1, stored/16, off/16, restype}
  * COL_JOAAT    b707.. 4B  joaat of the name, only with `by_name32`: some of the engine's stores (the cloth maps)
                 know an entry by that number alone and pass over a resource without it, silently
  * COL_CHUNKS   e0c1.. 8B  {u32 rel->table, u16 count, u8 8, u8 fmt=2} + fmt2 words
  * sys/gfx segments packed as zlib (78da) chunks, codec=3, like the game's own
    resources. codec=0 (stored) is selectable per resource: the engine has an
    uncompressed branch (cycle 47 Q1), but the SixNG index cannot see stored data,
    while the mod's own archive tab (archive.rs, no inflater) can ONLY read stored.
Plain files (File) go into the same table, exactly like the rows of the game's own packs:
  * COL_ENTRY    33f7.. 24B {offset/16 | type << 40, stored/16, unpacked}
  * COL_JOAAT    b707.. 4B  joaat of the same name (not for .rpf)
  * COL_CHUNKS   fmt=3, 64 KiB zlib chunks (not for .rpf: a nested archive is stored raw, on 4 KiB)
The engine cuts a KNOWN extension (.rpf, .zmt) off before hashing the name and compares its type
number instead; any other extension (.xml, .meta) is part of the hashed name, with type 0xFF.
section-B (chunk dir incl. signature chunk 6) is copied verbatim ONCE for the
whole archive -- required for the engine's archive-open (cycle: native-rpf-mount).

Header: magic 9FPR, +0x19 platform 'z' (0x7A Xbox Series), +0x2D bit0=1 (16-byte
section align), +0x2E selector 0 (plaintext). Output round-trips through
rpf9_pack.round_trip (COL_LOC_RSC == COL_RESOURCE).
"""
from __future__ import annotations
import os
import struct
import zlib
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
import sys as _sys
_sys.path.insert(0, HERE)
from rpf9_pack import asset_id, r16, align8  # noqa: E402

COL_NAME = 0x73BCB72DCE74F11F
COL_LOC_RSC = 0xBA180AFB232D1B4B   # == COL_RESOURCE
COL_CHUNKS = 0xE0C12D7A5D4884C5
COL_ENTRY = 0x33F70DFAF2C50989
COL_JOAAT = 0xB7076B6245D35FB5
FILE_TYPES = {"rpf": 0x00, "zmt": 0x0B}    # extensions the engine keeps as a type number
FILE_UNTYPED = 0xFF
MAGIC = b"9FPR"
PLATFORM_Z = 0x7A                  # header +0x19 (Xbox Series)
CHUNK = 0x10000                    # 64 KiB
CODEC_ZLIB = 3                     # fmt2 codec field: zlib (78da)
CODEC_STORED = 0                   # fmt2 codec field: raw bytes
LEAD = 16                          # resource stored bytes start with a 16-byte zero lead


def chunk_word_fmt2(stored: int, pad: int, size: int, codec: int) -> int:
    """Mirror vicerpf rpf::chunk_word for format 2 (== build_mask_rpf)."""
    total = stored + pad
    assert total % 16 == 0 and pad < 16 and codec < 4
    assert size % 16 == 0 and size < (1 << 28) and total < (1 << 28)
    return (codec << 62) | (pad << 58) | ((total >> 4) << 32) | (size >> 4)


def pack_chunk(seg: bytes, codec: int) -> tuple[bytes, int, int]:
    """One chunk for a 16-aligned segment -> (chunk_bytes, pad, unpacked)."""
    assert len(seg) % 16 == 0, f"segment {len(seg)} not 16-aligned"
    if codec == CODEC_STORED:
        return seg, 0, len(seg)
    assert codec == CODEC_ZLIB, f"unsupported codec {codec}"
    comp = zlib.compress(seg, 9)
    assert comp[:2] == b"\x78\xda", comp[:2].hex()
    pad = (-len(comp)) % 16
    return comp, pad, len(seg)


@dataclass
class Resource:
    """One sibling resource (drawable / 0x7a meta / txd)."""
    name: str                       # -> COL_NAME = asset_id(name) = name64 the engine keys on
    restype: int                    # 4 = drawable, 0x7a = wardrobe meta, ...
    sys_seg: bytes                  # system (virtual) segment, 16-aligned
    gfx_seg: bytes = b""            # graphics (physical) segment, 16-aligned; empty for sys-only
    codec: int = CODEC_ZLIB         # CODEC_ZLIB or CODEC_STORED, for both segments
    by_name32: bool = False         # its store finds it by the 32-bit name
    version: int | None = None      # what its store asks for; None: 0xB1, as drawables have it (0xB0 without a gfx segment)
    # derived
    stored: bytes = field(default=b"", init=False)
    chunks: list = field(default_factory=list, init=False)  # [(comp_len, pad, unpacked, codec)]
    w0: int = field(default=0, init=False)
    w1: int = field(default=0, init=False)

    def encode(self) -> None:
        assert len(self.sys_seg) % 16 == 0, f"sys seg {len(self.sys_seg)} not 16-aligned"
        assert len(self.gfx_seg) % 16 == 0, f"gfx seg {len(self.gfx_seg)} not 16-aligned"
        blob = bytearray(b"\x00" * LEAD)
        chunks = []
        # The game maps each segment as a block of whole 64 KiB plus a block for the rest, and no
        # chunk may cross from one into the other (notes/research/archive-streaming-device.md).
        for seg in (self.sys_seg, self.gfx_seg):
            assert len(seg) < 0x2000000, "over the 32 MiB cap of one chunk"
            whole = len(seg) & ~0xFFFF
            for part in (seg[:whole], seg[whole:]):
                if part:
                    comp, pad, size = pack_chunk(part, self.codec)
                    blob += comp + b"\x00" * pad
                    chunks.append((len(comp), pad, size, self.codec))
        self.stored = bytes(blob)
        self.chunks = chunks
        # The size of each segment, and in the low four bits of the two the resource version: high half in
        # w0, low half in w1. The engine passes over a resource silently if it isn't its store's version.
        version = self.version if self.version is not None else 0xB1 if self.gfx_seg else 0xB0
        self.w0 = len(self.sys_seg) | version >> 4
        self.w1 = len(self.gfx_seg) | version & 15


def joaat(name: str) -> int:
    h = 0
    for c in name.lower().encode():
        h = (h + c) & 0xFFFFFFFF
        h = (h + (h << 10)) & 0xFFFFFFFF
        h ^= h >> 6
    h = (h + (h << 3)) & 0xFFFFFFFF
    h ^= h >> 11
    return (h + (h << 15)) & 0xFFFFFFFF


def chunk_word_fmt3(at: int, stored: int, size: int, codec: int) -> int:
    """One 64 KiB chunk of a plain file; a full 64 KiB is written as 0."""
    assert at % 16 == 0 and at >> 4 < 1 << 28 and 0 < stored <= CHUNK and 0 < size <= CHUNK
    return codec << 60 | (at >> 4) << 32 | (-stored & 0xFFFF) << 16 | (-size & 0xFFFF)


@dataclass
class File:
    """One plain file; `path` is its path inside the archive, with the extension."""
    path: str
    data: bytes
    plain: bool = False                             # stored as it is, before everything else: the mod reads it
    name: str = field(default="", init=False)       # the part that is hashed
    type: int = field(default=FILE_UNTYPED, init=False)
    stored: bytes = field(default=b"", init=False)
    words: list = field(default_factory=list, init=False)
    align: int = field(default=16, init=False)

    def encode(self) -> None:
        assert self.data, f"{self.path}: empty file"
        stem, _, ext = self.path.lower().rpartition(".")
        self.type = FILE_TYPES.get(ext, FILE_UNTYPED)
        self.name = stem if ext in FILE_TYPES else self.path.lower()
        self.words = []
        if ext == "rpf":
            self.align = 0x1000
            self.stored = self.data + bytes(-len(self.data) % 16)
            return
        out = bytearray()
        for i in range(0, len(self.data), CHUNK):
            raw = self.data[i:i + CHUNK]
            comp = zlib.compress(raw, 9)
            codec, part = (CODEC_ZLIB, comp) if len(comp) < len(raw) and not self.plain else (CODEC_STORED, raw)
            self.words.append(chunk_word_fmt3(len(out), len(part), len(raw), codec))
            out += part + bytes(-len(part) % 16)
        self.stored = bytes(out)


def build_flat_archive(resources: list,
                       section_b: list[tuple[int, int, bytes]]) -> bytes:
    """Build a plaintext RPF9 image. All entries (Resource or File) are siblings
    in one flat sel=0 TOC. Returns the full archive bytes."""
    assert resources, "need at least one resource"
    for res in resources:
        res.encode()
    rows = len(resources)

    # row-index element width
    if rows <= 0xFE:
        wdt = 1
    elif rows <= 0xFFFE:
        wdt = 2
    else:
        wdt = 4
    none = (1 << (8 * wdt)) - 1
    assert rows < none

    assert len({asset_id(e.name) for e in resources}) == rows, "two entries with one name"
    is_file = lambda e: isinstance(e, File)
    member = {COL_NAME: [True] * rows,
              COL_LOC_RSC: [not is_file(e) for e in resources],
              COL_CHUNKS: [not is_file(e) or bool(e.words) for e in resources],
              COL_ENTRY: [is_file(e) for e in resources],
              COL_JOAAT: [bool(e.words) if is_file(e) else e.by_name32 for e in resources]}
    cols = [(h, sz, 0) for h, sz in ((COL_NAME, 8), (COL_LOC_RSC, 20), (COL_CHUNKS, 8), (COL_ENTRY, 24), (COL_JOAAT, 4))
            if any(member[h])]
    ncol = len(cols)
    indexed = [i for i in range(ncol) if cols[i][2] == 0]
    ntr = ncol - len(indexed)       # 0: all indexed

    # --- section B (verbatim, whole-archive) ---
    a = 0x40
    nsec = len(section_b)
    a_end = a + r16(nsec * 8)
    secb_dir = bytearray()
    secb_data = bytearray()
    for (cid, cpad, cbytes) in section_b:
        secb_dir += struct.pack("<HHI", cid, cpad, len(secb_data))
        secb_data += cbytes
    bsz = len(secb_data)
    b = a_end
    c = r16(b + bsz)                # column table
    d = c + ncol * 24              # row index
    t = align8(d + len(indexed) * rows * wdt)   # indexed column data region (T)

    # --- indexed column data blob (T-relative offsets) ---
    # layout: the cells of each column, then the per-row chunk tables.
    blob = bytearray()
    col_off, cell_at = {}, {}      # cell_at[column][row] = byte position of the cell in blob
    for chash, size, _ in cols:
        col_off[chash], cell_at[chash] = len(blob), {}
        for i, e in enumerate(resources):
            if not member[chash][i]:
                continue
            cell_at[chash][i] = len(blob)
            if chash == COL_NAME:
                cell = struct.pack("<Q", asset_id(e.name))
            elif chash == COL_JOAAT:
                cell = struct.pack("<I", joaat(e.name))
            elif chash == COL_LOC_RSC:      # offset patched below
                cell = struct.pack("<IIIII", e.w0, e.w1, len(e.stored) // 16, 0, e.restype)
            elif chash == COL_ENTRY:        # offset patched below
                cell = struct.pack("<QQQ", e.type << 40, len(e.stored) // 16, len(e.data))
            else:                           # table position patched below
                cell = struct.pack("<IHBB", 0, len(e.words if is_file(e) else e.chunks), 8, 3 if is_file(e) else 2)
            assert len(cell) == size
            blob += cell
    # per-row chunk tables, 8-aligned, patch each cell's rel
    for i, cell in cell_at.get(COL_CHUNKS, {}).items():
        e = resources[i]
        while len(blob) % 8:
            blob.append(0)
        struct.pack_into("<I", blob, cell, len(blob) - cell)
        for w in e.words if is_file(e) else [chunk_word_fmt2(*c) for c in e.chunks]:
            blob += struct.pack("<Q", w)

    toc_end = t + len(blob)         # no trailer columns
    toc_size = align8(toc_end)
    data_base = (toc_size + 0xFFF) & ~0xFFF    # 4 KiB aligned (game convention)

    # --- lay resources into the data region, patch each LOC_RSC off/16 ---
    body = bytearray()
    res_off = [0] * rows
    for i in sorted(range(rows), key=lambda i: not (is_file(resources[i]) and resources[i].plain)):
        res = resources[i]
        while (data_base + len(body)) % (res.align if is_file(res) else 16):
            body.append(0)
        off = data_base + len(body)
        res_off[i] = off
        body += res.stored
    for i, cell in cell_at.get(COL_LOC_RSC, {}).items():
        struct.pack_into("<I", blob, cell + 12, res_off[i] >> 4)
    for i, cell in cell_at.get(COL_ENTRY, {}).items():
        struct.pack_into("<Q", blob, cell, resources[i].type << 40 | res_off[i] >> 4)

    # --- assemble header + TOC ---
    h = bytearray(data_base)
    h[0:4] = MAGIC
    struct.pack_into("<I", h, 0x04, toc_size)   # TOC size
    struct.pack_into("<I", h, 0x08, toc_end)    # end of indexed region (trailer start)
    struct.pack_into("<I", h, 0x0C, 0)          # names_size
    h[0x19] = PLATFORM_Z
    struct.pack_into("<H", h, 0x1A, nsec)
    struct.pack_into("<I", h, 0x1C, bsz)
    h[a:a + len(secb_dir)] = secb_dir
    h[a_end:a_end + len(secb_data)] = secb_data
    struct.pack_into("<H", h, 0x20, ncol)
    struct.pack_into("<H", h, 0x22, ntr)
    struct.pack_into("<I", h, 0x24, rows)
    h[0x2C] = wdt
    h[0x2D] = 1                                 # 16-byte section align flag (required)
    h[0x2E] = 0                                 # selector 0 = plaintext
    struct.pack_into("<I", h, 0x30, 0)

    # column table
    for i, (chash, sz, fl) in enumerate(cols):
        o = c + i * 24
        struct.pack_into("<QIIHHI", h, o, chash, sum(member[chash]), col_off[chash], sz, fl, 0)

    # row index: the row's element number in every column, all ones where it has none
    for j, i in enumerate(indexed):
        n = 0
        for r in range(rows):
            has = member[cols[i][0]][r]
            o = d + (r * len(indexed) + j) * wdt
            h[o:o + wdt] = (n if has else none).to_bytes(wdt, "little")
            n += has

    # indexed column data at T
    h[t:t + len(blob)] = blob

    return bytes(h) + bytes(body)


def _selftest():
    from rpf9_pack import round_trip
    # two resources: a sys+gfx "drawable" and a sys-only "0x7a meta".
    sys_a = bytes((i * 3) % 251 for i in range(1584))   # multiple of 16
    gfx_a = bytes((i * 5) % 251 for i in range(40048))
    sys_b = bytes((i * 7) % 251 for i in range(65536))
    section_b = [(5, 0, b"\x11" * 24), (6, 0, b"\x22" * 272), (9, 1, b"\x33" * 16)]
    r_draw = Resource("plaguemask_viper_000_hc_un_full", 4, sys_a, gfx_a)
    r_item = Resource("plaguemask_viper_000_item", 0x7A, sys_b)
    img = build_flat_archive([r_draw, r_item], section_b)
    got = round_trip(img)
    assert len(got) == 2, f"expected 2 resources, got {len(got)}"
    assert all(k == "resource" for k, _ in got), got
    assert got[0][1] == r_draw.stored, "drawable stored mismatch"
    assert got[1][1] == r_item.stored, "item stored mismatch"
    # chunks must decompress back to the exact segments
    def first_chunk(res):
        c0 = res.chunks[0]
        return zlib.decompress(res.stored[LEAD:LEAD + c0[0]])
    assert first_chunk(r_draw) == sys_a, "drawable sys chunk mismatch"
    assert first_chunk(r_item) == sys_b, "item sys chunk mismatch"
    assert all(c[3] == CODEC_ZLIB for c in r_item.chunks), "item must be zlib (not stored)"
    r_raw = Resource("plaguemask_viper_000_item", 0x7A, sys_b, codec=CODEC_STORED)
    got = round_trip(build_flat_archive([r_draw, r_raw], section_b))
    assert got[1][1] == b"\x00" * LEAD + sys_b, "stored item must sit raw after the lead"
    # files beside a nested archive, as in a pack; one bigger than a chunk, one that doesn't compress
    big = bytes((i * i) % 251 for i in range(150000))
    files = [File("setup2.xml", b"<a/>" * 200), File("x/big.zmt", big), File("noise.meta", os.urandom(70000)), File("in.rpf", img)]
    pack = build_flat_archive(files + [r_draw], section_b)
    got = round_trip(pack)
    assert [k for k, _ in got] == ["file"] * 4 + ["resource"]
    assert all(g[1] == f.data for g, f in zip(got, files)), "file mismatch"
    assert files[1].name == "x/big" and files[1].type == 0x0B and files[0].name == "setup2.xml" and files[0].type == 0xFF
    # words of a game pack (777 bytes in 426) and (chunk 2 of 91072 bytes)
    assert chunk_word_fmt3(0, 426, 777, 3) == 0x30000000FE56FCF7
    assert chunk_word_fmt3(0x3770, 0x10000 - 0xA10E, 91072 - CHUNK, 3) == 0x30000377A10E9C40
    print(f"rpf9_flat selftest PASS: {len(img)} B archive, 2 resources round-tripped, codec=zlib")


if __name__ == "__main__":
    _selftest()
