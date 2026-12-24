#!/usr/bin/env python3
"""texture_build -- image -> grcTexture (0x70-byte struct + SW_4KB_S pixels).

Layout facts (measured on the user's own install, see
notes/research/drawable-dictionary-spec.md):
  +0x08 u32 pixel bytes / bytes-per-element (819/819 real 2D textures)
  +0x0C u16 bytes per element, +0x0E u16 8, +0x10 u32 0x980
  +0x18 graphics pointer, +0x28 self+0x50, +0x30 pointer to key record
  +0x38 w,h,depth u16, +0x3E dimension 1 (2D), +0x3F DXGI format
  +0x40 u8 5, +0x42 u8 mips, +0x46 u8 1, +0x4C u8 2, +0x60 41 02 ff*6

The swizzle comes from gfx10_swizzle (port of SixNG code, treat as GPL).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np

import images
from gfx10_swizzle import Layout

RGBA8, RGBA8_SRGB = 28, 29
BC1, BC1_SRGB, BC3, BC3_SRGB, BC5 = 71, 72, 77, 78, 83
_FMT = {  # dxgi: (bytes per element, block dim, block format)
    RGBA8: (4, 1, None), RGBA8_SRGB: (4, 1, None),
    BC1: (8, 4, "BC1"), BC1_SRGB: (8, 4, "BC1"),
    BC3: (16, 4, "BC3"), BC3_SRGB: (16, 4, "BC3"),
    BC5: (16, 4, "BC5"),
}


@dataclass
class Texture:
    name: str
    width: int
    height: int
    mips: int
    dxgi: int
    pixels: bytes          # tiled mip chain, multiple of 4096

    def struct_bytes(self, at: int, gfx_off: int, rec: int) -> bytes:
        """The 0x70-byte struct placed at sys offset `at`; `rec` is the key record pointer target."""
        bpe = _FMT[self.dxgi][0]
        s = bytearray(0x70)
        struct.pack_into("<IHHI", s, 0x08, len(self.pixels) // bpe, bpe, 8, 0x980)
        struct.pack_into("<Q", s, 0x18, 0x6000_0000 | gfx_off)
        struct.pack_into("<QQ", s, 0x28, 0x5000_0000 | (at + 0x50), 0x5000_0000 | rec)
        struct.pack_into("<HHHBB", s, 0x38, self.width, self.height, 1, 1, self.dxgi)
        s[0x40], s[0x42], s[0x46], s[0x4C] = 5, self.mips, 1, 2
        s[0x60:0x68] = b"\x41\x02" + b"\xff" * 6
        return bytes(s)


def _tile_into(lay: Layout, m: int, linear: bytes, out: np.ndarray) -> None:
    """Vectorised Layout.tile for one mip."""
    p = lay.mips[m]
    y, x = np.mgrid[0:p.h, 0:p.w]
    if p.tail is not None:
        x, y = x + p.tail[0], y + p.tail[1]
        block = np.zeros_like(x)
    else:
        pitch = -(-p.w // lay.block_w)
        block = (y // lay.block_h) * pitch + x // lay.block_w
        x, y = x % lay.block_w, y % lay.block_h
    inb = np.zeros_like(x)
    for k, (axis, bit) in enumerate(lay.eq):
        inb |= (((x, y)[axis] >> bit) & 1) << k
    addr = (lay._level_start(m, 0) + block * lay.block_bytes + inb * lay.bpe).ravel()
    src = np.frombuffer(linear, np.uint8).reshape(-1, lay.bpe)
    assert len(src) == p.w * p.h, (len(src), p.w, p.h)
    out[addr[:, None] + np.arange(lay.bpe)] = src


def _encode_level(img: np.ndarray, dxgi: int) -> bytes:
    kind = _FMT[dxgi][2]
    return images.compress(img, kind) if kind else img.tobytes()


def encode(name: str, img: np.ndarray, dxgi: int, max_size: int = 2048) -> Texture:
    """Encode an image with a full mip chain down to 4 texels on the short side."""
    w, h = (1 << max(2, min(max_size, d).bit_length() - 1) for d in img.shape[1::-1])  # power of two, >= 4
    img = images.resize(img, w, h)
    mips = max(1, min(w, h).bit_length() - 2)
    bpe, bd, _ = _FMT[dxgi]
    lay = Layout("S4K", w, h, mips, bpe, bd)
    out = np.zeros(lay.total, np.uint8)
    for m in range(mips):
        _tile_into(lay, m, _encode_level(images.half(img, m), dxgi), out)
    return Texture(name, w, h, mips, dxgi, out.tobytes())


def _selftest() -> None:
    rng = np.random.default_rng(1)
    for w, h, mips, bpe, bd in ((64, 64, 5, 4, 1), (256, 128, 6, 8, 4), (128, 128, 6, 16, 4), (4, 4, 1, 8, 4)):
        lay = Layout("S4K", w, h, mips, bpe, bd)
        out = np.zeros(lay.total, np.uint8)
        ref = bytearray(lay.total)
        for m in range(mips):
            p = lay.mips[m]
            lin = rng.integers(0, 256, p.w * p.h * bpe, np.uint8).tobytes()
            _tile_into(lay, m, lin, out)
            lay.tile(lin, m, 0, ref)
        assert out.tobytes() == bytes(ref), (w, h, bpe)
    print("texture_build selftest PASS: vectorised tiler == reference tiler")


if __name__ == "__main__":
    _selftest()
