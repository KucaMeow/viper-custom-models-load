#!/usr/bin/env python3
"""pack_model -- standalone "model -> our archive" tool.

    pack_model.py new    PACK.rpf MODEL ITEM   start a pack with this item
    pack_model.py add    PACK.rpf MODEL ITEM   put one more item into a pack
    pack_model.py remove PACK.rpf ITEM
    pack_model.py list   PACK.rpf
    pack_model.py merge  NEW.rpf PACK.rpf PACK.rpf ...   one pack out of several

A pack is two files, whatever number of items it holds: <pack>.rpf (models, wardrobe data, lists)
and <pack>.ttpf (textures; the engine opens these only as files on disk, the game ships them the
same way). How to use it: tools/README.md.

  1. glb_model       mesh in game axes, seated on the head; material images
  2. texture_build   images -> BC1/BC3/BC5 mip chains in the console layout
  3. drawable_build  drawable dictionary (restype 4) with the textures embedded
  4. ttpf_build      the same textures as a texture pool: the renderer takes a worn piece's
                     maps from the registry keys, not from the model
     pso_build       registry rows for our model and texture keys, and catalogue items
                     that use only them (no template, no key of a game item)
     rpf9_flat       all models in one archive, that archive and the other files in <pack>.rpf
  5. verify          read back from disk: every key resolves inside the pack, items that were in
                     it before are unchanged, then SixNG decodes the new mesh and pixels and they
                     are compared with the source (needs SIXNG_GAME)

Passing step 5 means an independent decoder agrees with us. It does NOT prove that
the engine accepts the archive; only a run of the game does.

Simulated cloth and the unwrap for dirt come with the mesh (see cloth_build and drawable_build); the Blender
add-on makes them, this command line doesn't. An item can bring a cloth and fur of its own (Item.parts).
"""
from __future__ import annotations
import argparse
import glob
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from rpf9_flat import COL_JOAAT, LEAD, File, Resource, build_flat_archive  # noqa: E402
from rpf9_pack import PackError, rows, asset_id  # noqa: E402
import cloth_build  # noqa: E402
import drawable_build as db  # noqa: E402
import glb_model  # noqa: E402
import groom_build  # noqa: E402
import images  # noqa: E402
import pso_build  # noqa: E402
import texture_build as tb  # noqa: E402
import ttpf_build  # noqa: E402

WORK = os.path.join(HERE, "_work", "pack_model")
SIXNG = os.path.join(HERE, "..", "external", "SixNG", "target", "release", "sixng.exe")
SECTIONB_JSON = os.path.join(HERE, "data", "sectionb.json")
SECTIONB_BIN = os.path.join(HERE, "data", "sectionb.bin")
# speculartex2: green scales the gloss, blue sits at 127 on nearly every item. This is the constant
# the game shares between several metal pieces (a 4x4 texture of 49, 147, 127).
SPEC2_NEUTRAL = (49 / 255, 147 / 255, 127 / 255, 1.0)

KINDS_JSON = os.path.join(HERE, "data", "kinds.json")      # made by build_kinds.py
GARMENTS_JSON = os.path.join(HERE, "data", "garments.json")
PED_STANDARD = 1                        # our models' shader, as the registry numbers them
WORN_BY = 978821372                     # item tag: the bodies the item is for
# An item names states in which it wants the other things that are worn; each takes the first one it has.
# Hair has one that fits under a hat (made for some haircuts only), and an empty one.
HAIR_FLAT, HAIR_GONE = 0x93BE327E, 0x612D31EA
HAIR = {"keep": [], "flat": [HAIR_FLAT], "hide": [HAIR_GONE, HAIR_FLAT]}
UPPER, LOWER = 0xB4D9D470, 0xE0622B84   # layers of the body itself: from the waist up, and down
ROLES = {"diffuse": "_d", "spec": "_s", "normal": "_n", "spec2": "_s2"}      # endings of the texture names
POOL_DEVICE = "viper_pool"              # the folder the packs are in; the mod mounts it under this name
LIST = "items.txt"                      # what is in the pack, for the mod and for `add`
SPEC_KEY, SPEC2_KEY = 0x179EB44A, 0x4CF41EF4    # texture roles inside a Material row


def kinds_table() -> dict:
    """{"kinds": {word_m or word_f: ...}, "bodies": ..., "bones": ...}"""
    if kinds_table.cache is None:
        if not os.path.exists(KINDS_JSON):
            raise PackError(f"no {KINDS_JSON}: make it from your copy of the game with build_kinds.py")
        kinds_table.cache = json.load(open(KINDS_JSON))
    return kinds_table.cache


kinds_table.cache = None


def garments_table() -> dict:
    """{name of a garment's model: {"kind", "slot", "category", "tags", "state", "model_tags"}}; build_kinds.py makes it."""
    if garments_table.cache is None:
        if not os.path.exists(GARMENTS_JSON):
            raise PackError(f"no {GARMENTS_JSON}: make it from your copy of the game with build_kinds.py")
        garments_table.cache = json.load(open(GARMENTS_JSON))
    return garments_table.cache


garments_table.cache = None


def volumes_of(kind: str) -> list[int]:
    """The game's shapes that keep cloth out of the head, as its garments of this kind name them; [] for most kinds."""
    path = os.path.join(os.path.dirname(GARMENTS_JSON), "volumes.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        table = json.load(f)
    on_head = kinds_table()["kinds"].get(kind, {}).get("bone") in ("SKEL_Head", "BM_Head")
    return table.get(kind) or (table.get("bandanaheadband_" + kind[-1], []) if on_head else [])


def wardrobe_of(kind: str, body: str = "", hide: dict[int, bytes] | None = None, like: str = "", hair: str = "") -> dict:
    """What makes an item one of its kind: slot, tags, layers. `body` is mr, mb, mo, fr, fb or fo.

    `hide` replaces the masks of the body's own parts (UPPER, LOWER); the kind's masks for clothes stay.
    `like` is the game's garment the model has its bones from: the programs that move those bones are named
    by that garment's tags, and what it hides fits it better than the kind's usual.
    `hair` is what becomes of the hair: "" as with the kind, or one of HAIR."""
    table = kinds_table()
    if kind not in table["kinds"]:
        near = [k for k in table["kinds"] if kind.rsplit("_", 1)[0][:5] in k]
        raise PackError(f"no kind {kind}" + (f"; did you mean {', '.join(near[:8])}?" if near else "; `kinds` lists them"))
    k = table["kinds"][kind]
    if like:
        g = garments_table().get(like)
        if not g:
            raise PackError(f"the game has no garment {like}")
        k = k | ({"model_tags": g["model_tags"]} if g["kind"] != kind or not g["state"]["layers"] else g)
    numbers = lambda t: {int(a): list(b) for a, b in t.items()}
    tags, state = numbers(k["tags"]), k["state"]
    if body:
        if body not in table["bodies"] or body[0] != kind[-1]:
            raise PackError(f"{kind} isn't for the body {body}")
        value = table["bodies"][body]
        if value not in tags.setdefault(WORN_BY, []):
            tags[WORN_BY].append(value)
    layers = {int(a): bytes.fromhex(b) for a, b in state["layers"].items()}
    for layer, mask in (hide or {}).items():
        old = layers.get(layer)
        if any(mask):
            layers[layer] = mask
        else:
            layers.pop(layer, None)
        # Some kinds hide the same parts of a second layer (tights over legs): keep them alike.
        for other in [x for x, v in layers.items() if old and v == old and x != layer]:
            layers[other] = mask
    others = list(state.get("others", []))
    if hair:
        others = HAIR[hair] + [o for o in others if o not in (HAIR_FLAT, HAIR_GONE)]
    return {"slot": k["slot"], "category": k["category"], "tags": tags, "style": state["name"], "kit_layer": state["kit_layer"],
            "to_states": others, "state_tags": numbers(state["tags"]), "layers": layers, "model_tags": numbers(k["model_tags"])}


def run(cmd: list[str]) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"cmd failed ({r.returncode}): {' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
    return r.stdout


def load_section_b() -> list[tuple[int, int, bytes]]:
    meta = json.load(open(SECTIONB_JSON))
    raw = open(SECTIONB_BIN, "rb").read()
    out, off = [], 0
    for (cid, cpad, sz) in meta["chunks"]:
        out.append((cid, cpad, raw[off:off + sz]))
        off += sz
    assert off == len(raw), f"sectionb bytes {off} != file {len(raw)}"
    return out


def make_textures(base: str, m: "glb_model.Material", max_size: int) -> tuple[dict, dict]:
    """glTF material -> embedded textures for ped_standard. Returns (textures, source images)."""
    def gray(img, ch):
        return img[..., ch].astype(float)

    # base colour (factor is linear, the texture is sRGB: apply it in linear light)
    srgb = lambda c: np.where(c <= 0.0031308, 12.92 * c, 1.055 * np.maximum(c, 1e-9) ** (1 / 2.4) - 0.055)
    lin = lambda c: np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    fac = np.array(m.base_factor, float)
    if m.base is None:
        dif = images.flat([*srgb(fac[:3]), fac[3]])
    elif np.allclose(fac, 1):
        dif = m.base.copy()
    else:
        a = m.base / 255.0
        a = np.concatenate([srgb(lin(a[..., :3]) * fac[:3]), a[..., 3:] * fac[3]], -1)
        dif = np.round(a * 255).astype(np.uint8)
    if m.alpha_mode == "OPAQUE":
        dif[..., 3] = 255

    # speculartex: R = metallic, G = linear roughness (glTF has roughness in G, metallic in B).
    if m.metal_rough is None:
        spec = images.flat((m.metallic, m.roughness, 0, 1))
    else:
        size = m.metal_rough.shape[:2]
        r = np.stack([gray(m.metal_rough, 2) * m.metallic, gray(m.metal_rough, 1) * m.roughness,
                      np.zeros(size), np.full(size, 255.0)], -1)
        spec = np.round(r).astype(np.uint8)

    # normal: glTF is +Y (OpenGL), the game is DirectX green
    if m.normal is None:
        nrm = images.flat((0.5, 0.5, 1, 1))
    else:
        a = m.normal.copy()
        a[..., 1] = 255 - a[..., 1]
        nrm = a

    src = {"diffuse": dif, "spec": spec, "normal": nrm, "spec2": images.flat(SPEC2_NEUTRAL)}
    has_alpha = dif[..., 3].min() < 255
    fmt = {"diffuse": tb.BC3_SRGB if has_alpha else tb.BC1_SRGB, "spec": tb.BC1, "normal": tb.BC5, "spec2": tb.BC1}
    return {k: tb.encode(base + ROLES[k], src[k], fmt[k], max_size) for k in src}, src


SETUP2 = """<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<SSetupData>
  <deviceName>@PACK@</deviceName>
  <datFile>content.xml</datFile>
  <timeStamp />
  <nameHash>@PACK@</nameHash>
  <contentChangeSets />
  <contentChangeSetGroups>
    <Item>
      <NameHash>GROUP_DEFAULT</NameHash>
      <ContentChangeSets>
        <Item>@PACK@_models</Item>
      </ContentChangeSets>
    </Item>
  </contentChangeSetGroups>
  <startupScript />
  <type>EXTRACONTENT_LEVEL_PACK</type>
  <order value="100" />
  <minorOrder value="0" />
  <dependencyPackHash />
  <requiredVersion />
  <subPackCount value="0" />
  <platformDataUnderRoot value="false" />
</SSetupData>
"""
CONTENT = """<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<CDataFileMgr__ContentDef>
  <contentSets />
  <includedSets />
  <includedChangesets>
    <Item>
      <loadPath>$(root)/changesets/models.meta</loadPath>
      <changesetIncludeFlags>kDefault</changesetIncludeFlags>
    </Item>
  </includedChangesets>
</CDataFileMgr__ContentDef>
"""
CHANGESET = """<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<CDataFileMgr__ContentChangeSetDef>
  <id>@PACK@_models</id>
  <registrationGroup />
  <fileList>
@FILES@  </fileList>
  <flags>Default</flags>
  <changesetIncludeFlags />
  <mapAddAtPhase value="0" />
  <mapRemoveAtPhase value="0" />
  <executionConditions>
    <activeChangesetConditions />
    <genericConditions />
  </executionConditions>
</CDataFileMgr__ContentChangeSetDef>
"""
FILE_ITEM = """    <Item>
      <filename>{name}</filename>
      <fileType>{type}</fileType>
      <flags>Persistent</flags>
      <contents>CONTENTS_DEFAULT</contents>
    </Item>
"""


@dataclass
class Item:
    """One item of a pack; every id is a hash of a name made from `base`."""
    base: str
    label: str                                      # what the mod calls it
    colour: int                                     # average ARGB of the colour texture
    credit: str                                     # who made the model, and its licence
    drawable: tuple[bytes, bytes]                   # system and graphics segment
    textures: dict[str, "ttpf_build.PoolTexture"]   # by role
    wardrobe: dict                                  # see wardrobe_of
    cloth: tuple[list[int], list[int]] | None = None        # file ids of its cloths, and of what belongs to them, its fur too
    parts: dict[str, tuple[bytes, bytes]] = field(default_factory=dict)     # own ones among those: see PARTS

    @property
    def key(self) -> int:
        return db.joaat(self.base)

    @property
    def model_name(self) -> str:
        return self.base + "_hc_un_full"

    @property
    def lods(self) -> tuple[str, str]:
        """The far and the near model. The game paints blood and dirt only on pieces that have them (seen in the game)."""
        return self.model_name + "+lo", self.model_name + "+hi"


PARTS = ("cloth1", "cloth2", "cloth3", "cloth4", "fur1", "fur2", "fur3", "fur4")       # names of an item's own resources, after its base


def part_name(base: str, part: str) -> str:
    if part not in PARTS:
        raise PackError(f"an item can't have a part {part}")
    return f"{base}_{part}"


def one_line(text: str) -> str:
    return " ".join(text.split())


def write_list(pack: str, items: list[Item]) -> bytes:
    """Tab-separated UTF-8. Kept uncompressed at the start of the archive, so the mod needs no unpacker."""
    # The last word tells the mod that this pack must be in before the game reads its asset maps.
    out = [f"viper-pack\t1\t{pack}" + ("\tcloth" if any(i.cloth for i in items) else "")]
    for i in items:
        tex = ",".join(f"{asset_id(i.base + e):016X}" for e in ROLES.values())
        out.append("\t".join(("item", f"{i.key:08X}", i.base, i.label, f"{i.colour:08X}", f"{i.wardrobe['style']:08X}",
                              f"{asset_id(i.model_name):016X}", tex, i.credit)))
    return ("\n".join(out) + "\n\0").encode()        # the zero ends it for the mod


def pack_files(pack: str, items: list[Item]) -> tuple[bytes, dict[str, File]]:
    """The .ttpf, and the files that go into the archive by path."""
    models, albedo, normals, materials, catalogue = {}, {}, [], {}, []
    for i in items:
        key = {r: asset_id(i.base + e) for r, e in ROLES.items()}
        material, model = asset_id(i.base + "_m"), asset_id(i.model_name)
        w = i.wardrobe
        models[model] = {"shader": PED_STANDARD, "tags": w["model_tags"], "lods": tuple(asset_id(n) for n in i.lods)}
        albedo[key["diffuse"]] = i.colour
        normals.append(key["normal"])
        materials[material] = {SPEC_KEY: key["spec"], SPEC2_KEY: key["spec2"]}
        catalogue.append({"key": i.key, "slot": w["slot"], "category": w["category"], "tags": w["tags"], "states": [{
            "name": w["style"], "kit_layer": w["kit_layer"], "layers": w["layers"], "to_states": w.get("to_states", []), "tags": w["state_tags"],
            "drawable": model, "albedo": key["diffuse"], "normal": key["normal"], "material": material}]})
    # Both levels are the model itself for now. As in the game, they have no registry or cloth rows of their own.
    archive = build_flat_archive(
        sorted((Resource(n, 4, *i.drawable) for i in items for n in (i.model_name, *i.lods)), key=lambda r: asset_id(r.name)), load_section_b())
    names = [(f"{pack}:/{pack}_models.rpf", "RPF_FILE"),
             (f"{POOL_DEVICE}:/{pack}", "TILED_TEXTURE_FILE"),          # the loader adds .ttpf itself
             (f"{pack}:/{pack}_registry.zmt", "METAPED_ASSETS"),
             (f"{pack}:/{pack}_textures.zmt", "METAPED_ASSETS"),
             (f"{pack}:/{pack}_items.zmt", "CHARACTER_KITS")]
    rows_of_cloth = {asset_id(i.model_name): i.cloth for i in items if i.cloth}
    if rows_of_cloth:
        names.insert(1, (f"{pack}:/{pack}_cloth.rpf", "RPF_FILE"))
    if any(i.parts for i in items):
        names.insert(1, (f"{pack}:/{pack}_parts.rpf", "RPF_FILE"))
    files = {
        f"{pack}_models.rpf": archive,
        f"{pack}_registry.zmt": pso_build.model_registry(models),
        f"{pack}_textures.zmt": pso_build.texture_registry(albedo, normals, materials),
        f"{pack}_items.zmt": pso_build.catalogue(catalogue),
        "setup2.xml": SETUP2.replace("@PACK@", pack).encode(),
        "content.xml": CONTENT.encode(),
        "changesets/models.meta": CHANGESET.replace("@PACK@", pack).replace(
            "@FILES@", "".join(FILE_ITEM.format(name=n, type=t) for n, t in names)).encode(),
        LIST: write_list(pack, items),
    }
    if rows_of_cloth:
        files[f"{pack}_cloth.rpf"] = build_flat_archive(
            [Resource(f"{pack}_cloth_map", cloth_build.MAP_TYPE, cloth_build.build_map(rows_of_cloth),
                      by_name32=True, version=cloth_build.MAP_VERSION)], load_section_b())
    own = sorted((Resource(part_name(i.base, n), groom_build.GROOM_TYPE, *seg, version=groom_build.GROOM_VERSION)
                  for i in items for n, seg in i.parts.items()), key=lambda r: asset_id(r.name))
    if own:
        files[f"{pack}_parts.rpf"] = build_flat_archive(own, load_section_b())
    pool = ttpf_build.build([t for i in items for t in i.textures.values()])
    return pool, {n: File(n, d, plain=n == LIST) for n, d in files.items()}


def inside(img: bytes) -> dict[int, tuple]:
    return {name: (kind, data, w0, w1) for kind, name, data, w0, w1 in rows(img)}


def file_id(path: str) -> int:
    f = File(path, b"x")
    f.encode()
    return asset_id(f.name)


def segments(stored: bytes, w0: int, w1: int) -> tuple[bytes, bytes]:
    """System and graphics segment of a resource that rpf9_flat wrote."""
    out, at = bytearray(), LEAD
    while at < len(stored):
        d = zlib.decompressobj()
        out += d.decompress(stored[at:])
        at += (len(stored) - at - len(d.unused_data) + 15) & ~15
    sys_size, gfx_size = w0 & ~15, w1 & ~15
    assert len(out) == sys_size + gfx_size, "resource size"
    return bytes(out[:sys_size]), bytes(out[sys_size:])


def read_wardrobe(items: bytes, registry: bytes) -> dict[int, dict]:
    """item -> what wardrobe_of gave when it was made, from the pack's own files."""
    import pso_read
    tags = pso_read.registry(registry)["tags"]
    out = {}
    for e in pso_read.items(items):
        s = e["states"][0]
        out[e["key"]] = {"slot": e["slot"], "category": e["category"], "tags": e["tags"], "style": s["name"], "kit_layer": s["kit_layer"],
                         "state_tags": s["tags"], "layers": s["layers"], "to_states": s["to_states"], "model_tags": tags[s["drawable"]]}
    return out


def tables(pack: str, got: dict, what: str) -> list[bytes]:
    """The pack's tables of one sort: <pack>_items.zmt, then _items2 and on, as the mod leaves them when it merges packs."""
    out = []
    while (n := file_id(f"{pack}_{what}{len(out) + 1 if out else ''}.zmt")) in got:
        out.append(got[n][1])
    return out


def cloth_rows(pack: str, got: dict) -> dict[int, tuple[list[int], list[int]]]:
    """The rows of the pack's asset map; a pack without cloth has none."""
    if file_id(pack + "_cloth.rpf") not in got:
        return {}
    (_, stored, w0, w1), = inside(got[file_id(pack + "_cloth.rpf")][1]).values()
    return cloth_build.read_map(segments(stored, w0, w1)[0])


def read_pack(path: str) -> list[Item]:
    """The items of a pack this tool wrote."""
    pack = pack_name(path)
    pool_path = path[:-4] + ".ttpf"
    for p in (path, pool_path):
        if not os.path.exists(p):
            raise PackError(f"no {p}: a pack is its .rpf and .ttpf together")
    got = inside(open(path, "rb").read())
    if file_id(LIST) not in got:
        raise PackError(f"{path}: has no {LIST}, so it isn't a pack of this tool (or it is of an older version): make it with `new`")
    lines = got[file_id(LIST)][1].decode().rstrip("\0").splitlines()
    head = lines[0].split("\t")
    if head[:2] != ["viper-pack", "1"]:
        raise PackError(f"{path}: made by another version of this tool ({lines[0]!r})")
    if head[2] != pack:
        raise PackError(f"{path}: this pack is called {head[2]}; its files can't be renamed")
    models, cloth = inside(got[file_id(pack + "_models.rpf")][1]), cloth_rows(pack, got)
    pool = ttpf_build.read(open(pool_path, "rb").read())
    own = inside(got[file_id(pack + "_parts.rpf")][1]) if file_id(pack + "_parts.rpf") in got else {}
    wardrobe = {}
    for catalogue, registry in zip(tables(pack, got, "items"), tables(pack, got, "registry"), strict=True):
        wardrobe |= read_wardrobe(catalogue, registry)
    items = []
    for line in lines[1:]:
        _, _, base, label, colour, _, model, _, credit = line.split("\t")
        _, stored, w0, w1 = models[int(model, 16)]
        tex = {}
        for role, end in ROLES.items():
            tex[role] = pool[asset_id(base + end)]
            tex[role].name = base + end
        parts = {n: segments(*own[asset_id(part_name(base, n))][1:]) for n in PARTS if asset_id(part_name(base, n)) in own}
        items.append(Item(base, label, int(colour, 16), credit, segments(stored, w0, w1), tex, wardrobe[db.joaat(base)], cloth.get(int(model, 16)), parts))
    return items


def write_pack(path: str, items: list[Item]) -> None:
    """Writes both files whole beside the old ones, then swaps them in."""
    pool, files = pack_files(pack_name(path), items)
    whole = build_flat_archive(sorted(files.values(), key=lambda f: file_id(f.path)), load_section_b())
    out = {path: whole, path[:-4] + ".ttpf": pool}
    for p, data in out.items():
        with open(p + ".new", "wb") as f:
            f.write(data)
    for p, data in out.items():
        os.replace(p + ".new", p)
        print(f"    wrote {p} ({len(data)} B)")


def pack_name(path: str) -> str:
    stem, ext = os.path.splitext(os.path.basename(path))
    # Names are hashed in lower case. The game keeps the pack's name in short strings: 13 letters is
    # the most that was seen to work with ":/" after it.
    if ext != ".rpf" or not re.fullmatch(r"[a-z0-9_]{3,13}", stem):
        raise PackError(f"{os.path.basename(path)}: a pack is called <name>.rpf, the name being 3 to 13 of a-z, 0-9 and _")
    return stem


def make_item(model: "glb_model.Model", mesh: "db.Mesh", base: str, wardrobe: dict, name: str = "", credit: str | None = None,
              max_texture: int = 2048) -> tuple[Item, dict, dict, list[int]]:
    """An item from a model whose `mesh` is where it is worn. Also the embedded textures, their sources and places."""
    for n in model.notes:
        print("    note:", n)
    size = mesh.pos.max(0) - mesh.pos.min(0)
    print(f"    {len(mesh.pos)} verts, {len(mesh.tri)} tris, {size[0]:.3f} x {size[1]:.3f} x {size[2]:.3f} m (width, depth, height)")

    print("[2] textures")
    tex, src = make_textures(base, model.material, max_texture)
    for k, t in tex.items():
        print(f"    {k:8s} {t.name:32s} {t.width}x{t.height} mips {t.mips} DXGI {t.dxgi} {len(t.pixels)} B")

    print(f"[3] drawable dictionary {base}_hc_un_full")
    sys_seg, gfx_seg, st = db.build(base + "_hc_un_full", mesh, tex)
    offsets = st.pop("texture_structs")
    print("   ", ", ".join(f"{k} {v}" for k, v in st.items()), f"| sys {len(sys_seg)} B, gfx {len(gfx_seg)} B")
    r, g, b, _ = images.mean(src["diffuse"])
    pool = {k: ttpf_build.encode(t.name, src[k], t.dxgi, max_texture) for k, t in tex.items()}
    item = Item(base, one_line(name or base), 0xFF << 24 | int(r) << 16 | int(g) << 8 | int(b),
                one_line(credit if credit is not None else model.credit), (sys_seg, gfx_seg), pool, wardrobe,
                (list(mesh.cloth.ids), []) if mesh.cloth else None)
    return item, tex, src, offsets


def hang(mesh: "db.Mesh", kind: str, bone: str | None = None) -> "db.Skin | None":
    """The bones a model moves with: its own weights, or one bone for the whole of it."""
    table = kinds_table()
    known = {db.joaat(b) for b in table["bones"]}
    if mesh.skeleton:
        known |= {db.joaat(b["name"]) for b in mesh.skeleton.bones}
    if not bone and mesh.skin:
        used = {mesh.skin.bones[i] for i in np.unique(mesh.skin.joints[mesh.skin.weights > 0])}
        if used <= known:
            return mesh.skin
        raise PackError(f"{len(used - known)} of the {len(used)} bones of this model aren't the game's: give it the weights of the game's body, or one bone")
    bone = bone or table["kinds"][kind]["bone"]
    if not bone:
        raise PackError(f"{kind} bends with the body, so the model needs weights of the game's bones (the Blender add-on copies them from the body), or one bone")
    if db.joaat(bone) not in known:
        raise PackError(f"the game's peds have no bone {bone}")
    if bone in ("SKEL_Head", "BM_Head"):
        return None                     # what the template does by itself; proven in the game
    n = len(mesh.pos)
    return db.Skin([db.joaat(bone)], np.zeros((n, 1), np.int64), np.ones((n, 1)))


def put_item(path: str, old: list[Item], base: str, replace: bool, make) -> tuple[bool, list[Item], tuple]:
    """Adds the item `make()` returns to the items `old` of a pack (none: a new pack) and checks the files."""
    pack_name(path)
    if not re.fullmatch(r"[a-z0-9_]{3,48}", base):        # hashed in lower case, and part of file names
        raise PackError(f"{base}: an item name is 3 to 48 of a-z, 0-9 and _")
    same = [i for i in old if i.key == db.joaat(base)]
    if same and not (replace and same[0].base == base):
        raise PackError(f"the pack has {same[0].base} already: use another name, or replace it")
    made = make()
    item = made[0]
    # A replaced item keeps its place.
    items = [item if i.key == item.key else i for i in old] if same else old + [item]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    print(f"[4] pack {pack_name(path)}, {len(items)} item(s)")
    write_pack(path, items)
    show(items)
    print("[5] verify")
    return check_pack(path, items, item, made[2]), items, made


def drop_item(path: str, base: str) -> bool:
    old = read_pack(path)
    keep = [i for i in old if i.base != base]
    if len(keep) == len(old):
        raise PackError(f"no {base} in this pack")
    if not keep:
        raise PackError("that is its only item: delete the two files instead")
    write_pack(path, keep)
    return check_pack(path, keep, None, {})


def merge_packs(path: str, sources: list[str]) -> bool:
    """One pack with the items of several. Every number is made from an item's name, not the pack's: a save finds them as before."""
    if os.path.exists(path) or os.path.exists(path[:-4] + ".ttpf"):
        raise PackError(f"{os.path.basename(path)} is there already: use another name")
    pack_name(path)
    items, where = [], {}
    for source in sources:
        for i in read_pack(source):
            if i.key in where:
                raise PackError(f"{i.base} is in both {where[i.key]} and {os.path.basename(source)}: remove it from one of them first")
            where[i.key] = os.path.basename(source)
            items.append(i)
    if len(set(where.values())) < 2:
        raise PackError("choose two packs or more")
    write_pack(path, items)
    return check_pack(path, items, None, {})


def show(items: list[Item]) -> None:
    for i in items:
        print(f"    {i.key:08X}  {i.base:28s} {i.label}" + (f"  ({i.credit})" if i.credit else ""))


def main() -> bool:
    ap = argparse.ArgumentParser(description="Wardrobe items of any kind from .glb/.gltf models, any number of them in one pack: <pack>.rpf + <pack>.ttpf")
    sub = ap.add_subparsers(dest="do", required=True)
    for do, text in (("new", "start a pack with this item"), ("add", "put one more item into a pack")):
        p = sub.add_parser(do, help=text)
        p.add_argument("pack", help="the archive, <name>.rpf; its textures are in <name>.ttpf beside it")
        p.add_argument("model", help=".glb or .gltf")
        p.add_argument("item", help="unique item name, e.g. mymask_mr1_viper_000 (mr1: regular man, fr1: regular woman)")
        p.add_argument("--kind", required=True, help="what it is and for whom, e.g. masksnovelty_m, tshirtcrewneck_f; see `kinds`")
        p.add_argument("--body", default="", help="build it is made for besides the kind's own: mr, mb, mo, fr, fb, fo (regular, big, old)")
        p.add_argument("--name", help="what the menu calls it")
        p.add_argument("--credit", help="author and licence (default: what the model file says)")
        p.add_argument("--place", choices=("fit", "keep"), default="fit",
                       help="fit: seat the model where items of its kind are; keep: it is made on the game's body already (needed for weights)")
        p.add_argument("--bone", help="hang the whole model on this bone, e.g. SKEL_L_Hand")
        p.add_argument("--yaw", type=float, default=0.0, help="turn about the vertical axis, degrees (180 if it faces backwards)")
        p.add_argument("--scale", type=float, help="fixed scale instead of the width of items of its kind")
        p.add_argument("--offset", type=float, nargs=3, default=(0, 0, 0), metavar=("X", "Y", "Z"), help="metres; Y is backwards, Z is up")
        p.add_argument("--max-texture", type=int, default=2048)
        if do == "add":
            p.add_argument("--replace", action="store_true", help="the pack has an item of this name: make it anew")
    p = sub.add_parser("merge", help="one new pack with the items of several; those stay as they are")
    p.add_argument("pack")
    p.add_argument("sources", nargs="+")
    sub.add_parser("list", help="what is in a pack").add_argument("pack")
    sub.add_parser("kinds", help="the kinds of items").add_argument("word", nargs="?", default="", help="only those with this in their name")
    p = sub.add_parser("remove", help="take an item out of a pack")
    p.add_argument("pack")
    p.add_argument("item")
    o = ap.parse_args()
    if o.do == "kinds":
        for name, k in kinds_table()["kinds"].items():
            if o.word in name:
                print(f"    {name:30s} {k['bone'] or 'weights':14s} like {k['count']} items of the game")
        return True
    path = os.path.abspath(o.pack)
    pack_name(path)

    if o.do == "merge":
        ok = merge_packs(path, [os.path.abspath(p) for p in o.sources])
        print("OK" if ok else "FAILED")
        return ok
    if o.do == "new":
        for p in (path, path[:-4] + ".ttpf"):
            if os.path.exists(p):
                raise PackError(f"{p} is there already: use `add`, or another name")
        old = []
    else:
        old = read_pack(path)
    if o.do == "list":
        show(old)
        return True
    if o.do == "remove":
        ok = drop_item(path, o.item)
        print("OK" if ok else "FAILED")
        return ok

    def make():
        print(f"[1] read {os.path.basename(o.model)}")
        model = glb_model.load(o.model)
        k = kinds_table()["kinds"][o.kind]
        placed.append(model.mesh if o.place == "keep" else glb_model.place(model.mesh, o.kind, k["box"], o.yaw, o.scale, o.offset))
        placed[0].skin = hang(placed[0], o.kind, o.bone)
        return make_item(model, placed[0], o.item, wardrobe, o.name, o.credit, o.max_texture)

    placed, wardrobe = [], wardrobe_of(o.kind, o.body)
    ok, items, (item, tex, src, offsets) = put_item(path, old, o.item, o.do == "add" and o.replace, make)
    game = os.environ.get("SIXNG_GAME")
    if not game or not os.path.exists(SIXNG):
        print("    SixNG check SKIPPED (set SIXNG_GAME and build external/SixNG)")
    else:
        # from the written archive: check what is on disk, not what we meant to write
        os.makedirs(WORK, exist_ok=True)
        inner = os.path.join(WORK, "models.rpf")
        with open(inner, "wb") as f:
            f.write(inside(open(path, "rb").read())[file_id(pack_name(path) + "_models.rpf")][1])
        ok = sixng_check(inner, game, item.model_name, len(items), placed[0], tex, offsets, src) and ok
    print(f"\n{'OK' if ok else 'FAILED'}: {path}")
    return ok


def check_pack(path: str, items: list[Item], new: Item | None, src: dict) -> bool:
    """Read the written pack back and follow every key of every item inside it."""
    import pso_read
    ok = []

    def say(good: bool, text: str) -> None:
        ok.append(good)
        print(f"    {'PASS' if good else 'FAIL'}: {text}")

    pack = pack_name(path)
    got, pool_raw = inside(open(path, "rb").read()), open(path[:-4] + ".ttpf", "rb").read()
    data = lambda end: got[file_id(pack + end)][1]
    models, maps = {}, {}
    for all_of, what in ((models, "registry"), (maps, "textures")):
        for raw in tables(pack, got, what):
            for name, rows_of in pso_read.registry(raw).items():
                all_of[name] = all_of[name] | rows_of if name in all_of else rows_of
    entries, pool = [e for raw in tables(pack, got, "items") for e in pso_read.items(raw)], pso_read.pool(pool_raw)
    say(read_pack(path) == items, f"all {len(items)} item(s) read back the same: model, textures, names")
    say(sorted(e["key"] for e in entries) == sorted(i.key for i in items) and not any(e["template"] for e in entries),
        "the catalogue has exactly these items, without a template")
    drawn = {n: r[1:] for n, r in inside(data("_models.rpf")).items()}
    want = {asset_id(i.model_name): tuple(asset_id(n) for n in i.lods) for i in items}
    say(models["lods"] == want and set(drawn) == {k for m, two in want.items() for k in (m, *two)}
        and all(drawn[k] == drawn[m] for m, two in want.items() for k in two),
        "one registry row each, with a far and a near model that are in the archive")
    broken = []
    for number, (_, stored, w0, w1) in inside(data("_models.rpf")).items():
        try:
            bones = db.read_skeleton(segments(stored, w0, w1)[0])
            if bones:
                bones.check()
        except db.PackError:
            broken.append(f"{number:016X}")
    say(not broken, "the game can delete every model's own bones when it unloads it" + "".join(f" (not {n})" for n in broken))
    soft, cloth = {asset_id(i.model_name): i.cloth for i in items if i.cloth}, cloth_rows(pack, got)
    shaders = {asset_id(i.model_name): db.shader_of(i.drawable[0]) for i in items}
    say(cloth == soft and all((s == db.PED_STANDARD_CLOTH) == bool(m in soft and soft[m][0]) for m, s in shaders.items()),
        f"{len(soft)} item(s) with simulated cloth or fur: each has its row in the pack's asset map, and those with cloth the shader for it")
    own = {asset_id(part_name(i.base, n)): i for i in items for n in i.parts}
    there = inside(data("_parts.rpf")) if own else {}
    say(set(there) == set(own) and all((w0 & 15) << 4 | (w1 & 15) == groom_build.GROOM_VERSION for _, _, w0, w1 in there.values())
        and all(k in i.cloth[0] + i.cloth[1] for k, i in own.items()), f"{len(own)} cloth(s) and fur(s) of its own are in the archive, of the right version, and named by their item's row")
    if soft:
        raw = data("_cloth.rpf")
        say(struct.pack("<Q", COL_JOAAT) in raw[:0x1000] and struct.pack("<I", db.joaat(pack + "_cloth_map")) in raw[:0x1000],
            "the asset map has its 32-bit name, without which the game passes over it")
        (_, _, w0, w1), = inside(raw).values()
        say((w0 & 15) << 4 | (w1 & 15) == cloth_build.MAP_VERSION, "the asset map has the version its store asks for")
    wanted, names = set(), {i.key: i for i in items}
    for e in entries:
        i, s = names[e["key"]], e["states"][0]
        mine = {asset_id(i.base + end) for end in ROLES.values()}
        keys = {s["albedo"], s["normal"], *maps["material"].get(s["material"], {}).values()}
        wanted |= keys
        say(s["drawable"] == asset_id(i.model_name) and s["drawable"] in models["models"] and s["albedo"] in maps["albedo"]
            and s["normal"] in maps["normals"] and keys == mine, f"{i.base}: model and 4 texture keys are its own and registered")
    say(wanted == set(pool), f"the {len(wanted)} texture keys are exactly the {len(pool)} textures of our pool")
    say(set(pso_read.streams(pool_raw).values()) == {True}, "the engine's own size rule holds for every pool texture")
    for k, t in (new.textures.items() if new else ()):
        w, h, dxgi, mip0 = pool[t.key]
        want = tb._encode_level(images.resize(src[k], w, h), dxgi)
        say(mip0 == want, f"pool texture {k}: {w}x{h} DXGI {dxgi}, unpacked mip 0 equals the encoded image")
    return all(ok)


def sixng_check(out: str, game: str, name: str, count: int, mesh, tex: dict, offsets: list[int], src: dict) -> bool:
    """Decode the archive with SixNG and compare mesh and pixels with the source."""
    stem = f"_pack_model_validate_{os.getpid()}_{int(time.time())}"
    tmp = os.path.join(game, stem + ".rpf")          # SixNG only opens archives inside the game folder
    work = os.path.join(WORK, "check", stem)
    common = ["--game", game, "--work", work, "--quiet"]
    res: list[bool] = []

    def say(ok: bool, text: str) -> None:
        res.append(ok)
        print(f"    {'PASS' if ok else 'FAIL'}: {text}")

    try:
        shutil.copyfile(out, tmp)
        # It names bones by the peds' common skeleton, which it finds through the index of the game's packs.
        index = os.path.join(HERE, "..", "work", "index", "packs.json")
        os.makedirs(os.path.join(work, "index"), exist_ok=True)
        if mesh.skin and os.path.exists(index):
            shutil.copyfile(index, os.path.join(work, "index", "packs.json"))
        run([SIXNG, "index", stem + ".rpf"] + common)
        run([SIXNG, "extract", stem + ".rpf", "--rtype", "dr", "--tex", "png", "--force", "--out", work] + common)
        found = {json.load(open(f, encoding="utf-8"))["name"]: os.path.dirname(f)
                 for f in glob.glob(os.path.join(work, "models", "**", "model.json"), recursive=True)}
        say(len(found) == count and name in found, f"{len(found)} drawable(s) of {count} decoded: {', '.join(sorted(found))}")
        if name in found:
            compare_mesh(os.path.join(found[name], "model.glb"), mesh, say)
            compare_textures(found[name], tex, offsets, src, say)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return all(res)


def compare_mesh(path: str, mesh, say) -> None:
    raw = open(path, "rb").read()
    jl = struct.unpack_from("<I", raw, 12)[0]
    g, blob = json.loads(raw[20:20 + jl]), raw[28 + jl:]
    q = g["meshes"][0]["primitives"][0]

    def acc(i, dt, nc):
        a = g["accessors"][i]
        v = g["bufferViews"][a["bufferView"]]
        return np.ndarray((a["count"], nc), dt, blob, v.get("byteOffset", 0) + a.get("byteOffset", 0),
                          (v.get("byteStride") or np.dtype(dt).itemsize * nc, np.dtype(dt).itemsize))
    p = acc(q["attributes"]["POSITION"], "<f4", 3).astype(float)
    p = np.stack([p[:, 0], -p[:, 2], p[:, 1]], 1)
    uv = acc(q["attributes"]["TEXCOORD_0"], "<f4", 2).astype(float)
    ia = g["accessors"][q["indices"]]
    t = acc(q["indices"], {5123: "<u2", 5125: "<u4"}[ia["componentType"]], 1).reshape(-1, 3).astype(np.int64)
    say(len(t) == len(mesh.tri), f"triangles {len(t)} of {len(mesh.tri)}")

    def soup(P, U, T):      # per-triangle corner data
        return np.concatenate([P[T], U[T]], -1)
    a, b = soup(p, uv, t), soup(mesh.pos, mesh.uv, mesh.tri)
    if len(a) != len(b):
        return
    # look up each source triangle among decoded ones with a centroid in the same or a neighbouring 1 mm cell
    cell = defaultdict(list)
    ca, cb = a.mean(1), b.mean(1)
    for i, c in enumerate(np.floor(ca[:, :3] / 1e-3).astype(int)):
        cell[tuple(c)].append(i)
    match = []                  # (decoded corner's vertex, source corner's vertex)
    worst_p = worst_u = 0.0
    miss = 0
    offs = [(x, y, z) for x in (0, -1, 1) for y in (0, -1, 1) for z in (0, -1, 1)]
    for i, c in enumerate(np.floor(cb[:, :3] / 1e-3).astype(int)):
        best = None
        for d in offs:
            for k in cell.get((c[0] + d[0], c[1] + d[1], c[2] + d[2]), ()):
                for r in range(3):      # same winding, any first corner
                    e = np.abs(np.roll(a[k], r, 0) - b[i])
                    s = (e[:, :3].max(), e[:, 3:].max())
                    if best is None or max(s[0] * 100, s[1]) < max(best[0] * 100, best[1]):
                        best, corners = s, np.roll(t[k], r)
        if best is None or best[0] > 2e-5 or best[1] > 5e-4:
            miss += 1
        else:
            worst_p, worst_u = max(worst_p, best[0]), max(worst_u, best[1])
            match += zip(corners.tolist(), mesh.tri[i].tolist())
    say(miss == 0, f"every triangle matches the source in place, UV and winding ({miss} missing; max error {worst_p * 1e6:.1f} um, uv {worst_u:.1e})")
    if mesh.skin and match:
        if not re.search(r"_[mf][rbo]1_", os.path.basename(os.path.dirname(path))):
            print("    note: bone weights not compared: SixNG reads them only if the item's name has _mr1_, _fr1_ or the like")
            return
        got = glb_model.load(path).mesh.skin
        if not got:
            say(False, "the decoded model has no bones")
            return
        every = sorted({*got.bones, *mesh.skin.bones})

        def dense(k):
            w = np.zeros((len(k.weights), len(every)))
            np.add.at(w, (np.arange(len(w))[:, None], np.searchsorted(every, k.bones)[k.joints]), k.weights)
            return w / np.maximum(w.sum(1, keepdims=True), 1e-9)
        pairs = np.array(match)
        want = dense(mesh.skin)
        eighth = -np.sort(-want, axis=1)[:, 7:8] if len(every) > 8 else 0.0
        want = np.where(want >= np.maximum(eighth, 1e-9), want, 0.0)        # the game keeps 8 bones of a vertex
        want /= want.sum(1, keepdims=True)
        off = np.abs(dense(got)[pairs[:, 0]] - want[pairs[:, 1]]).max(1)
        say(off.max() < 0.02, f"bone weights of {len(pairs)} corners over {len(every)} bones match the source (max error {off.max():.4f}, mean {off.mean():.5f})")


def compare_textures(folder: str, tex: dict, offsets: list[int], src: dict, say) -> None:
    # tex_<struct offset>.png = every texture struct SixNG finds; <key>.png = resolved from a shader slot.
    # SixNG tests the header of the FOLLOWING record, so it never resolves the last slot (spec2),
    # on the game's own masks either.
    d = os.path.join(folder, "textures")
    keyed = [k for k, t in tex.items() if os.path.exists(os.path.join(d, f"{asset_id(t.name):016x}.png"))]
    say(set(keyed) >= set(tex) - {"spec2"}, f"shader slots resolve to our textures: {', '.join(keyed)}")
    for (role, t), at in zip(tex.items(), offsets):
        f = os.path.join(d, f"tex_{at:x}.png")
        if not os.path.exists(f):
            say(False, f"texture {role}: struct at {at:#x} not decoded")
            continue
        got = images.decode(open(f, "rb").read()).astype(float)
        want = images.resize(src[role], t.width, t.height).astype(float)
        ch = {"normal": 2}.get(role, 3)
        mse = ((got[..., :ch] - want[..., :ch]) ** 2).mean()
        psnr = 99.0 if mse == 0 else 10 * np.log10(255 ** 2 / mse)
        say(got.shape == want.shape and psnr > 25, f"texture {role}: {got.shape[1]}x{got.shape[0]}, PSNR {psnr:.1f} dB against the source")


if __name__ == "__main__":
    try:
        sys.exit(0 if main() else 1)
    except PackError as e:
        sys.exit(str(e))
