#!/usr/bin/env python3
"""glb_model -- read a .glb or .gltf: world-space mesh in game axes, plus its material images."""
from __future__ import annotations

import base64
import json
import os
import struct
import urllib.parse
from dataclasses import dataclass, field

import numpy as np

import images
from drawable_build import Mesh, Skin, joaat
from rpf9_pack import PackError

_CT = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
_NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}

SPEC_GLOSS = "KHR_materials_pbrSpecularGlossiness"

# Head masks of the game (vertex space, metres): x centred, back and top of the box, width.
FIT = {
    "m": {"width": 0.24, "back": 0.098, "top": 0.823},     # masksnovelty_mr1_047
    "f": {"width": 0.225, "back": 0.082, "top": 0.717},    # masksnovelty_fr1_047
}


@dataclass
class Material:
    base: np.ndarray | None = None
    metal_rough: np.ndarray | None = None
    normal: np.ndarray | None = None
    occlusion: np.ndarray | None = None
    base_factor: tuple = (1.0, 1.0, 1.0, 1.0)
    metallic: float = 1.0
    roughness: float = 1.0
    alpha_mode: str = "OPAQUE"


@dataclass
class Model:
    mesh: Mesh
    material: Material
    credit: str = ""
    notes: list[str] = field(default_factory=list)


def _node_matrix(n: dict) -> np.ndarray:
    if "matrix" in n:
        return np.array(n["matrix"], float).reshape(4, 4).T
    m = np.diag([*n.get("scale", (1, 1, 1)), 1.0]).astype(float)
    x, y, z, w = n.get("rotation", (0, 0, 0, 1))
    r = np.eye(4)
    r[:3, :3] = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                 [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                 [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
    m = r @ m
    m[:3, 3] = n.get("translation", (0, 0, 0))
    return m


def load(path: str) -> Model:
    raw = open(path, "rb").read()
    folder = os.path.realpath(os.path.dirname(path))

    def beside(uri: str) -> bytes:
        """A data URI, or a file in the model's own folder."""
        if uri.startswith("data:"):
            return base64.b64decode(uri.split(",", 1)[1])
        f = os.path.realpath(os.path.join(folder, urllib.parse.unquote(uri)))
        if os.path.commonpath([f, folder]) != folder:
            raise PackError(f"{path}: names a file outside its own folder: {uri}")
        if not os.path.exists(f):
            raise PackError(f"{path}: {uri} is missing beside the model")
        return open(f, "rb").read()

    if raw[:4] == b"glTF":
        jl = struct.unpack_from("<I", raw, 12)[0]
        g = json.loads(raw[20:20 + jl])
        blobs = [raw[28 + jl:]] + [beside(b["uri"]) for b in g.get("buffers", [])[1:]]
    else:
        try:
            g = json.loads(raw)
        except ValueError:
            raise PackError(f"{path}: neither .glb nor .gltf") from None
        blobs = [beside(b["uri"]) for b in g.get("buffers", [])]
    if other := set(g.get("extensionsRequired", ())) - {SPEC_GLOSS}:
        raise PackError(f"unsupported required glTF extensions: {sorted(other)} (re-export without compression)")

    def acc(i: int) -> np.ndarray:
        a = g["accessors"][i]
        if "sparse" in a or "bufferView" not in a:
            raise PackError("sparse/empty accessors are not supported")
        v = g["bufferViews"][a["bufferView"]]
        dt, nc = np.dtype(_CT[a["componentType"]]), _NC[a["type"]]
        o = v.get("byteOffset", 0) + a.get("byteOffset", 0)
        step = v.get("byteStride") or dt.itemsize * nc
        out = np.ndarray((a["count"], nc), dt, blobs[v["buffer"]], o, (step, dt.itemsize)).copy()
        if a.get("normalized"):
            out = out / float(np.iinfo(dt).max)
        return out

    def image(slot: dict | None) -> np.ndarray | None:
        if not slot:
            return None
        im = g["images"][g["textures"][slot["index"]]["source"]]
        if "bufferView" not in im:
            return images.decode(beside(im["uri"]))
        v = g["bufferViews"][im["bufferView"]]
        o = v.get("byteOffset", 0)
        return images.decode(blobs[v["buffer"]][o:o + v["byteLength"]])

    about = g.get("asset", {}).get("extras") or {}
    credit = ", ".join(str(about[k]) for k in ("title", "author", "license", "source") if k in about) or g.get("asset", {}).get("copyright", "")

    P, N, U, T, mats, notes = [], [], [], [], [], []
    J, W, S = [], [], []                        # per primitive: joints, weights, skin

    def skin_of(q: dict, n: dict) -> None:
        """Joints and weights of a primitive; None if it has none."""
        at, js, ws = q["attributes"], [], []
        while "skin" in n and f"JOINTS_{len(js)}" in at and f"WEIGHTS_{len(js)}" in at:
            k = len(js)
            js.append(acc(at[f"JOINTS_{k}"]).astype(np.int64))
            ws.append(acc(at[f"WEIGHTS_{k}"]).astype(float))
        J.append(np.hstack(js) if js else None)
        W.append(np.hstack(ws) if js else None)

    world: dict[int, np.ndarray] = {}

    def survey(i: int, parent: np.ndarray) -> None:
        world[i] = parent @ _node_matrix(g["nodes"][i])
        for c in g["nodes"][i].get("children", ()):
            survey(c, world[i])

    def at_rest(skin: int, weights: np.ndarray, joints: np.ndarray) -> np.ndarray:
        """The one matrix that all bones in use share while the model is in its bind pose."""
        s = g["skins"][skin]
        used = np.unique(joints[weights > 0])
        inverse = acc(s["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1) if "inverseBindMatrices" in s else np.tile(np.eye(4), (len(s["joints"]), 1, 1))
        m = np.stack([world[s["joints"][j]] @ inverse[j] for j in used])
        if np.abs(m - m[0]).max() > 1e-3:
            raise PackError("the model is saved in a pose: put its skeleton into the rest pose first")
        return m[0]

    def walk(i: int, parent: np.ndarray) -> None:
        n = g["nodes"][i]
        w = parent @ _node_matrix(n)
        if "mesh" in n:
            for q in g["meshes"][n["mesh"]]["primitives"]:
                if q.get("mode", 4) != 4:
                    notes.append("skipped a non-triangle primitive")
                    continue
                at = q["attributes"]
                skin_of(q, n)
                p = acc(at["POSITION"]).astype(float)
                w = parent @ _node_matrix(n)
                if W[-1] is not None:           # a skinned mesh ignores its node and follows its bones, here at rest
                    w = at_rest(n["skin"], W[-1], J[-1])
                p = p @ w[:3, :3].T + w[:3, 3]
                t = acc(q["indices"]).astype(np.int64).reshape(-1, 3) if "indices" in q else np.arange(len(p)).reshape(-1, 3)
                if np.linalg.det(w[:3, :3]) < 0:
                    t = t[:, ::-1]
                if "NORMAL" in at:
                    nn = acc(at["NORMAL"]).astype(float) @ np.linalg.inv(w[:3, :3])
                else:
                    nn = np.zeros_like(p)
                    fn = np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])
                    for k in range(3):
                        np.add.at(nn, t[:, k], fn)
                uv = acc(at["TEXCOORD_0"]).astype(float) if "TEXCOORD_0" in at else np.zeros((len(p), 2))
                T.append(t + sum(len(x) for x in P))
                P.append(p)
                N.append(nn)
                U.append(uv)
                S.append(n.get("skin"))
                mats.append(q.get("material"))
        for c in n.get("children", ()):
            walk(c, w)

    for r in g["scenes"][g.get("scene", 0)]["nodes"]:
        survey(r, np.eye(4))
    for r in g["scenes"][g.get("scene", 0)]["nodes"]:
        walk(r, np.eye(4))
    if not P:
        raise PackError("no triangle mesh in the file")
    if len(set(mats)) > 1:
        notes.append(f"{len(set(mats))} materials in the file: only the first one's textures are used")
    p, n, u, t = (np.concatenate(x) for x in (P, N, U, T))
    zup = lambda a: np.stack([a[:, 0], -a[:, 2], a[:, 1]], 1)       # glTF Y-up -> game Z-up
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.where(ln > 1e-12, n / np.maximum(ln, 1e-12), [0.0, 0.0, 1.0])
    good = (t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])
    if not good.all():
        notes.append(f"dropped {int((~good).sum())} degenerate triangles")

    m = Material()
    if mats[0] is not None:
        s = g["materials"][mats[0]]
        b = s.get("pbrMetallicRoughness", {})
        m = Material(image(b.get("baseColorTexture")), image(b.get("metallicRoughnessTexture")), image(s.get("normalTexture")),
                     image(s.get("occlusionTexture")), tuple(b.get("baseColorFactor", (1, 1, 1, 1))),
                     b.get("metallicFactor", 1.0), b.get("roughnessFactor", 1.0), s.get("alphaMode", "OPAQUE"))
        if old := s.get("extensions", {}).get(SPEC_GLOSS):
            m.base, m.metal_rough = image(old.get("diffuseTexture")), None
            m.base_factor, m.metallic = tuple(old.get("diffuseFactor", (1, 1, 1, 1))), 0.0
            m.roughness = 1.0 - old.get("glossinessFactor", 1.0)
            if "specularGlossinessTexture" in old:
                notes.append("specular/glossiness texture: only its overall gloss factor is used")
    skin = None
    if any(a is not None for a in W):
        bones: dict[int, int] = {}              # joaat -> index
        k = max(a.shape[1] for a in J if a is not None)
        js, ws = [], []
        for part, j, w, of in zip(P, J, W, S):
            js.append(np.zeros((len(part), k), np.int64))
            ws.append(np.zeros((len(part), k)))
            if w is not None:
                names = [joaat(g["nodes"][x].get("name", "")) for x in g["skins"][of]["joints"]]
                js[-1][:, :j.shape[1]] = np.array([bones.setdefault(h, len(bones)) for h in names])[j]
                ws[-1][:, :w.shape[1]] = w
        skin = Skin(list(bones), np.concatenate(js), np.concatenate(ws))
    if m.base is None:
        notes.append("NO COLOUR TEXTURE in this model: it will be one flat colour")
    return Model(Mesh(zup(p), zup(n), u, t[good], skin), m, credit, notes)


def place(mesh: Mesh, kind: str, box: list[float] | None, yaw: float = 0.0, scale: float | None = None, offset=(0.0, 0.0, 0.0)) -> Mesh:
    """Turn about the vertical axis, scale to the width of items of this kind (or by `scale`) and seat like them."""
    a = np.radians(yaw)
    r = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    p, n = mesh.pos @ r.T, mesh.nrm @ r.T
    k, move = seat(p.min(0), p.max(0), kind, box, scale)
    return Mesh(p * k + move + np.array(offset), n, mesh.uv, mesh.tri)      # its own weights are for another place


def seat(lo, hi, kind: str, box: list[float] | None, scale: float | None = None) -> tuple[float, np.ndarray]:
    """Scale and shift that put a model with these bounds where the game's items of this kind are.

    `box`: bounds of such an item. Matched: the width, the middle of it, the back and the top."""
    lo, hi = np.array(lo, float), np.array(hi, float)
    if kind.startswith("masksnovelty_"):
        f = FIT[kind[-1]]
    elif box:
        f = {"width": box[3] - box[0], "middle": (box[0] + box[3]) / 2, "back": box[4], "top": box[5]}
    else:
        raise PackError(f"where a {kind} is worn isn't known: put the model in place yourself")
    k = scale or f["width"] / max(hi[0] - lo[0], 1e-6)
    return k, np.array([f.get("middle", 0.0) - (lo[0] + hi[0]) * k / 2, f["back"] - hi[1] * k, f["top"] - hi[2] * k])
