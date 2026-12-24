# SPDX-License-Identifier: GPL-3.0-or-later
"""rig_play -- runs the game's rig programs (RIG0) over an animation, to see garments move outside the game.

A garment has helper bones of its own (GM_...). No animation holds them: programs in the game's rig dictionary
work them out in every frame from the pose of the body; that is where folds at the armpit or the waist come from.
Which programs run is said by the garment's rig sets (registry tag "rigsets").

The programs' layout and the meaning of their blocks are taken from SixNG (GPL-3.0-or-later,
crates/sixng-core/src/bodyshape.rs), written anew here for numpy: every register holds all frames at once.
The blocks 0x44, 0x47 and 0x57 are read from the game's own evaluator.
"""
from __future__ import annotations

import json
import struct
import xml.etree.ElementTree as ET
import zipfile

import numpy as np

from drawable_build import joaat

# Order of the groups in a frame. Others belong to the simulation of cloth and hair, to collisions and to the solver.
GROUPS = ("deformation", "deformation[1]", "deformation[2]")


# --- quaternions (x, y, z, w), arrays (4, frames); vectors (3, frames)
def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return np.stack([aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
                     aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz])


def conj(q):
    return np.stack([-q[0], -q[1], -q[2], q[3]])


def cross(a, b):
    return np.stack([a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]])


def qrot(q, v):
    t = 2 * cross(q[:3], v)
    return v + q[3] * t + cross(q[:3], t)


def normed(v):
    n = np.sqrt((v * v).sum(0))
    return np.where(n > 0, v / np.where(n > 0, n, 1), v)


def qpow(q, w):
    a = np.arccos(np.clip(q[3], -1, 1))
    s = np.sin(a)
    small = np.abs(s) < 1e-8
    k = np.sin(a * w) / np.where(small, 1, s)
    out = np.stack([q[0] * k, q[1] * k, q[2] * k, np.cos(a * w)])
    return np.where(small, np.array([0, 0, 0, 1.0])[:, None], out)


def frame_q(x, y, z):
    """Rotation whose axes are the columns x, y, z."""
    m = np.stack([x, y, z], 1)                          # m[row, col, frame]
    t = np.stack([1 + m[0, 0] - m[1, 1] - m[2, 2], 1 - m[0, 0] + m[1, 1] - m[2, 2], 1 - m[0, 0] - m[1, 1] + m[2, 2], 1 + m[0, 0] + m[1, 1] + m[2, 2]])
    rows = [[t[0], m[1, 0] + m[0, 1], m[0, 2] + m[2, 0], m[2, 1] - m[1, 2]], [m[1, 0] + m[0, 1], t[1], m[2, 1] + m[1, 2], m[0, 2] - m[2, 0]],
            [m[0, 2] + m[2, 0], m[2, 1] + m[1, 2], t[2], m[1, 0] - m[0, 1]], [m[2, 1] - m[1, 2], m[0, 2] - m[2, 0], m[1, 0] - m[0, 1], t[3]]]
    return normed(np.array(rows)[t.argmax(0), :, np.arange(t.shape[1])].T)


def compose(parent, local):
    """The game's way: a parent's scale reaches the place and the scale of a child, never as shear."""
    (pt, pq, ps), (lt, lq, ls) = parent, local
    return pt + qrot(pq, ps * lt), qmul(pq, lq), ps * ls


def from_gltf(which: int, v):
    """A local value (0 place, 1 rotation, 2 scale) of SixNG's glTF in the game's axes: the export turns every bone's own axes."""
    return np.stack([v[0], v[2], v[1]] if which == 2 else [v[0], -v[2], v[1], *v[3:]])


def to_gltf(which: int, v):
    return np.stack([v[0], v[2], v[1]] if which == 2 else [v[0], v[2], -v[1], *v[3:]])


# The rig set of a build's body.
BODY_SETS = {"mr": "male/body/MR", "mb": "maleBodyBuilder/body/MB", "mo": "maleXXL/body/MO", "fr": "female/body/FR", "fb": "femaleBodyBuilder/body/FB", "fo": "femaleXXL/body/FO"}


def body_set(build: str) -> int:
    return joaat(f"anim/rigset/ped/human/{BODY_SETS[build[:2]]}_000_Deformation")


class Rig:
    KNOWN = {0x20, 0x21, 0x22, 0x24, 0x25, 0x40, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x4B, 0x50, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57, 0x60, 0x61, 0x62,
             0x70, 0x71, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86}

    def __init__(self, b: bytes):
        assert b[:4] == b"RIG0"
        u32 = lambda o: struct.unpack_from("<I", b, o)[0]
        at = {u32(o): o for o in struct.unpack_from(f"<{u32(0x10)}I", b, 0x14)}
        table, prog = at[0xE636C3E9], at[0xB00F0959]
        rows = lambda o: [struct.unpack_from("<BBHI", b, o + 12 + 8 * i) for i in range(u32(o + 8))]
        self.inputs = rows(at[0x2316833F])
        self.outputs = [r for r in rows(at[0x7224F987]) if r[1] == 3] if 0x7224F987 in at else []
        self.registers = u32(table + 12)
        self.prog = b[prog + 8:prog + u32(prog + 4)]
        self.blocks = []
        for i in range(u32(table + 8)):
            e = u32(table + 16 + 4 * i)
            if e >> 24 == 0xFF:
                break
            self.blocks.append((e >> 24, e & 0xFFFFFF))
        self.unknown = {t for t, _ in self.blocks} - self.KNOWN

    def run(self, bones: dict, frames: int) -> list:
        """bones: hash -> [translation (3,F), rotation (4,F), scale (3,F)]. Returns [(channel, hash, values)]."""
        r = np.zeros((self.registers + 8, frames))
        for t, kind, reg, h in self.inputs:             # float inputs (body shape, ...) stay 0
            if kind == 3 and t < 3 and h in bones:
                v = bones[h][t]
                r[reg:reg + len(v)] = v
        p = self.prog
        H = lambda o, n=1: struct.unpack_from(f"<{n}H", p, o)
        F = lambda o, n=1: np.array(struct.unpack_from(f"<{n}f", p, o))
        v3, q4 = (lambda i: r[i:i + 3].copy()), (lambda i: r[i:i + 4].copy())
        for t, o in self.blocks:
            if t in (0x20, 0x21, 0x22):
                n, d = {0x20: 1, 0x21: 3, 0x22: 4}[t], H(o)[0]
                r[d:d + n] = F(o + 2, n)[:, None]
            elif t in (0x24, 0x25):
                (a, d), n = H(o, 2), t - 0x21
                r[d:d + n] = r[a:a + n].copy()
            elif t == 0x85:
                d, n = H(o, 2)
                r[d:d + n] = F(o + 4, n)[:, None]
            elif t in (0x40, 0x44, 0x46):
                a, b, d = H(o, 3)
                r[d] = r[a] + r[b] if t == 0x40 else r[a] - r[b] if t == 0x44 else r[a] * r[b]
            elif t == 0x47:
                k, i, d = H(o, 3)          # the number comes first
                r[d:d + 3] = v3(i) * r[k].copy()
            elif t == 0x57:
                i, j, d = H(o, 3)
                r[d] = np.sqrt(((v3(j) - v3(i)) ** 2).sum(0))
            elif t == 0x42:
                a, b, k, d = H(o, 4)
                r[d] = r[a] + r[b] * r[k]
            elif t in (0x41, 0x45, 0x48, 0x4B):
                i, j, d = H(o, 3)
                a, b = v3(i), v3(j)
                r[d:d + 3] = a + b if t == 0x41 else a - b if t == 0x45 else a * b if t == 0x48 else np.where(b != 0, a / np.where(b != 0, b, 1), 0)
            elif t in (0x43, 0x55):
                i, j, k, d = H(o, 4)
                a, b = v3(i), v3(j)
                r[d:d + 3] = a + (b if t == 0x43 else b - a) * r[k].copy()
            elif t in (0x50, 0x53):
                i, j, d = H(o, 3)
                q = q4(i)
                r[d:d + 3] = qrot(conj(q) if t == 0x53 else q, v3(j))
            elif t in (0x51, 0x54):
                i, j, d = H(o, 3)
                q = q4(i)
                r[d:d + 4] = qmul(conj(q) if t == 0x54 else q, q4(j))
            elif t == 0x52:
                i, j, k, d = H(o, 4)
                b, k = q4(j), r[k].copy()
                b = np.where(b[3] < 0, -b, b)
                b = k * b
                b[3] += 1 - k
                r[d:d + 4] = qmul(q4(i), normed(b))
            elif t == 0x56:
                i, j, k, d = H(o, 4)
                r[d:d + 4] = self.mix(q4(i), q4(j), r[k].copy())
            elif t == 0x60:
                i, j, d = H(o, 3)
                v = v3(j) - v3(i)
                r[d:d + 3] = np.where((v * v).sum(0) > 1e-12, normed(v), np.array([1.0, 0, 0])[:, None])
            elif t == 0x61:
                i, j, d = H(o, 3)
                a, b = normed(v3(i)), normed(v3(j))
                c = (a * b).sum(0)
                axis = np.where(np.abs(a[0]) < 0.9, np.array([0, 0, 1.0])[:, None], np.array([0, 1.0, 0])[:, None])
                back = np.concatenate([normed(cross(a, axis)), np.zeros((1, frames))])
                r[d:d + 4] = np.where(np.abs(c + 1) < 1e-6, back, normed(np.concatenate([cross(a, b), (1 + c)[None]])))
            elif t == 0x62:
                i, j, k, d = H(o, 4)
                a = v3(i)
                x, v = normed(v3(j) - a), v3(k) - a
                y = normed(v - (x * v).sum(0) * x)
                r[d:d + 4] = frame_q(x, y, cross(x, y))
            elif t in (0x70, 0x71):
                v = v3(H(o)[0])
                for i in range(struct.unpack_from("<I", p, o + 0x12)[0]):
                    e = o + 0x16 + 0x12 * i
                    x, y, z, k = F(e + 2, 4)
                    dot = v[0] * x + v[1] * y + v[2] * z
                    if t == 0x70:
                        w = (1 - dot) * k + 1
                    else:
                        s = np.abs(2 * dot + 2)
                        w = 1 - k * np.sqrt(np.abs(2 - np.sqrt(s)))
                    r[H(e)[0]] = np.maximum(w, 0)
            elif t in (0x81, 0x82, 0x83):
                d, i = H(o, 2)
                n, size = struct.unpack_from("<I", p, o + 8)[0], t - 0x7F if t > 0x81 else 1
                if not n:
                    continue
                size = {0x81: 1, 0x82: 3, 0x83: 4}[t]
                x = r[i].copy()
                if p[o + 4] & 1:
                    x -= np.floor(x)
                knots, vals = F(o + 12, n), H(o + 12 + 4 * n, n)
                if n == 1:
                    j, s = np.zeros(frames, int), np.zeros(frames)
                else:
                    j = np.clip(np.searchsorted(knots[1:], x, side="left"), 0, n - 2)
                    s = np.clip((x - knots[j]) / np.maximum(knots[j + 1] - knots[j], 1e-10), 0, 1)
                table = np.stack([r[k:k + size] for k in vals])          # (n, size, frames)
                f = np.arange(frames)
                a, b = table[j, :, f].T, table[np.minimum(j + 1, n - 1), :, f].T
                r[d:d + size] = self.mix(a, b, s) if size == 4 else a + s * (b - a)
            elif t == 0x84:
                n = struct.unpack_from("<I", p, o)[0]
                ix = np.array(H(o + 4, 24 * n)).reshape(n, 8, 3)
                wt = F(o + 4 + 48 * n, 8 * n).reshape(n, 8)
                of = F(o + 4 + 80 * n, 24 * n).reshape(n, 3, 8)
                qq = F(o + 4 + 176 * n, 32 * n).reshape(n, 4, 8)
                ds = np.array(H(o + 4 + 304 * n, 2 * n)).reshape(n, 2)
                for i in range(n):
                    pos, acc = np.zeros((3, frames)), None
                    for k in range(8):
                        tt, q, sc = r[ix[i, k, 0]:ix[i, k, 0] + 3], r[ix[i, k, 1]:ix[i, k, 1] + 4], r[ix[i, k, 2]:ix[i, k, 2] + 3]
                        pos += wt[i, k] * (tt + qrot(q, sc * of[i, :, k, None]))
                        rk = wt[i, k] * qmul(q, np.broadcast_to(qq[i, :, k, None], (4, frames)))
                        acc = rk if acc is None else acc + np.where((acc * rk).sum(0) < 0, -1, 1) * rk
                    r[ds[i, 0]:ds[i, 0] + 3] = pos
                    l2 = (acc * acc).sum(0)
                    r[ds[i, 1]:ds[i, 1] + 4] = np.where(l2 > 1e-5, acc / np.sqrt(np.maximum(l2, 1e-20)), 0)
            elif t == 0x86:
                nt, ns, nq = H(o, 3)
                n = nt + ns + nq
                at = o + 8 + 6 * n
                for i in range(n):
                    src, wr, dst = H(o + 8 + 6 * i, 3)
                    w = r[wr].copy()
                    if i >= nt + ns:
                        delta = np.broadcast_to(F(at, 4)[:, None], (4, frames))
                        q = q4(src)
                        r[dst:dst + 4] = np.where(w != 0, qmul(q, qpow(delta, w)), q)
                        at += 16
                    else:
                        r[dst:dst + 3] = v3(src) + w * F(at, 3)[:, None]
                        at += 12
        return [(t, h, r[reg:reg + (4 if t == 1 else 3)].copy()) for t, _, reg, h in self.outputs if t < 3]

    @staticmethod
    def mix(a, b, k):
        b = np.where((a * b).sum(0) < 0, -b, b)
        return normed(a + k * (b - a))


class RigBook:
    """Programs by their path, and the rig sets: which programs run, in which group and order."""

    def __init__(self, blob, sets: dict, names: dict):
        self.blob, self.sets, self.names, self.rigs = blob, sets, names, {}

    @staticmethod
    def of_file(path: str) -> "RigBook":
        """What build_rigs wrote."""
        z = zipfile.ZipFile(path)
        there = set(z.namelist())
        table = json.loads(z.read("sets.json"))
        name = lambda p: f"{joaat(p):08x}"
        return RigBook(lambda p: z.read(name(p)) if name(p) in there else None,
                       {int(k): [tuple(e) for e in v[1]] for k, v in table.items()}, {int(k): v[0] for k, v in table.items()})

    @staticmethod
    def of_game(pages: list[bytes], sets_xml: str) -> "RigBook":
        """Rig dictionaries (system pages of the resources) and the table of rig sets (its XML)."""
        at = {}
        for page in pages:
            u32, ptr = (lambda o, p=page: struct.unpack_from("<I", p, o)[0]), (lambda o, p=page: struct.unpack_from("<Q", p, o)[0] & 0x0FFF_FFFF)
            buckets = ptr(0x48)
            for i in range(u32(0x50)):
                e = ptr(buckets + 8 * i)
                while e:
                    at.setdefault(u32(e), (page, ptr(ptr(e + 8) + 0x20)))
                    e = ptr(e + 16)

        def blob(path):
            page, o = at.get(joaat(path), (b"", 0))
            return page[o + 0x100:o + 0x100 + struct.unpack_from("<I", page, o + 4)[0]] if page[o:o + 3] == b"RIG" else None

        rows = {s.get("key"): [(e.findtext("Group"), int(e.find("Priority").get("value")), e.findtext("Rig")) for e in s.find("Entries")]
                for s in ET.parse(sets_xml).getroot().find("RigSet")}
        return RigBook(blob, {joaat(k): v for k, v in rows.items()}, {joaat(k): k for k in rows})

    def rig(self, path: str) -> Rig | None:
        h = joaat(path)
        if h not in self.rigs:
            b = self.blob(path)
            self.rigs[h] = Rig(b) if b else None
        return self.rigs[h]

    def chain(self, sets: list[int]) -> tuple[list[tuple[str, Rig]], list[str]]:
        """Programs of these sets in the order they run; and those left out (not in the dictionary, or not understood)."""
        rows = sorted({(GROUPS.index(g), p, r) for s in sets for g, p, r in self.sets.get(s, []) if g in GROUPS})
        good, left = [], []
        for _, _, path in dict.fromkeys(rows):
            rig = self.rig(path)
            if rig and not rig.unknown:
                good.append((path, rig))
            else:
                left.append(path)
        return good, left


def play(rigs: list[tuple[str, Rig]], bones: dict, frames: int) -> None:
    """Changes `bones` (hash -> [t, q, s] local, each for all frames) as the programs do, one after another."""
    for _, rig in rigs:
        for t, h, v in rig.run(bones, frames):
            if h not in bones:
                bones[h] = [np.zeros((3, frames)), np.tile(np.array([0, 0, 0, 1.0])[:, None], frames), np.ones((3, frames))]
            bones[h][t] = v
