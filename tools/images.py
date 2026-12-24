#!/usr/bin/env python3
"""images -- what the packer does with pictures, in numpy only, as Blender's Python has no Pillow.

A picture is a uint8 array (height, width, 4), RGBA, first row on top.
`python tools/images.py` compares the block encoders and resizing with Pillow (that is its only use here).
"""
from __future__ import annotations

import numpy as np


def flat(rgba, size: int = 4) -> np.ndarray:
    """One colour, numbers 0 to 1."""
    c = [int(round(255 * min(max(float(v), 0), 1))) for v in rgba]
    return np.tile(np.array(c, np.uint8), (size, size, 1))


def decode(data: bytes) -> np.ndarray:
    """A PNG or JPEG file. Blender sets its own reader in place of this one."""
    import io

    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"))


# ------------------------------------------------------------------ sizes
def _axis(a: np.ndarray, n: int) -> np.ndarray:
    """Lanczos-3 along the first axis."""
    m = a.shape[0]
    if m == n:
        return a
    scale = max(m / n, 1.0)
    mid = (np.arange(n) + 0.5) * m / n
    first = np.floor(mid - 3 * scale).astype(int)
    out = np.zeros((n, *a.shape[1:]), np.float32)
    total = np.zeros(n)
    for k in range(int(np.ceil(6 * scale)) + 2):
        at = first + k
        x = (at + 0.5 - mid) / scale
        w = np.where((np.abs(x) < 3) & (at >= 0) & (at < m), np.sinc(x) * np.sinc(x / 3), 0)
        total += w
        out += a[np.clip(at, 0, m - 1)] * w.reshape(-1, *[1] * (a.ndim - 1)).astype(np.float32)
    return out / total.reshape(-1, *[1] * (a.ndim - 1)).astype(np.float32)


def resize(img: np.ndarray, w: int, h: int) -> np.ndarray:
    if img.shape[:2] == (h, w):
        return img
    whole = lambda a: np.clip(np.floor(a + 0.5), 0, 255)
    # Rounded after each direction, across first, as Pillow does: overshoot at sharp edges is cut off.
    a = whole(_axis(img.astype(np.float32).swapaxes(0, 1), w)).swapaxes(0, 1)
    return whole(_axis(a, h)).astype(np.uint8)


def half(img: np.ndarray, m: int) -> np.ndarray:
    """Mip `m` of a power-of-two picture: the mean of each square of 2^m texels."""
    if m == 0:
        return img
    h, w = img.shape[:2]
    fy, fx = min(1 << m, h), min(1 << m, w)
    s = img.reshape(h // fy, fy, w // fx, fx, 4).sum((1, 3), dtype=np.uint32)
    return ((2 * s + fy * fx) // (2 * fy * fx)).astype(np.uint8)


def mean(img: np.ndarray) -> np.ndarray:
    return np.floor(img.reshape(-1, 4).mean(0) + 0.5).astype(int)


# ------------------------------------------------------------------ BC1, BC3, BC5
def _blocks(img: np.ndarray) -> np.ndarray:
    """(blocks, 16, 4); edges are repeated up to whole blocks."""
    h, w = img.shape[:2]
    a = np.pad(img, ((0, -h % 4), (0, -w % 4), (0, 0)), mode="edge")
    h, w = a.shape[:2]
    return a.reshape(h // 4, 4, w // 4, 4, 4).swapaxes(1, 2).reshape(-1, 16, 4)


def _to565(c: np.ndarray) -> np.ndarray:
    q = np.clip(np.floor(c * (np.array([31, 63, 31], np.float32) / 255) + 0.5), 0, [31, 63, 31]).astype(np.uint32)
    return q[:, 0] << 11 | q[:, 1] << 5 | q[:, 2]


def _from565(v: np.ndarray) -> np.ndarray:
    r, g, b = v >> 11, v >> 5 & 63, v & 31
    return np.stack([r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2], 1).astype(np.float32)


# Share of the first end colour at index 0..3.
_SHARE = np.array([1, 0, 2 / 3, 1 / 3], np.float32)


def _pick(p: np.ndarray, a: np.ndarray, b: np.ndarray):
    """The nearest of the four colours between ends `a` and `b` (565) for every texel, and the error."""
    lo, hi = np.minimum(a, b), np.maximum(a, b)     # the first end above the second: four colours, no hole
    x, y = _from565(hi), _from565(lo)
    table = y[:, None] + (x - y)[:, None] * _SHARE[None, :, None]
    d = ((p[:, :, None] - table[:, None]) ** 2).sum(3)
    i = d.argmin(2)
    i[hi == lo] = 0
    return hi, lo, i, np.take_along_axis(d, i[..., None], 2)[..., 0].sum(1)


def _colour(p: np.ndarray) -> bytes:
    """Colour halves of the blocks: ends along the main axis, then moved to the least-squares best."""
    c = p.mean(1, keepdims=True)
    q = p - c
    cov = np.einsum("nik,nil->nkl", q, q)
    axis = np.ptp(p, axis=1) + 1e-3
    axis *= np.where(cov[np.arange(len(p)), :, np.ptp(p, axis=1).argmax(1)] < 0, -1, 1)
    for _ in range(6):
        axis = np.einsum("nkl,nl->nk", cov, axis)
        axis /= np.maximum(np.linalg.norm(axis, axis=1, keepdims=True), 1e-9)
    t = np.einsum("nik,nk->ni", q, axis)
    best = _pick(p, _to565(c[:, 0] + axis * t.max(1, keepdims=True)), _to565(c[:, 0] + axis * t.min(1, keepdims=True)))
    for _ in range(2):
        s = _SHARE[best[2]]
        r = 1 - s
        aa, bb, ab = (s * s).sum(1), (r * r).sum(1), (s * r).sum(1)
        det = aa * bb - ab * ab
        ok = det > 1e-3
        det = np.where(ok, det, 1)[:, None]
        ax, bx = np.einsum("ni,nik->nk", s, p), np.einsum("ni,nik->nk", r, p)
        e0 = (ax * bb[:, None] - bx * ab[:, None]) / det
        e1 = (bx * aa[:, None] - ax * ab[:, None]) / det
        new = _pick(p, np.where(ok, _to565(e0), best[0]), np.where(ok, _to565(e1), best[1]))
        better = new[3] < best[3]
        best = tuple(np.where(better.reshape(-1, *[1] * (n.ndim - 1)), n, o) for n, o in zip(new, best))
    hi, lo, i, _ = best
    word = (i.astype(np.uint32) << (2 * np.arange(16, dtype=np.uint32))).sum(1, dtype=np.uint32)
    return np.stack([(hi | lo << 16).astype("<u4"), word.astype("<u4")], 1)


def _one(v: np.ndarray) -> np.ndarray:
    """One channel in 8 bytes: its largest and smallest value and six steps between."""
    v = v.astype(np.int32)
    hi, lo = v.max(1), v.min(1)
    steps = np.array([7, 0, 6, 5, 4, 3, 2, 1])
    table = (hi[:, None] * steps + lo[:, None] * (7 - steps)) / 7
    i = np.abs(v[:, :, None] - table[:, None]).argmin(2).astype(np.uint64)
    i[hi == lo] = 0
    word = hi.astype(np.uint64) | lo.astype(np.uint64) << np.uint64(8)
    word |= (i << (np.uint64(16) + np.uint64(3) * np.arange(16, dtype=np.uint64))).sum(1, dtype=np.uint64)
    return word.astype("<u8").view("<u4").reshape(-1, 2)


def compress(img: np.ndarray, kind: str) -> bytes:
    """`kind`: BC1 (colour), BC3 (colour and alpha), BC5 (red and green)."""
    out = []
    b = _blocks(img)
    for at in range(0, len(b), 1 << 14):
        p = b[at:at + (1 << 14)]
        parts = {"BC1": lambda: [_colour(p[..., :3].astype(np.float32))],
                 "BC3": lambda: [_one(p[..., 3]), _colour(p[..., :3].astype(np.float32))],
                 "BC5": lambda: [_one(p[..., 0]), _one(p[..., 1])]}[kind]()
        out.append(np.concatenate(parts, 1).tobytes())
    return b"".join(out)


def _selftest() -> None:
    import io
    import struct
    import sys
    import time

    from PIL import Image
    pics = [decode(open(f, "rb").read()) for f in sys.argv[1:]]
    y, x = np.mgrid[0:256, 0:256]
    pics.append(np.stack([x, y, 255 - x, (x + y) // 2], 2).astype(np.uint8))
    pics.append(np.random.default_rng(1).integers(0, 256, (64, 64, 4), np.uint8))
    pics.append(flat((0.2, 0.5, 0.7, 1), 8))
    psnr = lambda a, b: 10 * np.log10(255 ** 2 / max(((a.astype(float) - b) ** 2).mean(), 1e-9))
    for img in pics:
        h, w = img.shape[:2]
        for kind, dds, hdr, ch in (("BC1", "DXT1", 128, 3), ("BC3", "DXT5", 128, 4), ("BC5", "BC5", 148, 2)):
            pil = Image.fromarray(img).convert("RGB" if kind == "BC5" else "RGBA")
            buf = io.BytesIO()
            pil.save(buf, "DDS", pixel_format=dds)
            head = buf.getvalue()[:hdr]
            t = time.time()
            ours = compress(img, kind)
            t = time.time() - t
            assert len(ours) == len(buf.getvalue()) - hdr
            see = lambda d: np.asarray(Image.open(io.BytesIO(head + d)).convert("RGBA"))[..., :ch]
            a, b = psnr(see(ours), img[..., :ch]), psnr(see(buf.getvalue()[hdr:]), img[..., :ch])
            print(f"{w}x{h} {kind}: ours {a:.2f} dB, Pillow {b:.2f} dB, {t:.2f} s")
            assert a > b - 0.3, "worse than Pillow"
        if h >= 64:
            ref = np.asarray(Image.fromarray(img).convert("RGBX").resize((w // 2, h // 2), Image.BOX))[..., :3]
            assert np.abs(half(img, 1)[..., :3].astype(int) - ref).max() <= 1, "box"      # Pillow rounds twice
            ref = np.asarray(Image.fromarray(img[..., :3]).resize((w * 3 // 4, h * 3 // 4), Image.LANCZOS)).astype(int)
            assert np.abs(resize(img, w * 3 // 4, h * 3 // 4)[..., :3] - ref).max() <= 2, "lanczos"
    print("images selftest PASS")


if __name__ == "__main__":
    _selftest()
