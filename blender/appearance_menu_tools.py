# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender add-on: makes a model ready for the Custom models of Appearance Menu."""

bl_info = {
    "name": "Appearance Menu Tools",
    "author": "KucaMeow",
    "version": (0, 7, 0),
    "blender": (4, 1, 0),
    "location": "3D View > Sidebar > Appearance Menu",
    "description": "Makes own wardrobe items for Appearance Menu, worn on any character of the game",
    "category": "Import-Export",
}

import json
import os
import re
import struct
import subprocess
from array import array

import bmesh
import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy_extras.io_utils import ImportHelper
from mathutils import Matrix, Vector

# The add-on's name: this file is a module of it, or all of it.
ADDON = __package__ or __name__
SIXNG_PAGE = "https://github.com/holdmysocks/SixNG"
BASE = "am_base"
BODY = "am_body"
REGION = "am_region"
HIDDEN = "am_hidden"
LAYER = "am_layer"
NORMAL_NODE = "AM normal"
SHINE_NODE = "AM shine"
# Numbers of the material that are worth changing: name, how many, what it does.
NUMBERS = (
    ("bumpiness", 1, "How strong the bumps are"),
    ("fresnel", 1, "Shine at grazing angles"),
    ("tintoverride", 4, "A color over the whole piece; the fourth number is how strong it is"),
    ("maxwetness", 1, "How wet it can get"),
)


# --- Helpers ---------------------------------------------------------------------------------


def base_of(context):
    obj = context.scene.am_tools.base
    return obj if obj and obj.name in context.scene.objects else None


def models(context):
    """The meshes of the player's own model: what is selected, without the base."""
    return [o for o in context.selected_objects if o.type == "MESH" and not o.get(BASE) and not o.get(BODY)]


def box(objects):
    points = [o.matrix_world @ Vector(c) for o in objects for c in o.bound_box]
    low = Vector(min(p[i] for p in points) for i in range(3))
    high = Vector(max(p[i] for p in points) for i in range(3))
    return low, high


def game_counts(obj):
    """Vertices and triangles as the game has them: a vertex on a seam counts more than once."""
    mesh = obj.data
    mesh.calc_loop_triangles()
    uv = mesh.uv_layers.active.data if mesh.uv_layers.active else None
    normals = mesh.corner_normals
    seen = set()
    for loop in mesh.loops:
        t = tuple(round(c, 5) for c in uv[loop.index].uv) if uv else ()
        n = tuple(round(c, 3) for c in normals[loop.index].vector)
        seen.add((loop.vertex_index, t, n))
    return len(seen), len(mesh.loop_triangles)


def only(context, obj):
    if context.object and context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    bpy.ops.object.select_all(action="DESELECT")
    obj.hide_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def color_image(obj):
    """The picture that gives the model its color, if it is simply plugged in."""
    for slot in obj.material_slots:
        mat = slot.material
        if not mat or not mat.use_nodes:
            continue
        for node in mat.node_tree.nodes:
            if node.type != "BSDF_PRINCIPLED":
                continue
            links = node.inputs["Base Color"].links
            if links and links[0].from_node.type == "TEX_IMAGE":
                image = links[0].from_node.image
                if image and len(image.pixels):
                    return image
    return None


def safe_name(text):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", text).strip(" .") or "My model"


def problems(context, obj):
    """What would go wrong in the game: (text, whether it stops the export)."""
    out = []
    tools = context.scene.am_tools
    mesh = obj.data
    if not mesh.polygons:
        return [("The model has no faces", True)]
    if not mesh.uv_layers:
        out.append(("No UV map: the picture can't be placed", False))
    if mesh.shape_keys:
        out.append(("It has shape keys: your edits may be lost", False))
    if tools.own_color and color_image(obj) and tools.model and not tools.has_picture:
        out.append(("This base shows no picture of its own", False))
    vertices, _ = game_counts(obj)
    if tools.limit and vertices > tools.limit:
        out.append((f"{vertices} vertices, the base has room for {tools.limit}", False))
    if any(abs(s - 1) > 1e-4 for s in obj.scale):
        out.append(("The scale isn't applied", False))
    base = base_of(context)
    if base:
        low, high = box([base])
        low2, high2 = box([obj])
        size = max((high - low).length, 0.01)
        if ((low + high) / 2 - (low2 + high2) / 2).length > size * 0.5:
            out.append(("It is far from the base", False))
        if (high2 - low2).length > size * 3 or (high2 - low2).length < size / 5:
            out.append(("Its size is very different from the base's", False))
    return out


def pieces():
    """What is known of the game's models: IDs of pieces, whether they have a picture, what they hide."""
    if pieces.cache is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pieces.json"), encoding="utf-8") as f:
                pieces.cache = json.load(f)
        except (OSError, ValueError):
            pieces.cache = {}
    return pieces.cache


pieces.cache = None


def prefs(context):
    addon = context.preferences.addons.get(ADDON)
    return addon.preferences if addon else None


def local_paths():
    """{"sixng", "game"} of this computer, written by a build of the add-on made on it."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "paths.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def tidy(path):
    """A path as people paste it: quotes, spaces and the last slash go."""
    path = path.strip().strip('"').strip()
    return os.path.normpath(bpy.path.abspath(path)) if path else ""


def sixng_path(context):
    """sixng.exe as it is set; the folder it is in will do too."""
    p = prefs(context)
    exe = tidy(p.sixng) if p else ""
    exe = exe or os.environ.get("AM_SIXNG") or local_paths().get("sixng", "")
    return os.path.join(exe, "sixng.exe") if exe and os.path.isdir(exe) else exe


def game_folder(context):
    """The game's folder as it is set; "" leaves it to SixNG."""
    p = prefs(context)
    return (tidy(p.game) if p else "") or os.environ.get("SIXNG_GAME") or local_paths().get("game", "")


def setup_problem(context):
    """What is wrong with the two paths, as far as a look at the disk tells; "" if nothing."""
    exe, game = sixng_path(context), game_folder(context)
    if not exe:
        return "Choose sixng.exe"
    if not os.path.isfile(exe):
        return "sixng.exe isn't there"
    if game and not os.path.isfile(os.path.join(game, "packs.rpf")):
        return "No packs.rpf in the game folder"
    return ""


def run_sixng(context, args, seconds=180):
    """Runs SixNG and returns its JSON answer."""
    exe, game = sixng_path(context), game_folder(context)
    if not os.path.isfile(exe):
        raise RuntimeError("Set the path to sixng.exe in the panel Game and SixNG")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = dict(os.environ)
    if game:
        env["SIXNG_GAME"] = game
    env.setdefault("SIXNG_WORK", sixng_work(context))

    def run(words, limit):
        try:
            r = subprocess.run([exe, *words, "--quiet"], cwd=os.path.dirname(exe), capture_output=True, timeout=limit, creationflags=flags, env=env)
        except subprocess.TimeoutExpired:
            raise RuntimeError("SixNG took too long")
        try:
            return json.loads(r.stdout.decode("utf-8", "replace"))
        except ValueError:
            raise RuntimeError("SixNG: " + r.stderr.decode("utf-8", "replace").strip()[-200:])

    answer = run(args, seconds)
    for _ in range(3):
        missing = re.search(r"([a-z0-9_]+\.rpf) is not indexed", str(answer.get("error", "")))
        if not missing:
            break
        # Once per copy of the game, about half a minute.
        made = run(["index", missing[1]], 600)
        if not made.get("ok"):
            raise RuntimeError("SixNG can't read the game: " + str(made.get("error", ""))[:200])
        answer = run(args, seconds)
    return answer


def models_folder(context):
    p = prefs(context)
    return bpy.path.abspath(p.work) if p and p.work else os.path.join(os.path.expanduser("~"), "AppearanceMenuModels")


def work_folder(context):
    path = models_folder(context)
    os.makedirs(path, exist_ok=True)
    return path


def sixng_work(context):
    """Where SixNG keeps its indexes of the game."""
    return os.path.join(models_folder(context), "sixng")


def data_folder(context):
    """Where the tables made from this copy of the game are. Not in the add-on: a new version of it would take them away."""
    return os.path.join(models_folder(context), "data")


draw_data = None            # gamedata_ui.py puts its part of the panel here


def extract(context, entry, textures=True):
    """Has SixNG write one model; returns its folder."""
    out = work_folder(context)
    args = ["extract", "packs", "--id", entry, "-o", out]
    args += ["--force"] if textures else ["--tex", "none"]
    r = run_sixng(context, args)
    if not r.get("ok"):
        raise RuntimeError("SixNG can't extract this model: " + str(r.get("error", ""))[:200])
    tail = "_" + entry.split("@")[1]
    root = os.path.join(out, "models", "packs")
    found = [d for d in os.listdir(root) if d.endswith(tail)] if os.path.isdir(root) else []
    if not found:
        raise RuntimeError("SixNG wrote nothing for this model")
    return os.path.join(root, found[0])


def find_entries(context, pattern, limit=400):
    """Models whose name fits: {name: ids of its copies}."""
    r = run_sixng(context, ["list", "packs", "--rtype", "dr", "--name", pattern, "--limit", str(limit)])
    found = {}
    for e in r.get("entries", []):
        found.setdefault(e["name"], []).append(e["id"])
    return dict(sorted(found.items()))


def most_detailed(context, entries):
    """The copy with the most vertices: the game keeps one for near and others for far away."""
    best = (-1, entries[0])
    for entry in entries if len(entries) > 1 else ():
        try:
            with open(os.path.join(extract(context, entry, textures=False), "model.json"), encoding="utf-8") as f:
                # A file may hold a simpler copy too: that one doesn't count.
                best = max(best, (sum(m["vertex_count"] for m in json.load(f)["meshes"] if m.get("lod", 0) == 0), entry))
        except (OSError, ValueError, KeyError, RuntimeError):
            continue
    return best[1]


def load_glb(path):
    """Imports a .glb of the game and returns its largest mesh, without what is not needed."""
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in new if o.type == "MESH" and o.data.polygons and not o.name.startswith("Icosphere")]
    if not meshes:
        raise RuntimeError("There is no mesh in this file")
    obj = max(meshes, key=lambda o: len(o.data.vertices))
    if obj.data.shape_keys:
        obj.shape_key_clear()
    for m in list(obj.modifiers):
        if m.type == "ARMATURE":
            obj.modifiers.remove(m)
    world = obj.matrix_world.copy()
    obj.parent = None
    obj.matrix_world = world
    for o in new:
        if o is not obj:
            bones = o.data if o.type == "ARMATURE" else None
            bpy.data.objects.remove(o)
            if bones and not bones.users:
                bpy.data.armatures.remove(bones)
    return obj


def glb_regions(path):
    """The body part of each vertex, read from the file itself: Blender would round the numbers."""
    with open(path, "rb") as f:
        data = f.read()
    size = struct.unpack_from("<I", data, 12)[0]
    info, raw = json.loads(data[20 : 20 + size]), data[28 + size :]
    for mesh in info["meshes"]:
        for prim in mesh["primitives"]:
            k = prim["attributes"].get("_REGION")
            if k is not None:
                a = info["accessors"][k]
                v = info["bufferViews"][a["bufferView"]]
                at = v.get("byteOffset", 0) + a.get("byteOffset", 0)
                step = v.get("byteStride", 4)
                return [raw[at + step * i] for i in range(a["count"])]
    return []


def number_mask(regions):
    bits = 0
    for r in regions:
        if 1 <= r <= 256:
            bits |= 1 << (r - 1)
    return f"{bits:064x}"


def mask_regions(text):
    bits = int(text or "0", 16)
    return [r for r in range(1, 257) if bits >> (r - 1) & 1]


def bodies(context):
    return [o for o in context.scene.objects if o.type == "MESH" and o.get(BODY)]


def show_hidden(obj):
    """Shows the body without its hidden parts."""
    hidden = set(obj[HIDDEN])
    regions = obj.data.attributes.get(REGION)
    group = obj.vertex_groups.get("AM shown") or obj.vertex_groups.new(name="AM shown")
    everything = range(len(obj.data.vertices))
    group.remove(list(everything))
    # A triangle goes only if all its corners are in hidden parts, as in the game.
    shown = set()
    for p in obj.data.polygons:
        if not all(regions.data[v].value in hidden for v in p.vertices):
            shown.update(p.vertices)
    group.add(list(shown), 1.0, "REPLACE")
    m = obj.modifiers.get("AM mask") or obj.modifiers.new("AM mask", "MASK")
    m.vertex_group = group.name
    m.show_in_editmode = True
    m.show_on_cage = False


def picture_of(obj, name):
    """The picture of a named texture node of the model."""
    for slot in obj.material_slots:
        if slot.material and slot.material.use_nodes:
            node = slot.material.node_tree.nodes.get(name)
            if node and node.type == "TEX_IMAGE" and node.image and len(node.image.pixels):
                return node.image
    return None


def save_png(image, path, side):
    # A plain copy of the image would lose what was baked or painted and not saved.
    pixels = array("f", bytes(4 * len(image.pixels)))
    image.pixels.foreach_get(pixels)
    if image.channels != 4:
        raise RuntimeError(f"{image.name}: the picture needs 4 channels")
    copy = bpy.data.images.new("am_export", image.size[0], image.size[1], alpha=True)
    try:
        copy.colorspace_settings.name = image.colorspace_settings.name
        copy.pixels.foreach_set(pixels)
        copy.update()
        if max(copy.size) > side:
            k = side / max(copy.size)
            copy.scale(max(4, int(copy.size[0] * k)), max(4, int(copy.size[1] * k)))
        copy.filepath_raw = path
        copy.file_format = "PNG"
        copy.save()
    finally:
        bpy.data.images.remove(copy)


COLORS = 128


def write_png(path, width, height, rgba):
    """Saves 8-bit RGBA rows (top row first) as a PNG."""
    image = bpy.data.images.new("am_out", width, height, alpha=True)
    try:
        image.colorspace_settings.name = "Non-Color"
        flipped = rgba.reshape(height, width, 4)[::-1].reshape(-1)
        image.pixels.foreach_set((flipped / 255.0).astype("float32"))
        image.filepath_raw = path
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)


def save_palette_pair(image, folder, side):
    """The game colors clothes through a palette: each gray value of the picture picks one of its
    colors. So the picture becomes up to 128 colors: texture.png holds which, palette.png the colors."""
    import numpy as np

    w, h = image.size
    px = np.empty(w * h * 4, dtype=np.float32)
    image.pixels.foreach_get(px)
    px = px.reshape(h, w, 4)[::-1]
    if max(w, h) > side:
        step = int(np.ceil(max(w, h) / side))
        px = px[::step, ::step]
        h, w = px.shape[:2]
    rgb = px[..., :3].reshape(-1, 3)
    if image.colorspace_settings.name != "Non-Color":
        # Blender keeps the picture's colors linear: back to sRGB to choose colors as they look.
        rgb = np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.power(np.clip(rgb, 0, 1), 1 / 2.4) - 0.055)
    rgb8 = np.clip(np.round(rgb * 255), 0, 255).astype(np.int32)
    # The most common colors, five bits each, then every pixel to its nearest.
    keys = (rgb8[:, 0] >> 3) << 10 | (rgb8[:, 1] >> 3) << 5 | (rgb8[:, 2] >> 3)
    counts = np.bincount(keys, minlength=1 << 15)
    chosen = np.argsort(counts)[::-1][: min(COLORS, int((counts > 0).sum()))]
    sums = np.zeros((1 << 15, 3))
    np.add.at(sums, keys, rgb8)
    colors = sums[chosen] / np.maximum(counts[chosen], 1)[:, None]
    # Darkest first: neighbors in the palette look alike, so blurring between them is unseen.
    colors = colors[np.argsort(colors @ [0.299, 0.587, 0.114])]
    index = np.empty(len(rgb8), dtype=np.int32)
    for a in range(0, len(rgb8), 1 << 16):
        d = ((rgb8[a : a + (1 << 16), None, :] - colors[None]) ** 2).sum(axis=2)
        index[a : a + (1 << 16)] = d.argmin(axis=1)
    gray = np.round((2 * index + 1) * 255 / 256).astype(np.uint8)
    alpha = np.clip(np.round(px[..., 3].reshape(-1) * 255), 0, 255).astype(np.uint8)
    write_png(os.path.join(folder, "texture.png"), w, h, np.stack([gray, gray, gray, alpha], axis=1).reshape(-1))
    # Each color two texels wide, every row the same: the game picks a row by itself. Stored
    # linear, as the game reads the palette.
    full = np.zeros((COLORS, 3))
    full[: len(colors)] = colors
    linear = np.round(255 * (full / 255) ** 2.2).astype(np.uint8)
    row = np.repeat(np.concatenate([linear, np.full((COLORS, 1), 255, np.uint8)], axis=1), 2, axis=0)
    write_png(os.path.join(folder, "palette.png"), 2 * COLORS, 8, np.tile(row.reshape(-1), 8))
    return len(colors)


def add_picture_nodes(obj, folder):
    """Puts the game's bumps and shine into the material, and reads its numbers."""
    try:
        with open(os.path.join(folder, "materials.json"), encoding="utf-8") as f:
            materials = json.load(f)["materials"]
    except (OSError, ValueError, KeyError):
        return {}, False
    root = os.path.dirname(os.path.dirname(os.path.dirname(folder)))
    if not obj.data.materials:
        obj.data.materials.append(bpy.data.materials.new("AM " + obj.name))
    mat = obj.data.materials[0]
    mat.use_nodes = True
    tree = mat.node_tree
    bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    first = materials[0]
    textures = first.get("textures", {})

    def load(key):
        t = textures.get(key, {})
        path = os.path.join(root, t.get("file", "")) if t.get("file") else ""
        if not os.path.isfile(path):
            return None
        image = bpy.data.images.load(path, check_existing=True)
        if key != "diffusetex":
            image.colorspace_settings.name = "Non-Color"
        return image

    for name, key, y in ((NORMAL_NODE, "bumptex", -300), (SHINE_NODE, "speculartex", -600)):
        image = load(key)
        if image:
            # The import may have made one for the same picture.
            stem = os.path.splitext(os.path.basename(image.filepath))[0]
            same = (n for n in tree.nodes if n.type == "TEX_IMAGE" and n.image and os.path.splitext(n.image.name)[0].split(".")[0] == stem)
            node = tree.nodes.get(name) or next(same, None) or tree.nodes.new("ShaderNodeTexImage")
            node.name = node.label = name
            node.image = image
            node.location = (-700, y)
    normal = tree.nodes.get(NORMAL_NODE)
    if normal and bsdf and not bsdf.inputs["Normal"].links:
        bump = tree.nodes.new("ShaderNodeNormalMap")
        bump.location = (-350, -300)
        tree.links.new(normal.outputs["Color"], bump.inputs["Color"])
        tree.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    color = load("diffusetex")
    if color and bsdf and not bsdf.inputs["Base Color"].links:
        node = tree.nodes.new("ShaderNodeTexImage")
        node.image = color
        node.location = (-700, 0)
        tree.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
    return first.get("parameters", {}), color is not None


# --- Settings --------------------------------------------------------------------------------


class AM_Found(bpy.types.PropertyGroup):
    entry: StringProperty()


class AM_Number(bpy.types.PropertyGroup):
    count: IntProperty(default=1)
    about: StringProperty()
    change: BoolProperty(name="Change", description="Use this number instead of the base's")
    value: FloatProperty(name="Value")
    vector: FloatVectorProperty(name="Value", size=4)


def paths_changed(self, context):
    # Blender saves the preferences when it closes only if it knows of a change.
    context.preferences.is_dirty = True
    AM_OT_setup_check.answer = ""


def draw_setup(layout, context):
    """The paths, in the preferences and in the sidebar."""
    p = prefs(context)
    col = layout.column()
    if p:
        for name, title in (("sixng", "sixng.exe"), ("game", "Game folder"), ("work", "Models folder")):
            col.label(text=title)
            col.prop(p, name, text="")
    wrong = setup_problem(context)
    if wrong:
        col.label(text=wrong, icon="ERROR")
    elif AM_OT_setup_check.answer:
        col.label(text=AM_OT_setup_check.answer, icon="CHECKMARK" if AM_OT_setup_check.fine else "ERROR")
    col.operator("am.setup_check", icon="FILE_REFRESH")
    if not sixng_path(context):
        col.operator("wm.url_open", text="Get SixNG", icon="URL").url = SIXNG_PAGE
    if draw_data and not wrong:
        draw_data(layout, context)


class AM_Preferences(bpy.types.AddonPreferences):
    bl_idname = ADDON

    sixng: StringProperty(name="sixng.exe", subtype="FILE_PATH", update=paths_changed, description="SixNG gets the models out of your copy of the game")
    game: StringProperty(name="Game folder", subtype="DIR_PATH", update=paths_changed, description="The folder with packs.rpf and the game's other .rpf files. Empty: the folder SixNG remembers")
    work: StringProperty(name="Models folder", subtype="DIR_PATH", update=paths_changed, description="Where models from the game are put. Empty: AppearanceMenuModels in your user folder")

    def draw(self, context):
        draw_setup(self.layout, context)


class AM_OT_setup_check(bpy.types.Operator):
    """Starts SixNG and has it read the game's folder"""

    bl_idname = "am.setup_check"
    bl_label = "Check"

    answer, fine = "", False

    def execute(self, context):
        cls = AM_OT_setup_check
        cls.answer, cls.fine = setup_problem(context), False
        if not cls.answer:
            try:
                r = run_sixng(context, ["info"], 60)
                names = {os.path.basename(str(a.get("id", ""))) for a in r.get("archives", [])}
                if not r.get("ok"):
                    cls.answer = "Choose the game folder" if "no game folder" in str(r.get("error", "")) else "SixNG: " + str(r.get("error", ""))[:120]
                elif "packs.rpf" not in names:
                    cls.answer = "SixNG finds no packs.rpf in the game folder"
                else:
                    cls.answer, cls.fine = f"Works: SixNG sees {len(names)} archives", True
            except (RuntimeError, OSError) as e:
                cls.answer = str(e)[:160]
        self.report({"INFO"} if cls.fine else {"ERROR"}, cls.answer)
        return {"FINISHED"} if cls.fine else {"CANCELLED"}


class AM_Settings(bpy.types.PropertyGroup):
    search: StringProperty(name="Find", description="A part of a model's name, such as tshirt, jacket or jeans")
    fit: EnumProperty(name="For", items=[("fr1", "Woman", ""), ("mr1", "Man", ""), ("any", "Anyone", "")])
    found: CollectionProperty(type=AM_Found)
    found_at: IntProperty()
    model: StringProperty(name="Model", description="The game's name of the base model")
    has_picture: BoolProperty()
    numbers: CollectionProperty(type=AM_Number)
    through_palette: BoolProperty(
        name="Colors through a palette",
        default=True,
        description="Most clothes color their picture through a palette: the picture becomes 128 colors and a palette. Off: the picture is used as it is",
    )
    own_color: BoolProperty(name="Own color", default=True, description="Export the color picture")
    own_normal: BoolProperty(name="Own bumps", description="Export the picture of the node 'AM normal'")
    own_shine: BoolProperty(name="Own shine", description="Export the picture of the node 'AM shine'")
    own_hide: BoolProperty(name="Own hidden body parts", description="Export which parts of the body the piece hides")
    cover: FloatProperty(name="Reach", default=0.04, min=0.001, max=0.3, unit="LENGTH", description="How far above the skin the model may be to cover it")
    base: PointerProperty(type=bpy.types.Object, name="Base", description="The piece of the game your model stands on")
    limit: IntProperty(name="Vertex limit", min=0, description="How many vertices the base has room for (0: not known)")
    smooth: BoolProperty(name="Smooth", default=True, description="Smooth shading. Flat shading needs up to six times as many vertices")
    base_id: StringProperty(name="Base ID", description="The ID of the base piece, as the mod's menu shows it (8 letters and digits). Empty: the mod chooses one")
    name: StringProperty(name="Name", default="My model", description="The name in the mod's menu, and of the folder")
    folder: StringProperty(
        name="Section folder", subtype="DIR_PATH", description="A folder of custom_models, for example Clothes/Tops/T-shirts/Crop"
    )
    size: EnumProperty(
        name="Picture size", items=[(str(s), f"{s} x {s}", "") for s in (512, 1024, 2048, 4096)], default="1024"
    )
    keep_maps: BoolProperty(
        name="Keep the base's bumps", description="Keep the folds and shine of the base. Leave off if the shape or UV map is your own"
    )


# --- Operators -------------------------------------------------------------------------------


class AM_OT_import_base(bpy.types.Operator, ImportHelper):
    """Loads a piece of the game (model.glb) and makes it ready as a base"""

    bl_idname = "am.import_base"
    bl_label = "Import base (.glb)"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".glb"
    filter_glob: StringProperty(default="*.glb", options={"HIDDEN"})

    def execute(self, context):
        try:
            obj = load_glb(self.filepath)
        except RuntimeError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        obj[BASE] = True
        obj.name = "Base " + os.path.basename(os.path.dirname(self.filepath))[:40]
        obj.display_type = "WIRE"
        tools = context.scene.am_tools
        tools.base = obj
        tools.limit = game_counts(obj)[0]
        self.report({"INFO"}, f"Base ready, room for about {tools.limit} vertices")
        return {"FINISHED"}


class AM_OT_search(bpy.types.Operator):
    """Looks for models in your copy of the game"""

    bl_idname = "am.search"
    bl_label = "Search the game"

    def execute(self, context):
        tools = context.scene.am_tools
        word = re.sub(r"[^a-z0-9_]", "", tools.search.lower().replace(" ", "_"))
        if not word:
            self.report({"ERROR"}, "Type what to look for, such as tshirt")
            return {"CANCELLED"}
        fit = "" if tools.fit == "any" else f".*_{tools.fit}_"
        try:
            found = find_entries(context, f"{word}{fit}.*_full$")
        except RuntimeError as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        tools.found.clear()
        for name, entries in found.items():
            f = tools.found.add()
            f.name, f.entry = name, " ".join(entries)
        self.report({"INFO"}, f"{len(found)} models")
        return {"FINISHED"}


class AM_OT_load(bpy.types.Operator):
    """Loads the chosen model with its material, ready to edit"""

    bl_idname = "am.load"
    bl_label = "Load with material"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        tools = context.scene.am_tools
        return 0 <= tools.found_at < len(tools.found)

    def execute(self, context):
        tools = context.scene.am_tools
        f = tools.found[tools.found_at]
        try:
            folder = extract(context, most_detailed(context, f.entry.split()))
            obj = load_glb(os.path.join(folder, "model.glb"))
        except (RuntimeError, OSError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        numbers, _ = add_picture_nodes(obj, folder)
        tools.model = f.name
        tools.numbers.clear()
        for name, count, about in NUMBERS:
            if name not in numbers:
                continue
            n = tools.numbers.add()
            n.name, n.count, n.about = name, count, about
            v = numbers[name] if isinstance(numbers[name], list) else [numbers[name]]
            n.value = float(v[0])
            n.vector = [float(v[i]) if i < len(v) else 0.0 for i in range(4)]
        known = pieces().get(f.name, {})
        tools.base_id = known["ids"][0][0] if known.get("ids") else ""
        tools.has_picture = bool(known.get("picture"))
        base = obj.copy()
        base.data = obj.data.copy()
        base[BASE] = True
        base.name = "Base " + f.name[:40]
        base.display_type = "WIRE"
        context.collection.objects.link(base)
        base.hide_set(True)
        obj.name = "Edit " + f.name[:40]
        tools.base = base
        tools.limit = game_counts(base)[0]
        tools.own_color = tools.has_picture
        only(context, obj)
        note = "" if tools.base_id else ". The ID of a piece with this model isn't known"
        self.report({"INFO"}, f"Loaded {f.name}, room for about {tools.limit} vertices{note}")
        return {"FINISHED"}


class AM_OT_fix_uv(bpy.types.Operator):
    """Lays stretched parts of the picture out anew. The rest of the UV map stays"""

    bl_idname = "am.fix_uv"
    bl_label = "Fix stretched picture"
    bl_options = {"REGISTER", "UNDO"}

    factor: FloatProperty(name="Stretched", default=2.0, min=1.1, max=20, description="How many times more than usual counts as stretched")
    rings: IntProperty(name="Around", default=1, min=0, max=10, description="How many faces around are laid out too")

    @classmethod
    def poll(cls, context):
        return len(models(context)) == 1

    def execute(self, context):
        obj = models(context)[0]
        only(context, obj)
        mesh = obj.data
        if not mesh.uv_layers:
            self.report({"ERROR"}, "The model has no UV map. Use Prepare first")
            return {"CANCELLED"}
        active = mesh.uv_layers.active_index
        done = 0
        # The first set holds the folds, the second the weave: both get stretched.
        for layer in range(min(2, len(mesh.uv_layers))):
            mesh.uv_layers.active_index = layer
            done = max(done, self.layer(mesh))
        mesh.uv_layers.active_index = active
        self.report({"INFO"}, f"{done} faces laid out anew" if done else "Nothing is stretched")
        return {"FINISHED"}

    def layer(self, mesh):
        bm = bmesh.new()
        bm.from_mesh(mesh)
        uv = bm.loops.layers.uv.active
        ratio = {}
        for f in bm.faces:
            points = [l[uv].uv for l in f.loops]
            area = abs(sum(points[i].cross(points[(i + 1) % len(points)]) for i in range(len(points)))) / 2
            ratio[f] = f.calc_area() / max(area, 1e-9)
        good = sorted(r for r in ratio.values() if r < 1e8)
        if not good:
            bm.free()
            return 0
        usual = good[len(good) // 2]
        bad = {f for f, r in ratio.items() if r > usual * self.factor}
        for _ in range(self.rings):
            bad |= {g for f in bad for e in f.edges for g in e.link_faces}
        count = len(bad)
        for f in bm.faces:
            f.select_set(f in bad)
        for f in bm.faces:
            for l in f.loops:
                # The edge of the patch stays where it is.
                outside = any(g not in bad for g in l.vert.link_faces)
                l[uv].pin_uv = f in bad and outside
        bm.to_mesh(mesh)
        bm.free()
        if count and count < len(mesh.polygons):
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.uv.unwrap(method="ANGLE_BASED", margin=0)
            bpy.ops.object.mode_set(mode="OBJECT")
        bm = bmesh.new()
        bm.from_mesh(mesh)
        uv = bm.loops.layers.uv.active
        for f in bm.faces:
            for l in f.loops:
                l[uv].pin_uv = False
        bm.to_mesh(mesh)
        bm.free()
        return count if count < len(mesh.polygons) else 0


def load_bodies(context, fit):
    """The bare body of a build (mr1, fb1 ...) with its parts numbered; all of it is shown."""
    out = []
    for name, entries in find_entries(context, f"^(hand|feet)_{fit}_000_nude_cull$").items():
        path = os.path.join(extract(context, most_detailed(context, entries), textures=False), "model.glb")
        regions = glb_regions(path)
        obj = load_glb(path)
        if len(regions) != len(obj.data.vertices):
            raise RuntimeError("The body's parts can't be read")
        a = obj.data.attributes.new(REGION, "INT", "POINT")
        a.data.foreach_set("value", regions)
        layer = "upper" if name.startswith("hand") else "lower"
        obj[BODY] = True
        obj[LAYER] = layer
        obj[HIDDEN] = []
        obj.name = f"Body {layer}"
        out.append(obj)
    if len(out) != 2:
        raise RuntimeError("The game has no body of this build")
    return out


class AM_OT_body(bpy.types.Operator):
    """Loads the body, to see and choose what the piece hides"""

    bl_idname = "am.body"
    bl_label = "Show the body"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        tools = context.scene.am_tools
        fit = "mr1" if "_mr1_" in tools.model or (tools.fit == "mr1" and "_fr1_" not in tools.model) else "fr1"
        selected = list(context.selected_objects)
        for o in bodies(context):
            bpy.data.objects.remove(o)
        known = pieces().get(tools.model, {}).get("hide", {})
        try:
            for obj in load_bodies(context, fit):
                obj[HIDDEN] = mask_regions(known.get(obj[LAYER], "0"))
                show_hidden(obj)
        except (RuntimeError, OSError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        bpy.ops.object.select_all(action="DESELECT")
        for o in selected:
            o.select_set(True)
        if selected:
            context.view_layer.objects.active = selected[0]
        return {"FINISHED"}


class AM_OT_cover(bpy.types.Operator):
    """Hides the parts of the body that the selected model covers, and shows the others"""

    bl_idname = "am.cover"
    bl_label = "Hide what is covered"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(bodies(context)) and len(models(context)) == 1 and not models(context)[0].get(BODY)

    def execute(self, context):
        from mathutils.bvhtree import BVHTree
        from mathutils.kdtree import KDTree

        obj = models(context)[0]
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bm.transform(obj.matrix_world)
        tree = BVHTree.FromBMesh(bm)
        # The skin has to go on a little under the model's edges (collar, sleeves, hem).
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
        places = []
        for e in bm.edges:
            if e.is_boundary:
                a, b = (v.co for v in e.verts)
                steps = int((b - a).length / 0.005) + 1
                places += [a.lerp(b, k / steps) for k in range(steps + 1)]
        bm.free()
        border = KDTree(len(places))
        for i, p in enumerate(places):
            border.insert(p, i)
        border.balance()
        reach = context.scene.am_tools.cover
        total = 0
        for body in bodies(context):
            regions = body.data.attributes[REGION]
            world = body.matrix_world
            turn = world.to_3x3()
            seen = {}
            for v in body.data.vertices:
                r = regions.data[v.index].value
                if not r:
                    continue
                at, way = world @ v.co, (turn @ v.normal).normalized()
                hit = tree.ray_cast(at - way * 0.003, way, reach + 0.003)
                n = seen.setdefault(r, [0, 0])
                n[0] += hit[0] is not None and (not places or border.find(at)[2] > 0.02)
                n[1] += 1
            # A part goes only if all of it is under the model: anything less is a hole in the body.
            hidden = [r for r, (a, b) in seen.items() if a == b]
            body[HIDDEN] = hidden
            total += len(hidden)
            show_hidden(body)
        context.scene.am_tools.own_hide = True
        self.report({"INFO"}, f"{total} parts of the body are hidden")
        return {"FINISHED"}


class AM_OT_hide_selected(bpy.types.Operator):
    """Hides or shows the body parts of the selected faces (edit mode of the body)"""

    bl_idname = "am.hide_selected"
    bl_label = "Hide selected parts"
    bl_options = {"REGISTER", "UNDO"}

    show: BoolProperty()

    @classmethod
    def poll(cls, context):
        return bool(context.object and context.object.get(BODY))

    def execute(self, context):
        obj = context.object
        mode = obj.mode
        bpy.ops.object.mode_set(mode="OBJECT")
        regions = obj.data.attributes[REGION]
        chosen = {regions.data[v.index].value for v in obj.data.vertices if v.select} - {0}
        hidden = set(obj[HIDDEN])
        obj[HIDDEN] = sorted(hidden - chosen if self.show else hidden | chosen)
        show_hidden(obj)
        context.scene.am_tools.own_hide = True
        bpy.ops.object.mode_set(mode=mode)
        return {"FINISHED"}


class AM_OT_new_picture(bpy.types.Operator):
    """Makes an empty color picture for the model, to paint on"""

    bl_idname = "am.new_picture"
    bl_label = "New color picture"
    bl_options = {"REGISTER", "UNDO"}

    color: FloatVectorProperty(name="Color", subtype="COLOR", size=4, default=(0.5, 0.5, 0.5, 1), min=0, max=1)

    @classmethod
    def poll(cls, context):
        return len(models(context)) == 1

    def execute(self, context):
        obj = models(context)[0]
        side = int(context.scene.am_tools.size)
        image = bpy.data.images.new("AM color", side, side)
        image.generated_color = self.color
        if not obj.data.materials:
            obj.data.materials.append(bpy.data.materials.new("AM " + obj.name))
        mat = obj.data.materials[0]
        mat.use_nodes = True
        tree = mat.node_tree
        bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if not bsdf:
            self.report({"ERROR"}, "The material has no Principled BSDF")
            return {"CANCELLED"}
        node = tree.nodes.new("ShaderNodeTexImage")
        node.image = image
        node.location = (-700, 0)
        tree.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
        tree.nodes.active = node
        context.scene.am_tools.own_color = True
        return {"FINISHED"}


class AM_UL_found(bpy.types.UIList):
    def draw_item(self, _context, layout, _data, item, _icon, _active, _prop, _index):
        known = pieces().get(item.name, {})
        layout.label(text=item.name, icon="TEXTURE" if known.get("picture") else ("CHECKMARK" if known.get("ids") else "MESH_DATA"))


class AM_OT_start_from_base(bpy.types.Operator):
    """Makes a copy of the base to edit"""

    bl_idname = "am.start_from_base"
    bl_label = "Edit a copy of the base"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return base_of(context) is not None

    def execute(self, context):
        base = base_of(context)
        new = base.copy()
        new.data = base.data.copy()
        if BASE in new:
            del new[BASE]
        new.name = context.scene.am_tools.name or "My model"
        new.display_type = "TEXTURED"
        for c in base.users_collection:
            c.objects.link(new)
        base.hide_set(True)
        only(context, new)
        return {"FINISHED"}


class AM_OT_fit(bpy.types.Operator):
    """Moves and scales the selected model to where the base is"""

    bl_idname = "am.fit"
    bl_label = "Fit to the base"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return base_of(context) is not None and bool(models(context))

    def execute(self, context):
        objects = models(context)
        low, high = box([base_of(context)])
        low2, high2 = box(objects)
        height, height2 = (high - low).z, (high2 - low2).z
        if height2 < 1e-6:
            self.report({"ERROR"}, "The model has no height")
            return {"CANCELLED"}
        k = height / height2
        move = Matrix.Translation((low + high) / 2) @ Matrix.Scale(k, 4) @ Matrix.Translation(-(low2 + high2) / 2)
        for o in objects:
            if o.parent not in objects:
                o.matrix_world = move @ o.matrix_world
        self.report({"INFO"}, f"Scaled by {k:.3f}")
        return {"FINISHED"}


class AM_OT_wrap(bpy.types.Operator):
    """Pushes the vertices that are inside the base out of it, so the body doesn't show through"""

    bl_idname = "am.wrap"
    bl_label = "Push out of the base"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return base_of(context) is not None and bool(models(context))

    def execute(self, context):
        base = base_of(context)
        for o in models(context):
            only(context, o)
            m = o.modifiers.new("AM wrap", "SHRINKWRAP")
            m.target = base
            m.wrap_method = "NEAREST_SURFACEPOINT"
            m.wrap_mode = "OUTSIDE"
            m.offset = 0.002
            if o.data.shape_keys:
                o.shape_key_clear()
            bpy.ops.object.modifier_apply(modifier=m.name)
        return {"FINISHED"}


class AM_OT_prepare(bpy.types.Operator):
    """Joins the selected model into one mesh, applies everything, adds a UV map if there is none, and simplifies it to fit the base"""

    bl_idname = "am.prepare"
    bl_label = "Prepare"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(models(context))

    def execute(self, context):
        objects = models(context)
        for o in objects:
            only(context, o)
            # A shared mesh can't be changed for one object.
            if o.data.users > 1:
                o.data = o.data.copy()
            if o.data.shape_keys:
                o.shape_key_clear()
            for m in list(o.modifiers):
                if m.type == "ARMATURE":
                    # The mod moves the model as the base moves.
                    o.modifiers.remove(m)
                    continue
                try:
                    bpy.ops.object.modifier_apply(modifier=m.name)
                except RuntimeError as e:
                    self.report({"WARNING"}, f"{o.name}: {m.name} not applied: {e}")
        only(context, objects[0])
        for o in objects[1:]:
            o.select_set(True)
        if len(objects) > 1:
            bpy.ops.object.join()
        obj = context.view_layer.objects.active
        world = obj.matrix_world.copy()
        obj.parent = None
        obj.matrix_world = world
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

        bm = bmesh.new()
        bm.from_mesh(obj.data)
        bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context="VERTS")
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.to_mesh(obj.data)
        bm.free()
        obj.data.update()
        if context.scene.am_tools.smooth:
            # Flat faces share no vertices, so they use up the limit.
            obj.data.polygons.foreach_set("use_smooth", [True] * len(obj.data.polygons))
            obj.data.update()

        if not obj.data.uv_layers:
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            bpy.ops.uv.smart_project(island_margin=0.01)
            bpy.ops.object.mode_set(mode="OBJECT")

        limit = context.scene.am_tools.limit
        before = game_counts(obj)[0]
        if limit:
            # Seams count more than once, so it takes a few tries.
            for _ in range(6):
                now = game_counts(obj)[0]
                if now <= limit:
                    break
                m = obj.modifiers.new("AM decimate", "DECIMATE")
                m.ratio = max(0.01, limit / now * 0.97)
                m.use_collapse_triangulate = True
                bpy.ops.object.modifier_apply(modifier=m.name)
        now, triangles = game_counts(obj)
        obj.data.validate()
        self.report({"INFO"}, f"{now} vertices (before: {before}), {triangles} triangles")
        return {"FINISHED"}


class AM_OT_bake(bpy.types.Operator):
    """Draws the color of all materials of the model into one picture"""

    bl_idname = "am.bake"
    bl_label = "Bake color into a picture"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return len(models(context)) == 1

    def execute(self, context):
        obj = models(context)[0]
        if not obj.data.uv_layers:
            self.report({"ERROR"}, "The model has no UV map. Use Prepare first")
            return {"CANCELLED"}
        if not any(s.material for s in obj.material_slots):
            self.report({"ERROR"}, "The model has no material")
            return {"CANCELLED"}
        only(context, obj)
        side = int(context.scene.am_tools.size)
        image = bpy.data.images.new("am_color", side, side)
        added = []
        for slot in obj.material_slots:
            mat = slot.material
            if not mat:
                continue
            mat.use_nodes = True
            nodes = mat.node_tree.nodes
            node = nodes.new("ShaderNodeTexImage")
            node.image = image
            node.select = True
            nodes.active = node
            added.append((nodes, node))
        scene = context.scene
        engine = scene.render.engine
        scene.render.engine = "CYCLES"
        samples = scene.cycles.samples
        scene.cycles.samples = 4
        ok = True
        try:
            bpy.ops.object.bake(type="DIFFUSE", pass_filter={"COLOR"}, margin=16)
        except RuntimeError as e:
            self.report({"ERROR"}, f"Can't bake: {e}")
            ok = False
        scene.cycles.samples = samples
        scene.render.engine = engine
        for nodes, node in added:
            nodes.remove(node)
        if not ok:
            bpy.data.images.remove(image)
            return {"CANCELLED"}
        # One material that shows the picture.
        mat = bpy.data.materials.new("AM " + obj.name)
        mat.use_nodes = True
        node = mat.node_tree.nodes.new("ShaderNodeTexImage")
        node.image = image
        bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        mat.node_tree.links.new(node.outputs["Color"], bsdf.inputs["Base Color"])
        obj.data.materials.clear()
        obj.data.materials.append(mat)
        self.report({"INFO"}, "The picture is ready. Paint on it, or export")
        return {"FINISHED"}


class AM_OT_check(bpy.types.Operator):
    """Says what would go wrong in the game"""

    bl_idname = "am.check"
    bl_label = "Check"

    @classmethod
    def poll(cls, context):
        return len(models(context)) == 1

    def execute(self, context):
        found = problems(context, models(context)[0])
        for text, _ in found:
            self.report({"WARNING"}, text)
        if not found:
            self.report({"INFO"}, "No problems found")
        return {"FINISHED"}


class AM_OT_export(bpy.types.Operator):
    """Writes model.glb, texture.png and model.txt into a folder of custom_models"""

    bl_idname = "am.export"
    bl_label = "Export to the game"

    @classmethod
    def poll(cls, context):
        return len(models(context)) == 1 and bool(context.scene.am_tools.folder)

    def execute(self, context):
        tools = context.scene.am_tools
        obj = models(context)[0]
        for text, stops in problems(context, obj):
            self.report({"ERROR" if stops else "WARNING"}, text)
            if stops:
                return {"CANCELLED"}
        if tools.base_id and not re.fullmatch(r"[0-9A-Fa-f]{1,8}", tools.base_id.strip()):
            self.report({"ERROR"}, "The base ID is up to 8 letters and digits, such as 4C56ADAE")
            return {"CANCELLED"}
        root = bpy.path.abspath(tools.folder)
        if not os.path.isdir(root):
            self.report({"ERROR"}, "The section folder isn't there")
            return {"CANCELLED"}
        folder = os.path.join(root, safe_name(tools.name))
        os.makedirs(folder, exist_ok=True)

        only(context, obj)
        # The model alone: the mod takes its movement from the base.
        bpy.ops.export_scene.gltf(
            filepath=os.path.join(folder, "model.glb"),
            export_format="GLB",
            use_selection=True,
            export_apply=True,
            export_yup=True,
            export_texcoords=True,
            export_normals=True,
            export_skins=False,
            export_morph=False,
            export_animations=False,
            export_materials="NONE",
            export_draco_mesh_compression_enable=False,
        )
        image = color_image(obj) if tools.own_color else None
        palette = os.path.join(folder, "palette.png")
        if os.path.exists(palette):
            os.remove(palette)
        if image and tools.through_palette:
            try:
                n = save_palette_pair(image, folder, int(tools.size))
            except (RuntimeError, OSError, ValueError) as e:
                self.report({"ERROR"}, f"Can't make the palette: {e}")
                return {"CANCELLED"}
            self.report({"INFO"}, f"The picture has {n} colors")
            image = None
        elif image is None and os.path.exists(os.path.join(folder, "texture.png")) and tools.own_color:
            os.remove(os.path.join(folder, "texture.png"))
        pictures = (
            (image, "texture.png"),
            (picture_of(obj, NORMAL_NODE) if tools.own_normal else None, "normal.png"),
            (picture_of(obj, SHINE_NODE) if tools.own_shine else None, "shine.png"),
        )
        try:
            for picture, name in pictures:
                path = os.path.join(folder, name)
                if picture:
                    save_png(picture, path, int(tools.size))
                elif name == "texture.png" and tools.own_color and tools.through_palette:
                    continue
                elif os.path.exists(path):
                    # From an earlier export: it would be used again.
                    os.remove(path)
        except (RuntimeError, OSError) as e:
            self.report({"ERROR"}, f"Can't save a picture: {e}")
            return {"CANCELLED"}
        lines = [f"name = {tools.name}"]
        path = os.path.join(folder, "model.txt")
        base_id = tools.base_id.strip().upper()
        if not base_id and os.path.exists(path):
            # Keep the one the mod chose.
            with open(path, encoding="utf-8", errors="replace") as f:
                old = re.search(r"^\s*base\s*=\s*([0-9A-Fa-f]+)", f.read(), re.M)
            base_id = old[1] if old else ""
        if base_id:
            lines.append(f"base = {base_id}")
            if tools.keep_maps:
                lines.append("keep_maps = yes")
            for n in tools.numbers:
                if n.change:
                    v = [n.value] if n.count == 1 else list(n.vector)[: n.count]
                    lines.append(f"number.{n.name} = " + " ".join(f"{x:.6g}" for x in v))
            if tools.own_hide:
                known = pieces().get(tools.model, {}).get("hide", {})
                for o in bodies(context):
                    # A piece that hides nothing there has no list to change.
                    if len(o[HIDDEN]) or o[LAYER] in known:
                        lines.append(f"hide_{o[LAYER]} = " + number_mask(o[HIDDEN]))
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write("\r\n".join(lines) + "\r\n")
        elif tools.own_hide or any(n.change for n in tools.numbers):
            self.report({"WARNING"}, "Without a base ID the numbers and hidden parts are not exported")
        size = os.path.getsize(os.path.join(folder, "model.glb"))
        if size > 16 << 20:
            self.report({"ERROR"}, "model.glb is over 16 MB: the mod can't read it")
            return {"CANCELLED"}
        self.report({"INFO"}, f"Exported to {folder}" + ("" if image else " (no picture)"))
        return {"FINISHED"}


# --- Panel -----------------------------------------------------------------------------------


class AM_PT_setup(bpy.types.Panel):
    bl_label = "Game and SixNG"
    # Before Own items, which has the same number and is registered later.
    bl_order = 0
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Appearance Menu"

    def draw_header(self, context):
        if setup_problem(context):
            self.layout.label(text="", icon="ERROR")

    def draw(self, context):
        draw_setup(self.layout, context)


class AM_PT_panel(bpy.types.Panel):
    bl_label = "Change a piece of the game"
    bl_options = {"DEFAULT_CLOSED"}
    bl_order = 3
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Appearance Menu"

    def draw(self, context):
        tools = context.scene.am_tools
        col = self.layout.column()
        col.label(text="1. Model from the game")
        row = col.row(align=True)
        row.prop(tools, "search", text="")
        row.prop(tools, "fit", text="")
        col.operator("am.search", icon="VIEWZOOM")
        if tools.found:
            col.template_list("AM_UL_found", "", tools, "found", tools, "found_at", rows=5)
            col.operator("am.load", icon="IMPORT")
        col.operator("am.import_base", icon="FILE_FOLDER")
        col.prop(tools, "base")
        col.prop(tools, "base_id")
        known = pieces().get(tools.model, {}).get("ids", [])
        for piece, label in known[:3]:
            col.label(text=f"{piece}  {label}")
        if tools.model and not tools.has_picture:
            col.label(text="No picture of its own: fabric", icon="INFO")
        col.prop(tools, "limit")

        col.separator()
        col.label(text="2. Shape (select your model)")
        col.operator("am.start_from_base", icon="DUPLICATE")
        col.operator("am.fit", icon="FULLSCREEN_ENTER")
        col.operator("am.wrap", icon="MOD_SHRINKWRAP")
        col.prop(tools, "smooth")
        col.operator("am.prepare", icon="MODIFIER")
        col.operator("am.fix_uv", icon="UV")

        col.separator()
        col.label(text="3. Body under it")
        col.operator("am.body", icon="OUTLINER_OB_ARMATURE")
        col.prop(tools, "cover")
        col.operator("am.cover", icon="HIDE_ON")
        row = col.row(align=True)
        row.operator("am.hide_selected", text="Hide part").show = False
        row.operator("am.hide_selected", text="Show part").show = True

        col.separator()
        col.label(text="4. Material")
        col.prop(tools, "size")
        col.operator("am.new_picture", icon="IMAGE_DATA")
        col.operator("am.bake", icon="RENDER_STILL")
        col.prop(tools, "own_color")
        col.prop(tools, "through_palette")
        col.prop(tools, "own_normal")
        col.prop(tools, "own_shine")
        col.prop(tools, "keep_maps")
        for n in tools.numbers:
            row = col.row(align=True)
            row.prop(n, "change", text=n.name)
            sub = col.row(align=True)
            sub.enabled = n.change
            sub.prop(n, "value" if n.count == 1 else "vector", text="")

        col.separator()
        col.label(text="5. To the game")
        col.prop(tools, "name")
        col.prop(tools, "folder")
        col.prop(tools, "own_hide")
        col.operator("am.check", icon="CHECKMARK")
        col.operator("am.export", icon="EXPORT")


CLASSES = (
    AM_Found,
    AM_Number,
    AM_OT_setup_check,
    AM_Preferences,
    AM_Settings,
    AM_UL_found,
    AM_OT_search,
    AM_OT_load,
    AM_OT_fix_uv,
    AM_OT_body,
    AM_OT_cover,
    AM_OT_hide_selected,
    AM_OT_new_picture,
    AM_OT_import_base,
    AM_OT_start_from_base,
    AM_OT_fit,
    AM_OT_wrap,
    AM_OT_prepare,
    AM_OT_bake,
    AM_OT_check,
    AM_OT_export,
    AM_PT_setup,
    AM_PT_panel,
)


def register():
    # Folded once the paths are there.
    AM_PT_setup.bl_options = set() if setup_problem(bpy.context) else {"DEFAULT_CLOSED"}
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.am_tools = PointerProperty(type=AM_Settings)


def unregister():
    del bpy.types.Scene.am_tools
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
