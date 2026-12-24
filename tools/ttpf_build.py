#!/usr/bin/env python3
"""Writer for the game's texture pools (.ttpf, RDS5/ETPF).

One pool holds any number of 2D textures keyed by the 64-bit hash of their name. Each
texture is a complete SW_64KB_D mip chain down to 4x4 texels, smallest mips first, cut into
zlib chunks at mip boundaries like the game's own pools: the 64 KiB tail, then one per mip.
"""
from __future__ import annotations
import hashlib
import struct
import zlib
from dataclasses import dataclass

import numpy as np

import images
from gfx10_swizzle import Layout
from rpf9_pack import asset_id
from texture_build import _FMT, _encode_level, _tile_into

PAGE = 0x1000
MAX_SECTIONS = 3    # top mips the game streams one by one; the rest of the chain is the base block


@dataclass
class PoolTexture:
    name: str
    width: int
    height: int
    mips: int
    dxgi: int
    chunks: list[bytes]
    sections: int           # top mips streamed one by one: those outside the shared 64 KiB tail, at most 3

    @property
    def key(self) -> int:
        return asset_id(self.name)


def read(raw: bytes) -> dict[int, PoolTexture]:
    """The textures of a pool written by `build`, by key; the caller knows their names."""
    assert raw[:4] == b"RDS5", "not a texture pool"
    n = struct.unpack_from("<I", raw, 4)[0]
    rows = [struct.unpack_from("<II", raw, 0x10 + 8 * i) for i in range(n)]
    at = [((a & 0x3FFFFFF) << 8, (v & 0xFFFFF) * 0x4000 + (a >> 30) * PAGE) for a, v in rows]
    index = raw[at[0][0]:at[1][0]]
    m = struct.unpack_from("<I", index, 8)[0]
    assert index[:4] == b"ETPF"
    out, first = {}, []
    for i in range(m):
        d0, d1, page = struct.unpack_from("<IIQ", index, 16 + 16 * i)
        first.append((page * PAGE, i, d0, d1))
    first.sort()
    for (start, i, d0, d1), end in zip(first, [f[0] for f in first[1:]] + [at[-1][1]]):
        chunks = [zlib.decompressobj().decompress(raw[f:]) for f, v in at[1:-1] if start <= v < end]
        assert sum(map(len, chunks)) == end - start, "texture size"
        w, h = (d0 & 0x3FFF) + 1, (d0 >> 14 & 0x3FFF) + 1
        out[struct.unpack_from("<Q", index, 16 + 16 * m + 8 * i)[0]] = PoolTexture(
            "", w, h, (d0 >> 28) + (d1 & 7), d1 >> 3 & 0x7F, chunks, d1 & 7)
    return out


def encode(name: str, img: np.ndarray, dxgi: int, max_size: int = 2048) -> PoolTexture:
    w, h = (max(512, 1 << (min(max_size, d).bit_length() - 1)) for d in img.shape[1::-1])
    img = images.resize(img, w, h)
    mips = min(w, h).bit_length() - 2
    bpe, bd, _ = _FMT[dxgi]
    lay = Layout("D64K", w, h, mips, bpe, bd)
    out = np.zeros(lay.total, np.uint8)
    for m in range(mips):
        _tile_into(lay, m, _encode_level(images.half(img, m), dxgi), out)
    cuts = sorted({0, lay.total} | {p.offset for p in lay.mips if p.tail is None})
    raw = out.tobytes()
    own = sum(p.tail is None for p in lay.mips)
    return PoolTexture(name, w, h, mips, dxgi, [raw[a:b] for a, b in zip(cuts, cuts[1:])], min(own, MAX_SECTIONS))


def build(textures: list[PoolTexture]) -> bytes:
    tex = sorted(textures, key=lambda t: t.key)
    if len({t.key for t in tex}) != len(tex):
        raise ValueError("duplicate texture names")
    n = len(tex)
    head = 16 + 24 * n + 48 * n
    index_pages = -(-head // PAGE)
    desc, page = b"", index_pages
    chunks: list[tuple[int, bytes]] = []            # (virtual offset, data)
    for t in tex:
        # The section count must be what the engine counts itself (whole 64 KiB blocks). One too many
        # makes the base section empty, the texture never loads and the average colour is drawn.
        # Bit 23 marks chains with fewer than three sections, as in all of the game's pools.
        few = t.sections < MAX_SECTIONS
        desc += struct.pack("<IIQ", (t.width - 1) | (t.height - 1) << 14 | (t.mips - t.sections) << 28,
                            t.sections | t.dxgi << 3 | 2 << 20 | few << 23, page)
        at = page * PAGE
        for c in t.chunks:
            assert len(c) % PAGE == 0
            chunks.append((at, c))
            at += len(c)
        page = at // PAGE
    digests = b"".join(hashlib.sha256(b"".join(t.chunks)).digest() for t in tex)
    lists = b"".join(hashlib.md5(b"".join(t.chunks)).digest() for t in tex)
    etpf = b"ETPF" + struct.pack("<III", 0x27A, n, len(lists)) + desc
    etpf += b"".join(struct.pack("<Q", t.key) for t in tex) + lists + digests
    etpf += bytes(index_pages * PAGE - len(etpf))

    entries = 1 + len(chunks) + 1                # index chunk, data chunks, terminator
    table_end = 0x10 + 8 * entries
    body_at = (table_end + 0xFF) & ~0xFF
    blob, rows = bytearray(etpf), [_row(body_at, 0, 0, 0)]
    pad = 0
    for virt, data in chunks:
        z = zlib.compress(data, 9)
        pad = -len(z) % 0x100
        rows.append(_row(body_at + len(blob), virt, 0x20, pad))
        blob += z + bytes(pad)
    size = page * PAGE
    rows.append(_row(body_at + len(blob), size, 0x20, pad))
    assert len(rows) == entries
    out = b"RDS5" + struct.pack("<IIBBH", entries, size & 0xFFFFFFFF, size >> 32, 0, 0x1600) + b"".join(rows)
    return out + bytes(body_at - len(out)) + bytes(blob)


def _row(file_at: int, virt: int, codec: int, pad: int) -> bytes:
    assert file_at % 0x100 == 0 and virt % PAGE == 0
    return struct.pack("<II", file_at >> 8 | codec << 24 | (virt % 0x4000 // PAGE) << 30, virt // 0x4000 | pad << 20)
