#!/usr/bin/env python3
"""build_kinds -- table of the wardrobe's kinds of items, for men and for women, from the game's own files.

A step of make_data.py; writes kinds.json, garments.json and volumes.json.

An item's data says where it is worn, what it hides and what it goes with. For every kind (T-shirt,
jeans, watch, hat ...) this finds the game's item that is most like all others of its kind, and
keeps those numbers. None of them names an item, a model or a texture; pack_model fills in ours.
The table is derived from game data: keep it out of the repository, like the rest of data/.
"""
from __future__ import annotations
import glob
import json
import os
import re
import struct
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cloth_build  # noqa: E402
import gamedata  # noqa: E402
import drawable_build as db  # noqa: E402
import pso_read  # noqa: E402
from rpf9_pack import PackError, asset_id  # noqa: E402

WORK = os.path.join(HERE, "_work", "kinds")            # make_data.py chooses another
CLOTH_MAP = "packs.rpf@113b56010"             # which garment has which cloths; the place is of the version the table is made with
KITS, REGISTRY = 0x8DCB4CF5, 0x1EDEE47E     # root structures of the two kinds of file
WORN_BY = 0x3A57A0FC                        # item tag: the bodies an item is for
STYLE_TAG = 0xA9473AB4                      # item tag: novelty mask, dust mask, crew neck ...
BODIES = {                                  # body -> the tag's value; first letter: man or woman
    "mr": 0x1C2B2213, "mb": 0xEC8426CF, "mo": 0x69BF94F9,
    "fr": 0x6D155A1B, "fb": 0x581034CE, "fo": 0x5C0BDD1F,
}
# Tried in the game with our own models; the rest is as good as the game's items, but not tried.
PROVEN = {"masksnovelty_m": 0xB93F835C}         # key of the item
# These have laces, chains or fur that SixNG doesn't list, which can't be told from volumes.
NO_VOLUMES = re.compile(r"^(cs_[a-z]+_)?(braceletchain|shoessneakers|jacketfur|jacketblouson)_|^hatbucket_fr1_007_")
# Not something to wear: parts of the ped itself that need other shaders, shop dummies, helpers.
SKIP = re.compile(r"^(mannequin|head$|hand$|feet$|eyes$|eyecap|teethmodular|legacy|sc[a-z]*hidden|tagname$|u$|s\d+$)")


class Game(pso_read.Psin):
    """The game's files have no usable root reference: the root is the block of the given type."""

    def __init__(self, path: str, root: int):
        self.b, self.types, self.at = open(path, "rb").read(), [], []
        o = 8
        while self.b[o + 8:o + 16] == b"\xAA" * 8:
            self.types.append(struct.unpack_from("<II", self.b, o))
            o += 16
        for _, n in self.types:
            o = (o + 15) & ~15
            self.at.append(o)
            o += n
        self.root = self.at[[t for t, _ in self.types].index(root)]


def extract() -> None:
    """The game's catalogue and registries of clothes: files with one of the two root structures."""
    if os.path.exists(os.path.join(WORK, "files.json")):
        return
    gamedata.sixng("extract", "packs", "--kind", "pso", "--raw", "--tex", "none", "-o", os.path.join(WORK, "pso"))
    files = {"kits": [], "registries": []}
    for f in sorted(glob.glob(os.path.join(WORK, "pso", "raw", "packs", "*.pso"))):
        head = open(f, "rb").read(4096)
        o = 8
        types = set()
        while head[o + 8:o + 16] == b"\xAA" * 8:
            types.add(struct.unpack_from("<I", head, o)[0])
            o += 16
        if head[:4] == b"PSIN" and KITS in types:
            files["kits"].append(f)
        elif head[:4] == b"PSIN" and REGISTRY in types:
            files["registries"].append(f)
    if not files["kits"] or not files["registries"]:
        raise PackError("the game's catalogue of clothes isn't where this tool looks for it: another version of the game?")
    files["kits"].sort(key=os.path.getsize, reverse=True)       # the main catalogue is the biggest by far
    found = gamedata.sixng("list", "packs", "--rtype", "dr", "--limit", "100000")["entries"]
    json.dump(sorted({e["name"] for e in found if e.get("name")}), open(os.path.join(WORK, "names.json"), "w"))
    json.dump(files, open(os.path.join(WORK, "files.json"), "w"))


def found_files(which: str) -> list[str]:
    return json.load(open(os.path.join(WORK, "files.json")))[which]


def items() -> list[dict]:
    """Every item of the main catalogue that has a model of its own; the first state with one."""
    p = Game(found_files("kits")[0], KITS)
    out = []
    for g in range(2):
        for i in p.array(p.root + 48 * g + 8, 88):
            states = p.array(i + 8, 184)
            for s in states:
                if not p.u("Q", s + 8)[0]:
                    continue
                state = {"name": p.u("I", s)[0], "kit_layer": p.u("I", s + 64)[0], "tags": p.tag_map(s + 160),
                         "others": [p.u("I", x)[0] for x in p.array(s + 72, 4)],
                         "layers": {p.u("I", e)[0]: p.b[e + 4:e + 36].hex() for e in p.sorted_map(s + 88, 36)}}
                slot, _, _, _, _, category, _ = p.u("IIBBBBI", i + 24)
                out.append({"key": p.u("I", i)[0], "model": p.u("Q", s + 8)[0], "states": len(states), "slot": slot,
                            "category": category, "tags": p.tag_map(i + 40), "state": state})
                break
    return out


def model_tags() -> dict[int, dict[int, list[int]]]:
    out = {}
    for f in found_files("registries"):
        p = Game(f, REGISTRY)
        out.update({k: p.tag_map(v) for k, v in p.hash_map(p.root, 64).items()})
    return out


def features(i: dict) -> set:
    tags = lambda which, t: {(which, k, v) for k, vs in t.items() for v in vs}
    return (tags("item", i["tags"]) | tags("model", i["model_tags"]) | tags("state", i["state"]["tags"])
            | {("layer", k) for k in i["state"]["layers"]} | {("kit", i["state"]["kit_layer"]), ("style", i["state"]["name"])})


def typical(group: list[dict]) -> dict:
    """The item most like the others; one state is better, as ours have one."""
    f = [features(i) for i in group]
    score = [sum(len(a & b) / len(a | b) for b in f) for a in f]
    top = max(score)
    close = [n for n, s in enumerate(score) if s >= top * 0.95]
    return group[min(close, key=lambda n: (group[n]["states"], -score[n], group[n]["key"]))]


def shared_bones() -> dict[int, str]:
    """Bones every grown ped has: those two very different characters have in common."""
    both = []
    for who in ("player_story000_00", "player_story000_01"):
        f = os.path.join(WORK, who + ".glb")
        if not os.path.exists(f):
            # --cloth has SixNG find which garment has which cloths as well (cloth_links.json).
            gamedata.sixng("outfit", who, "--parts", "head_[mf]r1_[a-z]+_000_m$", "--cloth", "-o", f)
        b = open(f, "rb").read()
        g = json.loads(b[20:20 + struct.unpack_from("<I", b, 12)[0]])
        both.append({g["nodes"][j]["name"] for s in g["skins"] for j in s["joints"]})
    return {db.joaat(n): n for n in sorted(both[0] & both[1])}


def look(name: str, entry: dict, bones: dict[int, str]) -> dict:
    """Where the game's model is, and the bone that carries most of it."""
    raw = open(next(iter(glob.glob(os.path.join(WORK, "models*", "raw", "packs", f"{name}_{entry['off']:x}.rsc")))), "rb").read()
    sizes = [s[2] for s in entry["streams"]]
    size = sizes[0] + (sizes[1] if sizes[0] == 0x10000 else 0)      # a system page over 64 KiB is in two pieces
    p, gfx = db.Page(raw[:size]), raw[size:]
    m = p.ptr(p.ptr(p.ptr(p.ptr(p.ptr(0x30)) + 0x50)))
    n = p.u("H", m + 0x14)
    palette = struct.unpack_from(f"<{n}I", p.b, p.ptr(m + 0x28))
    box = struct.unpack_from("<8f", p.b, p.ptr(m + 0x18))
    share, spread, whole = np.zeros(n), 0, 0
    for i in range(p.u("H", m + 0x10)):
        vb = p.ptr(p.ptr(p.ptr(m + 8) + 8 * i) + 8)
        layout, base = p.ptr(vb + 0x40), p.u("Q", vb + 0x18) & 0x0FFF_FFFF
        nv = p.u("I", layout + 0x138) >> 10
        if p.b[layout + 0xD0 + 31]:             # the unwrap for dirt: all in one place on things that take none
            uv = np.frombuffer(gfx, "<i2", 2 * nv, base + p.u("I", layout + 124)).reshape(nv, 2) / 32767 * struct.unpack_from("<f", gfx, base + 0x7C)[0]
            spread += nv * bool(np.ptp(uv, axis=0).min() > 0.3)
        whole += nv
        for w, j in ((16, 20), (17, 21)):
            if p.b[layout + 0xD0 + w]:
                a = np.frombuffer(gfx, np.uint8, 4 * nv, base + p.u("I", layout + 4 * w))
                # The wide form has the joint in the low 12 bits and something else above.
                b = np.frombuffer(gfx, np.uint8 if p.b[layout + 0xD0 + j] == 4 else "<u4", 4 * nv, base + p.u("I", layout + 4 * j)).astype(np.int64) & 0xFFF
                share += np.bincount(b[a > 0], a[a > 0], n)
    if not share.any():
        share[0] = 1                    # one bone: the vertices have no joints
    top = int(share.argmax())
    part = float(share[top] / share.sum())
    bone = bones.get(palette[top])
    if part <= 0.6:
        bone = None
    if bone is None and box[2] > 0.5:   # hangs on helper bones of its own (a hat): above the neck that is the head
        bone = "SKEL_Head"
    if bone == "Watch_Case":            # watches are drawn at the origin and put on the wrist by the game
        return {"box": None, "bone": None, "dirt": False}
    return {"dirt": bool(spread > whole / 2), "box": [round(v, 4) for v in (*box[:3], *box[4:7])], "bone": bone}


def add_models(kinds: dict, bones: dict[int, str]) -> int:
    names = sorted({k["like"] for k in kinds.values()})
    there = {os.path.basename(f).rsplit("_", 1)[0] for f in glob.glob(os.path.join(WORK, "models*", "raw", "packs", "*.rsc"))}
    parts = [p for p in ([n for n in names if n not in there][i::4] for i in range(4)) if p]
    if parts:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda i: gamedata.sixng("extract", "packs", "--name", f"^({'|'.join(parts[i])})$", "--rtype", "dr", "--raw", "--tex", "none",
                                          "--limit", "2000", "-o", os.path.join(WORK, f"models{i}")), range(len(parts))))
    index = json.load(open(os.path.join(gamedata.work, "index", "packs.json"), encoding="utf-8"))["entries"]
    entries = {}
    for e in index:
        if e.get("name") in names:
            entries.setdefault(e["name"], []).append(e)
    bad = 0
    for k in kinds.values():
        for e in entries.get(k["like"], []):
            try:
                k |= look(k["like"], e, bones)
                break
            except (AssertionError, StopIteration, ValueError, struct.error, KeyError):
                continue
        else:
            bad += 1
            k |= {"box": None, "bone": None, "dirt": False}
    return bad


def cloth_map() -> dict[int, tuple[list[int], list[int]]]:
    """Garment -> ids of its cloths, and of its fur and collision volumes."""
    page = lambda: glob.glob(os.path.join(WORK, "cloth_map", "raw", "packs", "*.rsc"))
    if not page():
        gamedata.sixng("extract", "packs", "--id", CLOTH_MAP, "--raw", "--tex", "none", "-o", os.path.join(WORK, "cloth_map"))
    if not page():
        raise PackError("the game's map of cloths isn't where this tool looks for it: another version of the game?")
    return cloth_build.read_map(open(page()[0], "rb").read())


def volumes(garments: dict) -> dict[str, list[int]]:
    """Kind -> the shapes that keep cloth out of the body, of its garment with the most of them.

    A garment's row lists its fur first and its volumes last. SixNG knows the fur of hair and beards, and how many
    of a row's ids are none; what it doesn't know has none, but for NO_VOLUMES."""
    links = os.path.join(gamedata.work, "index", "hair_links.json")
    if not os.path.exists(links):       # made on the way when SixNG is asked for the fur of anything
        gamedata.sixng("extract", "packs", "--name", f"^{db.TEMPLATE_NAME}$", "--rtype", "dr", "--hair", "--tex", "none", "--lod", "0", "-o", os.path.join(WORK, "hair"))
    known = json.load(open(links, encoding="utf-8"))
    if not known.get("exact"):
        raise PackError("SixNG can't read which garment has which fur in this copy of the game")
    fur, rows, out = known["links"], cloth_map(), {}
    for name, g in sorted(garments.items()):
        rest = rows.get(asset_id(name), ([], []))[1]
        about = fur.get(f"{asset_id(name):016x}")
        if about:
            rest = rest[len(rest) - about[0]["missing"]:]
        elif NO_VOLUMES.match(name):
            continue
        if len(rest) > len(out.get(g["kind"], [])):
            out[g["kind"]] = rest
    return out


def cloths() -> dict[str, dict]:
    """Garment -> its cloths: file ids for a pack, and places in packs.rpf for reading them."""
    links, rows, out, odd = os.path.join(gamedata.work, "index", "cloth_links.json"), cloth_map(), {}, 0
    for name, g in json.load(open(links, encoding="utf-8"))["by_garment"].items():
        ids, rest = rows.get(asset_id(name), ([], []))
        at = g.get("cloth_offs", [])
        # Both lists are in the order of the garment's vertices only if none is missing.
        if ids and len(ids) == len(at):
            out[name] = {"ids": ids, "rest": rest, "at": [f"{o:x}" for o in at]}
        else:
            odd += 1
    print(f"{len(out)} garments with cloth, {odd} left out")
    return out


def write_garments(groups: dict, kinds: dict, keys: set[int]) -> dict:
    out = {}
    for (word, body), group in groups.items():
        for i in sorted(group, key=lambda i: (not i["state"]["layers"], i["states"], i["key"])):
            clean = lambda t: {k: [v for v in vs if v not in keys] for k, vs in t.items()}      # some name items of the game
            out.setdefault(i["name"], {"kind": f"{word}_{body}", "slot": i["slot"], "category": i["category"], "tags": clean(i["tags"]),
                                       "state": i["state"] | {"tags": clean(i["state"]["tags"])}, "model_tags": clean(i["model_tags"])})
    out = {n: g for n, g in out.items() if g["kind"] in kinds and "_full" in n}
    for n, c in cloths().items():
        if n in out:
            out[n]["cloth"] = c
    for k in kinds.values():
        k["soft"] = 0
    for g in out.values():
        kinds[g["kind"]]["soft"] += "cloth" in g        # how many of a kind have cloth
    json.dump(out, open(os.path.join(gamedata.folder, "garments.json"), "w"), separators=(",", ":"), sort_keys=True)
    return out


def main() -> None:
    extract()
    names = {asset_id(n): n for n in json.load(open(os.path.join(WORK, "names.json")))}
    tags, groups, unnamed = model_tags(), defaultdict(list), 0
    for i in items():
        name = names.get(i["model"], "")
        m = re.search(r"(?:^|_)([a-z]+)_([mf][rbo])1_", name)
        if not m or not i["slot"] or i["model"] not in tags:
            unnamed += 1
            continue
        if SKIP.match(m[1]):
            continue
        i |= {"name": name, "model_tags": tags[i["model"]]}
        groups[m[1], m[2][0]].append(i)
    # The slot of most items of a word is its slot: a scarf worn as a belt doesn't make scarves belts.
    out = {}
    for (word, body), group in sorted(groups.items()):
        slot = Counter(i["slot"] for i in group).most_common(1)[0][0]
        same = [i for i in group if i["slot"] == slot]
        whole = [i for i in same if i["name"].endswith("_full")]
        # The game hides what is under an item in one of two ways, never both: masks of parts in the item,
        # or rules by tags. Only the masks can be edited, and only they were tried with our items.
        same = whole or same
        t = typical([i for i in same if i["key"] == PROVEN.get(f"{word}_{body}")] or [i for i in same if i["state"]["layers"]] or same)
        out[f"{word}_{body}"] = {
            "like": t["name"], "count": len(same), "masks": bool(t["state"]["layers"]), "slot": t["slot"], "category": t["category"], "tags": t["tags"],
            "state": t["state"], "model_tags": t["model_tags"],
        }
    # A kind whose items all use rules takes the masks way of its nearest neighbour in the slot,
    # and keeps the tag that says which style of clothes it is.
    for name, kind in out.items():
        if kind["masks"]:
            continue
        near = [k for n, k in out.items() if n[-1] == name[-1] and k["slot"] == kind["slot"] and k["masks"] and "masks_of" not in k]
        if near:
            same = lambda k: len(os.path.commonprefix([k["like"].split("_")[0], name]))
            n = max(near, key=lambda k: (same(k), k["count"]))
            tags = dict(n["tags"])
            if STYLE_TAG in kind["tags"]:
                tags[STYLE_TAG] = kind["tags"][STYLE_TAG]
            kind |= {"masks": True, "masks_of": n["like"], "tags": tags, "state": n["state"], "model_tags": n["model_tags"], "category": n["category"]}
    keys = {i["key"] for g in groups.values() for i in g}
    named = {v for k in out.values() for t in (k["tags"], k["model_tags"], k["state"]["tags"]) for vs in t.values() for v in vs} & keys
    if named:
        raise PackError(f"tags name items of the game: {[f'{v:08X}' for v in named]}")
    os.makedirs(gamedata.folder, exist_ok=True)
    kinds_json = os.path.join(gamedata.folder, "kinds.json")
    bones = shared_bones()
    bad = add_models(out, bones)
    garments = write_garments(groups, out, keys)
    shapes = volumes(garments)
    json.dump(shapes, open(os.path.join(gamedata.folder, "volumes.json"), "w"), sort_keys=True)
    print(f"{len(garments)} garments; {len(shapes)} kinds with collision volumes")
    json.dump({"bodies": BODIES, "bones": sorted(bones.values()), "kinds": out}, open(kinds_json, "w"), indent=0, sort_keys=True)
    print(f"{len(bones)} bones; {sum(bool(k['bone']) for k in out.values())} kinds hang on one bone; {bad} without a readable model")
    print(f"{len(out)} kinds ({sum(k.endswith('_m') for k in out)} for men, {sum(k.endswith('_f') for k in out)} for women) "
          f"from {sum(len(g) for g in groups.values())} items; {sum(k['masks'] for k in out.values())} kinds hide by masks; {unnamed} items without a known model name left out; {os.path.getsize(kinds_json)} B")

