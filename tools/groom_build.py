#!/usr/bin/env python3
"""groom_build -- fur of our own: the strand resource ("groom") that the game grows hair and fur from.

A groom holds guide strands (S of them, K points each) and triangles between their roots. The game grows the
real strands inside the triangles, each a blend of its three guides. A guide hangs on up to 8 bones; if it is
bound to simulated cloth too, its root rides on that cloth. The colour isn't here: it is a tag of the worn model
(COLOURS, SHINE). Files: resource type 0x58, version 0x6A, found by their 64-bit names, which the pack's asset
map lists for the model (cloth_build.build_map, second list).

Layout: read from the game's own files, and for the most part from SixNG's groom.rs (GPL-3.0). `check` below
writes a game groom anew from what `read` finds in it and compares the bytes.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

from drawable_build import joaat
from rpf9_pack import PackError

GROOM_TYPE, GROOM_VERSION = 0x58, 0x6A
TAG_SHINE, TAG_COLOUR = 0x86A7E2F6, 0x3938F375          # tags of the model
SHINE = {"garment fur": 0xD7DDBA76, "thick fur": 0xBAC06080, "hair": 0xF9D4F535}
# Names of the game's colour ramps (the tag is their joaat) and about what colour each is. Only "white" was seen in
# the game on fur of our own; the others are given to a model in the same way.
RAMPS = {
    "white": ("albedo_white_000", 0xFFFFFF), "off-white": ("white_natural_001", 0xE5E5E5), "cream": ("platinum_white_001", 0xE7DACD),
    "silver": ("gray_silver_000", 0xB2A59E), "grey": ("gray_medium_000", 0x6D6C67), "dark grey": ("gray_dark_000", 0x333130),
    "black": ("black_jet_000", 0x121212), "ash blonde": ("blonde_light_ash_001", 0xC3B3A6), "blonde": ("blonde_light_004", 0xC8A786),
    "golden blonde": ("blonde_bleach_007", 0xAC8E5A), "beige": ("blonde_beige_000", 0x7E6756), "light brown": ("brown_golden_000", 0x6A4B36),
    "brown": ("brown_chestnut_000", 0x4E3427), "dark brown": ("brown_dark_000", 0x261E1A), "ginger": ("red_light_001", 0x9D2D1B),
    "dark red": ("red_dark_000", 0x4D0D0B), "red": ("neon_red_000", 0xBF1413), "peach": ("orange_000", 0xDF784E), "orange": ("orange_001", 0xCD5110),
    "yellow": ("yellow_000", 0xDFBB54), "lime": ("color_s01_lime_000", 0xADBF0E), "green": ("green_000", 0x549614), "teal": ("neon_teal_000", 0x259BA0),
    "light blue": ("powder_blue_000", 0xA3C3CC), "blue": ("blue_baby_000", 0x214CA9), "dark blue": ("blue_dark_000", 0x00152B),
    "lavender": ("lavander_000", 0x7D81FF), "purple": ("purple_light_000", 0x8054A3), "light pink": ("powder_pink_000", 0xC6A3A7),
    "pink": ("neon_pink_000", 0x991742), "dark with white tips": ("dark_root_white_tip_000", 0x5D5652),
}
COLOURS = {k: joaat(name) for k, (name, _) in RAMPS.items()}
MOST_BONES = 8
ON_CLOTH = 0x10                                         # flag of the graphics header; 0x40 in the system page


@dataclass
class Look:
    """What isn't geometry; the values are those of the fur on a bucket hat of the game."""
    flags: int = 0x4C0                  # graphics header +0x50
    vary: bytes = bytes.fromhex("473bae2f000099395138ae2f0b555555")     # +0x60: length and thickness of the grown strands
    profile: bytes = bytes.fromhex("00030a1733b1dcdcceb09a8d86817e7d")  # +0x90: how clumps draw together, root to tip
    style: bytes = bytes.fromhex("8739df2d0000df2dbc110000ff7b00000a331e21181c00009a4d000099351e29241e00001a500000")     # system +0xE8..+0x110
    taper: bytes = bytes.fromhex("fffffffffffffffffffffffff02f0e07")    # width from root to tip
    tail: bytes = bytes.fromhex("4f4d3331bf00002b5555ffffff0000")       # system +0x120..+0x12E; the last byte is K
    context: int = 0x1CBD7A5A           # presets for moving about and for distance
    lod: int = 0x1CBD7A5A


@dataclass
class Groom:
    points: np.ndarray                  # (S,K,3) game space, metres, root first
    tri: np.ndarray                     # (T,3) guides; by the right-hand rule they face away from where the strands go
    uv: np.ndarray                      # (S,2) at the roots
    bones: list[int]                    # joaat of names
    joints: np.ndarray                  # (S,k) indices into `bones`
    weights: np.ndarray                 # (S,k)
    counts: np.ndarray                  # (T,4) u8: strands grown, strands in clumps, clumps, radius of a clump in mm
    cloth: tuple[np.ndarray, np.ndarray] | None = None      # (S,3) particles of the model's first cloth and their shares; no share at all: this one stays on the bones
    clump: tuple[int, int] = (3, 2)     # strands of one clump, its radius in mm
    spread: np.ndarray | None = None    # (S,) u8, third byte of A0
    steps: tuple[int, int, int] = (64, 128, 191)            # how often each of the four colours comes
    look: Look = field(default_factory=Look)
    lengths: np.ndarray | None = None   # (S,) of a game groom, whose points are too coarse to give them back
    w: np.ndarray | None = None         # (S,K) likewise
    raw_weights: np.ndarray | None = None


def eight(joints: np.ndarray, weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The eight strongest bones, weights as bytes adding up to 255."""
    order = np.argsort(-weights, axis=1, kind="stable")[:, :MOST_BONES]
    j, w = np.take_along_axis(joints, order, 1), np.take_along_axis(weights, order, 1).astype(float)
    if (w.sum(1) <= 0).any():
        raise PackError("a strand without a bone")
    b = np.floor(w / w.sum(1, keepdims=True) * 255).astype(int)
    b[:, 0] += 255 - b.sum(1)
    pad = MOST_BONES - j.shape[1]
    j, b = np.pad(j, ((0, 0), (0, pad))), np.pad(b, ((0, 0), (0, pad)))
    return np.where(b > 0, j, 0).astype("u1"), b.astype("u1")


def build(g: Groom) -> tuple[bytes, bytes]:
    """System and graphics segment."""
    s, k = g.points.shape[:2]
    t = len(g.tri)
    if not (3 <= s < 65536 and 1 <= t < 65536 and 2 <= k <= 64):
        raise PackError(f"a groom can't have {s} guides of {k} points and {t} triangles")
    if g.tri.min() < 0 or g.tri.max() >= s or len(np.unique(g.tri)) != s:
        raise PackError("every guide must be a corner of a triangle, and every corner a guide")
    seg = np.linalg.norm(np.diff(g.points, axis=1), axis=2)
    lengths = g.lengths if g.lengths is not None else seg.sum(1)
    w = g.w if g.w is not None else np.concatenate([seg / 10, np.zeros((s, 1))], 1)
    corner = np.zeros(s, "<u4")
    corner[g.tri[::-1].ravel()] = np.repeat(np.arange(t)[::-1], 3)      # the first triangle a guide is in
    joints, weights = eight(g.joints, g.weights) if g.raw_weights is None else (g.joints.astype("u1"), g.raw_weights)
    spread = g.spread if g.spread is not None else np.full(s, 100)

    gfx = bytearray(0xC0)

    def put(at: int, a: np.ndarray) -> None:
        gfx.extend(bytes(-len(gfx) % 4))
        struct.pack_into("<I", gfx, at, len(gfx))
        gfx.extend(a.tobytes())

    put(0x40, g.tri.astype("<u2"))
    put(0x30, lengths.astype("<f2"))
    put(0x44, np.concatenate([g.points, w[..., None]], 2).astype("<f2"))
    put(0x48, g.counts.astype("u1"))
    put(0x4C, np.zeros(t, "u1"))
    put(0x00, np.stack([np.full(s, g.clump[0]), np.full(s, g.clump[1]), spread, np.full(s, 255)], 1).astype("u1"))
    put(0x04, corner)
    put(0x10, joints)
    put(0x14, weights)
    if g.cloth:
        share = np.floor(g.cloth[1] * 255 + 0.5).astype(int)
        rides = share.sum(1) > 0
        share[np.arange(s), share.argmax(1)] += np.where(rides, 255 - share.sum(1), 0)
        put(0x18, np.where(rides[:, None], g.cloth[0], 0).astype("<u4"))
        put(0x1C, np.concatenate([share, np.zeros((s, 4), int), np.where(rides, 255, 0)[:, None]], 1).astype("u1"))
    put(0x08, g.uv.astype("<f2"))
    put(0x0C, np.tile(np.array([*g.steps, 255], "u1"), (s, 1)))
    used = (len(gfx) + 3) // 4
    gfx += bytes(-len(gfx) % 16)
    struct.pack_into("<I", gfx, 0x2C, 0xFFFFFFFF)
    struct.pack_into("<IIHHI", gfx, 0x50, (g.look.flags & ~ON_CLOTH) | (ON_CLOTH if g.cloth else 0), s * k * 256, s, t, k)
    gfx[0x60:0x70] = g.look.vary
    struct.pack_into("<I", gfx, 0x70, 0xBC00)
    gfx[0x90:0xA0] = g.look.profile
    struct.pack_into("<I", gfx, 0xA8, 3)

    n = len(g.bones)
    if not 1 <= n <= 255:
        raise PackError(f"a groom can't hang on {n} bones")
    names = 0x1A0
    blocks = (names + 4 * n + 15) & ~15
    level = blocks + 0x20
    page = bytearray(level + 0x10)
    at = lambda o: 0x5000_0000 | o
    roots, total = g.points[:, 0].astype("<f2").astype(float), g.counts.sum(0, dtype=np.int64)
    share = np.zeros(n)
    np.add.at(share, joints.ravel(), weights.ravel().astype(float))
    first = [g.bones[i] for i in np.argsort(-share, kind="stable")[:4]]
    first += [first[0]] * (4 - len(first))
    struct.pack_into("<QQQHBBI", page, 0, 0, 0, at(blocks), 0, 0, 0, 0)
    struct.pack_into("<QII", page, 0x10, 0, 0x0003_0000, 0x7D8F3DB3)
    struct.pack_into("<Q", page, 8, at(blocks))
    struct.pack_into("<II", page, 0x20, 0, 0x7A06 | (0x40 if g.cloth else 0))
    struct.pack_into("<3fI3fI", page, 0x30, *roots.min(0), 0, *roots.max(0), 0)
    struct.pack_into("<8I", page, 0x50, *[0x7F7FFFFF] * 4, *[0xFF7FFFFF] * 4)
    struct.pack_into("<Q", page, 0x70, at(0x140))
    struct.pack_into("<IIQIIQ", page, 0x98, n, n, at(names), 1, 1, at(level))
    struct.pack_into("<4IIIII", page, 0xB8, *first, g.look.context, g.look.lod, int(total[0]), int(total[1]))
    struct.pack_into("<HHII", page, 0xDC, t, s, 0, 0x0003_0000)
    page[0xE8:0x110] = g.look.style
    page[0x110:0x120] = g.look.taper
    page[0x120:0x12F] = g.look.tail
    page[0x12F] = k
    struct.pack_into("<IIQQQQ", page, 0x148, used, 0x0008_0004, 0x1380, 0x6000_0000, 0, at(0x180))
    struct.pack_into("<II", page, 0x190, 0xFFFF0214, 0xFFFFFFFF)
    struct.pack_into(f"<{n}I", page, names, *g.bones)
    struct.pack_into("<QHH", page, blocks + 8, 0, 0, 0)
    struct.pack_into("<I", page, blocks + 8, 0x0101)
    struct.pack_into("<HHII", page, level, t, s, int(total[0]), int(total[1]))
    return bytes(page), bytes(gfx)


def read(page: bytes, gfx: bytes) -> Groom:
    """A groom without simulation or styles of its own."""
    u = lambda f, o, b=gfx: struct.unpack_from("<" + f, b, o)
    if page[0x1A] != 3 or u("I", 0x1C, page)[0] != 0x7D8F3DB3:
        raise PackError("this is no groom")
    s, t = u("HH", 0x58)
    k, a, b = u("I", 0x5C)[0], u("8I", 0), u("8I", 0x30)
    arr = lambda o, f, *shape: np.frombuffer(gfx, f, int(np.prod(shape)), o).reshape(shape)
    n, names = u("I", 0x98, page)[0], u("Q", 0xA0, page)[0] & 0x0FFF_FFFF
    pts, corner = arr(b[5], "<f2", s, k, 4).astype(float), arr(a[0], "u1", s, 4)
    look = Look(u("I", 0x50)[0] & ~ON_CLOTH, gfx[0x60:0x70], gfx[0x90:0xA0], page[0xE8:0x110], page[0x110:0x120], page[0x120:0x12F], *u("II", 0xC8, page))
    cloth = (arr(a[6], "<u4", s, 3).astype(np.int64), arr(a[7], "u1", s, 8)[:, :3] / 255) if a[6] else None
    return Groom(pts[..., :3], arr(b[4], "<u2", t, 3).astype(np.int64), arr(a[2], "<f2", s, 2).astype(float), list(u(f"{n}I", names, page)),
                 arr(a[4], "u1", s, 8).astype(np.int64), arr(a[5], "u1", s, 8).astype(float), arr(b[6], "u1", t, 4), cloth, tuple(int(x) for x in corner[0, :2]),
                 corner[:, 2], tuple(int(x) for x in arr(a[3], "u1", s, 4)[0, :3]), look, arr(b[0], "<f2", s).astype(float), pts[..., 3], arr(a[5], "u1", s, 8))


# ------------------------------------------------------------------ fur on a surface
# The game's largest grooms have about 1400 guides, 2500 triangles and 250 000 strands: stay within that.
MOST_TRIANGLES, MOST_STRANDS = 2400, 240_000


@dataclass
class Fur:
    length: float = 0.02                # metres, where the paint is 1
    density: float = 100                # strands per square centimetre
    lay: float = 0.1                    # 0 stands up, 1 lies down along the surface
    mess: float = 0.4                   # 0 combed, 1 every which way
    seed: int = 1


def _split(pos: np.ndarray, tri: np.ndarray, longest: float) -> tuple[np.ndarray, np.ndarray]:
    """Halves every edge longer than that until none is left. `pos` may have more columns than x y z."""
    for _ in range(12):
        edge = np.sort(np.stack([tri, np.roll(tri, -1, 1)], 2).reshape(-1, 2), 1)
        pair, of = np.unique(edge, axis=0, return_inverse=True)
        cut = np.linalg.norm(pos[pair[:, 0], :3] - pos[pair[:, 1], :3], axis=1) > longest
        if not cut.any():
            break
        new = np.full(len(pair), -1)
        new[cut] = len(pos) + np.arange(cut.sum())
        pos = np.concatenate([pos, (pos[pair[cut, 0]] + pos[pair[cut, 1]]) / 2])
        out = []
        for (a, b, c), (x, y, z) in zip(tri.tolist(), new[of.reshape(-1, 3)].tolist()):     # x between a and b, y b c, z c a
            n = (x >= 0) + (y >= 0) + (z >= 0)
            if n == 0:
                out.append((a, b, c))
            elif n == 3:
                out += [(a, x, z), (x, b, y), (z, y, c), (x, y, z)]
            else:
                while x < 0 or n == 2 and z >= 0:           # turn it so that x is cut, and y if two are
                    a, b, c, x, y, z = b, c, a, y, z, x
                out += [(a, x, c), (x, b, c)] if n == 1 else [(x, b, y), (a, x, y), (a, y, c)]
        tri = np.array(out)
    return pos, tri


def _thin(pos: np.ndarray, nrm: np.ndarray, tri: np.ndarray, cell: float) -> tuple[np.ndarray, np.ndarray]:
    """Joins vertices nearer than about `cell` that face the same way; returns (kept vertices, triangles of them)."""
    key = np.concatenate([np.floor(pos / cell), nrm > 0.3, nrm < -0.3], 1).astype(np.int64)
    _, of = np.unique(key, axis=0, return_inverse=True)
    of = of.reshape(-1)
    count = np.bincount(of)
    middle = np.stack([np.bincount(of, pos[:, i]) for i in range(3)], 1) / count[:, None]
    off = ((pos - middle[of]) ** 2).sum(1)
    order = np.lexsort((off, of))
    keep = order[np.concatenate([[0], np.cumsum(count)[:-1]])]
    t = of[tri]
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
    _, first = np.unique(np.sort(t, 1), axis=0, return_index=True)
    return keep, t[np.sort(first)]


def plant(pos: np.ndarray, tri: np.ndarray, paint: np.ndarray, uv: np.ndarray, joints: np.ndarray, weights: np.ndarray, bones: list[int], fur: Fur,
          ride=None, triangles: int = MOST_TRIANGLES) -> tuple[Groom, dict]:
    """Fur on the painted part of a surface: (groom, what became of it).

    `paint` (n,) says how long it is there, 0..1. `ride(points)` gives (particles, shares) of the places that are
    simulated cloth, without shares for the rest. Triangles are counter-clockwise from outside."""
    unit = lambda a: a / np.maximum(np.linalg.norm(a, axis=-1, keepdims=True), 1e-12)
    _, first, of = np.unique(np.round(pos * 2e4), axis=0, return_index=True, return_inverse=True)       # one vertex per place
    of = of.reshape(-1)
    pos, paint, uv = pos[first], paint[first], uv[first]
    table = np.zeros((len(first), len(bones)))
    for k in range(joints.shape[1]):
        np.add.at(table, (np.arange(len(first)), joints[first, k]), weights[first, k])
    tri = of[tri]
    tri = tri[(paint[tri] > 0.02).all(1)]
    if not len(tri):
        raise PackError("no face is painted as fur: all corners of a face must be")
    fn = np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]])
    area = float(np.linalg.norm(fn, axis=1).sum()) / 2 * 1e4
    if area < 0.05:
        raise PackError("the painted part is too small for fur")
    nrm = np.zeros_like(pos)
    for i in range(3):
        np.add.at(nrm, tri[:, i], fn)
    density = min(fur.density, MOST_STRANDS / area / 1.5)       # half as many again go into clumps
    # The fewer triangles, the lighter; but a triangle grows 255 strands at most, and must follow the shape.
    size = max(min(150 / density, 1.0), 1.6 * area / triangles)
    have = np.concatenate([pos, unit(nrm), paint[:, None], uv, table], 1)
    side = (size / 0.433) ** 0.5 / 100
    for _ in range(8):
        cut, t = _split(have, tri, 1.5 * side)
        keep, t = _thin(cut[:, :3], unit(cut[:, 3:6]), t, 0.75 * side)
        if len(t) <= triangles:
            break
        side *= 1.15
    used, t = np.unique(t, return_inverse=True)
    t, v = t.reshape(-1, 3), cut[keep][used]
    p, n, long, table = v[:, :3], unit(v[:, 3:6]), v[:, 6], v[:, 9:]
    fn = np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])
    out = (fn * n[t].sum(1)).sum(1) > 0
    t[out] = t[out][:, ::-1]                                    # they face away from the strands
    cm2 = np.linalg.norm(fn, axis=1) / 2 * 1e4
    fine = cm2 > 1e-4
    used, t = np.unique(t[fine], return_inverse=True)
    t, cm2, p, n, long, table, uv = t.reshape(-1, 3), cm2[fine], p[used], n[used], long[used], table[used], v[used, 7:9]
    if not 3 <= len(p):
        raise PackError("the painted part is too small for fur")

    rng, s = np.random.default_rng(fur.seed), len(p)
    k = 4 if fur.length <= 0.05 else 8
    down = np.array([0, 0, -1.0])
    along = unit(down - n * (n @ down)[:, None])
    way = unit(n * (1 - 0.85 * fur.lay) + along * fur.lay + 0.75 * fur.mess * rng.normal(size=(s, 3)) * 0.6)
    way = unit(way + n * np.maximum(0.12 - (way * n).sum(1), 0)[:, None])       # never into the surface
    step = fur.length * long * rng.uniform(1 - 0.35 * fur.mess, 1 + 0.2 * fur.mess, s) / (k - 1)
    points = np.empty((s, k, 3))
    points[:, 0] = p
    for i in range(1, k):
        points[:, i] = points[:, i - 1] + way * np.maximum(step, 2e-4)[:, None]
        way = unit(way + (0.35 * fur.mess * rng.normal(size=(s, 3)) * 0.6 + down * (0.05 + 0.1 * fur.lay)) * 4 / k)
        way = unit(way + n * np.maximum(0.08 - (way * n).sum(1), 0)[:, None])
    grown = np.clip(np.floor(cm2 * density + rng.random(len(t))), 1, 255)
    clumps = np.clip(np.round(grown * 0.16), 1, 85)
    counts = np.stack([grown, clumps * 3, clumps, np.full(len(t), 2)], 1).astype("u1")
    j = np.argsort(-table, axis=1, kind="stable")[:, :MOST_BONES]
    w = np.take_along_axis(table, j, 1)
    if (w.sum(1) <= 0).any():
        raise PackError("a place with fur has no bone")
    names = np.unique(j[w > 0])
    number = np.zeros(len(bones), int)
    number[names] = np.arange(len(names))
    cloth = ride(p) if ride else None
    if cloth is not None and not (cloth[1].sum(1) > 0).any():
        cloth = None
    g = Groom(points, t, uv, [bones[i] for i in names], np.where(w > 0, number[j], 0), w, counts, cloth)
    about = {"guides": s, "triangles": len(t), "cm2": area, "strands": int(counts[:, :2].sum()), "density": density,
             "on cloth": 0 if cloth is None else int((cloth[1].sum(1) > 0).sum())}
    return g, about


def shares(pos: np.ndarray, tri: np.ndarray, paint: np.ndarray, density: float, most: int) -> list[np.ndarray]:
    """Cuts a large painted surface into slabs, each for a groom of its own: triangles of each."""
    tri = tri[(paint[tri] > 0.02).all(1)]
    if not len(tri):
        return [tri]
    size = np.linalg.norm(np.cross(pos[tri[:, 1]] - pos[tri[:, 0]], pos[tri[:, 2]] - pos[tri[:, 0]]), axis=1) / 2 * 1e4
    n = int(np.clip(np.ceil(size.sum() * density * 1.5 / MOST_STRANDS), 1, most))
    middle = pos[tri].mean(1)
    order = np.argsort(middle[:, np.ptp(middle, 0).argmax()], kind="stable")
    slab = np.minimum((np.cumsum(size[order]) / size.sum() * n).astype(int), n - 1)
    return [tri[order[slab == k]] for k in range(n) if (slab == k).any()]


def sample(g: Groom, most: int, seed: int = 1) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Some of the strands the game would grow: (points (m,K,3), guides (m,3), their shares)."""
    rng, c = np.random.default_rng(seed), g.counts[:, 0].astype(float)
    of = rng.choice(len(c), min(most, int(c.sum())), p=c / c.sum())
    share = rng.dirichlet((1, 1, 1), len(of))
    return (g.points[g.tri[of]] * share[:, :, None, None]).sum(1), g.tri[of], share
