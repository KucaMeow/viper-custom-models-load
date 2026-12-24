# SPDX-License-Identifier: GPL-3.0-or-later
"""Own wardrobe items: dress a character of the game in Blender and write the item into a pack.

A pack (<name>.rpf + <name>.ttpf) is what the game loads. The files are written by the packer in
`packer/`, the same modules as the command line tool (tools/pack_model.py): nothing of the format
is here. This file loads the character, reads the scene and calls the packer.
"""

import io
import json
import os
import re
import struct
import sys
import tempfile
from contextlib import redirect_stdout

import bmesh
import bpy
import numpy as np
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy_extras.io_utils import ExportHelper, ImportHelper
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import main as am

PERSON = "am_person"                # on every object of the loaded character: "body", "self" or "clothes"
ROOM, WORN = "AM character", "AM character's clothes"
BUILDS = {"mr1": "Man", "mb1": "Big man", "mo1": "Old man", "fr1": "Woman", "fb1": "Big woman", "fo1": "Old woman"}
# Parts of the character itself; everything else it wears.
SELF = re.compile(r"(^|_)(hand|feet|head|teeth[a-z]*|eyecap[a-z]*|hair[a-z]*|brows[a-z]*|lashes[a-z]*|beard[a-z]*|mustache[a-z]*|chin[a-z]*|"
                  r"fingernails[a-z]*|toenails[a-z]*|body(hair)?[a-z]*|leghair[a-z]*|chesthair[a-z]*|genital[a-z]*)_[mf][a-z]+1_")
WORDS = ("tshirt", "shirt", "tanktop", "sweatshirt", "hoodie", "jacket", "gilet", "vest", "pants", "shorts", "skirt", "dress", "swimsuit", "shoes",
         "boots", "socks", "gloves", "hat", "helmet", "masks", "wrap", "bandana", "shades", "specs", "goggles", "headphones", "necklace", "bracelet",
         "watch", "rings", "piercinginv", "piercings", "bagstrap", "backpack", "beltattachment", "armor", "bra", "undies", "basetops", "basebottoms",
         "lingerie", "bodice", "bodysuit", "fullbody", "costume", "wigs", "hair", "beard", "mustache", "brows", "lashes", "towel", "apron", "holsters")


# --- The packer ------------------------------------------------------------------------------


def packer():
    """The packer's modules, with pictures read by Blender: its Python has no Pillow."""
    if packer.module is None:
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "packer")
        if here not in sys.path:
            sys.path.append(here)
        import images
        import pack_model

        images.decode = decode_picture
        packer.module = pack_model
    import gamedata

    folder = am.data_folder(bpy.context)
    if gamedata.folder != folder:
        gamedata.folder = folder
        forget_tables()
    return packer.module


packer.module = None


def forget_tables():
    """They are read again when they are needed."""
    packer.module.kinds_table.cache = packer.module.garments_table.cache = None
    if forget_tables.also:
        forget_tables.also()


forget_tables.also = None


def decode_picture(data):
    """Bytes of a .png, .jpg ... -> rows from the top, 8 bits RGBA."""
    kind = ".png" if data[:4] == b"\x89PNG" else ".jpg" if data[:2] == b"\xff\xd8" else ".webp"
    f = tempfile.NamedTemporaryFile(suffix=kind, delete=False)
    try:
        f.write(data)
        f.close()
        image = bpy.data.images.load(f.name, check_existing=False)
        try:
            # The numbers of the file as they are.
            image.colorspace_settings.name = "Non-Color"
            image.alpha_mode = "CHANNEL_PACKED"
            w, h = image.size
            if not w or not h:
                raise RuntimeError("A picture of the material can't be read")
            a = np.empty(w * h * 4, np.float32)
            image.pixels.foreach_get(a)
        finally:
            bpy.data.images.remove(image)
    finally:
        os.unlink(f.name)
    return np.clip(np.round(a.reshape(h, w, 4)[::-1] * 255), 0, 255).astype(np.uint8)


def kinds():
    return packer().kinds_table()["kinds"]


def kind_label(name):
    word = name.rsplit("_", 1)[0]
    first = next((w for w in sorted(WORDS, key=len, reverse=True) if word.startswith(w)), None)
    if not first:
        return word
    rest = word[len(first):]
    return f"{first}: {rest}" if rest else first


def fill_kinds(tools, sex):
    tools.kinds.clear()
    try:
        names = [k for k in kinds() if k.endswith("_" + sex)]
    except Exception:           # no table: the panel says so
        return
    for name in sorted(names, key=kind_label):
        k = tools.kinds.add()
        k.name, k.kind = kind_label(name), name


def kind_of(tools):
    """The chosen kind as the packer calls it, or ''."""
    k = tools.kinds.get(tools.kind)
    return k.kind if k else ""


# --- The character ---------------------------------------------------------------------------


def people():
    """Characters of the game: [{"model", "fit", "about"}]."""
    if people.cache is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "people.json"), encoding="utf-8") as f:
                people.cache = json.load(f)
        except (OSError, ValueError):
            people.cache = []
    return people.cache


people.cache = None


def persons(context, what=None):
    return [o for o in context.scene.objects if o.get(PERSON) and (what is None or o[PERSON] == what)]


def person_build(tools):
    """mr, mb ... of the loaded character."""
    return tools.build[:2]


def glb_meshes(path):
    """Names of the meshes in a .glb."""
    with open(path, "rb") as f:
        size = struct.unpack("<5I", f.read(20))[3]
        return [n.get("name", "") for n in json.loads(f.read(size))["nodes"] if "mesh" in n]


def collection(context, name, parent=None):
    c = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    parent = parent or context.scene.collection
    if name not in parent.children:
        parent.children.link(c)
    return c


def drop_person(context):
    for o in persons(context):
        bones = o.data if o.type == "ARMATURE" else None
        bpy.data.objects.remove(o)
        if bones and not bones.users:
            bpy.data.armatures.remove(bones)


def sixng_character(context, model, outfit):
    """Has SixNG write the character in one of its outfits; returns the .glb."""
    if not re.fullmatch(r"[A-Za-z0-9_]+", model):
        raise RuntimeError("A character's name has only letters, digits and _")
    folder = os.path.join(am.work_folder(context), "characters", f"{model}_{outfit}")
    path = os.path.join(folder, "character.glb")
    if os.path.isfile(path):
        return path
    os.makedirs(folder, exist_ok=True)
    args = ["outfit", model, "--look", str(outfit), "-o", path]
    r = am.run_sixng(context, args)
    if not r.get("ok") and "texture-users" in str(r.get("error", "")):
        # An index it needs once.
        made = am.run_sixng(context, ["texture-users"], seconds=600)
        if not made.get("ok", True):
            raise RuntimeError("SixNG can't index the wardrobe: " + str(made.get("error", ""))[:200])
        r = am.run_sixng(context, args)
    if not r.get("ok") or not os.path.isfile(path):
        raise RuntimeError("SixNG can't make this character: " + str(r.get("error", ""))[:200])
    return path


def bring_person(context, path, build):
    """Imports the character: the whole body with its parts, the head and so on, and the clothes apart."""
    room = collection(context, ROOM)
    worn = collection(context, WORN, room)

    def put(o, what, where):
        for c in list(o.users_collection):
            c.objects.unlink(o)
        where.objects.link(o)
        o[PERSON] = what

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    skins, skeleton = {}, None
    for o in [o for o in bpy.data.objects if o not in before]:
        if o.type == "ARMATURE":
            o.name = "AM skeleton"
            put(o, "self", room)
            skeleton = o
            continue
        part = re.match(r"(hand|feet)_[mf][a-z]+1_\d+_nude", o.name)
        if part and o.data.materials:
            skins[part[1]] = o.data.materials[0]
        if part or o.type != "MESH" or o.name.startswith("Icosphere"):
            # Its body lacks what its clothes cover: the whole one comes below.
            bpy.data.objects.remove(o)
            continue
        o[am.BASE] = True           # never taken for the player's own model
        o.hide_select = True
        put(o, *(("self", room) if SELF.search(o.name) else ("clothes", worn)))
    for o in am.load_bodies(context, build):
        put(o, "body", room)
        skin = skins.get("hand" if o[am.LAYER] == "upper" else "feet")
        if skin:
            o.data.materials.clear()
            o.data.materials.append(skin)
        if skeleton:
            o.modifiers.new("AM movement", "ARMATURE").object = skeleton
        am.show_hidden(o)
    if skeleton:
        skeleton.hide_set(True)
    context.scene.am_packs.build = build


def show_clothes(context):
    layer = context.view_layer.layer_collection.children.get(ROOM)
    layer = layer and layer.children.get(WORN)
    if layer:
        layer.hide_viewport = not context.scene.am_packs.clothes
        layer.collection.hide_render = layer.hide_viewport


def on_head(kind):
    """Hats, helmets, masks and scarves of the head: what hair has to make room for."""
    return bool(kind) and kinds()[kind]["slot"] in (0x9925C067, 0x119F1244, 0x7505EF42, 0xBF718B3A)


def hide_like_kind(context):
    """Hides the parts of the body that the game's items of the chosen kind hide."""
    tools = context.scene.am_packs
    kind = kind_of(tools)
    if not kind or not am.bodies(context):
        return
    pm = packer()
    layers = pm.wardrobe_of(kind, like=garment_name(context, pm))["layers"]
    for o in am.bodies(context):
        mask = layers.get(pm.UPPER if o[am.LAYER] == "upper" else pm.LOWER, b"")
        bits = int.from_bytes(mask, "little")
        o[am.HIDDEN] = [r for r in range(1, 257) if bits >> (r - 1) & 1]
        am.show_hidden(o)


def garments():
    from . import garments as module

    return module


def extras():
    from . import extras as module

    return module


def garment_name(context, pm):
    """The game's garment that the selected model has its bones from, or ''."""
    mine = am.models(context)
    name = mine[0].get(garments().GARMENT, "") if len(mine) == 1 else ""
    return name if name in pm.garments_table() else ""


# --- The model -------------------------------------------------------------------------------


def nearest_weights(context, obj, sources, extra=()):
    """For every vertex of `obj`, the bones and weights of the nearest place on the sources.
    Only bones that every character has are taken, and those named in `extra`."""
    points, faces, rows, names = [], [], [], {}
    known = {*packer().kinds_table()["bones"], *extra}
    for s in sources:
        s.data.calc_loop_triangles()
        first = len(points)
        points += [s.matrix_world @ v.co for v in s.data.vertices]
        faces += [tuple(first + i for i in t.vertices) for t in s.data.loop_triangles]
        label = {g.index: g.name for g in s.vertex_groups if g.name in known}
        for v in s.data.vertices:
            rows.append({names.setdefault(label[g.group], len(names)): g.weight for g in v.groups if g.group in label and g.weight > 0})
    if not faces:
        raise RuntimeError("There is nothing to take the movement from")
    tree = BVHTree.FromPolygons(points, faces)
    out = np.zeros((len(obj.data.vertices), len(names)), np.float32)
    for v in obj.data.vertices:
        at, _, face, _ = tree.find_nearest(obj.matrix_world @ v.co)
        a, b, c = (points[i] for i in faces[face])
        n = (b - a).cross(c - a)
        area = n.length_squared
        if area < 1e-18:
            share = (1.0, 0.0, 0.0)
        else:
            u = (c - b).cross(at - b).dot(n) / area
            w = (a - c).cross(at - c).dot(n) / area
            share = (max(u, 0), max(w, 0), max(1 - u - w, 0))
        for i, k in zip(faces[face], share):
            for bone, weight in rows[i].items():
                out[v.index, bone] += weight * k
    empty = out.sum(1) <= 0
    if empty.any():
        raise RuntimeError(f"{int(empty.sum())} vertices are near a part without the common bones")
    # Eight bones are the most a vertex can have in the game.
    if out.shape[1] > 8:
        least = -np.partition(-out, 7, axis=1)[:, 7:8]
        out[out < least] = 0
    return list(names), out / out.sum(1, keepdims=True)


def PAINTS():
    g = garments()
    return g.CLOTH, g.CLEAN, g.FUR


def put_weights(obj, names, weights):
    for g in list(obj.vertex_groups):
        if g.name not in PAINTS():
            obj.vertex_groups.remove(g)
    for k, name in enumerate(names):
        used = np.nonzero(weights[:, k] > 0)[0]
        if len(used):
            g = obj.vertex_groups.new(name=name)
            for i in used.tolist():
                g.add([i], float(weights[i, k]), "REPLACE")


def read_material(context, material, pm):
    """The material as the packer wants it: written by Blender's own exporter on a small square."""
    import glb_model

    mesh = bpy.data.meshes.new("AM square")
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
    mesh.uv_layers.new(name="UVMap")
    if material:
        mesh.materials.append(material)
        # Nodes that name a UV map look for that name.
        for node in material.node_tree.nodes if material.use_nodes else ():
            if node.type == "UVMAP" and node.uv_map and node.uv_map not in mesh.uv_layers:
                mesh.uv_layers[0].name = node.uv_map
    square = bpy.data.objects.new("AM square", mesh)
    context.scene.collection.objects.link(square)
    selected, active = list(context.selected_objects), context.view_layer.objects.active
    folder = tempfile.mkdtemp(prefix="am_material_")
    path = os.path.join(folder, "square.glb")
    try:
        am.only(context, square)
        bpy.ops.export_scene.gltf(filepath=path, export_format="GLB", use_selection=True, export_skins=False, export_morph=False,
                                  export_animations=False, export_materials="EXPORT", export_image_format="AUTO")
        return glb_model.load(path)
    finally:
        bpy.data.objects.remove(square)
        bpy.data.meshes.remove(mesh)
        if os.path.exists(path):
            os.remove(path)
        os.rmdir(folder)
        for o in selected:
            o.select_set(True)
        context.view_layer.objects.active = active


def dirt_unwrap(context, shape, world):
    """An unwrap without overlaps for dirt and liquids: (corners, 2), in the order of the mesh's corners.
    The model's own can't serve: it may be tiled, mirrored or have places in common."""
    mesh = bpy.data.meshes.new_from_object(shape)
    mesh.transform(world)
    while mesh.uv_layers:
        mesh.uv_layers.remove(mesh.uv_layers[0])
    layer = mesh.uv_layers.new(name="AM dirt").name
    temp = bpy.data.objects.new("AM dirt", mesh)
    context.scene.collection.objects.link(temp)
    selected, active = list(context.selected_objects), context.view_layer.objects.active
    try:
        am.only(context, temp)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.reveal(select=False)
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=np.radians(75), island_margin=0.004)
        bpy.ops.object.mode_set(mode="OBJECT")
        uv = np.empty(2 * len(mesh.loops), np.float32)
        mesh.uv_layers[layer].data.foreach_get("uv", uv)
    finally:
        bpy.data.objects.remove(temp)
        bpy.data.meshes.remove(mesh)
        for o in selected:
            o.select_set(True)
        context.view_layer.objects.active = active
    uv = 0.01 + 0.98 * np.clip(uv.reshape(-1, 2), 0, 1)        # the corner is where the clean parts sit
    return np.stack([uv[:, 0], 1 - uv[:, 1]], 1)


def read_mesh(context, obj, pm, dirt=False):
    """The model as it stands in the scene, in the packer's form; the numbers of its materials; and what is
    painted on each vertex, by the name of the group. With `dirt` it also gets an unwrap for dirt and liquids."""
    import drawable_build as db

    # Modifiers count, but not the skeleton: the game bends the model itself.
    bend = [m for m in obj.modifiers if m.type == "ARMATURE" and m.show_viewport]
    for m in bend:
        m.show_viewport = False
    try:
        context.view_layer.update()
        shape = obj.evaluated_get(context.evaluated_depsgraph_get())
        around = dirt_unwrap(context, shape, obj.matrix_world.copy()) if dirt else None
        shape = obj.evaluated_get(context.evaluated_depsgraph_get())
        mesh = shape.to_mesh()
        mesh.calc_loop_triangles()
        world = np.array(obj.matrix_world)
        flip = np.linalg.det(world[:3, :3]) < 0
        get = lambda what, name, n, t: (lambda a: (what.foreach_get(name, a), a)[1])(np.empty(n, t))
        pos = get(mesh.vertices, "co", 3 * len(mesh.vertices), np.float32).reshape(-1, 3) @ world[:3, :3].T + world[:3, 3]
        loops = get(mesh.loops, "vertex_index", len(mesh.loops), np.int32)
        nrm = get(mesh.corner_normals, "vector", 3 * len(mesh.loops), np.float32).reshape(-1, 3) @ np.linalg.inv(world[:3, :3])
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-9)
        tri = get(mesh.loop_triangles, "loops", 3 * len(mesh.loop_triangles), np.int32).reshape(-1, 3)
        slots = set(get(mesh.loop_triangles, "material_index", len(mesh.loop_triangles), np.int32).tolist())
        if mesh.uv_layers.active:
            uv = get(mesh.uv_layers.active.data, "uv", 2 * len(mesh.loops), np.float32).reshape(-1, 2)
            uv = np.stack([uv[:, 0], 1 - uv[:, 1]], 1)
        else:
            uv = np.zeros((len(mesh.loops), 2), np.float32)
        names = [g.name for g in obj.vertex_groups]
        own = garments().own_bones(obj)
        known = {*pm.kinds_table()["bones"], *garments().bone_names(own)}
        weights = np.zeros((len(mesh.vertices), len(names)))
        paint = {k: np.zeros(len(mesh.vertices)) for k in PAINTS()}
        for v in mesh.vertices:
            for g in v.groups:
                if g.group < len(names) and names[g.group] in known:
                    weights[v.index, g.group] = g.weight
                elif g.group < len(names) and names[g.group] in paint:
                    paint[names[g.group]][v.index] = g.weight
        if dirt:
            clean = paint[garments().CLEAN]
            for p in mesh.polygons if clean.any() else ():
                if all(clean[v] > 0.5 for v in p.vertices):
                    around[p.loop_indices] = db.CLEAN
        shape.to_mesh_clear()
    finally:
        for m in bend:
            m.show_viewport = True
    if flip:
        tri = tri[:, ::-1]
    # One vertex per different corner, as the game has them.
    key = np.concatenate([loops[:, None], np.round(uv * 1e5), np.round(nrm * 1e3), *([np.round(around * 1e5)] if dirt else [])], 1)
    _, first, of = np.unique(key, axis=0, return_index=True, return_inverse=True)
    tri = of.reshape(-1)[tri].astype(np.int64)
    tri = tri[(tri[:, 0] != tri[:, 1]) & (tri[:, 1] != tri[:, 2]) & (tri[:, 0] != tri[:, 2])]
    skin = None
    w = weights[loops[first]]
    if w.any():
        skin = db.Skin([db.joaat(n) for n in names], np.tile(np.arange(len(names)), (len(first), 1)), w)
    return db.Mesh(pos[loops[first]].astype(float), nrm[first].astype(float), uv[first].astype(float), tri, skin, own,
                   around[first].astype(float) if dirt else None), slots, {k: v[loops[first]] for k, v in paint.items()}


def takes_dirt(tools):
    """Whether dirt and liquids show on the item: chosen, or as on the game's items of this kind."""
    return tools.dirt == "ON" or tools.dirt == "KIND" and bool(kinds().get(kind_of(tools), {}).get("dirt"))


def quiet(work):
    """Runs the packer without its report; returns (result, report)."""
    out = io.StringIO()
    with redirect_stdout(out):
        result = work()
    return result, out.getvalue()


def pack_path(tools):
    return os.path.abspath(bpy.path.abspath(tools.pack)) if tools.pack else ""


def refresh(context):
    """Reads the list of the pack's items."""
    tools = context.scene.am_packs
    tools.items.clear()
    path = pack_path(tools)
    if not path or not os.path.exists(path):
        return []
    items = packer().read_pack(path)
    for i in items:
        r = tools.items.add()
        r.name, r.label, r.about = i.base, i.label, f"{i.key:08X}  {i.credit}"
    tools.at = min(tools.at, len(items) - 1)
    return items


def item_name(tools):
    """The name inside the pack; its hash is the item's ID in the game, so it must not change later."""
    word = tools.item.strip().lower()
    if word:
        return word
    word = re.sub(r"[^a-z0-9]+", "", tools.label.lower()) or "item"
    return f"{word[:24]}_{tools.build}_viper_000"


# --- Settings --------------------------------------------------------------------------------


class AM_Kind(bpy.types.PropertyGroup):
    kind: StringProperty()


class AM_PackItem(bpy.types.PropertyGroup):
    label: StringProperty()
    about: StringProperty()


class AM_Person(bpy.types.PropertyGroup):
    build: StringProperty()
    about: StringProperty()


def kind_changed(self, context):
    try:
        hide_like_kind(context)
    except Exception as e:
        print("Appearance Menu:", e)
    context.scene.am_tools.own_hide = False


class AM_Packs(bpy.types.PropertyGroup):
    look_for: StringProperty(name="Find", description="A part of a character's name, or of what it wears. Empty: everyone")
    people: CollectionProperty(type=AM_Person)
    person_at: IntProperty()
    person: StringProperty(name="Character", description="The game's name of the character, such as player_story000_01 or cs_ali")
    outfit: IntProperty(name="Outfit", min=0, description="Which of the character's outfits; 0 is the first")
    build: StringProperty(default="mr1")
    clothes: BoolProperty(name="Its own clothes", description="Show what the character wears", update=lambda _, context: show_clothes(context))
    kinds: CollectionProperty(type=AM_Kind)
    kind: StringProperty(name="Kind", description="What the item is: where it is worn and what it goes with", update=kind_changed)
    bone: StringProperty(name="Bone", description="Hangs the whole model on one bone, such as SKEL_L_Hand. Empty: as items of this kind do")
    like: PointerProperty(type=bpy.types.Object, name="Move like", description="Take the movement from this piece. Empty: from the body",
                          poll=lambda _, o: o.type == "MESH" and bool(o.get(PERSON)))
    pack: StringProperty(name="Pack", subtype="FILE_PATH", description="The .rpf file; its textures are in the .ttpf beside it")
    items: CollectionProperty(type=AM_PackItem)
    at: IntProperty()
    label: StringProperty(name="Name", default="My item", description="What the mod's menu calls it")
    item: StringProperty(name="Item name", description="The name inside the pack: a-z, 0-9 and _. The game's ID is made from it. Empty: made from the name")
    credit: StringProperty(name="Credit", description="Who made the model, and its licence")
    cloth: BoolProperty(name="Simulated cloth", default=True,
                        description="The parts painted as cloth crease, swing and blow in the wind, as on the game's garment the model takes its movement from")
    dirt: EnumProperty(name="Dirt and liquids", default="KIND", items=[
        ("KIND", "As this kind", "As on the game's items of the chosen kind: clothes take them, masks and jewellery don't"),
        ("ON", "Yes", "Dirt, blood and water can show on the item"), ("OFF", "No", "They never show on it")])
    hair: EnumProperty(name="Hair", default="KIND", items=[
        ("KIND", "As this kind", "What the game's items of the chosen kind do with it"),
        ("FLAT", "Under the hat", "A haircut that fits under a hat, if the hair has one"),
        ("HIDE", "Hide", "No hair at all, if the hair can be hidden. For masks, and for hats with hair of their own"),
        ("KEEP", "Leave", "The hair stays as it is")])
    texture: EnumProperty(name="Largest picture", items=[(s, f"{s} x {s}", "") for s in ("512", "1024", "2048")], default="2048")


# --- Operators -------------------------------------------------------------------------------


def fail(op, e):
    op.report({"ERROR"}, str(e) or type(e).__name__)
    return {"CANCELLED"}


class AM_OT_people(bpy.types.Operator):
    """Lists the characters of the game that fit the text"""

    bl_idname = "am.people"
    bl_label = "Find characters"

    def execute(self, context):
        tools = context.scene.am_packs
        words = tools.look_for.lower().split()
        tools.people.clear()
        for p in people():
            text = f"{p['model']} {p['about']} {BUILDS.get(p['fit'], '')}".lower()
            if all(w in text for w in words) and p["fit"] in BUILDS:
                r = tools.people.add()
                r.name, r.build, r.about = p["model"], p["fit"], p["about"]
        self.report({"INFO"}, f"{len(tools.people)} characters")
        return {"FINISHED"}


class AM_OT_person(bpy.types.Operator):
    """Loads the character with its body, head and clothes, to put your model on it"""

    bl_idname = "am.person"
    bl_label = "Load the character"
    bl_options = {"REGISTER", "UNDO"}

    model: StringProperty(options={"HIDDEN"})

    def execute(self, context):
        tools = context.scene.am_packs
        if self.model:
            tools.person = self.model
        elif 0 <= tools.person_at < len(tools.people):
            tools.person = tools.people[tools.person_at].name
        if not tools.person:
            return fail(self, "Choose a character first")
        known = next((p for p in people() if p["model"] == tools.person), None)
        selected = [o for o in context.selected_objects if not o.get(PERSON)]
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            path = sixng_character(context, tools.person, tools.outfit)
            build = known["fit"] if known else self.build_of(path)
            if build not in BUILDS:
                return fail(self, "Only grown characters can be dressed")
            for o in am.bodies(context):
                bpy.data.objects.remove(o)
            drop_person(context)
            sex = tools.build[0]
            bring_person(context, path, build)
            if not tools.kinds or sex != build[0]:
                old = kind_of(tools).rsplit("_", 1)[0]
                fill_kinds(tools, build[0])
                tools.kind = next((k.name for k in tools.kinds if k.kind == f"{old}_{build[0]}"), "")
            hide_like_kind(context)
            show_clothes(context)
            for o in context.scene.objects:
                if o.type == "MESH" and not o.get(PERSON) and any(m.type == "ARMATURE" and not m.object for m in o.modifiers):
                    garments().give_skeleton(context, o)
        except Exception as e:
            return fail(self, e)
        bpy.ops.object.select_all(action="DESELECT")
        for o in selected:
            o.select_set(True)
        context.view_layer.objects.active = selected[0] if selected else None
        self.report({"INFO"}, f"{tools.person}: {BUILDS[build].lower()}")
        return {"FINISHED"}

    @staticmethod
    def build_of(path):
        """From the body's own name."""
        for name in glb_meshes(path):
            m = re.match(r"(?:.*_)?(?:hand|feet)_([mf][a-z]+1)_\d+_nude", name)
            if m:
                return m[1]
        return ""


class AM_OT_kind_hide(bpy.types.Operator):
    """Hides the parts of the body that the game's items of this kind hide"""

    bl_idname = "am.kind_hide"
    bl_label = "Hide as this kind does"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(am.bodies(context) and kind_of(context.scene.am_packs))

    def execute(self, context):
        try:
            hide_like_kind(context)
        except Exception as e:
            return fail(self, e)
        context.scene.am_tools.own_hide = False
        return {"FINISHED"}


class AM_OT_seat(bpy.types.Operator):
    """Scales and moves the model to where the game's items of this kind are. A start: finish it by hand"""

    bl_idname = "am.seat"
    bl_label = "Put in place"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(am.models(context) and kind_of(context.scene.am_packs))

    def execute(self, context):
        from mathutils import Matrix

        kind, objects = kind_of(context.scene.am_packs), am.models(context)
        try:
            packer()
            import glb_model

            low, high = am.box(objects)
            k, move = glb_model.seat(low, high, kind, kinds()[kind]["box"])
        except Exception as e:
            return fail(self, e)
        m = Matrix.Translation(Vector(move)) @ Matrix.Scale(float(k), 4)
        for o in objects:
            if o.parent not in objects:
                o.matrix_world = m @ o.matrix_world
        self.report({"INFO"}, f"Scaled by {k:.3f}")
        return {"FINISHED"}


class AM_OT_weld(bpy.types.Operator):
    """Joins vertices that are in one place. Models from the game and from .glb files are cut along the seams of their
    pictures, and the cuts open as soon as the shape is changed: use this first. The pictures stay as they are"""

    bl_idname = "am.weld"
    bl_label = "Join seams"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return len(am.models(context)) == 1 and am.models(context)[0].mode == "OBJECT"

    def execute(self, context):
        obj = am.models(context)[0]
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        me = obj.data
        before = len(me.vertices)
        bm = bmesh.new()
        bm.from_mesh(me)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
        bm.to_mesh(me)
        bm.free()
        me.update()
        self.report({"INFO"}, f"{before - len(me.vertices)} vertices joined")
        return {"FINISHED"}


class AM_OT_move_like(bpy.types.Operator):
    """Copies the movement (bone weights) from the nearest places of the body, so the model bends with it"""

    bl_idname = "am.move_like"
    bl_label = "Take movement from the body"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(persons(context)) and len(am.models(context)) == 1

    def execute(self, context):
        obj, tools = am.models(context)[0], context.scene.am_packs
        sources = [tools.like] if tools.like else [o for o in persons(context) if o.type == "MESH" and (o[PERSON] == "body" or re.search(r"_head_[a-z0-9]+_[a-z]+_\d+_[a-z](\b|/)", o.data.name))]
        try:
            names, weights = nearest_weights(context, obj, sources)
        except Exception as e:
            return fail(self, e)
        if obj.data.users > 1:
            obj.data = obj.data.copy()
        put_weights(obj, names, weights)
        garments().detach(obj)
        garments().give_skeleton(context, obj)
        used = int((weights > 0).any(0).sum())
        self.report({"INFO"}, f"The model moves with {used} bones")
        return {"FINISHED"}


class AM_OT_part(bpy.types.Operator):
    """Says what the selected part of the model is. In Edit Mode: the selected vertices; otherwise the whole model"""

    bl_idname = "am.part"
    bl_label = "Part"
    bl_options = {"REGISTER", "UNDO"}

    group: StringProperty(options={"HIDDEN"})
    put: BoolProperty(options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return len(am.models(context)) == 1

    def execute(self, context):
        obj, g = am.models(context)[0], garments()
        if self.group not in PAINTS():
            return fail(self, "No such part")
        if self.group == g.CLOTH and self.put and obj.am_extra.cloth != "OWN" and not g.has_cloth(garment_name(context, packer())):
            return fail(self, "Take the movement of a game's garment with simulated cloth first")
        edit = obj.mode == "EDIT"
        if obj.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            which = [v.index for v in obj.data.vertices if v.select or not edit]
            if self.put:
                g.group(obj, self.group).add(which, 1.0, "REPLACE")
            elif self.group in obj.vertex_groups:
                obj.vertex_groups[self.group].remove(which)
        finally:
            if edit:
                bpy.ops.object.mode_set(mode="EDIT")
        self.report({"INFO"}, f"{len(which)} vertices")
        return {"FINISHED"}


class AM_OT_part_paint(bpy.types.Operator):
    """Shows the part in color, to be painted by hand: red is all of it, blue is none"""

    bl_idname = "am.part_paint"
    bl_label = "Paint"

    group: StringProperty(options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return len(am.models(context)) == 1

    def execute(self, context):
        obj = am.models(context)[0]
        if obj.mode == "WEIGHT_PAINT":
            bpy.ops.object.mode_set(mode="OBJECT")
            return {"FINISHED"}
        am.only(context, obj)
        obj.vertex_groups.active = garments().group(obj, self.group)
        bpy.ops.object.mode_set(mode="WEIGHT_PAINT")
        return {"FINISHED"}


class AM_OT_pack_new(bpy.types.Operator, ExportHelper):
    """Chooses a name for a new pack. The files are made with its first item"""

    bl_idname = "am.pack_new"
    bl_label = "New pack"
    filename_ext = ".rpf"
    filter_glob: StringProperty(default="*.rpf", options={"HIDDEN"})
    check_existing: BoolProperty(default=False, options={"HIDDEN"})

    def execute(self, context):
        try:
            packer().pack_name(self.filepath)
        except Exception as e:
            return fail(self, e)
        if os.path.exists(self.filepath) or os.path.exists(self.filepath[:-4] + ".ttpf"):
            return fail(self, "This pack is there already: open it")
        tools = context.scene.am_packs
        tools.pack = self.filepath
        tools.items.clear()
        return {"FINISHED"}


class AM_OT_pack_open(bpy.types.Operator, ImportHelper):
    """Opens a pack made with this tool"""

    bl_idname = "am.pack_open"
    bl_label = "Open pack"
    filename_ext = ".rpf"
    filter_glob: StringProperty(default="*.rpf", options={"HIDDEN"})

    def execute(self, context):
        tools = context.scene.am_packs
        old, tools.pack = tools.pack, self.filepath
        try:
            items = refresh(context)
        except Exception as e:
            tools.pack = old
            return fail(self, e)
        self.report({"INFO"}, f"{len(items)} items")
        return {"FINISHED"}


class AM_OT_pack_write(bpy.types.Operator):
    """Writes the selected model into the pack, as it is placed and with its material"""

    bl_idname = "am.pack_write"
    bl_label = "Add to the pack"

    @classmethod
    def poll(cls, context):
        tools = context.scene.am_packs
        return len(am.models(context)) == 1 and bool(tools.pack and kind_of(tools))

    def execute(self, context):
        tools, obj = context.scene.am_packs, am.models(context)[0]
        if obj.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        window = context.window_manager
        window.progress_begin(0, 3)
        try:
            pm, path, base, kind = packer(), pack_path(tools), item_name(tools), kind_of(tools)
            if kind[-1] != tools.build[0]:
                return fail(self, "This kind isn't for this character")
            mesh, slots, paint = read_mesh(context, obj, pm, takes_dirt(tools))
            if not len(mesh.tri):
                return fail(self, "The model has no faces")
            used = {obj.material_slots[i].material for i in slots if i < len(obj.material_slots)}
            if len(used) > 1:
                return fail(self, f"The model has {len(used)} materials, an item has one: use 'Bake color into a picture' first")
            window.progress_update(1)
            model = read_material(context, next(iter(used), None), pm)
            model.credit = tools.credit
            bone = tools.bone.strip() or None
            like = "" if bone else garment_name(context, pm)
            if mesh.skeleton and not like:
                mesh.skeleton = None            # nothing would move those bones
            mesh.skin = pm.hang(mesh, kind, bone)
            far, soft, extra = 0.0, paint[garments().CLOTH], extras().Extra()
            if obj.am_extra.cloth == "OWN":
                far = extras().add_cloth(context, obj, mesh, soft, base, extra)
            elif tools.cloth and like and mesh.skin and soft.any() and garments().has_cloth(like):
                mesh.cloth, far = garments().bind_cloth(context, like, mesh.pos, soft)
            extras().add_fur(context, obj, mesh, paint[garments().FUR], base, extra)
            hide = None
            if context.scene.am_tools.own_hide and am.bodies(context):
                hide = {pm.UPPER if o[am.LAYER] == "upper" else pm.LOWER: sum(1 << (r - 1) for r in o[am.HIDDEN]).to_bytes(32, "little")
                        for o in am.bodies(context)}
            hair = tools.hair.lower() if on_head(kind) and tools.hair != "KIND" else ""
            wardrobe = pm.wardrobe_of(kind, person_build(tools), hide, like, hair)
            wardrobe["model_tags"] = {**wardrobe["model_tags"], **extra.tags}
            window.progress_update(2)
            old = pm.read_pack(path) if os.path.exists(path) else []
            if not old and os.path.exists(path[:-4] + ".ttpf"):
                return fail(self, "There is a .ttpf of this name without its .rpf: choose another name")
            there = any(i.base == base for i in old)
            make = lambda: extra.put(pm.make_item(model, mesh, base, wardrobe, tools.label, tools.credit, int(tools.texture)))
            (ok, items, made), report = quiet(lambda: pm.put_item(path, old, base, there, make))
            print(report)
            if not ok:
                return fail(self, "The pack was written but a check failed, don't use it: see the console")
            refresh(context)
            tools.item = base
            tools.at = next(n for n, i in enumerate(tools.items) if i.name == base)
        except Exception as e:
            return fail(self, e)
        finally:
            window.progress_end()
        if model.material.base is None:
            self.report({"WARNING"}, "The material has no color picture: the item is one flat color")
        bones = len(set(mesh.skin.joints[mesh.skin.weights > 0].tolist())) if mesh.skin else 1
        for note in extra.notes:
            self.report({"WARNING"}, note)
        if far > 0.1 and obj.am_extra.cloth != "OWN":
            self.report({"WARNING"}, f"Some cloth is {far * 100:.0f} cm away from the cloth of {like}: it may move oddly, choose a garment of a closer shape")
        more = (f", {int((mesh.cloth.hold > 0).sum())} of them cloth" if mesh.cloth else "", ", takes dirt" if mesh.dirt is not None else "", f", {extra.strands} strands of fur" if extra.strands else "")
        self.report({"INFO"}, f"{'Replaced' if there else 'Added'} {base}: {len(mesh.pos)} vertices{more[0]}, {len(mesh.tri)} triangles, {bones} bones{more[1]}{more[2]}")
        return {"FINISHED"}


class AM_OT_pack_remove(bpy.types.Operator):
    """Takes the chosen item out of the pack"""

    bl_idname = "am.pack_remove"
    bl_label = "Remove from the pack"

    @classmethod
    def poll(cls, context):
        tools = context.scene.am_packs
        return 0 <= tools.at < len(tools.items)

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        tools = context.scene.am_packs
        base = tools.items[tools.at].name
        try:
            ok, report = quiet(lambda: packer().drop_item(pack_path(tools), base))
            print(report)
            refresh(context)
        except Exception as e:
            return fail(self, e)
        if not ok:
            return fail(self, "The pack was written but a check failed, don't use it: see the console")
        self.report({"INFO"}, f"Removed {base}")
        return {"FINISHED"}


class AM_OT_pack_merge(bpy.types.Operator, ImportHelper):
    """Makes one new pack out of the open pack and others. The game has room for only a few packs with cloth or fur, and a merged one counts once. The old packs stay as they are"""

    bl_idname = "am.pack_merge"
    bl_label = "Merge with other packs"
    filename_ext = ".rpf"
    filter_glob: StringProperty(default="*.rpf", options={"HIDDEN"})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    name: StringProperty(name="New pack", default="merged", description="Name of the new pack: 3 to 13 of a-z, 0-9 and _. It is made beside the open one")

    @classmethod
    def poll(cls, context):
        return bool(context.scene.am_packs.items)

    def execute(self, context):
        tools = context.scene.am_packs
        path = pack_path(tools)
        others = [os.path.abspath(os.path.join(self.directory, f.name)) for f in self.files if f.name]
        others = [p for p in dict.fromkeys(others) if os.path.normcase(p) != os.path.normcase(path)]
        if not others:
            return fail(self, "Choose the packs to merge with the open one (Shift or Ctrl for several)")
        new = os.path.join(os.path.dirname(path), self.name.strip() + ".rpf")
        try:
            ok, report = quiet(lambda: packer().merge_packs(new, [path, *others]))
            print(report)
        except Exception as e:
            return fail(self, e)
        if not ok:
            return fail(self, "The pack was written but a check failed, don't use it: see the console")
        tools.pack = new
        refresh(context)
        self.report({"INFO"}, f"{os.path.basename(new)}: {len(tools.items)} items. Use it instead of the {len(others) + 1} old packs, not beside them")
        return {"FINISHED"}


# --- Panel -----------------------------------------------------------------------------------


class AM_UL_people(bpy.types.UIList):
    def draw_item(self, _context, layout, _data, item, _icon, _active, _name, _index):
        row = layout.split(factor=0.5)
        row.label(text=item.name)
        row.label(text=f"{BUILDS.get(item.build, '')}, {item.about}" if item.about else BUILDS.get(item.build, ""))


class AM_UL_items(bpy.types.UIList):
    def draw_item(self, _context, layout, _data, item, _icon, _active, _name, _index):
        row = layout.split(factor=0.5)
        row.label(text=item.label)
        row.label(text=item.name)


class AM_PT_items(bpy.types.Panel):
    bl_label = "Own items"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Appearance Menu"
    bl_order = 0

    def part(self, col, group, yes, no):
        row = col.row(align=True)
        for text, put in ((yes, True), (no, False)):
            b = row.operator("am.part", text=text)
            b.group, b.put = group, put
        row.operator("am.part_paint", text="", icon="BRUSH_DATA").group = group

    def draw(self, context):
        tools, main = context.scene.am_packs, context.scene.am_tools
        col = self.layout.column()
        try:
            packer().kinds_table()
        except Exception:
            col.label(text="Needs game data", icon="INFO")
            col.label(text="See Game and SixNG")
            return

        col.label(text="1. Who will wear it")
        row = col.row(align=True)
        row.operator("am.person", text="Jason").model = "player_story000_01"
        row.operator("am.person", text="Lucia").model = "player_story000_00"
        row = col.row(align=True)
        row.prop(tools, "look_for", text="", icon="VIEWZOOM")
        row.operator("am.people", text="Find")
        if tools.people:
            col.template_list("AM_UL_people", "", tools, "people", tools, "person_at", rows=4)
            row = col.row(align=True)
            row.prop(tools, "outfit")
            row.operator("am.person", text="Load").model = ""
        if persons(context):
            col.label(text=f"{tools.person}: {BUILDS.get(tools.build, tools.build)}", icon="USER")
            col.prop(tools, "clothes")
        else:
            col.label(text="Load a character first", icon="INFO")
            return

        col.separator()
        col.label(text="2. What it is")
        col.prop_search(tools, "kind", tools, "kinds")
        kind = kind_of(tools)
        if kind:
            bone = tools.bone or kinds()[kind]["bone"]
            col.label(text=f"Hangs on {bone}" if bone else "Bends with the body", icon="BONE_DATA")
        col.operator("am.weld", icon="AUTOMERGE_ON")
        col.operator("am.seat", icon="FULLSCREEN_ENTER")
        if kind and not (tools.bone or kinds()[kind]["bone"]):
            col.prop(tools, "like")
            col.operator("am.move_like", icon="MOD_ARMATURE")
        col.prop(tools, "bone")

        col.separator()
        col.label(text="3. Body under it")
        col.operator("am.kind_hide", icon="HIDE_ON")
        col.prop(main, "cover")
        col.operator("am.cover", icon="MOD_SHRINKWRAP")
        row = col.row(align=True)
        row.operator("am.hide_selected", text="Hide part").show = False
        row.operator("am.hide_selected", text="Show part").show = True
        col.label(text="Your own choice" if main.own_hide else "As items of this kind", icon="INFO")
        if on_head(kind):
            col.prop(tools, "hair")

        col.separator()
        col.label(text="4. Cloth and dirt")
        g, model = garments(), am.models(context)
        like = garment_name(context, packer())
        own = model[0].am_extra if len(model) == 1 else None
        if own:
            col.row().prop(own, "cloth", expand=True)
        if own and own.cloth == "OWN":
            self.part(col, g.CLOTH, "Moves", "Fixed")
            extras().draw_cloth(col, own)
        elif like and g.has_cloth(like):
            col.prop(tools, "cloth")
            if tools.cloth:
                self.part(col, g.CLOTH, "Cloth", "Hard")
        else:
            col.label(text="No simulated cloth: this garment has none" if like else "Cloth: take a garment's movement first", icon="INFO")
        col.prop(tools, "dirt")
        if kind and takes_dirt(tools):
            self.part(col, g.CLEAN, "Stays clean", "Gets dirty")
        elif kind:
            col.label(text="Dirt and liquids won't show", icon="INFO")

        col.separator()
        col.label(text="5. Fur")
        if own:
            col.prop(own, "fur")
            if own.fur:
                self.part(col, g.FUR, "Fur", "No fur")
                extras().draw_fur(col, own)
        else:
            col.label(text="Select your model", icon="INFO")

        col.separator()
        col.label(text="6. Pack")
        row = col.row(align=True)
        row.operator("am.pack_new", icon="FILE_NEW")
        row.operator("am.pack_open", icon="FILE_FOLDER")
        if not tools.pack:
            return
        col.label(text=os.path.basename(tools.pack), icon="PACKAGE")
        if tools.items:
            col.template_list("AM_UL_items", "", tools, "items", tools, "at", rows=3)
            col.operator("am.pack_remove", icon="X")
            col.operator("am.pack_merge", icon="AUTOMERGE_ON")
        col.prop(tools, "label")
        col.prop(tools, "item", text="Item name")
        name = item_name(tools)
        if not tools.item:
            col.label(text=name, icon="BLANK1")
        col.prop(tools, "credit")
        col.prop(tools, "texture")
        there = name in tools.items
        col.operator("am.pack_write", text="Replace in the pack" if there else "Add to the pack", icon="FILE_REFRESH" if there else "ADD")


CLASSES = (
    AM_Kind, AM_PackItem, AM_Person, AM_Packs, AM_UL_people, AM_UL_items,
    AM_OT_people, AM_OT_person, AM_OT_kind_hide, AM_OT_seat, AM_OT_weld, AM_OT_move_like, AM_OT_part, AM_OT_part_paint,
    AM_OT_pack_new, AM_OT_pack_open, AM_OT_pack_write, AM_OT_pack_remove, AM_OT_pack_merge, AM_PT_items,
)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.am_packs = PointerProperty(type=AM_Packs)


def unregister():
    del bpy.types.Scene.am_packs
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
