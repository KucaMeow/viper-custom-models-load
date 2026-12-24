#!/usr/bin/env python3
"""Reader for the files pso_build and ttpf_build write; also reads the game's own.

Written against the game's files, not against the writers: hash maps are searched the way the
engine does (control byte, then key), so a row in a wrong group is not found.
"""
from __future__ import annotations
import struct
import zlib

from gfx10_swizzle import Layout


class Psin:
    def __init__(self, b: bytes):
        self.b, self.types, self.at = b, [], []
        assert b[:4] == b"PSIN"
        o = 8
        while b[o + 8:o + 16] == b"\xAA" * 8:
            self.types.append(struct.unpack_from("<II", b, o))
            o += 16
        for _, n in self.types:
            o = (o + 15) & ~15
            self.at.append(o)
            o += n
        p, self.sections = 0, {}
        while p + 8 <= len(b):
            n = struct.unpack_from(">I", b, p + 4)[0]
            if n < 8:
                break
            self.sections[b[p:p + 4]] = b[p + 8:p + n]
            p += n
        self.root = self.ref(struct.unpack_from("<Q", self.sections[b"LRSC"], 16)[0])

    def ref(self, r: int) -> int:
        n, off = (r & 0xFFFFF) - 1, r >> 20
        assert 0 <= n < len(self.types) and off < self.types[n][1], hex(r)
        return self.at[n] + off

    def u(self, fmt: str, at: int):
        return struct.unpack_from("<" + fmt, self.b, at)

    def array(self, at: int, size: int) -> list[int]:
        n, _, r = self.u("IIQ", at)
        a = self.ref(r) if n else 0
        return [a + i * size for i in range(n)]

    def sorted_map(self, at: int, size: int) -> list[int]:
        r, n = self.u("QH", at + 8)
        a = self.ref(r) if n else 0
        return [a + i * size for i in range(n)]

    def tag_map(self, at: int) -> dict[int, list[int]]:
        return {self.u("I", e)[0]: [self.u("I", x)[0] for x in self.array(e + 8, 4)] for e in self.sorted_map(at, 24)}

    def hash_map(self, at: int, slot: int) -> dict[int, int]:
        groups, count, r = self.u("IIQ", at)
        out: dict[int, int] = {}
        if not count:
            return out
        a = self.ref(r)
        for g in range(groups):
            grp = a + g * (16 + 16 * slot)
            for i in range(16):
                if self.b[grp + i] < 0x80:
                    e = grp + 16 + i * slot
                    out[self.u("Q", e)[0]] = e + 8
        assert len(out) == count, (len(out), count)
        for k in out:                       # every key must be reachable by the engine's probing
            g = ((k & 0xFFFFFFFF) >> 7) & (groups - 1)
            while True:
                grp = a + g * (16 + 16 * slot)
                if any(self.b[grp + i] == (k & 0x7F) and self.u("Q", grp + 16 + i * slot)[0] == k for i in range(16)):
                    break
                assert all(self.b[grp + i] < 0x80 for i in range(16)), f"{k:016x} not reachable"
                g = (g + 1) & (groups - 1)
        return out


def registry(b: bytes) -> dict:
    p = Psin(b)
    tex = lambda off: p.hash_map(p.root + off, 96)
    return {
        "models": {k: p.u("I", v + 52)[0] for k, v in p.hash_map(p.root, 64).items()},
        "tags": {k: p.tag_map(v) for k, v in p.hash_map(p.root, 64).items()},
        "lods": {k: tuple(p.u("2Q", v + 32)) for k, v in p.hash_map(p.root, 64).items()},
        "albedo": {k: p.u("I", v + 80)[0] for k, v in tex(16).items()},
        "normals": set(tex(32)),
        "material": {k: {p.u("I", e)[0]: p.u("Q", e + 8)[0] for e in p.sorted_map(v + 56, 16)} for k, v in tex(48).items()},
    }


def items(b: bytes, group: int = 0) -> list[dict]:
    p, out = Psin(b), []
    for i in p.array(p.root + 48 * group + 8, 88):
        states = []
        for s in p.array(i + 8, 184):
            d, a, n, m = p.u("QQQQ", s + 8)
            states.append({"name": p.u("I", s)[0], "drawable": d, "albedo": a, "normal": n, "material": m, "kit_layer": p.u("I", s + 64)[0], "to_states": [p.u("I", x)[0] for x in p.array(s + 72, 4)],
                           "layers": {p.u("I", e)[0]: bytes(p.b[e + 4:e + 36]) for e in p.sorted_map(s + 88, 36)}, "tags": p.tag_map(s + 160)})
        out.append({"key": p.u("I", i)[0], "slot": p.u("I", i + 24)[0], "template": p.u("I", i + 36)[0], "states": states,
                    "category": p.u("B", i + 35)[0], "tags": p.tag_map(i + 40)})
    return out


def _unpack_pool(b: bytes) -> tuple[bytearray, set[int]]:
    """The pool's virtual space and the addresses where its chunks start."""
    assert b[:4] == b"RDS5"
    n = struct.unpack_from("<I", b, 4)[0]
    rows = [struct.unpack_from("<II", b, 0x10 + 8 * i) for i in range(n)]
    ch = [((a & 0x3FFFFFF) << 8, (v & 0xFFFFF) * 0x4000 + (a >> 30) * 0x1000, a >> 24 & 0x3C, v >> 20) for a, v in rows]
    virt = bytearray(ch[-1][1])
    for (f, v, c, pad), (f2, v2, _, _) in zip(ch, ch[1:]):
        raw = b[f:f2 - pad]
        raw = zlib.decompress(raw) if c == 0x20 else raw
        assert len(raw) == v2 - v
        virt[v:v2] = raw
    assert ch[-1][0] == len(b) and virt[:4] == b"ETPF"
    return virt, {c[1] for c in ch}


def streams(b: bytes) -> dict[int, bool]:
    """key -> whether the engine will load the texture: what it computes from our descriptor, done anew.

    It streams the mips outside the last 64 KiB as sections (three at most) and reads each from its
    start. A wrong number is not reported anywhere: the piece is just drawn in one flat colour."""
    virt, starts = _unpack_pool(b)
    m, out = struct.unpack_from("<I", virt, 8)[0], {}
    for i in range(m):
        d0, d1, loc = struct.unpack_from("<IIQ", virt, 16 + 16 * i)
        w, h, bpe = (d0 & 0x3FFF) + 1, (d0 >> 14 & 0x3FFF) + 1, 8 if (d1 >> 3 & 0x7F) in (71, 72) else 16
        tail, sizes = (256 if bpe == 8 else 128), []
        while w > 256 or h > tail:
            sizes.append(-(-(w // 4) * (h // 4) * bpe // 0x10000) * 0x10000)
            w, h = w // 2, h // 2
        cuts = [(loc & 0x1FFFFF) * 0x1000]
        for n in [0x10000, *reversed(sizes)]:
            cuts.append(cuts[-1] + n)
        n = min(3, len(sizes))
        key = struct.unpack_from("<Q", virt, 16 + 16 * m + 8 * i)[0]
        out[key] = d1 & 7 == n and (d1 >> 23 & 1) == (n < 3) and starts.issuperset(cuts)
    return out


def pool(b: bytes) -> dict[int, tuple[int, int, int, bytes]]:
    """key -> (width, height, DXGI, linear mip 0) of a small zlib-only pool."""
    virt, _ = _unpack_pool(b)
    m, out = struct.unpack_from("<I", virt, 8)[0], {}
    for i in range(m):
        d0, d1, loc = struct.unpack_from("<IIQ", virt, 16 + 16 * i)
        key = struct.unpack_from("<Q", virt, 16 + 16 * m + 8 * i)[0]
        w, h, x = (d0 & 0x3FFF) + 1, (d0 >> 14 & 0x3FFF) + 1, d1 >> 3 & 0x7F
        lay = Layout("D64K", w, h, (d0 >> 28) + (d1 & 7), 8 if x in (71, 72) else 16, 4)
        at = (loc & 0x1FFFFF) * 0x1000
        out[key] = w, h, x, lay.untile(bytes(virt[at:at + lay.total]), 0)
    return out
