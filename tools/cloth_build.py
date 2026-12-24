#!/usr/bin/env python3
"""cloth_build -- cloth that the game simulates, for our own garments.

The simulation itself (particles, springs, what they are pinned to) is a resource of its own. A garment
uses it in two ways, and both are made here:

  * every vertex names three particles, their shares, and how much of the simulation it takes (0 is
    hard). A garment may be cloth in one part and hard in another. drawable_build writes this.
  * a "secondary motion asset map" (resource type 0x6E) says which cloths a model has. The game searches
    all loaded maps by the model's id. A pack brings a map with rows for its own models only.

A cloth is one of the game's, named by its file id (nothing of it is copied into a pack), or our own: `Net` and
`build_cloth` make one from nothing but places, bones and how far each particle may go.
Spec: notes/research/clothing-native-pack.md, section 15.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

from drawable_build import Cloth, Page
from rpf9_pack import PackError

MAP_TYPE = 0x6E
MAP_VERSION = 0x6A                      # what the game's store of maps asks for
MOST_CLOTHS = 4
GROUP, ROW = 16, 32                     # hash map: 16 control bytes, then 16 rows of 32 bytes
MARK = 0xB2


# ------------------------------------------------------------------ the game's cloth and garments
def check_pointers(raw: bytes) -> int:
    """Goes through a cloth as the game's loader does and looks at every word it takes for a pointer; one that isn't
    stops the game when the cloth is loaded. Gives their number."""
    if len(raw) < HEAD or raw[0x1A] != 2:
        raise PackError("this is no cloth")
    seen = 0

    def ptr(o: int) -> int:
        nonlocal seen
        v, = struct.unpack_from("<Q", raw, o)
        if v and (v >> 28 != 5 or not HEAD <= v & 0x0FFF_FFFF < len(raw)):
            raise PackError(f"the cloth is damaged: no pointer at {o:#x}")
        seen += v != 0
        return v & 0x0FFF_FFFF

    def rows(count_at: int, ptr_at: int) -> None:
        at = ptr(ptr_at)
        for i in range(struct.unpack_from("<I", raw, count_at)[0]):
            ptr(at + 24 * i + 16)

    def block(o: int) -> None:
        for k in (*range(0, 0xC0, 16), 0x138):
            ptr(o + k)

    table = ptr(8)
    if not table or table + 0x18 > len(raw):    # the loader writes the list of memory pages there
        raise PackError("the cloth has no room for the list of its pages")
    for o in (0x28, 0x2C8):
        block(o)
        for k in (0x148, 0x158, 0x168, 0x178, 0x188, 0x198, 0x1A8, 0x1C0, 0x1D0, 0x1E0, 0x1F8, 0x208, 0x218, 0x240, 0x250, 0x260, 0x280):
            ptr(o + k)
        for k in (0x188, 0x1F8):  # either a list with one bone per particle, or a map of bones and the mark "blended"; the second may be empty
            if k == 0x1F8 and not any(raw[o + k:o + k + 0x2C]):
                continue
            one, many = (struct.unpack_from("<Q", raw, o + k + i)[0] for i in (0x10, 0x20))
            if (raw[o + k + 0x2A] == 1) != bool(many) or bool(one) == bool(many):
                raise PackError("the cloth doesn't say how it hangs on the bones")
            if many:
                _find_bones(raw, *struct.unpack_from("<Q", raw, o + k), struct.unpack_from("<H", raw, o + 8)[0], *struct.unpack_from("<I", raw, o + k + 0x18), many)
        rows(o + 0x22C, o + 0x230)
        at = ptr(o + 0x270)
        for g in range(struct.unpack_from("<I", raw, o + 0x268)[0]):
            for i in range(16):
                if raw[at + 0x190 * g + i] != 0x80:
                    ptr(at + 0x190 * g + 16 + 24 * i + 16)
    block(0x588)
    for o in (0x570, 0x580, 0x6D0, 0x6E0, 0x6F0, 0x700, 0x710, 0x728, 0x748):
        ptr(o)
    rows(0x734, 0x738)
    return seen


def _find_bones(raw: bytes, rows: int, count: int, groups: int, table: int) -> None:
    """The game looks up all eight bones of every particle, also those without weight, and goes on for ever if one is missing."""
    rows, table = rows & 0x0FFF_FFFF, table & 0x0FFF_FFFF
    for bone in {b for i in range(count) for b in struct.unpack_from("<8I", raw, rows + 40 * i)}:
        for step in range(groups):
            g = table + 144 * ((bone >> 7) + step & groups - 1)
            if any(raw[g + i] == bone & 0x7F and struct.unpack_from("<I", raw, g + 16 + 8 * i)[0] == bone for i in range(GROUP)):
                break
        else:
            raise PackError(f"the cloth's list of bones lacks {bone:08x}")


def read_cloth(raw: bytes) -> tuple[np.ndarray, np.ndarray]:
    """Particles (n,3) at rest and triangles (m,3) of the detailed level; both ways to cut every quad are there."""
    u = lambda f, o: struct.unpack_from("<" + f, raw, o)
    n, at = u("H", 0x20 + 16)[0], u("Q", 0x20 + 8)[0] & 0x0FFF_FFFF
    count, quads = u("I", 0x20 + 0x240)[0], u("Q", 0x20 + 0x248)[0] & 0x0FFF_FFFF
    check_pointers(raw)
    pos = np.frombuffer(raw, "<f4", 4 * n, at).reshape(n, 4)[:, :3].astype(float)
    q = np.frombuffer(raw, "<u2", count, quads).reshape(-1, 4).astype(np.int64)
    if not n or not len(q) or q.max() >= n:
        raise PackError("this cloth of the game can't be read")
    tri = np.concatenate([q[:, k] for k in ([0, 1, 2], [0, 2, 3], [0, 1, 3], [1, 2, 3])])
    return pos, tri[(tri[:, 0] != tri[:, 1]) & (tri[:, 1] != tri[:, 2]) & (tri[:, 0] != tri[:, 2])]


def read_binding(sys_seg: bytes, gfx: bytes) -> tuple[np.ndarray, Cloth]:
    """Places of a garment's vertices (detailed level) and what they take from the simulation."""
    p = Page(sys_seg)
    model = p.ptr(p.ptr(p.ptr(p.ptr(p.ptr(0x30)) + 0x50)))
    pos, words = [], []
    for i in range(p.u("H", model + 0x10)):
        vb = p.ptr(p.ptr(p.ptr(model + 8) + 8 * i) + 8)
        layout, base = p.ptr(vb + 0x40), p.u("Q", vb + 0x18) & 0x0FFF_FFFF
        n = p.u("I", layout + 0x138) >> 10
        bias, axis = np.frombuffer(gfx, "<f4", 3, base + 0x60).astype(float), struct.unpack_from("<I", gfx, base + 0x6C)[0]
        scale = np.frombuffer(gfx, "<f4", 3, base + 0x70).astype(float)
        q = np.frombuffer(gfx, "<u8", n, base + p.u("I", layout))
        lanes = np.stack([(q >> np.uint64(8)) & np.uint64(0xFFFFFF), (q & np.uint64(255)) | ((q >> np.uint64(32)) & np.uint64(0xFFFF)) << np.uint64(8),
                          q >> np.uint64(48)], 1).astype(float) * scale + bias
        at = np.empty((n, 3))
        at[:, {0: [2, 1, 0], 1: [2, 0, 1], 2: [0, 1, 2]}[axis]] = lanes
        pos.append(at)
        wide = p.b[layout + 0xD0 + 20] == 16
        words.append(np.frombuffer(gfx, "<u4", 4 * n, base + p.u("I", layout + 80)).reshape(n, 4) if wide else np.zeros((n, 4), "<u4"))
    w = np.concatenate(words)
    bound = w[:, 3] >> 24 == MARK
    slot = np.where(bound, w[:, 3] >> 20 & 15, 0).astype(np.int64)
    share = (w[:, :3] >> 12 & 255) / 255
    hold = np.where(bound, 1 - (w[:, 3] >> 12 & 255) / 255, 0.0)
    return np.concatenate(pos), Cloth([], slot, np.where(bound[:, None], (w[:, :3] >> 20).astype(np.int64) - 1, 0), share, hold)


# ------------------------------------------------------------------ our garment on that cloth
def nearest(points: np.ndarray, tops: np.ndarray, tri: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For every point the nearest triangle: (number, shares of its corners, distance)."""
    a, e0, e1 = tops[tri[:, 0]], tops[tri[:, 1]] - tops[tri[:, 0]], tops[tri[:, 2]] - tops[tri[:, 0]]
    d00, d01, d11 = (e0 * e0).sum(1), (e0 * e1).sum(1), (e1 * e1).sum(1)
    den = np.maximum(d00 * d11 - d01 * d01, 1e-18)
    who, share, far = np.empty(len(points), np.int64), np.empty((len(points), 3)), np.empty(len(points))
    clip = lambda x: np.clip(x, 0, 1)
    for s in range(0, len(points), 2048):
        p = points[s:s + 2048, None] - a[None]
        d20, d21 = (p * e0).sum(2), (p * e1).sum(2)
        v, w = (d11 * d20 - d01 * d21) / den, (d00 * d21 - d01 * d20) / den
        out = (v < 0) | (w < 0) | (v + w > 1)
        # Outside: the nearest place on one of the three edges.
        t0, t1 = clip(d20 / np.maximum(d00, 1e-18)), clip(d21 / np.maximum(d11, 1e-18))
        t2 = clip((d21 - d20 - d01 + d00) / np.maximum(d00 - 2 * d01 + d11, 1e-18))
        zero = np.zeros_like(t0)
        vs, ws = np.stack([np.where(out, t0, v), zero, 1 - t2]), np.stack([np.where(out, zero, w), t1, t2])
        vs[1:, ~out], ws[1:, ~out] = v[~out], w[~out]
        dist = p[None] - vs[..., None] * e0 - ws[..., None] * e1
        dist = (dist * dist).sum(3)
        flat = dist.transpose(1, 0, 2).reshape(p.shape[0], -1)
        best = flat.argmin(1)
        edge, k = best // len(tri), best % len(tri)
        r = np.arange(p.shape[0])
        who[s:s + 2048], far[s:s + 2048] = k, np.sqrt(flat[r, best])
        share[s:s + 2048, 1], share[s:s + 2048, 2] = vs[edge, r, k], ws[edge, r, k]
    share[:, 0] = 1 - share[:, 1] - share[:, 2]
    return who, share, far


def bind(points: np.ndarray, hold: np.ndarray, like_pos: np.ndarray, like_slot: np.ndarray, cloths: list[tuple[int, np.ndarray, np.ndarray]]) -> tuple[Cloth, np.ndarray]:
    """Hangs points on the cloths of a garment of the game: (binding, distance of each to its cloth).

    `hold` is how much each point takes from the simulation, 0..1. Which cloth it goes to is taken from the
    nearest bound vertex of that garment. `cloths` has (file id, particles, triangles) in the garment's order."""
    if not 1 <= len(cloths) <= MOST_CLOTHS:
        raise PackError(f"a garment has 1 to {MOST_CLOTHS} cloths")
    n = len(points)
    out = Cloth([c[0] for c in cloths], np.zeros(n, np.int64), np.zeros((n, 3), np.int64), np.zeros((n, 3)), np.where(hold > 1 / 255, hold, 0.0).clip(0, 1))
    far, soft, bound = np.zeros(n), np.nonzero(out.hold > 0)[0], np.nonzero(like_slot > 0)[0]
    if not len(bound):
        raise PackError("that garment has no cloth")
    for s in range(0, len(soft), 1024):
        part = soft[s:s + 1024]
        d = ((points[part, None] - like_pos[bound][None]) ** 2).sum(2)
        out.slot[part] = like_slot[bound][d.argmin(1)]
    for k, (_, tops, tri) in enumerate(cloths, 1):
        mine = np.nonzero(out.slot == k)[0]
        if len(mine):
            t, share, d = nearest(points[mine], tops, tri)
            out.tri[mine], out.share[mine], far[mine] = tri[t], share, d
    return out, far


# ------------------------------------------------------------------ asset map
def build_map(rows: dict[int, tuple[list[int], list[int]]]) -> bytes:
    """System segment of a map: model id -> (file ids of its cloths, file ids of what else belongs to them)."""
    if not rows:
        raise PackError("an asset map needs a row")
    groups = 4                          # the fewest the game has
    where = lambda k: ((k & 0xFFFF_FFFF) >> 7) & (groups - 1)
    while True:
        full = {}
        for k in rows:
            full.setdefault(where(k), []).append(k)
        if max(map(len, full.values())) < GROUP:        # an empty place ends the search: no row is outside its group
            break
        groups *= 2
    page = bytearray(0x60 + groups * (GROUP + GROUP * ROW))
    for g in range(groups):
        at = 0x60 + g * (GROUP + GROUP * ROW)
        page[at:at + GROUP] = b"\x80" * GROUP
        for i, k in enumerate(sorted(full.get(g, []))):
            cloths, rest = rows[k]
            if not (len(cloths) < 8 and cloths + rest):       # rows with fur and no cloth are common in the game
                raise PackError("a row of an asset map has up to 7 cloths, and at least one thing")
            page += bytes(-len(page) % 16)
            record = len(page)
            page += struct.pack(f"<I{len(cloths) + len(rest)}Q", len(cloths) | len(rest) << 3, *cloths, *rest)
            page[at + i] = k & 0x7F
            struct.pack_into("<QQQQ", page, at + GROUP + ROW * i, k, 0, 0, 0x5000_0000 | record)
    page += bytes(-len(page) % 16)
    struct.pack_into("<QQIIQ", page, 0, 0, 0x5000_0000 | len(page), groups, len(rows), 0x5000_0060)
    page += struct.pack("<QII", 0, 1, 0) + bytes(16)       # how many blocks the segment has
    return bytes(page)


def find(page: bytes, key: int) -> tuple[list[int], list[int]] | None:
    """The row of a model, looked for as the game does."""
    u = lambda f, o: struct.unpack_from("<" + f, page, o)
    groups, _, table = u("IIQ", 0x10)
    g = ((key & 0xFFFF_FFFF) >> 7) & (groups - 1)
    for step in range(1, groups + 1):
        at = (table & 0x0FFF_FFFF) + g * (GROUP + GROUP * ROW)
        for i in range(GROUP):
            if page[at + i] == key & 0x7F and u("Q", at + GROUP + ROW * i)[0] == key:
                r = u("Q", at + GROUP + ROW * i + 24)[0] & 0x0FFF_FFFF
                n = u("I", r)[0]
                ids = u(f"{(n & 7) + (n >> 3)}Q", r + 4)
                return list(ids[:n & 7]), list(ids[n & 7:])
        if 0x80 in page[at:at + GROUP]:
            return None
        g = (g + step) & (groups - 1)
    return None


def read_map(page: bytes) -> dict[int, tuple[list[int], list[int]]]:
    groups, count, table = struct.unpack_from("<IIQ", page, 0x10)
    out = {}
    for g in range(groups):
        at = (table & 0x0FFF_FFFF) + g * (GROUP + GROUP * ROW)
        for i in range(GROUP):
            if page[at + i] < 0x80:
                k = struct.unpack_from("<Q", page, at + GROUP + ROW * i)[0]
                out[k] = find(page, k)
    if len(out) != count or None in out.values():
        raise PackError("this asset map can't be read")
    return out


# ------------------------------------------------------------------ a cloth of our own
LODS = (0x20, 0x2C0)                    # where the two levels begin
SLACK = 1.05                            # a tether is this much longer than the way along the net
PIN = 0xE4DF46D5                        # channel "default": how far a particle may go from where the bones have it


def _level(b: bytes, at: int) -> dict:
    """Places in the file of what `reshape` changes."""
    u = lambda f, o: struct.unpack_from("<" + f, b, at + o)
    p = lambda o: u("Q", o)[0] & 0x0FFF_FFFF
    channels = {struct.unpack_from("<I", b, p(0x238) + 24 * i)[0]: struct.unpack_from("<Q", b, p(0x238) + 24 * i + 16)[0] & 0x0FFF_FFFF
                for i in range(u("I", 0x230)[0])}
    return {"n": u("H", 0x10)[0], "particles": p(8), "edges": (u("H", 0x20)[0], p(0x18)), "skin": p(0x200),
            "quads": np.frombuffer(b, "<u2", u("I", 0x240)[0], p(0x248)).reshape(-1, 4).astype(np.int64), "soa": p(0x268), "channels": channels,
            "near": np.stack([np.frombuffer(b, "<u2", u("H", 0x10)[0], p(o)) for o in (0x150, 0x160, 0x170, 0x180)]).astype(np.int64), "ties": p(0x140)}


def _frames(pos: np.ndarray, near: np.ndarray) -> np.ndarray:
    """(n,3,3): rows are the axes of every particle's frame, as the game has them: from its neighbours along the
    two ways of the net, evenly turned until they are square to each other; the third is across the cloth."""
    unit = lambda a: a / np.linalg.norm(a, axis=1, keepdims=True)
    x, y = unit(pos[near[1]] - pos[near[0]]), unit(pos[near[3]] - pos[near[2]])
    s, d = unit(x + y), unit(x - y)
    return np.stack([(s + d) / 2 ** 0.5, (s - d) / 2 ** 0.5, unit(np.cross(x, y))], 1)


def _quat(m: np.ndarray) -> np.ndarray:
    """x y z w of rotation matrices."""
    out = np.empty((len(m), 4))
    for i, r in enumerate(m):
        k = np.array([[r[0, 0] - r[1, 1] - r[2, 2], 0, 0, 0], [r[0, 1] + r[1, 0], r[1, 1] - r[0, 0] - r[2, 2], 0, 0],
                      [r[0, 2] + r[2, 0], r[1, 2] + r[2, 1], r[2, 2] - r[0, 0] - r[1, 1], 0],
                      [r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1], r.trace()]]) / 3
        out[i] = np.linalg.eigh(k)[1][:, -1]
    return out


def _tethers(pos: np.ndarray, edges: list[tuple[int, int]], pins: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For every particle the fixed one it is nearest to along the net, and how far that is."""
    far, to = np.where(pins, 0.0, np.inf), np.arange(len(pos))
    long = [float(np.linalg.norm(pos[a] - pos[b])) for a, b in edges]
    for _ in range(len(pos)):
        for (a, b), r in zip(edges, long):
            for p, q in ((a, b), (b, a)):
                if far[p] + r < far[q] - 1e-9:
                    far[q], to[q] = far[p] + r, to[p]
    if not np.isfinite(far).all():
        raise PackError("a part of this cloth isn't tied to anything fixed")
    return to, far


def _areas(pos: np.ndarray, quads: np.ndarray) -> np.ndarray:
    """What every particle has of the cloth: a quarter of each quad around it."""
    out = np.zeros(len(pos))
    for q in quads:
        a, b, c, d = pos[q]
        out[q] += (np.linalg.norm(np.cross(b - a, c - a)) + np.linalg.norm(np.cross(c - a, d - a))) / 8
    return out


def _limit(reach: float) -> int:
    """How far a particle may go from where the bones have it, as in its record of ties: 1/4096 m."""
    return min(max(round(float(reach) * 4096), 0), 0xFFFE)


def reshape(raw: bytes, name_id: int, places: list[np.ndarray], reach: list[np.ndarray], bone: int, density: float | None = None) -> bytes:
    """A cloth with the net of the given one (which particle is tied to which) and everything else ours.

    `places` are the particles of both levels, `reach` how far each may go from where the bone has it, metres;
    0: it is fixed. All hang on `bone`."""
    b = bytearray(raw)
    most = max(float(r.max()) for r in reach)
    for at, pos, far in zip(LODS, places, reach):
        v = _level(raw, at)
        n, pos = v["n"], np.asarray(pos, float)
        if pos.shape != (n, 3) or far.shape != (n,):
            raise PackError(f"this net has {n} particles, not {len(pos)}")
        wide = (n + 7) & ~7
        old = np.frombuffer(raw, "<f4", 9 * wide, v["soa"]).reshape(9, wide)[:, :n].astype(float)
        area = _areas(pos, v["quads"])
        kg = density or float(np.median(1 / (old[7] * old[8])))
        inv = 1 / (kg * area)
        quat = _quat(_frames(pos, v["near"]))
        soa = np.frombuffer(raw, "<f4", 9 * wide, v["soa"]).reshape(9, wide).copy()
        soa[:, :n] = np.concatenate([pos.T, quat.T, inv[None], area[None]])
        b[v["soa"]:v["soa"] + soa.nbytes] = soa.tobytes()
        b[v["particles"]:v["particles"] + 16 * n] = np.concatenate([pos, inv[:, None]], 1).astype("<f4").tobytes()
        m, edges = v["edges"]
        rests, pairs = [], []
        for i in range(m):
            x, y, _, _, on = struct.unpack_from("<HHffI", b, edges + 16 * i)
            if x != y:
                r = float(np.linalg.norm(pos[x] - pos[y]))
                struct.pack_into("<f", b, edges + 16 * i + 4, r)
                if on:
                    pairs.append((x, y))
                    rests.append(r)
        for i in range(n):
            struct.pack_into("<8I8B", b, v["skin"] + 40 * i, bone, *[0] * 7, 255, *[0] * 7)
        # Ties: how far it may go from where the bones have it (all ones: no limit, which the game hardly ever has), a
        # second number near 1, the greatest distance to a fixed particle and which one it is, distances in 1/4096 m,
        # and a share. The neighbours after them stay.
        to, way = _tethers(pos, pairs, far <= 0)
        for i in range(n):
            tie = 0xFFFF if far[i] <= 0 else min(round(SLACK * way[i] * 4096), 0xFFFE)
            struct.pack_into("<5H", b, v["ties"] + 22 * i, _limit(far[i]), 0x7FFF, tie, int(to[i]), 0)
        for key, place in v["channels"].items():
            b[place:place + n] = np.round(far / most * 255).astype("u1").tobytes() if key == PIN else bytes(n)
        struct.pack_into("<Q", b, at + 0xF0, (name_id + at) & 0xFFFF_FFFF_FFFF_FFFF)
        struct.pack_into("<f", b, at + 0x120, float((1 / inv).sum()))
        struct.pack_into("<f", b, at + 0x12C, 1.05 * max(rests) ** 2)
        struct.pack_into("<ff", b, at + 0x290, float(np.mean(rests)), most)
    # How each level is laid on the other: three corners of a triangle there and their shares.
    for head, on, points in ((0x580, places[1], places[0]), (0x570, places[0], places[1])):
        table = struct.unpack_from("<Q", b, head)[0] & 0x0FFF_FFFF
        for i, q in enumerate(points):
            k = struct.unpack_from("<3I", b, table + 32 * i + 16)
            x, y, z = (np.asarray(on, float)[j] for j in k)
            (s1, s2), *_ = np.linalg.lstsq(np.stack([y - x, z - x], 1), q - x, rcond=None)
            s = np.clip([1 - s1 - s2, s1, s2], 0, 1)
            s /= s.sum()
            struct.pack_into("<4f", b, table + 32 * i, *s, s[0])
    return bytes(b)


# ------------------------------------------------------------------ a cloth from nothing
CLOTH_TYPE, CLOTH_VERSION = 0x58, 0x6A
SIDE = 0xFFFE0000                       # mark of an edge along the net; slanting and long ones have none
CORNERS = 0x89DDC1F5                    # name of the set with the net's corners
# How much each kind of edge gives: 1/60 s steps squared over mass, so that it doesn't depend on the size of the
# net. Sides, slanting, long (against bending). Within what the game's cloths have.
HEAD = 0x7A0                            # the root block: two levels, how one lies on the other, a third block, settings
# What every cloth of the game has after the levels, and the settings of the hat that moved well in the game.
THIRD = {0x64C: 1e-6, 0x650: 1e6, 0x654: 1.0}
SETTINGS = (0.09, 0.125, 0.3, 0.1, 0, 0.02, 0.02, 1, 0, 0, 0.5, 15, 0.11, 1, 39, 1, 1, 1, 0)   # from 0x754
GIVE = {"stiff": (3e-5, 3e-5, 3e-5), "cloth": (3e-5, 6e-5, 6e-5), "soft": (3e-5, 1e-3, 1e-2)}


@dataclass
class Net:
    """rows x cols particles, row by row; `closed`: the last column is tied to the first, as on a skirt."""
    pos: np.ndarray                     # (rows * cols, 3) game space, metres
    rows: int
    cols: int
    closed: bool
    reach: np.ndarray                   # (n,) how far each may go from where the bones have it, metres; 0: fixed
    bones: list[int]                    # joaat of names
    joints: np.ndarray                  # (n,k) indices into `bones`
    weights: np.ndarray                 # (n,k)
    give: tuple[float, float, float] = GIVE["cloth"]
    density: float = 0.3                # kg per square metre
    back: np.ndarray | None = None      # metres it may go in, against the normal of its frame, from there; None: no such stop
    quads: np.ndarray = field(init=False)
    near: np.ndarray = field(init=False)

    def __post_init__(self):
        r, c = self.rows, self.cols
        n = r * c
        if r < 2 or c < (5 if self.closed else 2):
            raise PackError("a cloth needs 2 rows and 2 columns, a closed one 5 columns")
        if n > 1024 or len(self.pos) != n or len(self.reach) != n:
            raise PackError(f"a cloth of {r} x {c} particles can't have {len(self.pos)} places")
        k = np.arange(n).reshape(r, c)
        right = np.roll(k, -1, 1)
        q = np.stack([k[:-1], right[:-1], right[1:], k[1:]], 2)
        self.quads = (q if self.closed else q[:, :-1]).reshape(-1, 4)
        left = np.roll(k, 1, 1)
        if not self.closed:
            right[:, -1], left[:, 0] = k[:, -1], k[:, 0]
        self.near = np.stack([np.concatenate([k[1:], k[-1:]]), np.concatenate([k[:1], k[:-1]]), left, right]).reshape(4, n)

    def edges(self) -> tuple[list, list, list]:
        """Sides, slanting ones, and long ones to the neighbour of the neighbour."""
        side, slant, long = {}, [], {}
        for a, b, c, d in self.quads.tolist():
            for x, y in ((a, b), (b, c), (c, d), (d, a)):
                side.setdefault((min(x, y), max(x, y)))
            slant += [(a, c), (b, d)]
        for i in range(len(self.pos)):
            for x, y in ((self.near[0, i], self.near[1, i]), (self.near[2, i], self.near[3, i])):
                if i not in (x, y) and x != y:
                    long.setdefault((min(int(x), int(y)), max(int(x), int(y))))
        return list(side), slant, list(long)


def _batches(kinds: tuple[list, list, list]) -> list[list[tuple[int, int, int]]]:
    """Edges in eights that share no particle: the game works on eight at a time."""
    out, busy = [], []
    for kind, edges in enumerate(kinds):
        for a, b in edges:
            k = next((k for k, u in enumerate(busy) if len(out[k]) < 8 and a not in u and b not in u), None)
            if k is None:
                k = len(out)
                out.append([])
                busy.append(set())
            out[k].append((a, b, kind))
            busy[k] |= {a, b}
    return out


def build_cloth(net: Net, name_id: int) -> bytes:
    """System segment of a cloth of our own. Both levels are the net itself, as in a fifth of the game's."""
    pos, n = np.asarray(net.pos, float), len(net.pos)
    if not np.isfinite(pos).all():
        raise PackError("a particle of the cloth has no place")
    wide = (n + 7) & ~7
    fixed = net.reach <= 0
    if not fixed.any() or fixed.all():
        raise PackError("a cloth needs a fixed part and a free one")
    kinds = net.edges()
    length = lambda a, b: float(np.linalg.norm(pos[a] - pos[b]))
    rests = [length(a, b) for a, b in kinds[0]]
    if min(rests) < 1e-4:
        raise PackError("two neighbours of the cloth's net are in one place")
    area = _areas(pos, net.quads)
    inv = 1 / (net.density * area)
    quat = _quat(_frames(pos, net.near))
    to, way = _tethers(pos, kinds[0], fixed)
    most = float(net.reach.max())

    page = bytearray(HEAD)
    at = lambda o: 0x5000_0000 | o

    def put(data: bytes) -> int:
        page.extend(bytes(-len(page) % 16))
        where = len(page)
        page.extend(data)
        return at(where)

    lanes = b""
    batches = _batches(kinds)
    for batch in batches:
        for a, b, kind in batch:
            lanes += struct.pack("<HHffI", a, b, length(a, b), net.give[kind] * (inv[a] + inv[b]), 0 if kind else SIDE)
        lanes += bytes(16 * (8 - len(batch)))
    soa = np.zeros((9, wide), "<f4")
    soa[:, :n] = np.concatenate([pos.T, quat.T, inv[None], area[None]])
    table = {b: i for i, b in enumerate(net.bones)}
    order = np.argsort(-net.weights, axis=1, kind="stable")[:, :8]
    joints, weights = np.take_along_axis(net.joints, order, 1), np.take_along_axis(net.weights, order, 1).astype(float)
    if (weights.sum(1) <= 0).any():
        raise PackError("a particle of the cloth hangs on no bone")
    weights = np.floor(weights / weights.sum(1, keepdims=True) * 255).astype(int)
    weights[:, 0] += 255 - weights.sum(1)
    skin = b""
    for j, w in zip(joints, weights):
        names = [net.bones[k] if x else 0 for k, x in zip(j, w)] + [0] * (8 - len(j))
        skin += struct.pack("<8I8B", *names, *w, *[0] * (8 - len(w)))
    used = sorted({net.bones[k] for k in np.unique(joints[weights > 0])}, key=table.get)
    if len(used) > 1:
        used.append(0)      # the empty places of a particle: the game looks them up too
    records = b""
    # The stop: a plane at (word / 32767.5 - 1) metres along the normal. The fifth number is 0 on the game's cloths that
    # hang free and 0.8 on most others.
    stop = np.full(n, 0x7FFF) if net.back is None else np.clip(np.round((1 - net.back) * 32767.5 - 0.5), 0, 0x7FFF).astype(int)
    hard = 0 if net.back is None else 0xCCCC
    for i in range(n):
        ring = [int(net.near[k, i]) for k in (0, 2, 1, 3) if net.near[k, i] != i]
        tie = 0xFFFF if fixed[i] else min(round(SLACK * way[i] * 4096), 0xFFFE)
        records += struct.pack("<5H2B5H", _limit(net.reach[i]), int(stop[i]), tie, int(to[i]), hard, len(ring), len(ring), *ring, *[0] * (4 - len(ring)), 0xFFFF)
    corners = [0] if net.closed else [0, net.cols - 1, n - net.cols, n - 1]
    reach = np.round(np.maximum(net.reach, 0) / most * 255).astype("u1")
    reach[~fixed] = np.maximum(reach[~fixed], 1)

    for level, o in enumerate(LODS):
        w = lambda f, k, *v: struct.pack_into("<" + f, page, o + k, *v)
        w("II", 0, *((2, 0) if level else (0xFF000100, 4)))
        w("QHH", 8, put(np.concatenate([pos, inv[:, None]], 1).astype("<f4").tobytes()), n, n)
        w("QHH", 0x18, put(lanes), 8 * len(batches), 8 * len(batches))
        w("fff", 0xCC, 1e-6, 1e6, 1.0)
        w("Q", 0xF0, (name_id + o) & 0xFFFF_FFFF_FFFF_FFFF)
        w("I", 0xFC, 8)
        w("f", 0x120, float((1 / inv).sum()))
        w("If", 0x128, 2 if level else 3, 1.05 * max(rests) ** 2)
        w("IIQII", 0x138, n, n, put(records), wide, wide)
        for k, row in enumerate(net.near):
            full = np.full(wide, row[-1], "<u2")
            full[:n] = row
            w("QII", 0x150 + 16 * k, put(full.tobytes()), *((n, n) if k == 3 else (wide, wide)))
        for k, body in ((0x190, False), (0x200, True)):
            w("Q", k, put(skin))
            if len(used) == 1:
                w("IIQ", k + 8, n, n, put(bytes(2 * n)))
                w("I", k + 0x28, 1)
            else:
                groups, rows = _bone_map(used)
                w("IIQI", k + 0x18, groups, len(used), put(rows), len(used) | 0x10000)
        one = b"".join(struct.pack("<IIIIQ", h, 0, n, n, put(data)) for h, data in ((PIN, reach.tobytes()), (0xBE8C1431, bytes(n))))
        w("IIQ", 0x230, 2, 2, put(one))
        w("IIQ", 0x240, net.quads.size, net.quads.size, put(net.quads.astype("<u2").tobytes()))
        w("IIQ", 0x260, 9 * wide, 9 * wide, put(soa.tobytes()))
        row = struct.pack("<IIIIQ", CORNERS, 0, len(corners), len(corners), put(np.array(corners, "<u2").tobytes()))
        w("IIQ", 0x270, 1, 1, put(bytes([CORNERS & 0x7F]) + b"\x80" * 15 + row + bytes(24 * 15)))
        w("ffHHI", 0x290, float(np.mean(rests)), most, *(len(k) for k in kinds))
    struct.pack_into("<I", page, 0x560, 1)
    for k, x in THIRD.items():
        struct.pack_into("<f", page, k, x)
    struct.pack_into("<HH19f", page, 0x750, 0, name_id >> 32 & 0xFFFF, *SETTINGS)
    struct.pack_into("<Q", page, 8, put(struct.pack("<QII", 0, 1, 0) + bytes(32)))
    struct.pack_into("<I", page, 0x18, 0x1902_9900)
    struct.pack_into("<I", page, 0x1C, 0x7D8F3DB3)
    page.extend(bytes(-len(page) % 16))
    return bytes(page)


def _bone_map(bones: list[int]) -> tuple[int, bytes]:
    """Bone -> its number: groups of 16 control bytes and 16 pairs, as in the asset map."""
    groups = 2
    while True:
        full = [[b for b in bones if b >> 7 & (groups - 1) == g] for g in range(groups)]
        if max(map(len, full)) < GROUP:
            break
        groups *= 2
    out = b""
    for g in full:
        out += bytes(b & 0x7F for b in g) + b"\x80" * (GROUP - len(g))
        out += b"".join(struct.pack("<II", b, bones.index(b)) for b in g) + bytes(8 * (GROUP - len(g)))
    return groups, out
