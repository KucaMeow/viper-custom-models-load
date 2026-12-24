#!/usr/bin/env python3
"""net_build -- lays the net of a simulated cloth over the soft part of a model, and shows how it will hang.

The game simulates a net of rows and columns, and the model follows it (cloth_build). Here the net is made from the
model: rows are lines of equal distance from where the soft part begins, columns run from there to the free end.
Two shapes: "strip" for whatever hangs from one place (tail, strap, scarf, cape), "round" for what goes round the
body (skirt, coat). Every separate soft part gets a net of its own.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass

import numpy as np

import cloth_build as cb
from rpf9_pack import PackError

SOFT = 0.02                             # paint below this is hard
MOST = 1024


@dataclass
class Laid:
    pos: np.ndarray                     # (rows * cols, 3), row by row; the first row is where it is fixed
    rows: int
    cols: int
    closed: bool
    length: float                       # metres from there to the free end
    round: bool

    def reach(self, freedom: float) -> np.ndarray:
        """How far each particle may go from where the bones have it: little near the fixed row, so that the part
        next to it keeps its shape."""
        v = np.repeat(np.arange(self.rows) / (self.rows - 1), self.cols)
        return freedom * self.length * (1.2 * v ** 1.3 if self.round else 2 * v ** 1.6)

    def normals(self) -> np.ndarray:
        near = cb.Net(self.pos, self.rows, self.cols, self.closed, np.zeros(len(self.pos)), [0], np.zeros((len(self.pos), 1), int), np.ones((len(self.pos), 1))).near
        return cb._frames(np.asarray(self.pos, float), near)[:, 2]

    def outward(self, centre: np.ndarray) -> float:
        """Turns the net so that its normals point away from `centre`; gives how well they do, 0..1."""
        way = _unit(self.pos - centre)
        good = float((self.normals() * way).sum(1).mean())
        if good < 0:
            self.pos = self.pos.reshape(self.rows, self.cols, 3)[:, ::-1].reshape(-1, 3)
        return abs(good)


def room(laid: Laid, soft: np.ndarray, pos: np.ndarray, hard: np.ndarray, pad: float | np.ndarray = 0.0) -> np.ndarray:
    """For every particle how far its row can go before the soft surface around it (points `soft`) meets the hard part
    of the model (triangles `hard` of `pos`). `pad`: thickness on top, such as fur. A little is kept in hand."""
    if not len(hard) or not len(soft):
        return np.full(len(laid.pos), np.inf)
    gap = cb.nearest(soft, pos, hard)[2] - pad
    row = np.concatenate([((p[:, None] - laid.pos[None]) ** 2).sum(2).argmin(1) for p in np.array_split(soft, len(soft) // 2000 + 1)]) // laid.cols
    least = np.full(laid.rows, np.inf)
    np.minimum.at(least, row, gap)
    seen = np.isfinite(least)
    least = np.interp(np.arange(laid.rows), np.nonzero(seen)[0], least[seen])
    return np.repeat(np.maximum(0.85 * least, 0.002), laid.cols)


def stay_out(laid: Laid, freedom: float, soft: np.ndarray, pos: np.ndarray, hard: np.ndarray, pad: float | np.ndarray = 0.0) -> tuple[np.ndarray, np.ndarray | None]:
    """(reach, how far in) of a net that keeps out of the hard part of its model, as the game's do: free outward and to
    the sides, but only a part of the room inward. A net that stands edgewise to it has no inward: there the reach is
    cut to the room."""
    far = laid.reach(freedom)
    if not len(hard) or not len(soft):
        return far, None
    gap = np.where(far > 0, room(laid, soft, pos, hard, pad), 0)
    if laid.outward(pos[np.unique(hard)].mean(0)) < 0.4:
        return np.minimum(far, gap), None
    return far, np.minimum(0.5 * gap, 0.04)


def _unit(a: np.ndarray) -> np.ndarray:
    return a / np.maximum(np.linalg.norm(a, axis=-1, keepdims=True), 1e-12)


def _smooth(a: np.ndarray, times: int, closed: bool = False) -> np.ndarray:
    """Along the first axis; the ends stay."""
    for _ in range(times if len(a) > 2 else 0):
        b = (np.roll(a, 1, 0) + 2 * a + np.roll(a, -1, 0)) / 4
        if not closed:
            b[0], b[-1] = a[0], a[-1]
        a = b
    return a


class Surface:
    """The soft parts of a model: which part a vertex is of, and how far it is from the hard ones."""

    def __init__(self, pos: np.ndarray, tri: np.ndarray, soft: np.ndarray):
        _, first, of = np.unique(np.round(pos * 2e4), axis=0, return_index=True, return_inverse=True)
        self.of = of.reshape(-1)
        self.pos, self.soft = pos[first], np.maximum.reduceat(soft[np.argsort(self.of, kind="stable")], np.r_[0, np.cumsum(np.bincount(self.of))[:-1]])
        self.tri = self.of[tri]
        n, free = len(self.pos), self.soft > SOFT
        if not free.any():
            raise PackError("nothing is painted as cloth")
        edge = np.unique(np.sort(np.concatenate([self.tri[:, [0, 1]], self.tri[:, [1, 2]], self.tri[:, [2, 0]]]), 1), axis=0)
        long = np.linalg.norm(self.pos[edge[:, 0]] - self.pos[edge[:, 1]], axis=1)
        links: list[list] = [[] for _ in range(n)]
        for (a, b), r in zip(edge.tolist(), long.tolist()):
            links[a].append((b, r))
            links[b].append((a, r))
        part, count = np.full(n, -1), 0
        for i in np.nonzero(free)[0].tolist():
            if part[i] < 0:
                part[i], todo = count, [i]
                while todo:
                    for b, _ in links[todo.pop()]:
                        if free[b] and part[b] < 0:
                            part[b] = count
                            todo.append(b)
                count += 1
        far = np.full(n, np.inf)
        far[~free] = 0
        heap = [(0.0, a) for a in range(n) if not free[a] and any(free[b] for b, _ in links[a])]
        tied = {int(part[b]) for _, a in heap for b, _ in links[a] if free[b]}
        if not tied:
            raise PackError("the cloth isn't fixed anywhere: leave the place where it hangs unpainted")
        while heap:
            d, a = heapq.heappop(heap)
            for b, r in links[a] if d <= far[a] else ():
                if free[b] and d + r < far[b]:
                    far[b] = d + r
                    heapq.heappush(heap, (far[b], b))
        # What isn't joined to anything (a pompom, a button) goes with the nearest part that is.
        big = np.nonzero(free & np.isin(part, list(tied)))[0]
        for k in range(count):
            if k not in tied:
                mine = np.nonzero(part == k)[0]
                d = np.linalg.norm(self.pos[mine, None] - self.pos[big[::max(1, len(big) // 2000)]][None], axis=2)
                near = big[::max(1, len(big) // 2000)][d.argmin(1)]
                part[mine], far[mine] = part[near[d.min(1).argmin()]], far[near] + d.min(1)
        # Specks that are painted by accident aren't worth a net: they stay hard.
        size = {k: float(far[part == k].max()) for k in tied}
        self.parts = [k for k in sorted(tied, key=lambda k: -size[k] * (part == k).sum()) if size[k] > 0.01][:cb.MOST_CLOTHS]
        if not self.parts:
            raise PackError("the part painted as cloth is too small")
        self.part, self.far, self.left = part, far, len(tied) - len(self.parts)

    def slice(self, k: int, level: float) -> tuple[np.ndarray, np.ndarray]:
        """Points on the line at that distance from the hard part, and how much of the line each stands for."""
        # Triangles that touch the part; their hard corners are at 0.
        t = self.tri[((self.part[self.tri] == k) | (self.soft[self.tri] <= SOFT)).all(1) & (self.part[self.tri] == k).any(1)]
        d, p = self.far[t] - level, self.pos[t]
        ends, hit = np.zeros((len(t), 3, 3)), np.zeros((len(t), 3), bool)
        for i in range(3):
            a, b = d[:, i], d[:, (i + 1) % 3]
            hit[:, i] = (a > 0) != (b > 0)
            f = np.where(hit[:, i], a / np.where(a == b, 1, a - b), 0)[:, None]
            ends[:, i] = p[:, i] * (1 - f) + p[:, (i + 1) % 3] * f
        ok = hit.sum(1) == 2
        two = ends[ok][hit[ok]].reshape(-1, 2, 3)
        w = np.linalg.norm(two[:, 0] - two[:, 1], axis=1)
        if w.sum() < 1e-6:
            near = np.argsort(np.where(self.part == k, abs(self.far - level), np.inf))[:4]
            return self.pos[near], np.full(4, 0.25)
        s = np.array([1 / 6, 0.5, 5 / 6])
        return (two[:, :1] * (1 - s)[None, :, None] + two[:, 1:] * s[None, :, None]).reshape(-1, 3), np.repeat(w / 3, 3)

    def lay(self, k: int, round_: bool, spacing: float = 0.0) -> Laid:
        """A net for part `k`. `spacing`: metres between particles, 0 to choose it."""
        length = float(self.far[self.part == k].max())
        step = spacing or min(max(length / 11, 0.02), 0.05)
        while True:
            rows = int(np.clip(round(length / step) + 1, 4, 32))
            levels = length * np.linspace(0, 1, rows)
            levels[0], levels[-1] = min(1e-4, length / 100), length * 0.985
            cuts = [self.slice(k, x) for x in levels]
            out = (self._round if round_ else self._strip)(cuts, step, length)
            if len(out.pos) <= MOST:
                return out
            step *= 1.2

    @staticmethod
    def _middles(cuts: list) -> np.ndarray:
        return np.array([(p * w[:, None]).sum(0) / w.sum() for p, w in cuts])

    def _strip(self, cuts: list, step: float, length: float) -> Laid:
        rows = len(cuts)
        mid = _smooth(self._middles(cuts), 2)
        way = _unit(np.gradient(mid, axis=0))
        spread = np.zeros((3, 3))
        for (p, w), c, t in zip(cuts, mid, way):
            q = p - c
            q -= np.outer(q @ t, t)
            spread += (q * w[:, None]).T @ q
        main, side = np.linalg.eigh(spread)[1][:, -1], []
        for t in way:
            s = main - t * (t @ main)
            if side and (np.linalg.norm(s) < 0.3):
                s = side[-1] - t * (t @ side[-1])
            s = _unit(s)
            side.append(s if not side or s @ side[-1] >= 0 else -s)
        side = _unit(_smooth(np.array(side), 1))
        low, high = [], []
        for (p, w), c, s in zip(cuts, mid, side):
            x = np.sort((p - c) @ s)
            low.append(x[int(0.02 * (len(x) - 1))])
            high.append(x[int(0.98 * (len(x) - 1))])
        half, off = (np.array(high) - low) / 2 * 0.95, (np.array(high) + low) / 2
        half, off = np.maximum(_smooth(half, 1), 0.012), _smooth(off, 1)
        cols = int(np.clip(round(2 * half.mean() / step) + 1, 3, 24))
        out = np.empty((rows, cols, 3))
        for i, (p, w) in enumerate(cuts):
            across = _unit(np.cross(way[i], side[i]))
            x, h, wide = (p - mid[i]) @ side[i], (p - mid[i]) @ across, max(2 * half[i] / (cols - 1), 0.01)
            for j, f in enumerate(np.linspace(-1, 1, cols)):
                at = off[i] + f * half[i]
                g = w * np.exp(-((x - at) / (0.6 * wide)) ** 2) + 1e-9 * w
                out[i, j] = mid[i] + side[i] * at + across * (g @ h) / g.sum()
        return Laid(self._apart(_smooth(out, 1)).reshape(-1, 3), rows, cols, False, length, False)

    def _round(self, cuts: list, step: float, length: float) -> Laid:
        rows = len(cuts)
        mid = _smooth(self._middles(cuts), 1)
        axis = _unit(mid[-1] - mid[0])
        x = _unit(np.cross(axis, [0, 1.0, 0]) if abs(axis[1]) < 0.9 else np.cross(axis, [1.0, 0, 0]))
        y = np.cross(axis, x)
        polar = []
        for (p, w), c in zip(cuts, mid):
            q = p - c
            polar.append((np.arctan2(q @ y, q @ x), np.hypot(q @ x, q @ y), q @ axis, w))
        # An opening all the way down (a coat) keeps the net open there.
        bins = np.zeros(72)
        for a, _, _, _ in polar[1:]:
            bins += np.bincount(((a + np.pi) / (2 * np.pi) * 72).astype(int) % 72, minlength=72) > 0
        empty, run, best = bins < 0.3 * (rows - 1), 0, (0, 0)
        for i in range(144):
            run = run + 1 if empty[i % 72] else 0
            best = max(best, (min(run, 72), i))
        closed = best[0] < 5
        if best[0] > 40:
            raise PackError("this part doesn't go round the body: choose the other shape")
        around = float(np.mean([2 * np.pi * (r * w).sum() / w.sum() for _, r, _, w in polar])) * (1 - (0 if closed else best[0] / 72))
        cols = int(np.clip(round(around / step), 8, 48)) + (not closed)
        if closed:
            angle = np.arange(cols) / cols * 2 * np.pi
        else:
            start = (best[1] + 1) / 72 * 2 * np.pi - np.pi
            angle = start + np.linspace(0.01, 0.99, cols) * (72 - best[0]) / 72 * 2 * np.pi
        turn = (2 * np.pi if closed else (72 - best[0]) / 72 * 2 * np.pi) / cols
        out = np.empty((rows, cols, 3))
        for i, (a, r, h, w) in enumerate(polar):
            for j, at in enumerate(angle):
                d = (a - at + np.pi) % (2 * np.pi) - np.pi
                g = w * np.exp(-(d / (0.5 * turn)) ** 2) + w * 1e-6 * np.exp(-(d / 0.5) ** 2) + 1e-15 * w
                g /= g.sum()
                out[i, j] = mid[i] + (x * np.cos(at) + y * np.sin(at)) * (g @ r) + axis * (g @ h)
        return Laid(self._apart(_smooth(out, 1)).reshape(-1, 3), rows, cols, closed, length, True)

    @staticmethod
    def _apart(net: np.ndarray) -> np.ndarray:
        """No two rows in one place."""
        for i in range(1, len(net)):
            close = np.linalg.norm(net[i] - net[i - 1], axis=1) < 2e-3
            if close.any():
                way = _unit(net[i].mean(0) - net[max(i - 2, 0)].mean(0) + [0, 0, -1e-6])
                net[i][close] = net[i - 1][close] + way * 2e-3
        return net

    def hold(self, lengths: dict[int, float]) -> np.ndarray:
        """For the model's vertices: how much each follows the cloth. It begins softly behind the hard part."""
        out = np.zeros(len(self.pos))
        for k, step in lengths.items():
            mine = self.part == k
            f = np.clip(self.far[mine] / step, 0, 1)
            out[mine] = self.soft[mine] * f * f * (3 - 2 * f)
        return out[self.of]

    def slot(self) -> np.ndarray:
        """For the model's vertices: the number of their net, from 1; 0: none."""
        out = np.zeros(len(self.pos), np.int64)
        for i, k in enumerate(self.parts, 1):
            out[self.part == k] = i
        return out[self.of]


def skin_of(points: np.ndarray, pos: np.ndarray, joints: np.ndarray, weights: np.ndarray, bones: int) -> tuple[np.ndarray, np.ndarray]:
    """Bones of particles: a blend of those of the eight nearest vertices."""
    out = np.zeros((len(points), bones))
    for i, p in enumerate(points):
        d = ((pos - p) ** 2).sum(1)
        near = np.argpartition(d, min(8, len(d) - 1))[:8]
        for k, s in zip(near, 1 / (np.sqrt(d[near]) + 0.005)):
            np.add.at(out[i], joints[k], weights[k] * s / max(weights[k].sum(), 1e-12))
    order = np.argsort(-out, axis=1, kind="stable")[:, :8]
    return order, np.take_along_axis(out, order, 1)


def hang(net: cb.Net, seconds: float = 2.0, push_out=None, wind=(0.0, 0.0, 0.0), frames: int = 0) -> np.ndarray:
    """Where the particles come to with what the file says of them (lengths, give, reach, ties). Our own simple
    simulation, near to the game's but not it. `push_out(points)` keeps them out of the body. With `frames`, that many
    moments on the way: (frames, n, 3)."""
    rest = np.asarray(net.pos, float)
    fixed = net.reach <= 0
    kinds = net.edges()
    inv = np.where(fixed, 0, 1 / (net.density * cb._areas(rest, net.quads)))
    full = 1 / (net.density * cb._areas(rest, net.quads))
    to, way = cb._tethers(rest, kinds[0], fixed)
    way = way * cb.SLACK
    groups = []
    for batch in cb._batches(kinds):
        a, b, kind = (np.array(x) for x in zip(*batch))
        give = np.array(net.give)[kind] * (full[a] + full[b]) / (1 / 60) ** 2 / 60
        w = inv[a] + inv[b]
        if (w > 0).any():
            a, b, give, w = a[w > 0], b[w > 0], give[w > 0], w[w > 0]
            groups.append((a, b, np.linalg.norm(rest[a] - rest[b], axis=1), (inv[a] / (w + give))[:, None], (inv[b] / (w + give))[:, None]))
    x, old, dt, out = rest.copy(), rest.copy(), 1 / 120, []
    steps = round(seconds / dt)
    pull = (np.array([0, 0, -9.8]) + wind) * dt * dt
    free = ~fixed
    out_way = cb._frames(rest, net.near)[:, 2]
    for n in range(steps):
        move = (x - old) * 0.985
        old = x.copy()
        x[free] += move[free] + pull
        for _ in range(6):
            for a, b, long, ia, ib in groups:
                q = x[a] - x[b]
                r = np.linalg.norm(q, axis=1, keepdims=True)
                q *= (r - long[:, None]) / np.maximum(r, 1e-9)
                x[a] -= q * ia
                x[b] += q * ib
        for base, most in ((x[to], way), (rest, net.reach)):
            q = x - base
            r = np.linalg.norm(q, axis=1)
            far = free & (r > most)
            x[far] = base[far] + q[far] * (most[far] / r[far])[:, None]
        if net.back is not None:
            deep = ((x - rest) * out_way).sum(1) + net.back
            x -= out_way * np.where(free, np.minimum(deep, 0), 0)[:, None]
        if push_out and n % 2 == 0:
            x[free] = push_out(x[free])
        if frames and (n + 1) * frames // steps > len(out):
            out.append(x.copy())
    return np.array(out) if frames else x


def follow(pos: np.ndarray, cloth: cb.Cloth, nets: list[cb.Net], moved: list[np.ndarray]) -> np.ndarray:
    """The model's vertices when the nets are `moved`: as the game does it, by the frames of three particles."""
    out = pos.copy()
    for k, (net, x) in enumerate(zip(nets, moved), 1):
        mine = np.nonzero(cloth.slot == k)[0]
        if not len(mine):
            continue
        f0, f1 = cb._frames(np.asarray(net.pos, float), net.near), cb._frames(x, net.near)
        new = np.zeros((len(mine), 3))
        for c in range(3):
            i = cloth.tri[mine, c]
            local = np.einsum("nij,nj->ni", f0[i], pos[mine] - net.pos[i])
            new += cloth.share[mine, c, None] * (x[i] + np.einsum("nji,nj->ni", f1[i], local))
        h = cloth.hold[mine, None]
        out[mine] = pos[mine] * (1 - h) + new * h
    return out
