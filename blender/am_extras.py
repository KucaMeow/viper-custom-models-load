# SPDX-License-Identifier: GPL-3.0-or-later
"""Fur and simulated cloth of one's own.

Fur grows where the vertex group "AM fur" is painted; the paint is also its length. Cloth: what is painted as
"AM cloth" hangs on a net that the packer lays over it (packer/net_build.py), fixed where the paint ends. The net is
an object that can be changed by hand. What is shown here of both is near to the game's own, not the same.
"""

import zlib
from dataclasses import dataclass, field

import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty
from mathutils import Vector
from mathutils.bvhtree import BVHTree

from . import main as am
from . import packs

NET, SHOWN = "am_net", "am_shown"       # on helper objects: about the net; what is shown ("fur", "hang")
STRANDS = 14000                         # shown at most


def fur_colours(_self, _context):
    if fur_colours.cache is None:
        packs.packer()
        import groom_build as gb

        fur_colours.cache = [(k, k.capitalize(), "") for k in gb.RAMPS]
    return fur_colours.cache


fur_colours.cache = None


class AM_Extra(bpy.types.PropertyGroup):
    cloth: EnumProperty(name="Cloth", items=[("GAME", "Garment's", "Simulated cloth of the game's garment that the model takes its movement from"),
                                             ("OWN", "Own cloth", "A net of its own, made to the shape of the painted part")])
    shape: EnumProperty(name="Shape", items=[("AUTO", "By the kind", "Skirts, dresses and coats go round the body, all else hangs"),
                                             ("STRIP", "Hangs from one place", "Tail, strap, scarf, ear flap, cape"),
                                             ("ROUND", "Goes round the body", "Skirt, coat; it may be open in front")])
    spacing: FloatProperty(name="Net step, cm", default=0, min=0, max=20, precision=1, description="Distance between points of the net. 0: chosen by the size. Finer costs the game more")
    freedom: FloatProperty(name="Freedom", default=1, min=0.05, max=1.5, description="How far the cloth may go from its place: less keeps it nearer to the shape of the model")
    outside: BoolProperty(name="Stays outside the model", default=True, description="The cloth moves freely outward and to the sides, but is stopped before it passes through the hard part of the model")
    give: EnumProperty(name="Softness", items=[("stiff", "Stiff", "Leather, thick felt"), ("cloth", "Cloth", ""), ("soft", "Soft", "Silk, thin knitwear")], default="cloth")
    weight: FloatProperty(name="Weight, g/m²", default=300, min=50, max=2000, description="A T-shirt is about 150, felt 300, leather 900")
    fur: BoolProperty(name="Fur", description="Grows fur where it is painted")
    length: FloatProperty(name="Length, cm", default=2, min=0.2, max=30, precision=1, description="Where the paint is full; half the paint gives half of it")
    density: IntProperty(name="Strands per cm²", default=100, min=5, max=250)
    lay: FloatProperty(name="Lies down", default=0.1, min=0, max=1, subtype="FACTOR", description="0 stands up, 1 lies along the surface")
    mess: FloatProperty(name="Messy", default=0.4, min=0, max=1, subtype="FACTOR")
    colour: EnumProperty(name="Color", items=fur_colours)
    shine: EnumProperty(name="Kind of fur", items=[("garment fur", "Fur", "As on the game's fur hats"), ("thick fur", "Thick, dull", "As on animal costumes"), ("hair", "Hair", "Glossy")])


@dataclass
class Extra:
    """What an item gets besides its model."""
    parts: dict = field(default_factory=dict)
    rows: list = field(default_factory=list)
    tags: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    cloths: list = field(default_factory=list)      # (particles, triangles) of its cloths
    strands: int = 0

    def put(self, made):
        item = made[0]
        item.parts = self.parts
        if self.rows:
            item.cloth = (item.cloth[0] if item.cloth else [], self.rows)
        return made


def common_skin(mesh):
    """(joints, weights, bones) of the vertices, with the bones that every character has: a garment's own bones
    are replaced by the one they hang on."""
    import drawable_build as db

    if mesh.skin is None:
        n = len(mesh.pos)
        return np.zeros((n, 1), np.int64), np.ones((n, 1)), [db.joaat("BM_Head")]
    bones = list(mesh.skin.bones)
    if mesh.skeleton:
        chain = mesh.skeleton.bones
        for b in chain:
            up = b
            while up["parent"] is not None:
                up = chain[up["parent"]]
            h = db.joaat(b["name"])
            bones = [up["hang"] if x == h else x for x in bones]
    names = list(dict.fromkeys(bones))
    return np.array([names.index(b) for b in bones])[mesh.skin.joints], np.asarray(mesh.skin.weights, float), names


# --- Cloth -----------------------------------------------------------------------------------


def goes_round(context, own):
    if own.shape != "AUTO":
        return own.shape == "ROUND"
    return packs.kind_of(context.scene.am_packs).startswith(("skirt", "dress", "jackettrench", "coat", "jacketrobe"))


def nets_of(context, obj):
    return sorted((o for o in context.scene.objects if o.type == "MESH" and o.get(NET) and o.am_net_of == obj), key=lambda o: o[NET][4])


def mark_of(mesh, soft, own, round_):
    data = np.round(np.concatenate([mesh.pos, soft[:, None]], 1) * 1e3).astype(np.int32).tobytes()
    return f"{zlib.crc32(data):08x} {own.spacing:.2f} {round_}"


def lay_nets(context, obj, mesh, soft):
    """(the soft surface, its nets, whether they are the ones shown): those shown, as changed by hand, if the model
    is still as it was; otherwise new ones."""
    packs.packer()
    import net_build as nb

    own = obj.am_extra
    if not (soft > nb.SOFT).any():
        raise RuntimeError("Paint what moves first: 4. Cloth, Moves")
    round_ = goes_round(context, own)
    surface = nb.Surface(mesh.pos, mesh.tri, soft)
    shown, mark = nets_of(context, obj), mark_of(mesh, soft, own, round_)
    if len(shown) == len(surface.parts) and all(o.get("am_mark") == mark and len(o.data.vertices) == o[NET][0] * o[NET][1] for o in shown):
        laid = []
        for o in shown:
            rows, cols, closed, round_, _ = o[NET]
            laid.append(nb.Laid(np.array([o.matrix_world @ v.co for v in o.data.vertices]), rows, cols, bool(closed), o["am_length"], bool(round_)))
        return surface, laid, True
    return surface, [surface.lay(k, round_, own.spacing / 100) for k in surface.parts], False


def reach_of(own, mesh, soft, surface, laid):
    """How far the particles of each net may go, and how far of that inward (None: no stop there)."""
    import net_build as nb

    if not own.outside:
        return [(l.reach(own.freedom), None) for l in laid]
    hard, slot = mesh.tri[(soft[mesh.tri] <= nb.SOFT).all(1)], surface.slot()
    return [nb.stay_out(l, own.freedom, mesh.pos[(slot == i) & (soft > nb.SOFT)], mesh.pos, hard) for i, l in enumerate(laid, 1)]


def make_cloth(context, obj, mesh, soft):
    """(nets for the packer, how the model hangs on them, farthest vertex, the soft surface)."""
    surface, laid, _ = lay_nets(context, obj, mesh, soft)
    import cloth_build as cb
    import net_build as nb

    own = obj.am_extra
    joints, weights, bones = common_skin(mesh)
    nets = []
    for l, (reach, back) in zip(laid, reach_of(own, mesh, soft, surface, laid)):
        j, w = nb.skin_of(l.pos, mesh.pos, joints, weights, len(bones))
        nets.append(cb.Net(l.pos, l.rows, l.cols, l.closed, reach, bones, j, w, cb.GIVE[own.give], own.weight / 1000, back))
    hold = surface.hold({k: l.length / (l.rows - 1) for k, l in zip(surface.parts, laid)})
    tops = [(i, n.pos, np.concatenate([n.quads[:, c] for c in ([0, 1, 2], [0, 2, 3], [0, 1, 3], [1, 2, 3])])) for i, n in enumerate(nets)]
    cloth, far = cb.bind(mesh.pos, hold, mesh.pos, surface.slot(), tops)
    return nets, cloth, float(far.max()), surface


def add_cloth(context, obj, mesh, soft, base, extra):
    if not soft.any():
        return 0.0
    pm = packs.packer()
    import cloth_build as cb
    from rpf9_pack import asset_id

    nets, mesh.cloth, far, surface = make_cloth(context, obj, mesh, soft)
    names = [f"cloth{i}" for i in range(1, len(nets) + 1)]
    mesh.cloth.ids = [asset_id(pm.part_name(base, n)) for n in names]
    for n, i, net in zip(names, mesh.cloth.ids, nets):
        extra.parts[n] = (cb.build_cloth(net, i), b"")
        extra.cloths.append(cb.read_cloth(extra.parts[n][0]))
    extra.rows += pm.volumes_of(packs.kind_of(context.scene.am_packs))
    if surface.left:
        extra.notes.append(f"{surface.left} more parts are painted as cloth and stay hard: an item has {cb.MOST_CLOTHS} cloths at most, and specks don't count")
    return far


# --- Fur -------------------------------------------------------------------------------------


def grow(context, obj, mesh, paint, extra):
    """The grooms of the painted fur, and notes about them into `extra`."""
    packs.packer()
    import cloth_build as cb
    import groom_build as gb

    own = obj.am_extra
    fur = gb.Fur(own.length / 100, own.density, own.lay, own.mess)
    ride = None
    if mesh.cloth and extra.cloths:
        tops, faces = extra.cloths[0]           # the game's grooms ride on the first cloth of a garment only
        soft = (mesh.cloth.hold > 0.5) & (mesh.cloth.slot == 1)
        if ((mesh.cloth.hold > 0.5) & (mesh.cloth.slot > 1) & (paint > 0.02)).any():
            extra.notes.append("Fur moves with the largest cloth only: on the other cloths it will stay behind")

        def ride(points):
            who, share, _ = cb.nearest(points, tops, faces)
            on, step = np.empty(len(points), bool), 512
            for s in range(0, len(points), step):
                on[s:s + step] = soft[((points[s:s + step, None] - mesh.pos[None]) ** 2).sum(2).argmin(1)]
            return faces[who], np.where(on[:, None], np.clip(share, 0, 1), 0)

    joints, weights, bones = common_skin(mesh)
    out = []
    for part in gb.shares(mesh.pos, mesh.tri, paint, fur.density, 4):
        g, about = gb.plant(mesh.pos, part, paint, mesh.uv, joints, weights, bones, fur, ride)
        extra.strands += about["strands"]
        out.append(g)
        if about["density"] < 0.95 * fur.density:
            extra.notes.append(f"So much fur is more than the game's own: {about['density']:.0f} strands per cm² instead of {fur.density:.0f}")
    return out


def add_fur(context, obj, mesh, paint, base, extra):
    own = obj.am_extra
    if not own.fur or not (paint > 0.02).any():
        return
    pm = packs.packer()
    import cloth_build as cb
    import groom_build as gb
    from rpf9_pack import asset_id

    if mesh.cloth and not extra.cloths:         # the game's garment
        name = packs.garment_name(context, pm)
        extra.cloths = [c[1:] for c in packs.garments().cloth_of(context, name)[2]]
    for i, g in enumerate(grow(context, obj, mesh, paint, extra), 1):
        extra.parts[f"fur{i}"] = gb.build(g)
        extra.rows.append(asset_id(pm.part_name(base, f"fur{i}")))
    extra.tags = {gb.TAG_COLOUR: [gb.COLOURS[own.colour]], gb.TAG_SHINE: [gb.SHINE[own.shine]]}


# --- What is shown ---------------------------------------------------------------------------


def shown(context, obj, what):
    return [o for o in context.scene.objects if o.get(SHOWN) == what and o.am_net_of == obj]


def drop(objects):
    for o in objects:
        data = o.data
        bpy.data.objects.remove(o)
        if not data.users:
            bpy.data.meshes.remove(data)


def helper(context, obj, name, vertices, edges, faces):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(p) for p in np.asarray(vertices).tolist()], edges, faces)
    o = bpy.data.objects.new(name, mesh)
    o[am.BASE] = True                           # never taken for the player's own model
    o.am_net_of = obj
    context.scene.collection.objects.link(o)
    return o


def read(context, obj):
    """The model with its bones, as far as it has them yet."""
    pm, tools = packs.packer(), context.scene.am_packs
    if obj.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    mesh, _, paint = packs.read_mesh(context, obj, pm)
    try:
        mesh.skin = pm.hang(mesh, packs.kind_of(tools), tools.bone.strip() or None)
    except Exception:                           # no kind or no weights yet: enough to look at
        mesh.skin = None
    return mesh, paint


def show_nets(context, obj, mesh, soft):
    surface, laid, same = lay_nets(context, obj, mesh, soft)
    if same:
        for o in nets_of(context, obj):
            o.hide_set(False)
        return laid
    drop(nets_of(context, obj))
    mark = mark_of(mesh, soft, obj.am_extra, goes_round(context, obj.am_extra))
    for i, l in enumerate(laid):
        k = np.arange(l.rows * l.cols).reshape(l.rows, l.cols)
        right = np.roll(k, -1, 1) if l.closed else k[:, 1:]
        left = k if l.closed else k[:, :-1]
        faces = np.stack([left[:-1], right[:-1], right[1:], left[1:]], 2).reshape(-1, 4).tolist()
        o = helper(context, obj, "AM net of " + obj.name, l.pos, [], faces)
        o[NET], o["am_mark"], o["am_length"] = [l.rows, l.cols, int(l.closed), int(l.round), i], mark, l.length
        o.display_type, o.show_in_front, o.hide_render = "WIRE", True, True
    return laid


def body_push(context):
    """Keeps points a centimetre out of the body and the head."""
    import re

    points, faces = [], []
    for o in packs.persons(context):
        if o.type == "MESH" and (o[packs.PERSON] == "body" or re.search(r"_head_[a-z0-9]+_[a-z]+_\d+_[a-z](\b|/)", o.data.name)):
            o.data.calc_loop_triangles()
            first = len(points)
            points += [o.matrix_world @ v.co for v in o.data.vertices]
            faces += [tuple(first + i for i in t.vertices) for t in o.data.loop_triangles]
    if not faces:
        return None
    tree = BVHTree.FromPolygons(points, faces)

    def push(x):
        x = x.copy()
        for i, p in enumerate(x):
            at, n, _, d = tree.find_nearest(Vector(p), 0.12)
            if at is not None:
                out = (Vector(p) - at).dot(n)
                if out < 0.01 and (out < 0 or d < 0.01):
                    x[i] = at + n * 0.01
        return x

    return push


def ribbons(points, width):
    """Strands as flat bands: (vertices, faces)."""
    m, k = points.shape[:2]
    way = np.gradient(points, axis=1)
    side = np.cross(way, np.random.default_rng(3).normal(size=(m, 1, 3)))
    side /= np.maximum(np.linalg.norm(side, axis=2, keepdims=True), 1e-9)
    thin = np.linspace(1, 0.3, k)[None, :, None] * width / 2
    v = np.stack([points - side * thin, points + side * thin], 2).reshape(-1, 3)
    a = (np.arange(m)[:, None] * k + np.arange(k - 1)[None]).ravel() * 2
    return v, np.stack([a, a + 1, a + 3, a + 2], 1)


def show_fur(context, obj):
    mesh, paint = read(context, obj)
    g, extra = packs.garments(), Extra()
    if not (paint[g.FUR] > 0.02).any():
        raise RuntimeError("Paint where the fur grows first")
    grooms = grow(context, obj, mesh, paint[g.FUR], extra)
    import groom_build as gb

    drop(shown(context, obj, "fur"))
    rgb = gb.RAMPS[obj.am_extra.colour][1]
    names = {gb.joaat(b): b for b in packs.packer().kinds_table()["bones"]}
    total = sum(int(x.counts[:, 0].sum()) for x in grooms)
    skeleton = packs.garments().body_skeleton(context)
    for groom in grooms:
        part = int(groom.counts[:, 0].sum())
        points, guides, share = gb.sample(groom, max(STRANDS * part // total, 200))
        seen = max(part / len(points), 1)
        v, f = ribbons(points, 0.0004 * min(seen, 25) ** 0.7)
        o = helper(context, obj, "AM fur of " + obj.name, v, [], f.tolist())
        o[SHOWN], o.hide_select = "fur", True
        mat = bpy.data.materials.get("AM fur " + obj.am_extra.colour) or bpy.data.materials.new("AM fur " + obj.am_extra.colour)
        linear = [(c / 255) ** 2.2 for c in (rgb >> 16, rgb >> 8 & 255, rgb & 255)]
        mat.diffuse_color, mat.use_nodes = (*linear, 1), True
        node = mat.node_tree.nodes.get("Principled BSDF")
        node.inputs["Base Color"].default_value, node.inputs["Roughness"].default_value = (*linear, 1), 0.6
        o.data.materials.append(mat)
        if skeleton and mesh.skin:
            # It moves with the body: each strand with the bones of its guides.
            table = np.zeros((len(groom.points), len(groom.bones)))
            for i in range(groom.joints.shape[1]):
                np.add.at(table, (np.arange(len(table)), groom.joints[:, i]), groom.weights[:, i])
            table = (table[guides] * share[:, :, None]).sum(1)
            per = 2 * groom.points.shape[1]
            for b, bone in enumerate(groom.bones):
                on = np.nonzero(table[:, b] > 0.01)[0]
                if bone in names and len(on):
                    group = o.vertex_groups.new(name=names[bone])
                    for i in on.tolist():
                        group.add(range(i * per, (i + 1) * per), float(table[i, b]), "REPLACE")
            o.modifiers.new("AM movement", "ARMATURE").object = skeleton
    return extra


def show_hang(context, obj):
    mesh, paint = read(context, obj)
    soft = paint[packs.garments().CLOTH]
    show_nets(context, obj, mesh, soft)
    nets, cloth, _, _ = make_cloth(context, obj, mesh, soft)
    import net_build as nb

    push = body_push(context)
    new = nb.follow(mesh.pos, cloth, nets, [nb.hang(n, 2.0, push) for n in nets])
    drop(shown(context, obj, "hang"))
    for n in nets_of(context, obj):
        n.hide_set(True)
    o = helper(context, obj, "AM hanging " + obj.name, new, [], mesh.tri.tolist())
    o[SHOWN], o.hide_select = "hang", True
    uv = o.data.uv_layers.new(name="UVMap")
    flat = np.stack([mesh.uv[:, 0], 1 - mesh.uv[:, 1]], 1)[mesh.tri.ravel()]
    uv.data.foreach_set("uv", flat.astype(np.float32).ravel())
    o.data.polygons.foreach_set("use_smooth", np.ones(len(mesh.tri), bool))
    packs.garments().join_seams(o)
    for s in obj.material_slots[:1]:
        o.data.materials.append(s.material)
    obj.display_type = "BOUNDS"
    return float(np.linalg.norm(new - mesh.pos, axis=1).max())


def back(context, obj):
    drop(shown(context, obj, "hang"))
    obj.display_type = "TEXTURED"


# --- Operators and panel ---------------------------------------------------------------------


class Mine:
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return len(am.models(context)) == 1


class AM_OT_net(Mine, bpy.types.Operator):
    """Lays the net of the cloth over the painted part and shows it. Its points may be moved by hand, but not added or removed"""

    bl_idname = "am.net"
    bl_label = "Show the net"

    def execute(self, context):
        obj = am.models(context)[0]
        try:
            mesh, paint = read(context, obj)
            soft = paint[packs.garments().CLOTH]
            show_nets(context, obj, mesh, soft)
            surface, laid, _ = lay_nets(context, obj, mesh, soft)
            most = [r.max() for r, _ in reach_of(obj.am_extra, mesh, soft, surface, laid)]
        except Exception as e:
            return packs.fail(self, e)
        am.only(context, obj)
        space = context.space_data
        if space and space.type == "VIEW_3D" and space.shading.type in ("MATERIAL", "RENDERED"):
            space.shading.type, space.shading.color_type = "SOLID", "TEXTURE"     # there the net would be behind the model
        self.report({"INFO"}, ", ".join(f"{n.rows} x {n.cols}, {n.length * 100:.0f} cm long, goes up to {m * 100:.0f} cm" for n, m in zip(laid, most)))
        return {"FINISHED"}


class AM_OT_hang(Mine, bpy.types.Operator):
    """Lets the cloth hang for two seconds and shows the result; it doesn't change the model"""

    bl_idname = "am.hang"
    bl_label = "Let it hang"

    def execute(self, context):
        obj = am.models(context)[0]
        try:
            far = show_hang(context, obj)
        except Exception as e:
            return packs.fail(self, e)
        am.only(context, obj)
        self.report({"INFO"}, f"The cloth moved by {far * 100:.0f} cm")
        return {"FINISHED"}


class AM_OT_hang_back(Mine, bpy.types.Operator):
    """Takes the net and the hanging cloth away; the model is as it was"""

    bl_idname = "am.hang_back"
    bl_label = "Back"

    def execute(self, context):
        obj = am.models(context)[0]
        back(context, obj)
        drop(nets_of(context, obj))
        return {"FINISHED"}


class AM_OT_fur_show(Mine, bpy.types.Operator):
    """Shows a part of the strands. After a change press it again"""

    bl_idname = "am.fur_show"
    bl_label = "Show the fur"

    def execute(self, context):
        obj = am.models(context)[0]
        try:
            extra = show_fur(context, obj)
        except Exception as e:
            return packs.fail(self, e)
        am.only(context, obj)
        for note in extra.notes:
            self.report({"WARNING"}, note)
        self.report({"INFO"}, f"{extra.strands} strands in the game")
        return {"FINISHED"}


class AM_OT_fur_hide(Mine, bpy.types.Operator):
    """Takes the shown strands away; the item keeps its fur"""

    bl_idname = "am.fur_hide"
    bl_label = "Hide"

    def execute(self, context):
        drop(shown(context, am.models(context)[0], "fur"))
        return {"FINISHED"}


def draw_cloth(col, own):
    col.prop(own, "shape")
    col.prop(own, "give")
    grid = col.column(align=True)
    grid.prop(own, "freedom")
    grid.prop(own, "weight")
    grid.prop(own, "spacing")
    col.prop(own, "outside")
    col.operator("am.net", icon="MESH_GRID")
    row = col.row(align=True)
    row.operator("am.hang", icon="MOD_CLOTH")
    row.operator("am.hang_back", icon="LOOP_BACK")
    col.label(text="Takes one of the cloth slots", icon="INFO")


def draw_fur(col, own):
    col.prop(own, "colour")
    col.prop(own, "shine")
    grid = col.column(align=True)
    for k in ("length", "density", "lay", "mess"):
        grid.prop(own, k)
    row = col.row(align=True)
    row.operator("am.fur_show", icon="STRANDS")
    row.operator("am.fur_hide", icon="X")
    if own.cloth != "OWN":
        col.label(text="Takes one of the cloth slots", icon="INFO")


CLASSES = (AM_Extra, AM_OT_net, AM_OT_hang, AM_OT_hang_back, AM_OT_fur_show, AM_OT_fur_hide)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Object.am_extra = PointerProperty(type=AM_Extra)
    bpy.types.Object.am_net_of = PointerProperty(type=bpy.types.Object)


def unregister():
    del bpy.types.Object.am_net_of
    del bpy.types.Object.am_extra
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
