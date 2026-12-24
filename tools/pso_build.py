#!/usr/bin/env python3
"""Writer for the game's PSIN metadata files: the clothing catalogue and the asset registry.

The engine merges files of these data-file types into its live tables at load, so an add-on
pack can ship its own next to the game's:

  CHARACTER_KITS   root 8dcb4cf5   wardrobe items (what can be worn)
  METAPED_ASSETS   root 1edee47e   registry rows: models, Albedo, normal and Material keys

The schema sections are layout descriptions kept in pso_schemas.json. Everything else is
written here. File layout: PSIN (block table + blocks), LSCH, LENM, LSNS, LGID, LRSC, CHKS.
"""
from __future__ import annotations
import json
import os
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMAS = os.path.join(HERE, "pso_schemas.json")
ANY = 0x4A      # block type of plain u32 arrays


def checksum(data: bytes) -> int:
    """joaat over signed bytes, seeded, with the CHKS length and checksum fields zeroed."""
    h = 0x3FAC7125
    for ch in data:
        h = (h + (ch - 256 if ch > 127 else ch)) & 0xFFFFFFFF
        h = (h + (h << 10)) & 0xFFFFFFFF
        h ^= h >> 6
    h = (h + (h << 3)) & 0xFFFFFFFF
    h ^= h >> 11
    return (h + (h << 15)) & 0xFFFFFFFF


class Blocks:
    """Typed blocks in file order. A reference is (byte offset << 20) | block number."""

    def __init__(self, order: list[int]):
        self.order = order
        self.data = {t: bytearray() for t in order}

    def add(self, kind: int, raw: bytes) -> int:
        if kind not in self.data:
            raise ValueError(f"block type {kind:08x} not declared")
        b = self.data[kind]
        at = len(b)
        b += raw
        return at << 20 | (self.order.index(kind) + 1)

    def array(self, kind: int, items: list[bytes]) -> bytes:
        if not items:
            return bytes(16)
        return struct.pack("<IIQ", len(items), len(items), self.add(kind, b"".join(items)))

    def u32s(self, values: list[int]) -> bytes:
        return self.array(ANY, [struct.pack("<I", v) for v in values])

    def sorted_map(self, kind: int, pairs: list[bytes]) -> bytes:
        ref = self.add(kind, b"".join(pairs)) if pairs else 0
        return struct.pack("<QQHHI", 1, ref, len(pairs), len(pairs), 0)

    def tags(self, kind: int, tags: dict[int, list[int]]) -> bytes:
        """u32 -> u32[] map, keys ascending."""
        return self.sorted_map(kind, [struct.pack("<II", k, 0) + self.u32s(v) for k, v in sorted(tags.items())])


def hash_map(b: Blocks, kind: int, rows: dict[int, bytes]) -> bytes:
    """Open-addressing map: groups of 16 control bytes followed by 16 slots {u64 key, value}."""
    if not rows:
        return bytes(16)
    slot = 8 + len(next(iter(rows.values())))
    n = 2                       # the smallest table the game writes
    while n * 14 < len(rows):
        n *= 2
    groups: list[dict[int, tuple[int, bytes]]] = [{} for _ in range(n)]
    for key, val in rows.items():
        g = ((key & 0xFFFFFFFF) >> 7) & (n - 1)
        while len(groups[g]) == 16:
            g = (g + 1) & (n - 1)
        groups[g][len(groups[g])] = (key, val)
    raw = bytearray()
    for g in groups:
        raw += bytes(g[i][0] & 0x7F if i in g else 0x80 for i in range(16))
        for i in range(16):
            raw += struct.pack("<Q", g[i][0]) + g[i][1] if i in g else bytes(slot)
    return struct.pack("<IIQ", n, len(rows), b.add(kind, bytes(raw)))


def finish(b: Blocks, schema: str, names: bytes = b"\x00\x00\x00\x00") -> bytes:
    """Assemble the file. The root object is the first item of the last block."""
    sc = json.load(open(SCHEMAS, encoding="utf-8"))[schema]
    empty = [f"{t:08x}" for t in b.order if not b.data[t]]
    if empty:
        raise ValueError("empty blocks: " + ", ".join(empty))
    table = b"".join(struct.pack("<II", t, len(b.data[t])) + b"\xAA" * 8 for t in b.order)
    ps = bytearray(8) + table
    ps += b"\x70" * (-len(ps) % 16)
    for t in b.order:
        ps += b.data[t]
        ps += b"\x70" * (-len(ps) % 16)

    def sec(tag: bytes, body: bytes) -> bytes:
        return tag + struct.pack(">I", len(body) + 8) + body
    ps[:8] = b"PSIN" + struct.pack(">I", len(ps))
    out = bytes(ps) + sec(b"LSCH", bytes.fromhex(sc["lsch"])) + sec(b"LENM", bytes.fromhex(sc["lenm"]))
    out += sec(b"LSNS", names) + sec(b"LGID", b"")
    out += sec(b"LRSC", b"0DRP" + struct.pack("<I", 0x7A) + bytes(8) + struct.pack("<Q", len(b.order)) + b"\xBB" * 32
               + struct.pack("<HHHH", sc["structs"], sc["enums"], len(b.order), 0) + b"\xBB" * 8 + bytes(8))
    size = len(out) + 20
    zeroed = out + b"CHKS" + struct.pack(">I", 20) + bytes(8) + b"\x7Appp"
    return out + b"CHKS" + struct.pack(">III", 20, size, checksum(zeroed)) + b"\x7Appp"


# --------------------------------------------------------------- registry (METAPED_ASSETS)
MODELS, ALBEDO, NORMALS, MATERIAL = 0, 16, 32, 48


def _texture_row(b: Blocks, key: int, textures: dict[int, int], colour: int) -> bytes:
    pairs = [struct.pack("<IIQ", k, 0, v) for k, v in sorted(textures.items())]
    return (bytes([1]) + bytes(23) + struct.pack("<Q", key) + bytes([1]) + bytes(23)
            + b.sorted_map(0x103, pairs) + struct.pack("<II", colour, 0))


def texture_registry(albedo: dict[int, int], normals: list[int], materials: dict[int, dict[int, int]]) -> bytes:
    """albedo: key -> average ARGB; materials: key -> {role: texture key}."""
    b = Blocks([0x101, 0x103, 0x1EDEE47E])
    root = bytearray(80)
    root[ALBEDO:ALBEDO + 16] = hash_map(b, 0x101, {k: _texture_row(b, k, {}, c) for k, c in albedo.items()})
    root[NORMALS:NORMALS + 16] = hash_map(b, 0x101, {k: _texture_row(b, k, {}, 0) for k in normals})
    root[MATERIAL:MATERIAL + 16] = hash_map(b, 0x101, {k: _texture_row(b, k, t, 0) for k, t in materials.items()})
    b.add(0x1EDEE47E, bytes(root))
    return finish(b, "asset_textures")


def model_registry(models: dict[int, dict]) -> bytes:
    """models: drawable key -> {"shader": id, "tags": {u32: [u32]}, "lods": (+lo key, +hi key), 0 for none}."""
    b = Blocks([0x101, 0x102, ANY, 0x1EDEE47E])
    rows = {k: b.tags(0x102, m["tags"]) + struct.pack("<QQQII", k, *m.get("lods", (0, 0)), 0, m["shader"]) for k, m in models.items()}
    root = bytearray(80)
    root[MODELS:MODELS + 16] = hash_map(b, 0x101, rows)
    b.add(0x1EDEE47E, bytes(root))
    return finish(b, "asset_models")


# --------------------------------------------------------------- catalogue (CHARACTER_KITS)
EMPTY_MAP = bytes([1]) + bytes(23)


def catalogue(items: list[dict]) -> bytes:
    """Self-contained wardrobe items (no template) in the main item group."""
    layers = any(s.get("layers") for it in items for s in it["states"])         # a block can't be empty
    b = Blocks([0xF795E8BA, 0x37E52277, 0x100, *([0x102] if layers else []), ANY, 0x8DCB4CF5])
    raw = []
    for it in sorted(items, key=lambda i: i["key"]):
        states = []
        for s in it["states"]:
            asset = struct.pack("<QQQQ", s["drawable"], s["albedo"], s["normal"], s["material"]) + EMPTY_MAP
            layers = [struct.pack("<I", k) + v for k, v in sorted(s.get("layers", {}).items())]
            states.append(struct.pack("<II", s["name"], 0) + asset + struct.pack("<II", s["kit_layer"], 0)
                          + b.u32s(s.get("to_states", [])) + b.sorted_map(0x102, layers)
                          + EMPTY_MAP + EMPTY_MAP + b.tags(0x100, s.get("tags", {})))
        raw.append(struct.pack("<II", it["key"], 0) + b.array(0x37E52277, states)
                   + struct.pack("<IIBBBBI", it["slot"], it.get("palette", 0), *it.get("rgb", (255, 255, 255)), it["category"], 0)
                   + b.tags(0x100, it["tags"]) + EMPTY_MAP)
    assert all(len(r) == 88 for r in raw)
    group = struct.pack("<Q", 0) + b.array(0xF795E8BA, raw) + bytes(24)
    b.add(0x8DCB4CF5, group + bytes(48 * 3))
    return finish(b, "kits")
