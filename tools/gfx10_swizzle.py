#!/usr/bin/env python3
"""AMD Gfx10 (RDNA2 / Xbox Series) SW_4KB_S texture layout -- Python port of the
2D part of SixNG's gfx10.rs (addrlib Gfx10Lib, MIT), used to TILE our own
textures for a texture dictionary.

SixNG only decodes (untile). This adds `tile` (linear -> tiled) as the exact
inverse of the same per-element address map `addr`, so our encoder lays pixels
out where the engine's loader reads them.

Scope: 2D / 2D-array, uncompressed (block_dim 1) or BCn (block_dim 4), SW_4KB_S
and SW_64KB_D, with the mip tail. 3D volumes are not ported (not needed for
wardrobe textures). Verified by the selftest: total sizes match SixNG's Rust
unit tests, and tile->untile is identity.
"""
from __future__ import annotations
from dataclasses import dataclass

X, Y, Z = 0, 1, 2

# element-coordinate bit order inside a block, low bit first (axis, coord-bit)
_EQ = {
    ("S4K", 16): [(Y, 0), (Y, 1), (X, 0), (X, 1), (Y, 2), (X, 2), (Y, 3), (X, 3)],
    ("S4K", 8): [(X, 0), (Y, 0), (Y, 1), (X, 1), (X, 2), (Y, 2), (X, 3), (Y, 3), (X, 4)],
    ("D64K", 16): [(X, 0), (Y, 0), (X, 1), (Y, 1), (Y, 2), (X, 2), (Y, 3), (X, 3), (Y, 4), (X, 4), (Y, 5), (X, 5)],
    ("D64K", 8): [(X, 0), (Y, 0), (X, 1), (X, 2), (Y, 1), (Y, 2), (X, 3), (Y, 3), (X, 4), (Y, 4), (X, 5), (Y, 5), (X, 6)],
    ("S4K", 4): [(X, 0), (X, 1), (Y, 0), (Y, 1), (Y, 2), (X, 2), (Y, 3), (X, 3), (Y, 4), (X, 4)],
    ("D64K", 4): [(X, 0), (X, 1), (Y, 0), (Y, 1), (X, 2), (Y, 2), (Y, 3), (X, 3), (Y, 4), (X, 4), (Y, 5), (X, 5), (Y, 6), (X, 6)],
    ("S4K", 2): [(X, 0), (X, 1), (X, 2), (Y, 0), (Y, 1), (Y, 2), (X, 3), (Y, 3), (X, 4), (Y, 4), (X, 5)],
    ("D64K", 2): [(X, 0), (X, 1), (X, 2), (Y, 0), (Y, 1), (Y, 2), (X, 3), (Y, 3), (X, 4), (Y, 4), (X, 5), (Y, 5), (X, 6), (Y, 6), (X, 7)],
    ("S4K", 1): [(X, 0), (X, 1), (X, 2), (X, 3), (Y, 0), (Y, 1), (Y, 2), (Y, 3), (Y, 4), (X, 4), (Y, 5), (X, 5)],
    ("D64K", 1): [(X, 0), (X, 1), (X, 2), (Y, 1), (Y, 0), (Y, 2), (X, 3), (Y, 3), (Y, 4), (X, 4), (Y, 5), (X, 5), (Y, 6), (X, 6), (Y, 7), (X, 7)],
}


@dataclass
class MipPlace:
    w: int
    h: int
    offset: int = 0
    tail: tuple | None = None   # (cx, cy) origin in the tail block, elements


class Layout:
    """2D SW_4KB_S / SW_64KB_D layout. w,h in TEXELS; block_dim=1 uncompressed,
    4 for BCn. bpe = bytes per element (8/16 for BC, 1/2/4 uncompressed)."""

    def __init__(self, sw: str, w: int, h: int, mips: int, bpe: int, block_dim: int = 1):
        eq = _EQ.get((sw, bpe))
        if eq is None:
            raise ValueError(f"no equation for {sw} bpe={bpe}")
        self.eq = eq
        self.bpe = bpe
        nx = sum(1 for a, _ in eq if a == X)
        self.block_w = 1 << nx
        self.block_h = 1 << (len(eq) - nx)
        self.block_bytes = self.block_w * self.block_h * bpe
        log2 = self.block_bytes.bit_length() - 1
        max_tail = (1 + (1 << (log2 - 9))) if log2 <= 11 else (log2 - 4)
        tw, th = self.block_w // 2, self.block_h
        nm = max(mips, 1)
        bd = max(block_dim, 1)
        dims = [(max(w >> i, 1) // bd + (1 if (max(w >> i, 1) % bd) else 0),
                 max(h >> i, 1) // bd + (1 if (max(h >> i, 1) % bd) else 0)) for i in range(nm)]
        if nm == 1:
            first = 1
        else:
            first = nm
            for i, (mw, mh) in enumerate(dims):
                if mw <= tw and mh <= th and nm - i <= max_tail:
                    first = i
                    break
        place = [MipPlace(mw, mh) for (mw, mh) in dims]
        off = self.block_bytes if first < nm else 0
        for i in range(first - 1, -1, -1):
            mw, mh = dims[i]
            place[i].offset = off
            off += _ceil(mw, self.block_w) * self.block_w * _ceil(mh, self.block_h) * self.block_h * bpe
        b256 = {16: (4, 4), 8: (8, 4), 4: (8, 8), 2: (16, 8)}.get(bpe, (16, 16))
        for k in range(first, len(place)):
            m = max_tail - 1 - (k - first)
            mo = (16 << m) if m > 6 else (m << 8)
            mx = my = 0
            for bphase in range(6):
                mx |= ((mo >> (9 + 2 * bphase)) & 1) << bphase
                my |= ((mo >> (8 + 2 * bphase)) & 1) << bphase
            place[k].offset = 0
            place[k].tail = (mx * b256[0], my * b256[1])
        self.mips = place
        self.slices = 1
        self.slice_bytes = off
        self.total = off

    def with_slices(self, n: int) -> "Layout":
        n = max(n, 1)
        self.slices = n
        self.total = self.slice_bytes * n
        return self

    def _inblock(self, x: int, y: int, z: int = 0) -> int:
        a = 0
        for k, (axis, b) in enumerate(self.eq):
            v = (x, y, z)[axis]
            a |= ((v >> b) & 1) << k
        return a

    def _level_bytes(self, m: int) -> int:
        p = self.mips[m]
        if p.tail is not None:
            return self.block_bytes
        return _ceil(p.w, self.block_w) * self.block_w * _ceil(p.h, self.block_h) * self.block_h * self.bpe

    def _level_start(self, m: int, s: int) -> int:
        base = 0 if self.mips[m].tail is not None else self.mips[m].offset * self.slices
        return base + s * self._level_bytes(m)

    def addr(self, m: int, s: int, x: int, y: int) -> int:
        p = self.mips[m]
        base = self._level_start(m, s)
        if p.tail is not None:
            cx, cy = p.tail
            return base + self._inblock(x + cx, y + cy) * self.bpe
        pitch = _ceil(p.w, self.block_w)
        blk = (y // self.block_h) * pitch + (x // self.block_w)
        return base + blk * self.block_bytes + self._inblock(x % self.block_w, y % self.block_h) * self.bpe

    def untile(self, src: bytes, m: int = 0, s: int = 0) -> bytes:
        p = self.mips[m]
        b = self.bpe
        out = bytearray(p.w * p.h * b)
        for y in range(p.h):
            for x in range(p.w):
                a = self.addr(m, s, x, y)
                if a + b <= len(src):
                    d = (y * p.w + x) * b
                    out[d:d + b] = src[a:a + b]
        return bytes(out)

    def tile(self, linear: bytes, m: int = 0, s: int = 0, buf: bytearray | None = None) -> bytes:
        """Inverse of untile: place row-major elements where `addr` reads them."""
        p = self.mips[m]
        b = self.bpe
        assert len(linear) >= p.w * p.h * b, f"linear too short {len(linear)} < {p.w * p.h * b}"
        if buf is None:
            buf = bytearray(self.total)
        for y in range(p.h):
            for x in range(p.w):
                a = self.addr(m, s, x, y)
                d = (y * p.w + x) * b
                buf[a:a + b] = linear[d:d + b]
        return bytes(buf) if not isinstance(buf, bytes) else buf


def _ceil(a: int, b: int) -> int:
    return (a + b - 1) // b


def _selftest():
    # total sizes match SixNG gfx10.rs unit tests (w,h in ELEMENTS, block_dim=1)
    assert Layout("S4K", 16, 16, 6, 8).total == 4096
    l = Layout("S4K", 32, 32, 7, 8)
    assert l.total == 12288 and l.mips[0].offset == 4096 and l.mips[1].tail == (16, 0)
    assert Layout("S4K", 32, 16, 6, 16).total == 16384
    assert Layout("S4K", 512, 512, 6, 1).total == 352256
    assert Layout("D64K", 512, 512, 6, 4).total == 1441792
    assert Layout("S4K", 256, 256, 5, 4).total == 352256
    # single-mip 16x8 RGBA8: offset 0, no tail, 4096
    l = Layout("S4K", 16, 8, 1, 4)
    assert (l.mips[0].offset, l.mips[0].tail, l.total) == (0, None, 4096)
    assert (l.addr(0, 0, 0, 0), l.addr(0, 0, 1, 0), l.addr(0, 0, 0, 1)) == (0, 4, 16)
    # round trip: tile then untile == identity (single-mip RGBA8 256x256)
    import os
    w = h = 256
    src = os.urandom(w * h * 4)
    lt = Layout("S4K", w, h, 1, 4)
    tiled = lt.tile(src)
    back = lt.untile(tiled)
    assert back == src, "RGBA8 256x256 round trip failed"
    # non-pot BC sizes
    assert Layout("S4K", 960, 540, 8, 8, 4).total == 413_696
    assert Layout("S4K", 512, 1056, 8, 16, 4).total == 770_048
    print("gfx10_swizzle selftest PASS (sizes match SixNG; tile->untile identity)")


if __name__ == "__main__":
    _selftest()
