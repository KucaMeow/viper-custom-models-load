#!/usr/bin/env python3
"""drawable_build -- mesh + textures -> drawable DICTIONARY resource (restype 4).

Every restype-4 resource in the clothing archive (24,423 of 24,423) is a drawable
dictionary, not a bare drawable. Rather than re-deriving each field, this starts
from the system page of a simple real mask (one model, one geometry, shader
ped_standard) that is read from the user's OWN install and cached locally, then
replaces name, key, bounds, mesh and textures. The cached page is game data:
never commit or ship it on its own.

Spec: notes/research/drawable-dictionary-spec.md
"""
from __future__ import annotations

import base64
import json
import os
import struct
import subprocess
from dataclasses import dataclass

import numpy as np

from rpf9_pack import PackError, asset_id
from texture_build import Texture

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_NAME = "masksnovelty_fr1_050_fc_un_full"
TEMPLATE = os.path.join(HERE, "data", "template_ped_standard.sys.bin")
SIXNG = os.path.join(HERE, "..", "external", "SixNG", "target", "release", "sixng.exe")

PED_STANDARD = 0x7574B09B
PED_STANDARD_CLOTH = 0x84AF5C61         # the same shader for vertices that follow simulated cloth ("secmo"); same slots and constants
SLOT = {"diffuse": 0xC8E8C282, "spec": 0xC6F46E79, "normal": 0x1E77BF4C, "spec2": 0x739E3D0D}
MAX_V = MAX_T = 128
# Where a vertex sits in the picture that dirt, blood and water are drawn into. Things that take none
# (jewellery, most masks) have all their vertices on this one place.
CLEAN = (1.0, 0.0)
# First byte of colour 0: how easily mud gets there. The shader starts at 32 (some) and 64 (more), so a vertex
# below 32 stays clean. By height above the hips; LOW is the middle of 469 garments of the game, DIRTY is the
# upper part of what its T-shirts and jeans have, for things that are to get dirty.
DIRTY = ((-1.0, -0.9, -0.8, -0.7, -0.5, -0.3, 0.0, 0.1, 0.2, 0.3, 0.8), (171, 162, 82, 62, 50, 50, 48, 45, 36, 34, 33))
MUD_FROM = 32
LOW = ((-1.0, -0.9, -0.8, -0.7, -0.5, -0.3, 0.0, 0.1, 0.3, 0.8), (171, 162, 82, 62, 42, 37, 35, 32, 27, 26))
UV_SCALE_MIN = 4.0
# drawable bounds are stored 1 m above vertex space in the template
BOUNDS_LIFT = np.array([0.0, 0.0, 1.0])


@dataclass
class Mesh:
    pos: np.ndarray        # (n,3) game space: Z up, front = -Y, metres
    nrm: np.ndarray        # (n,3) unit
    uv: np.ndarray         # (n,2) top-left origin
    tri: np.ndarray        # (m,3) counter-clockwise
    skin: "Skin | None" = None      # None: the whole model hangs on the head bone
    skeleton: "Skeleton | None" = None      # helper bones of the garment itself, taken from one of the game
    dirt: np.ndarray | None = None          # (n,2) unwrap for dirt and liquids, without overlaps, 0..1, top-left origin; None: takes none
    cloth: "Cloth | None" = None            # None: nothing of it is simulated


@dataclass
class Skin:
    bones: list[int]       # joaat of bone names
    joints: np.ndarray     # (n,k) indices into `bones`
    weights: np.ndarray    # (n,k) any scale


@dataclass
class Cloth:
    """What the vertices take from the game's cloth simulation; cloth_build.bind makes it."""
    ids: list[int]         # file ids of the cloths, 1 to 4
    slot: np.ndarray       # (n,) which of them a vertex follows, from 1; 0: none, the vertex is hard
    tri: np.ndarray        # (n,3) particles
    share: np.ndarray      # (n,3) their shares, adding up to 1
    hold: np.ndarray       # (n,) 0..1, how much it follows the simulation instead of the bones


@dataclass
class Skeleton:
    """The garment's own bones (GM_...), as a game garment has them: bytes with places counted from their start.
    There may be several sets (torso, upper arms, forearms ...); `heads` says where each begins.

    Programs named by the garment's rig sets move them; the bones without a parent here hang on a bone of
    the peds' common skeleton, named by its hash. Nothing in it is a pointer to the rest of the page."""
    data: bytes
    links: list[int]                # where in `data` a pointer into `data` is
    heads: list[int]

    @property
    def bones(self) -> list[dict]:
        """name, parent (number here, or None), hang (hash of the common bone), t, q (x y z w), s: local, in the game's axes."""
        u = lambda f, o: struct.unpack_from("<" + f, self.data, o)
        out = []
        for head in self.heads:
            at, first = u("I", head + 0x28)[0], len(out)
            for i in range(u("H", head + 0x6C)[0]):
                r = at + 0x50 * i
                name, up = u("I", r + 0x30)[0], u("H", r + 0x46)[0]
                out.append({"name": self.data[name:self.data.index(0, name)].decode(), "parent": None if up == 0xFFFF else first + up,
                            "hang": u("I", r + 0x2C)[0], "q": u("4f", r), "t": u("3f", r + 0x10), "s": u("3f", r + 0x20)})
        return out

    def text(self) -> str:
        return json.dumps({"heads": self.heads, "links": self.links, "data": base64.b64encode(self.data).decode()})

    @staticmethod
    def of_text(text: str) -> "Skeleton":
        d = json.loads(text)
        out = Skeleton(base64.b64decode(d["data"]), d["links"], d["heads"])
        out.check()
        return out

    def check(self) -> None:
        """The game deletes the bones when it unloads the model: their number must stand 16 bytes before each list."""
        for head in self.heads:
            at, n = struct.unpack_from("<I", self.data, head + 0x28)[0], struct.unpack_from("<H", self.data, head + 0x6C)[0]
            if at < 16 or struct.unpack_from("<Q", self.data, at - 16)[0] != n:
                raise PackError("these garment bones were saved by an older version and crash the game: take the garment's movement again")


SKELETON_HEAD = 0x80
SKELETON_PARTS = (0x20, 0x28, 0x30, 0x38, 0x40, 0x48)       # name table, bones, inverse binds, binds, parents, children


def read_skeleton(page: bytes) -> "Skeleton | None":
    """The own bones of a game garment, from the system page of its resource."""
    p = Page(page)
    d = p.ptr(p.ptr(0x30))
    more = p.u("I", d + 0x9C)
    if p.u("Q", d + 0x18) >> 28 != 5:
        if more:
            raise PackError("this garment's bones are laid out in a way that isn't known")
        return None
    heads = [p.ptr(d + 0x18)] + [p.ptr(p.ptr(d + 0xA0) + 8 * i) for i in range(more)]
    out, links = bytearray(SKELETON_HEAD * len(heads)), []

    def part(at: int, size: int) -> int:
        out.extend(bytes(-len(out) % 16))
        out.extend(p.b[at:at + size])
        return len(out) - size

    def link(at: int, to: int) -> None:
        struct.pack_into("<Q", out, at, to)
        links.append(at)

    for k, s in enumerate(heads):
        h = SKELETON_HEAD * k
        n, buckets, pairs = p.u("H", s + 0x6C), p.u("I", s + 0x18), p.u("H", s + 0x72)
        if not n or n != p.u("H", s + 0x6E) or p.u("I", s + 0x1C) != 2 * n:
            raise PackError("this garment's bones are laid out in a way that isn't known")
        out[h:h + 0x78] = p.b[s:s + 0x78]
        for o, size in zip(SKELETON_PARTS, (8 * buckets, 0x50 * n, 64 * n, 64 * n, 2 * n, 4 * pairs)):
            if p.u("Q", s + o) >> 28 == 5:
                if o == 0x28:
                    # The game deletes this list when it unloads the model, and takes the number of bones from here.
                    if p.u("Q", p.ptr(s + o) - 16) != n:
                        raise PackError("this garment's bones are laid out in a way that isn't known")
                    part(p.ptr(s + o) - 16, 16)
                link(h + o, part(p.ptr(s + o), size))
            elif p.u("Q", s + o):
                raise PackError("this garment's bones are laid out in a way that isn't known")
        bones = struct.unpack_from("<Q", out, h + 0x28)[0]
        for i in range(n):
            name = p.ptr(p.ptr(s + 0x28) + 0x50 * i + 0x30)
            link(bones + 0x50 * i + 0x30, part(name, p.b.index(0, name) + 1 - name))
    return Skeleton(bytes(out), links, [SKELETON_HEAD * k for k in range(len(heads))])


# Fabric detail layer of ped_standard, off as on the game's non-fabric items (watches, piercings,
# chains): strengths and tiling 0, fabric number 24. The template is a knitted mask and says 5x5, 20.
# For things that take dirt and liquids. The template is a mask: its maxwetness is 0, and the shader never makes
# a thing wetter than that (the game's layered fabrics have no such limit). dirtuvscale is how often the mud
# picture repeats over the texture; the template's (0.1, 2) smears it.
TAKES_DIRT = {0xDB203D02: (1.0,), 0xDC50E20B: (2.0, 2.0)}
DETAIL_OFF = {0x6022028B: (0.0, 0.0, 0.0, 0.0), 0x24FFD0A6: (24.0,), 0x8FA99D25: (24.0,)}


def joaat(s: str) -> int:
    h = 0
    for ch in s.lower().encode():
        h = (h + ch) & 0xFFFFFFFF
        h = (h + (h << 10)) & 0xFFFFFFFF
        h ^= h >> 6
    h = (h + (h << 3)) & 0xFFFFFFFF
    h ^= h >> 11
    return (h + (h << 15)) & 0xFFFFFFFF


def load_template() -> bytes:
    """System page of the template mask; extracted once from the local install."""
    if not os.path.exists(TEMPLATE):
        game = os.environ.get("SIXNG_GAME")
        if not game:
            raise PackError("template missing: set SIXNG_GAME to your game folder once to extract it")
        work = os.path.join(HERE, "_work", "template_extract")
        base = [SIXNG]
        common = ["--game", game, "--work", work, "--quiet"]
        subprocess.run(base + ["index", "packs.rpf"] + common, check=True, capture_output=True)
        subprocess.run(base + ["extract", "packs.rpf", "--name", f"^{TEMPLATE_NAME}$", "--raw", "--out", work] + common,
                       check=True, capture_output=True)
        idx = json.load(open(os.path.join(work, "index", "packs.json"), encoding="utf-8"))
        e = next(e for e in idx["entries"] if e.get("name") == TEMPLATE_NAME)
        raw = next(os.path.join(d, f) for d, _, fs in os.walk(os.path.join(work, "raw")) for f in fs if f.endswith(".rsc"))
        open(TEMPLATE, "wb").write(open(raw, "rb").read()[:e["streams"][0][2]])
    s = open(TEMPLATE, "rb").read()
    return s


# ------------------------------------------------------------------ mesh streams
def _duff_basis(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    s = np.where(n[:, 2] >= 0, 1.0, -1.0)
    a = -1.0 / (s + n[:, 2])
    b = n[:, 0] * n[:, 1] * a
    t = np.stack([1 + s * n[:, 0] ** 2 * a, s * b, -s * n[:, 0]], 1)
    return t, np.cross(n, t)


def tangents(m: Mesh) -> np.ndarray:
    f = m.tri
    e1, e2 = m.pos[f[:, 1]] - m.pos[f[:, 0]], m.pos[f[:, 2]] - m.pos[f[:, 0]]
    d1, d2 = m.uv[f[:, 1]] - m.uv[f[:, 0]], m.uv[f[:, 2]] - m.uv[f[:, 0]]
    det = d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1]
    tf = (e1 * d2[:, 1:2] - e2 * d1[:, 1:2]) * np.sign(det)[:, None]
    t = np.zeros_like(m.pos)
    for k in range(3):
        np.add.at(t, f[:, k], tf)
    t -= (t * m.nrm).sum(1, keepdims=True) * m.nrm
    ln = np.linalg.norm(t, axis=1, keepdims=True)
    return np.where(ln > 1e-12, t / np.maximum(ln, 1e-12), _duff_basis(m.nrm)[0])


def pack_normals(m: Mesh) -> np.ndarray:
    """octahedral xy in bits 0-19, tangent angle in the Duff basis in 20-29, bit 31 = valid."""
    n = m.nrm
    p = n[:, :2] / np.abs(n).sum(1, keepdims=True)
    fold = (1 - np.abs(p[:, ::-1])) * np.where(p >= 0, 1.0, -1.0)
    p = np.where(n[:, 2:3] < 0, fold, p)
    xy = np.clip(np.round((p + 1) * 511.5), 0, 1023).astype(np.uint32)
    a, b = _duff_basis(n)
    t = tangents(m)
    turn = (-np.arctan2((t * b).sum(1), (t * a).sum(1)) / (2 * np.pi)) % 1.0
    ang = np.round(turn * 1023).astype(np.uint32)
    return xy[:, 0] | xy[:, 1] << 10 | ang << 20 | np.uint32(1 << 31)


MAX_BONES = 255


def encode_skin(s: Skin) -> tuple[list[int], np.ndarray, np.ndarray]:
    """Bone palette, joints and weights as the game has them (checked on 30 garments).

    The palette is ascending and has only bones in use; a vertex has up to 8 of them, the
    heaviest first, in bytes that add up to 255; unused places are 0."""
    n = len(s.weights)
    w = np.zeros((n, len(s.bones)))
    np.add.at(w, (np.arange(n)[:, None], s.joints), np.maximum(s.weights, 0.0))
    if (w.sum(1) <= 0).any():
        raise PackError(f"{int((w.sum(1) <= 0).sum())} vertices have no bone: give the whole model weights")
    order = np.argsort(-w, axis=1, kind="stable")[:, :8]
    top = np.take_along_axis(w, order, 1)
    if top.shape[1] < 8:
        order, top = (np.pad(a, ((0, 0), (0, 8 - a.shape[1]))) for a in (order, top))
    share = top / top.sum(1, keepdims=True) * 255
    b = np.floor(share).astype(int)
    rest = 255 - b.sum(1)                       # hand the lost units to the largest remainders
    rank = np.argsort(np.argsort(-(share - b), axis=1, kind="stable"), axis=1)
    b += rank < rest[:, None]
    again = np.argsort(-b, axis=1, kind="stable")
    b, order = np.take_along_axis(b, again, 1), np.take_along_axis(order, again, 1)
    used = sorted({int(s.bones[i]) for i in np.unique(order[b > 0])})
    if len(used) > MAX_BONES:
        raise PackError(f"the model moves with {len(used)} bones, {MAX_BONES} is the most")
    place = {h: i for i, h in enumerate(used)}
    to = np.array([place.get(int(h), 0) for h in s.bones])
    return used, np.where(b > 0, to[order], 0).astype(np.uint8), b.astype(np.uint8)


def encode_cloth(c: Cloth, joints: np.ndarray) -> np.ndarray:
    """(n,4) words in place of the first four joints. Each: joint | share << 12 | particle + 1 << 20; the last:
    joint | (255 - hold) << 12 | cloth << 20 | 0xB2 << 24. A hard vertex has just the joints."""
    if c.slot.min() < 0 or c.slot.max() > 4 or c.tri.min() < 0 or c.tri.max() >= 0xFFF:
        raise PackError("this cloth has too many parts or particles")
    part = np.clip(c.share, 0, None)
    part = part / np.maximum(part.sum(1, keepdims=True), 1e-9) * 255
    b = np.floor(part).astype(np.int64)
    rank = np.argsort(np.argsort(-(part - b), axis=1, kind="stable"), axis=1)
    b += rank < (255 - b.sum(1))[:, None]
    hold = np.round(np.clip(c.hold, 0, 1) * 255).astype(np.int64)
    soft = (c.slot > 0) & (hold > 0)
    extra = np.concatenate([b << 12 | (c.tri + 1) << 20, ((255 - hold) << 12 | c.slot << 20 | 0xB2 << 24)[:, None]], 1)
    return (joints[:, :4].astype(np.int64) | np.where(soft[:, None], extra, 0)).astype("<u4")


def encode_vertices(m: Mesh) -> tuple[bytes, dict[int, int], list[int] | None]:
    """Vertex blob with the template's 12 streams. Returns (blob, {semantic: offset}, bone palette)."""
    n = len(m.pos)
    lo, hi = m.pos.min(0), m.pos.max(0)
    rng = np.where(hi > lo, hi - lo, 1.0)
    axis = int(np.argmin(hi - lo))                     # smallest range -> 16-bit lane
    lanes = {0: [2, 1, 0], 1: [2, 0, 1], 2: [0, 1, 2]}[axis]
    bias = lo[lanes]
    maxv = np.array([(1 << 24) - 1, (1 << 24) - 1, (1 << 16) - 1], np.float64)
    scale = rng[lanes] / maxv
    q = np.clip(np.round((m.pos[:, lanes] - bias) / scale), 0, maxv).astype(np.uint64)
    pos = q[:, 0] << np.uint64(8) | (q[:, 1] & np.uint64(255)) | (q[:, 1] >> np.uint64(8)) << np.uint64(32) | q[:, 2] << np.uint64(48)
    uvs = max(UV_SCALE_MIN, float(np.ceil(np.abs(m.uv).max())))
    uv = np.round(m.uv / uvs * 32767).astype("<i2").tobytes()
    dirt = np.tile(CLEAN, (n, 1)) if m.dirt is None else m.dirt
    if dirt.shape != (n, 2) or dirt.min() < -0.01 or dirt.max() > 1.01:
        raise PackError("the unwrap for dirt must be within 0..1")
    colour = np.tile(np.array([0, 0x1C, 0x1A, 0xFF], np.uint8), (n, 1))         # the template's middle, but for the first
    colour[:, 0] = mud(m.pos[:, 2], dirt, m.dirt is not None)
    const = lambda b4: b4 * n
    palette, j = None, np.zeros((n, 8), np.uint8)
    w8 = [const(b"\xff\0\0\0"), const(b"\0\0\0\0")]
    if m.skin:
        palette, j, w = encode_skin(m.skin)
        w8 = [w[:, :4].tobytes(), w[:, 4:].tobytes()]
    # A garment with cloth has 16 bytes for each four joints, others 4.
    if m.cloth:
        joint, j8 = 0x8C, [encode_cloth(m.cloth, j).tobytes(), j[:, 4:].astype("<u4").tobytes()]
    else:
        joint, j8 = 0x25, [j[:, :4].tobytes(), j[:, 4:].tobytes()]
    # (blob slot, kind, semantic, data) in the template's file order
    streams = [
        (2, 0x21, 4, pack_normals(m).astype("<u4").tobytes()),
        (6, 0x26, 16, w8[0]),                         # weights; without a skin all on joint 0,
        (7, 0x26, 17, w8[1]),
        (8, joint, 20, j8[0]),                        # joints: the template's palette[0] is the head bone
        (9, joint, 21, j8[1]),
        (1, 0x26, 24, colour.tobytes()),
        (12, 0x26, 25, const(b"\0\0\0\0")),
        (13, 0x26, 26, const(b"\0\0\0\0")),
        (3, 0x28, 28, uv),
        (4, 0x28, 29, uv),
        (15, 0x28, 31, np.round(dirt / uvs * 32767).astype("<i2").tobytes()),
    ]
    head = bytearray(0x80)
    struct.pack_into("<I", head, 0, 0x42 | 0x80 << 7)
    body = bytearray(pos.astype("<u8").tobytes())
    offs = {0: 0x80}
    for slot, kind, sem, data in streams:
        assert len(data) == (16 if kind == 0x8C else 4) * n
        off = 0x80 + len(body)
        struct.pack_into("<I", head, 4 * slot, off << 7 | kind)
        offs[sem] = off
        body += data
    struct.pack_into("<3fI3ff", head, 0x60, *bias, axis, *scale, uvs)
    return bytes(head + body), offs, palette


def cluster(tri: np.ndarray, nv: int) -> list[tuple[list[int], list[tuple[int, int, int]]]]:
    """Greedy adjacency meshlets: grow by the neighbour that adds the fewest vertices."""
    tris = tri.tolist()
    at: list[list[int]] = [[] for _ in range(nv)]
    for i, t in enumerate(tris):
        for v in t:
            at[v].append(i)
    used = bytearray(len(tris))
    out, seed, frontier_seed = [], 0, None
    left = len(tris)
    while left:
        if frontier_seed is None:
            while used[seed]:
                seed += 1
            cur = seed
        else:
            cur = frontier_seed
        local: dict[int, int] = {}
        done: list[tuple[int, int, int]] = []
        cand: dict[int, None] = {}
        while cur is not None:
            used[cur] = 1
            left -= 1
            cand.pop(cur, None)
            for v in tris[cur]:
                if v not in local:
                    local[v] = len(local)
                    for k in at[v]:
                        if not used[k]:
                            cand[k] = None
            done.append(tuple(local[v] for v in tris[cur]))
            cur = None
            if len(done) < MAX_T and not cand and left and len(local) + 3 <= MAX_V:
                while used[seed]:       # island finished: carry on with the next one
                    seed += 1
                cur = seed
            elif len(done) < MAX_T:
                best = 4
                for k in cand:
                    add = sum(v not in local for v in tris[k])
                    if add < best and len(local) + add <= MAX_V:
                        best, cur = add, k
                        if add == 0:
                            break
        out.append((list(local), done))
        frontier_seed = next(iter(cand), None)
    return out


def cull_sphere(p: np.ndarray) -> tuple[int, int, int]:
    """Bounding sphere of one meshlet -> (word 0 bits 16-31, word 2, word 3).

    Centre: 12 bits per axis, cell = value - 2048, position (cell + 0.5) / 16 m. Radius: half float.
    Encloses the vertices in 6,721 of 6,732 real meshlets. Word 3 bits 14-31 are a normal cone;
    zero (49% of real meshlets) = no back-face culling of the whole meshlet.
    """
    cell = np.floor((p.min(0) + p.max(0)) / 2 * 16)
    x, y, z = (int(v) for v in np.clip(cell + 2048, 0, 4095))
    centre = (np.array([x, y, z]) - 2048 + 0.5) / 16
    need = float(np.linalg.norm(p - centre, axis=1).max()) + 1e-4
    r = np.float16(need)
    if float(r) < need:
        r = np.nextafter(r, np.float16(np.inf))
    return int(r.view(np.uint16)), x | y << 12, z


def encode_indices(m: Mesh) -> tuple[bytes, int, int, int]:
    cl = cluster(m.tri, len(m.pos))
    refs = sum(len(v) for v, _ in cl)
    nt = sum(len(t) for _, t in cl)
    if len(m.pos) > 0xFFFF or refs > 0x1FFFF or nt > 0x1FFFF or len(cl) > 0x7FF:
        raise PackError(f"mesh too large for one geometry: {len(m.pos)} verts, {nt} tris, {refs} refs, {len(cl)} meshlets")
    rec, tw, rt = bytearray(), [], []
    vs = ts = 0
    for ci, (verts, tl) in enumerate(cl):
        r, w2, w3 = cull_sphere(m.pos[verts])
        w0 = (len(verts) - 1) | (len(tl) - 1) << 7 | (vs >> 16) << 14 | (ts >> 16) << 15 | r << 16
        rec += struct.pack("<IHHII", w0, vs & 0xFFFF, ts & 0xFFFF, w2, w3)
        tw += [a | b << 7 | c << 14 | ci << 21 for a, b, c in tl]
        rt += verts
        vs += len(verts)
        ts += len(tl)
    data = struct.pack("<III", len(cl) | 0x8000_0000, nt, refs) + bytes(rec)
    data += np.array(tw, "<u4").tobytes() + np.array(rt, "<u2").tobytes()
    return data + b"\0" * (-len(data) % 16), len(cl), nt, refs


# ------------------------------------------------------------------ system page
class Page:
    def __init__(self, base: bytes):
        self.b = bytearray(base)

    def u(self, fmt: str, o: int):
        return struct.unpack_from("<" + fmt, self.b, o)[0]

    def ptr(self, o: int) -> int:
        v = self.u("Q", o)
        assert v >> 28 == 5, f"no system pointer at {o:#x}: {v:#x}"
        return v & 0x0FFF_FFFF

    def put(self, fmt: str, o: int, *v) -> None:
        struct.pack_into("<" + fmt, self.b, o, *v)

    def setptr(self, o: int, target: int) -> None:
        self.put("Q", o, 0x5000_0000 | target)

    def add(self, data: bytes) -> int:
        self.b += b"\0" * (-len(self.b) % 16)
        at = len(self.b)
        self.b += data
        return at


def key_record(p: Page, name: str, at: int | None = None) -> int:
    """{u64 6, u64 joaat(name), self+5, u64 key}; pointers target the second half (+0x10).
    Overwrites the record at `at`, or adds one."""
    if at is None:
        at = p.add(b"\0" * 0x20)
    else:
        assert p.u("Q", at) == 6 and p.u("Q", at + 0x10) == 0x5000_0000 | (at + 5), "not a key record"
    p.put("QQQQ", at, 6, joaat(name), 0x5000_0000 | (at + 5), asset_id(name))
    return at + 0x10


def shader_of(page: bytes) -> int:
    p = Page(page)
    return p.u("I", p.ptr(p.ptr(p.ptr(p.ptr(p.ptr(0x30)) + 0x10) + 0x10)))


def mud(height: np.ndarray, dirt: np.ndarray, takes: bool) -> np.ndarray:
    """First byte of colour 0 (see DIRTY). `dirt` is the unwrap: what is on the one CLEAN place stays clean."""
    if not takes:
        return np.round(np.interp(height, *LOW)).astype(np.uint8)
    clean = np.abs(dirt - CLEAN).max(1) < 1e-4
    return np.where(clean, np.minimum(np.interp(height, *LOW), MUD_FROM - 6), np.interp(height, *DIRTY)).round().astype(np.uint8)


def set_constants(p: Page, shader: int, values: dict[int, tuple[float, ...]]) -> None:
    """Overwrites shader constants. Table entry {u32 name, u32 at}: count = at >> 22, dword = at >> 10 & 0xFFF."""
    tbl, block = p.ptr(shader + 0x20), p.ptr(shader + 8)
    textures, left = p.b[tbl + 1], dict(values)
    i = textures
    while left:
        h, at = p.u("I", tbl + 8 + 8 * i), p.u("I", tbl + 12 + 8 * i)
        assert i < 64, f"constants not found: {[hex(k) for k in left]}"
        if h in left:
            v = left.pop(h)
            assert at >> 22 == len(v), f"{h:08x} holds {at >> 22} numbers"
            p.put(f"{len(v)}f", block + 4 * (at >> 10 & 0xFFF), *v)
        i += 1


def build(name: str, mesh: Mesh, tex: dict[str, Texture]) -> tuple[bytes, bytes, dict]:
    """-> (sys, gfx, stats). `tex` maps slot names (see SLOT) to embedded textures."""
    p = Page(load_template())
    assert p.u("Q", 0x10) == 0 and p.u("H", 0x28) == 1, "template is not a one-member dictionary"
    d = p.ptr(p.ptr(0x30))
    grp, geoms = p.ptr(d + 0x10), None
    shader = p.ptr(p.ptr(grp + 0x10))
    lod = p.ptr(d + 0x50)
    model = p.ptr(p.ptr(lod))
    geom = p.ptr(p.ptr(model + 8))
    vb, idesc = p.ptr(geom + 8), p.ptr(geom + 0x40)
    layout, ib = p.ptr(vb + 0x40), p.ptr(idesc)
    assert p.u("I", shader) == PED_STANDARD and p.b[shader + 4:shader + 8] == b"atem"
    assert (p.u("H", grp + 0x18), p.u("H", lod + 8), p.u("H", model + 0x10)) == (1, 1, 1)

    # graphics segment: vertices, indices, then 4 KiB aligned textures
    vdata, offs, palette = encode_vertices(mesh)
    idata, ncl, nt, refs = encode_indices(mesh)
    gfx = bytearray(vdata)
    gfx += b"\0" * (-len(gfx) % 16)
    ioff = len(gfx)
    gfx += idata

    # identity
    old = p.ptr(d + 0xA8)
    end = p.b.index(0, old)
    assert p.b[old:end] == TEMPLATE_NAME.encode() + b".#dr", "unexpected template name"
    p.b[old:end] = b"\0" * (end - old)
    p.setptr(d + 0xA8, p.add(name.encode() + b".#dr\0"))
    p.put("I", p.ptr(0x20), joaat(name))

    # bounds
    lo, hi = mesh.pos.min(0), mesh.pos.max(0)
    c, half = (lo + hi) / 2 + BOUNDS_LIFT, (hi - lo) / 2
    p.put("4f", d + 0x20, *c, float(np.linalg.norm(half)))
    p.put("3f", d + 0x30, *(lo + BOUNDS_LIFT))
    p.put("3f", d + 0x40, *(hi + BOUNDS_LIFT))
    p.put("8f", p.ptr(model + 0x18), *lo, lo[0], *hi, hi[0])

    # bones: the count is also in the low byte of +0x30 (0x500 | n on every game model looked at)
    if palette:
        assert p.u("I", model + 0x30) == 0x500 | p.u("H", model + 0x14), "bone count"
        p.setptr(model + 0x28, p.add(struct.pack(f"<{len(palette)}I", *palette)))
        p.put("H", model + 0x14, len(palette))
        p.put("I", model + 0x30, 0x500 | len(palette))

    # helper bones of the garment
    if mesh.skeleton:
        k = mesh.skeleton
        k.check()
        assert p.u("Q", d + 0x18) == p.u("Q", d + 0xA0) == p.u("I", d + 0x9C) == 0, "the template has a skeleton already"
        at = p.add(k.data)
        for o in k.links:
            p.setptr(at + o, at + struct.unpack_from("<Q", k.data, o)[0])
        p.setptr(d + 0x18, at + k.heads[0])
        if len(k.heads) > 1:
            p.setptr(d + 0xA0, p.add(b"".join(struct.pack("<Q", 0x5000_0000 | (at + h)) for h in k.heads[1:])))
            p.put("I", d + 0x9C, len(k.heads) - 1)

    # mesh buffers
    n = len(mesh.pos)
    p.put("I", vb + 8, len(vdata) // 4)
    p.put("Q", vb + 0x18, 0x6000_0000)
    declared = {k for k in range(52) if p.b[layout + 0xD0 + k]}
    assert declared == set(offs), (declared, set(offs))
    for sem, off in offs.items():
        p.put("I", layout + 4 * sem, off)
    if mesh.cloth:
        p.put("I", shader, PED_STANDARD_CLOTH)
        for sem in (20, 21):
            assert (p.b[layout + 0xD0 + sem], p.b[layout + 0x104 + sem]) == (4, 0x1E), "joints of the template"
            p.b[layout + 0xD0 + sem], p.b[layout + 0x104 + sem] = 16, 3
    p.put("I", layout + 0x138, n << 10 | p.u("I", layout + 0x138) & 0x3FF)
    p.put("I", ib + 8, len(idata) // 4)
    p.put("Q", ib + 0x18, 0x6000_0000 | ioff)
    p.put("HHI", idesc + 8, ncl, nt & 0xFFFF, nt >> 16 | refs << 8)

    # textures: shader slot -> key record; the shader group's dictionary (+8) holds the pixels.
    # The engine searches that dictionary by joaat(name) for every slot except TintPaletteTex,
    # which alone uses the pointer list at +0x30 (see drawable-dictionary-spec.md section 4).
    tbl, slots = p.ptr(shader + 0x20), p.ptr(shader + 0x10)
    where = {p.u("I", tbl + 8 + 8 * i): p.u("Q", slots + 8 * i) & 0x0FFF_FFFF for i in range(p.b[tbl + 1])}
    set_constants(p, shader, DETAIL_OFF | (TAKES_DIRT if mesh.dirt is not None else {}))
    members = []
    for role, t in tex.items():
        slot = where[SLOT[role]]
        assert slot, f"slot {role} is empty in the template"
        key_record(p, t.name, p.ptr(slot + 0x30) - 0x10)
        gfx += b"\0" * (-len(gfx) % 4096)
        rec = key_record(p, t.name)
        at = p.add(b"\0" * 0x70)
        p.b[at:at + 0x70] = t.struct_bytes(at, len(gfx), rec)
        gfx += t.pixels
        members.append((joaat(t.name), at))
    if members:
        assert len(dict(members)) == len(members), "two textures share a name hash"
        order, nm = sorted(members), len(members)     # ascending keys: the engine bisects
        keys = p.add(b"".join(struct.pack("<I", k) for k, _ in order))
        vals = p.add(b"".join(struct.pack("<Q", 0x5000_0000 | a) for _, a in order))
        dic = p.add(b"\0" * 0x18 + b"\1" + b"\0" * 0x27)
        p.setptr(dic + 0x20, keys)
        p.put("HH", dic + 0x28, nm, nm)
        p.setptr(dic + 0x30, vals)
        p.put("HH", dic + 0x38, nm, nm)
        p.setptr(grp + 8, dic)
        assert p.u("Q", grp + 0x30) == 0, "template already lists tint palettes"
    p.b += b"\0" * (-len(p.b) % 16)
    if len(p.b) >= 0x10000:
        raise PackError("this garment has too many bones of its own")
    align = 0x10000 if len(gfx) > 0x10000 else 16
    gfx += b"\0" * (-len(gfx) % align)
    return bytes(p.b), bytes(gfx), {"verts": n, "tris": nt, "bones": len(palette or [0]), "meshlets": ncl, "refs": refs, "textures": len(members), "texture_structs": [a for _, a in members]}
