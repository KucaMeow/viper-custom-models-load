# SPDX-License-Identifier: GPL-3.0-or-later
"""Garments of the game as a start for own ones, and movement to watch them bend.

A garment of the game has helper bones of its own (GM_...). Programs of the game work out where they are from
the pose of the body, and that makes the folds. Here a model gets a garment's bones: by starting from that garment,
or by taking its movement. `packer/rig_play.py` runs the same programs, so what plays here is what the game does
with the bones.

Many garments also have cloth that the game simulates (it creases, swings, blows in the wind). A model made from
such a garment can use its cloth; the vertex group CLOTH says where and how much. That isn't in the preview.
"""

import json
import os
import re
import struct

import bmesh
import bpy
import numpy as np
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, StringProperty
from mathutils import Matrix, Quaternion, Vector
from mathutils.kdtree import KDTree

from . import main as am
from . import packs

GARMENT, BONES = "am_garment", "am_garment_bones"       # on the model: the garment's name, and its bones as text
CLOTH, CLEAN, FUR = "AM cloth", "AM clean", "AM fur"      # vertex groups: follows simulated cloth; takes no dirt and liquids; has fur
OWN = "bones"                       # value of packs.PERSON: an armature with a garment's bones beside the body's
UP = Matrix.Rotation(np.pi / 2, 4, "X")                 # what the importer of glTF does to bones without a parent
MOVES = {
    "WALK": ("Walk", "gameplay@locomotion@male_character@billy@normal@standing@walk@stance_neutral/move",
             "gameplay@locomotion@female_character@kat@normal@standing@walk@stance_neutral/move"),
    "RUN": ("Run", "gameplay@locomotion@male_character@dook@normal@standing@run@stance_neutral/move", "gameplay@locomotion@female_character@kat@normal@standing@run@stance_neutral/move"),
    "STRETCH": ("Stretch", "ambient@scenarios@stand@stretch@arms@male_a@average@idles@idle_med/idle_d",
                "ambient@scenarios@stand@stretch@female_a@average@idles@idle_med/idle_d"),
    "DANCE": ("Dance", "ambient@scenarios@stand@dance@hiphop@high@male_a@average@base/base",
              "ambient@scenarios@stand@dance@hiphop@high@female_a@average@base/base"),
    "YOGA": ("Yoga", "ambient@scenarios@sit@ground@yoga@male_a@average@base/base", "ambient@scenarios@sit@ground@yoga@female_a@average@base/base"),
}


# --- Bones of a garment ----------------------------------------------------------------------


def own_bones(obj):
    """The garment's bones a model has, or None."""
    packs.packer()
    import drawable_build as db

    text = obj.get(BONES)
    return db.Skeleton.of_text(text) if text else None


def bone_names(skeleton):
    return {b["name"] for b in skeleton.bones} if skeleton else set()


def body_skeleton(context):
    return next((o for o in packs.persons(context, "self") if o.type == "ARMATURE"), None)


def movers(context):
    """Every armature that plays: the body's, and one for each model with a garment's bones."""
    return [o for o in packs.persons(context) if o.type == "ARMATURE"]


def rig_module():
    packs.packer()
    import rig_play

    return rig_play


def matrix_of(t, q):
    """From a place and a rotation (x y z w)."""
    return Matrix.Translation(Vector(t)) @ Quaternion((q[3], q[0], q[1], q[2])).to_matrix().to_4x4()


def as_array(bone):
    """A bone of the garment as the preview counts: [place, rotation, scale], each (n, 1)."""
    return [np.array(bone[k], float)[:, None] for k in ("t", "q", "s")]


def give_skeleton(context, obj):
    """Makes the model move with the body, and with the garment's bones if it has them."""
    body = body_skeleton(context)
    m = next((m for m in obj.modifiers if m.type == "ARMATURE"), None)
    old = m and m.object
    own = own_bones(obj)
    if body and not m:
        m = obj.modifiers.new("AM movement", "ARMATURE")
    if m:
        m.object = body
    if old and old.get(packs.PERSON) == OWN:
        data = old.data
        bpy.data.objects.remove(old)
        bpy.data.armatures.remove(data)
    if not body or not own:
        return body
    import drawable_build as db
    R = rig_module()

    arm = bpy.data.objects.new("AM bones of " + obj.name, body.data.copy())
    arm.matrix_world = body.matrix_world
    arm[packs.PERSON] = OWN
    packs.collection(context, packs.ROOM).objects.link(arm)
    selected, active = list(context.selected_objects), context.view_layer.objects.active
    am.only(context, arm)
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        edit = arm.data.edit_bones
        # The character's own clothes may have bones of these names, in their places.
        for b in [b for b in edit if b.name.startswith("GM_") or b.name in bone_names(own)]:
            edit.remove(b)
        common = {db.joaat(b.name): b for b in edit}
        made = []
        for b in own.bones:
            up = made[b["parent"]] if b["parent"] is not None else common.get(b["hang"])
            if not up:
                raise RuntimeError(f"This character has no bone for {b['name']}")
            t, q, _ = as_array(b)
            e = edit.new(b["name"])
            e.head, e.tail = (0, 0, 0), (0, 0.03, 0)
            e.parent = up
            e.matrix = up.matrix @ matrix_of(R.to_gltf(0, t)[:, 0], R.to_gltf(1, q)[:, 0])
            made.append(e)
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
        arm.select_set(False)
        for o in selected:
            o.select_set(True)
        context.view_layer.objects.active = active
    # As in the game: a scale goes on along a child's own axes.
    for b in arm.data.bones:
        b.inherit_scale = "ALIGNED"
    m.object = arm
    show_bones(context)
    return arm


def show_bones(context):
    show = context.scene.am_garments.bones
    for arm in movers(context):
        own = arm.get(packs.PERSON) == OWN
        arm.show_in_front = True
        arm.data.display_type = "STICK"
        for b in arm.data.bones:
            b.hide = not (b.name.startswith("GM_") if own else b.name.startswith("SKEL_"))
        arm.hide_set(not show)


# --- Garments of the game --------------------------------------------------------------------


def fetch(context, name):
    """The garment as one mesh at the place it is worn, and its bones as text ('' if it has none)."""
    packs.packer()
    import drawable_build as db

    if not re.fullmatch(r"[a-z0-9_]+", name):
        raise RuntimeError("Choose a garment first")
    folder = os.path.join(am.work_folder(context), "garments", name)
    path, note = os.path.join(folder, "garment.glb"), os.path.join(folder, "skeleton.json")
    if not os.path.isfile(note):
        os.makedirs(folder, exist_ok=True)
        r = am.run_sixng(context, ["outfit", "garment", "--parts", f"^{name}$", "--body-shape", "gcweightback=0", "-o", path])
        part = next(iter(r.get("result", {}).get("parts", [])), None)
        if not r.get("ok") or not part or part.get("name") != name:
            raise RuntimeError("SixNG can't make this garment: " + str(r.get("error", ""))[:200])
        with open(os.path.join(am.extract(context, part["id"], textures=False), "sys.bin"), "rb") as f:
            bones = db.read_skeleton(f.read())
        with open(note, "w", encoding="utf-8") as f:
            json.dump({"id": part["id"], "bones": bones.text() if bones else ""}, f)
    with open(note, encoding="utf-8") as f:
        text = json.load(f)["bones"]

    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    parts = [o for o in new if o.type == "MESH" and o.data.polygons and not o.name.startswith("Icosphere")]
    if not parts:
        raise RuntimeError("There is no mesh in this garment")
    for o in parts:
        o.modifiers.clear()
        world = o.matrix_world.copy()
        o.parent = None
        o.matrix_world = world
    for o in new:
        if o not in parts:
            bpy.data.objects.remove(o)
    obj = max(parts, key=lambda o: len(o.data.vertices))
    if len(parts) > 1:
        bpy.ops.object.select_all(action="DESELECT")
        for o in parts:
            o.select_set(True)
        context.view_layer.objects.active = obj
        bpy.ops.object.join()
    # Parts of a garment that look the same are one material.
    slots, first = {}, []
    for s in obj.material_slots:
        key = tuple(sorted(n.image.filepath for n in s.material.node_tree.nodes if n.type == "TEX_IMAGE" and n.image)) if s.material and s.material.use_nodes else ()
        first.append(slots.setdefault(key or s.material, len(slots)))
    if len(slots) < len(first):
        faces = np.empty(len(obj.data.polygons), np.int32)
        obj.data.polygons.foreach_get("material_index", faces)
        keep = [obj.material_slots[first.index(i)].material for i in range(len(slots))]
        obj.data.materials.clear()
        for m in keep:
            obj.data.materials.append(m)
        obj.data.polygons.foreach_set("material_index", np.array(first, np.int32)[faces])
    join_seams(obj)
    return obj, text


def join_seams(obj):
    """Joins the cuts along the seams of the picture, if no face is lost by it: some garments have an inside in the same place."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    faces = len(bm.faces)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    if len(bm.faces) == faces:
        bm.to_mesh(obj.data)
        obj.data.update()
    bm.free()


def has_cloth(name):
    return bool(packs.packer().garments_table().get(name, {}).get("cloth"))


def cloth_of(context, name):
    """The garment's simulated cloth: (places of its vertices, their binding, [(file id, particles, triangles)])."""
    packs.packer()
    import cloth_build as cb

    about = packs.packer().garments_table()[name]["cloth"]
    folder = os.path.join(am.work_folder(context), "garments", name)
    with open(os.path.join(folder, "skeleton.json"), encoding="utf-8") as f:
        entry = json.load(f)["id"]

    def raw(what):
        there = os.path.join(folder, "raw", "packs")
        tail = "_" + what.split("@")[1] + ".rsc"
        for again in (False, True):
            found = [f for f in os.listdir(there) if f.endswith(tail)] if os.path.isdir(there) else []
            if found:
                with open(os.path.join(there, found[0]), "rb") as f:
                    return f.read()
            if not again:
                r = am.run_sixng(context, ["extract", "packs", "--id", what, "--raw", "--tex", "none", "-o", folder])
                if not r.get("ok"):
                    break
        raise RuntimeError("SixNG can't extract the cloth of this garment")

    whole = raw(entry)
    size = os.path.getsize(os.path.join(am.extract(context, entry, textures=False), "sys.bin"))
    places, binding = cb.read_binding(whole[:size], whole[size:])
    return places, binding, [(i, *cb.read_cloth(raw("packs.rpf@" + at))) for i, at in zip(about["ids"], about["at"])]


def group(obj, name):
    return obj.vertex_groups.get(name) or obj.vertex_groups.new(name=name)


def take_cloth(context, obj, name):
    """Makes cloth of what is cloth on the garment, and leaves the rest hard. Cloth of your own stays."""
    if obj.am_extra.cloth == "OWN":
        return
    old = obj.vertex_groups.get(CLOTH)
    if old:
        obj.vertex_groups.remove(old)
    if not has_cloth(name):
        return
    places, binding, _ = cloth_of(context, name)
    tree = KDTree(len(places))
    for i, p in enumerate(places):
        tree.insert(p, i)
    tree.balance()
    soft, parts = group(obj, CLOTH), {}
    for v in obj.data.vertices:
        hold = float(binding.hold[tree.find(obj.matrix_world @ v.co)[1]])
        if hold > 0:
            parts.setdefault(round(hold, 3), []).append(v.index)
    for hold, vertices in parts.items():
        soft.add(vertices, hold, "REPLACE")


def bind_cloth(context, name, points, hold):
    """(what the packer needs to hang these points on the garment's cloth, the greatest distance to it)."""
    import cloth_build as cb

    places, binding, cloths = cloth_of(context, name)
    out, far = cb.bind(points, hold, places, binding.slot, cloths)
    return out, float(far.max())


def attach(context, obj, name, text):
    obj[GARMENT] = name
    if text:
        obj[BONES] = text
    elif BONES in obj:
        del obj[BONES]
    take_cloth(context, obj, name)
    give_skeleton(context, obj)


def detach(obj):
    for k in (GARMENT, BONES):
        if k in obj:
            del obj[k]
    if CLOTH in obj.vertex_groups and obj.am_extra.cloth != "OWN":
        obj.vertex_groups.remove(obj.vertex_groups[CLOTH])


# --- Movement --------------------------------------------------------------------------------


def book():
    if book.rigs is None:
        packs.packer()
        import gamedata

        path = gamedata.path("rigs.zip")
        if not os.path.isfile(path):
            raise RuntimeError("The add-on's game data has no movement programs")
        book.rigs = rig_module().RigBook.of_file(path)
    return book.rigs


book.rigs = None


def clip_file(context, clip):
    """Has SixNG write a movement of the game for the body; returns the .glb."""
    tools = context.scene.am_packs
    folder = os.path.join(am.work_folder(context), "movements")
    path = os.path.join(folder, re.sub(r"[^A-Za-z0-9_]+", "_", f"{tools.person}_{clip}") + ".glb")
    if not os.path.isfile(path):
        os.makedirs(folder, exist_ok=True)
        r = am.run_sixng(context, ["outfit", tools.person, "--look", str(tools.outfit), "--clip", clip, "--in-place", "--anim-only", "-o", path], seconds=600)
        if not r.get("ok") or not os.path.isfile(path):
            raise RuntimeError("SixNG can't make this movement: " + str(r.get("error", ""))[:200])
    return path


def read_clip(path):
    """-> ({bone: {0 place, 1 rotation, 2 scale: (n, frames)}} as in the file, frames, frames a second)."""
    with open(path, "rb") as f:
        data = f.read()
    size = struct.unpack_from("<I", data, 12)[0]
    info, raw = json.loads(data[20:20 + size]), data[28 + size:]
    if not info.get("animations"):
        raise RuntimeError("There is no movement in this file")

    def numbers(i):
        a = info["accessors"][i]
        v = info["bufferViews"][a["bufferView"]]
        n = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[a["type"]]
        return np.frombuffer(raw, "<f4", a["count"] * n, v.get("byteOffset", 0) + a.get("byteOffset", 0)).reshape(-1, n).astype(float)

    a = info["animations"][0]
    times = [numbers(s["input"])[:, 0] for s in a["samplers"]]
    longest = max(times, key=len)
    span = longest[-1] - longest[0]
    frames = len(longest)
    out = {}
    for c in a["channels"]:
        which = {"translation": 0, "rotation": 1, "scale": 2}.get(c["target"]["path"])
        if which is None:
            continue
        s, t = a["samplers"][c["sampler"]], times[c["sampler"]]
        v = numbers(s["output"])
        if len(v) != frames:
            v = v[np.clip(np.searchsorted(t, longest + 1e-4, side="right") - 1, 0, len(t) - 1)]
        out.setdefault(info["nodes"][c["target"]["node"]]["name"], {})[which] = v.T
    return out, frames, (frames - 1) / span if span > 0 else 30.0


def rest_of(arm):
    """{bone: (place, rotation) against its parent, in the axes of the glTF}, each (n, 1)."""
    out = {}
    for b in arm.data.bones:
        m = b.parent.matrix_local.inverted() @ b.matrix_local if b.parent else UP.inverted() @ b.matrix_local
        t, q, _ = m.decompose()
        out[b.name] = np.array(t)[:, None], np.array([q.x, q.y, q.z, q.w])[:, None]
    return out


def programs(context, arm):
    """The rig sets that work on an armature: the body's, and those of the garment it is for."""
    R = rig_module()
    sets = [R.body_set(context.scene.am_packs.build)]
    if arm.get(packs.PERSON) == OWN:
        obj = next((o for o in context.scene.objects if o.type == "MESH" and any(m.type == "ARMATURE" and m.object == arm for m in o.modifiers)), None)
        if obj:
            sets += packs.packer().garments_table().get(obj.get(GARMENT, ""), {}).get("model_tags", {}).get(str(0xA2C6E7B9), [])
    return book().chain(sets)


def work_out(context, arm, moved, frames):
    """Runs the game's programs. `moved`: {bone: {which: values}} of the body, in the axes of the glTF.
    Returns {bone: [place, rotation, scale]} against the rest pose, ready for a pose bone."""
    R = rig_module()
    rest = rest_of(arm)
    ones, name_of, pose = np.ones((3, 1)), {}, {}
    for name, (t, q) in rest.items():
        v = [t, q, ones]
        for which, a in moved.get(name, {}).items():
            v[which] = a
        h = R.joaat(name)
        name_of[h] = name
        pose[h] = [np.array(np.broadcast_to(R.from_gltf(i, x), (len(x), frames))) for i, x in enumerate(v)]
    rigs, left = programs(context, arm)
    if left:
        print("Appearance Menu: movement programs left out:", ", ".join(p.rsplit("/", 1)[-1] for p in left))
    R.play(rigs, pose, frames)
    out = {}
    for h, name in name_of.items():
        t, q, s = (R.to_gltf(i, x) for i, x in enumerate(pose[h]))
        t0, q0 = rest[name]
        back = np.broadcast_to(R.conj(q0), (4, frames))
        q = R.normed(R.qmul(back, q))
        # The same rotation has two forms: stay with one, or the keys turn the long way round.
        flip = np.where((q[:, 1:] * q[:, :-1]).sum(0) < 0, -1.0, 1.0)
        q = q * np.concatenate([[1.0 if q[3, 0] >= 0 else -1.0], flip]).cumprod()
        out[name] = [R.qrot(back, t - t0), q, s]
    return out


def write_keys(arm, pose, frames, first, name):
    arm.animation_data_clear()
    action = bpy.data.actions.new(name)
    arm.animation_data_create().action = action
    times = np.arange(first, first + frames, dtype=np.float32)
    count = 0
    for bone, (t, q, s) in pose.items():
        arm.pose.bones[bone].rotation_mode = "QUATERNION"
        for path, v, still in (("location", t, (0, 0, 0)), ("rotation_quaternion", q[[3, 0, 1, 2]], (1, 0, 0, 0)), ("scale", s, (1, 1, 1))):
            if np.abs(v - np.array(still, float)[:, None]).max() < 1e-5:
                continue
            for i, row in enumerate(v):
                c = action.fcurves.new(f'pose.bones["{bone}"].{path}', index=i, action_group=bone)
                c.keyframe_points.add(frames)
                co = np.empty(2 * frames, np.float32)
                co[0::2], co[1::2] = times, row
                c.keyframe_points.foreach_set("co", co)
                c.keyframe_points.foreach_set("interpolation", np.full(frames, 1, np.int32))       # linear
                c.update()
                count += 1
    return count


def clear_pose(arm):
    action = arm.animation_data and arm.animation_data.action
    arm.animation_data_clear()
    if action and not action.users:
        bpy.data.actions.remove(action)
    for b in arm.pose.bones:
        b.matrix_basis.identity()


def play_moves(context, clip):
    """Puts the movement on the body and on every model with a garment's bones; returns (frames, garment bones that work)."""
    moved, frames, speed = read_clip(clip_file(context, clip))
    scene, working = context.scene, 0
    for o in context.scene.objects:             # a model that lost its armature with the last character
        if o.type == "MESH" and o.get(BONES) and not any(m.type == "ARMATURE" and m.object for m in o.modifiers):
            give_skeleton(context, o)
    for arm in movers(context):
        clear_pose(arm)
        pose = work_out(context, arm, moved, frames)
        write_keys(arm, pose, frames, 1, "AM " + clip.split("/")[-1])
        if arm[packs.PERSON] == OWN:
            working += sum(n.startswith("GM_") and (np.ptp(v[0], 1).max() > 1e-4 or np.ptp(v[1], 1).max() > 1e-3) for n, v in pose.items())
    scene.render.fps, scene.render.fps_base = max(round(speed), 1), max(round(speed), 1) / speed
    scene.frame_start, scene.frame_end = 1, frames
    scene.frame_set(1)
    return frames, working


# --- Settings and operators ------------------------------------------------------------------


class AM_Garment(bpy.types.PropertyGroup):
    kind: StringProperty()


class AM_Garments(bpy.types.PropertyGroup):
    look_for: StringProperty(name="Find", description="Parts of a garment's name, such as: tshirt loose. Empty: all for this build")
    found: CollectionProperty(type=AM_Garment)
    at: IntProperty()
    move: EnumProperty(name="Movement", items=[(k, v[0], "") for k, v in MOVES.items()] + [("OWN", "Other", "Any clip of the game by its name")])
    clip: StringProperty(name="Clip", description="<dictionary>/<clip>, as SixNG's `clips` command lists them")
    bones: BoolProperty(name="Show bones", description="The main bones of the body, and the helper bones of the garment",
                        update=lambda _, context: show_bones(context))


def chosen(context):
    g = context.scene.am_garments
    return g.found[g.at].name if 0 <= g.at < len(g.found) else ""


class AM_OT_garments(bpy.types.Operator):
    """Lists the game's garments for the build of the loaded character"""

    bl_idname = "am.garments"
    bl_label = "Find garments"

    def execute(self, context):
        g, build = context.scene.am_garments, context.scene.am_packs.build
        try:
            table = packs.packer().garments_table()
        except Exception as e:
            return packs.fail(self, e)
        words = g.look_for.lower().split()
        g.found.clear()
        for name, about in table.items():
            if f"_{build}_" in name and all(w in f"{name} {about['kind']}" for w in words):
                r = g.found.add()
                r.name, r.kind = name, about["kind"]
        g.at = 0
        self.report({"INFO"}, f"{len(g.found)} garments")
        return {"FINISHED"}


class AM_OT_garment_start(bpy.types.Operator):
    """Loads the game's garment as your model: with its shape, pictures, weights and helper bones, ready to be changed"""

    bl_idname = "am.garment_start"
    bl_label = "Start from this garment"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(chosen(context) and body_skeleton(context))

    def execute(self, context):
        name, tools = chosen(context), context.scene.am_packs
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            obj, text = fetch(context, name)
            obj.name = "My " + name.split("_")[0]
            for c in list(obj.users_collection):
                c.objects.unlink(obj)
            context.scene.collection.objects.link(obj)
            am.only(context, obj)
            attach(context, obj, name, text)
            kind = packs.packer().garments_table()[name]["kind"]
            tools.kind = next((k.name for k in tools.kinds if k.kind == kind), "")
            packs.hide_like_kind(context)
        except Exception as e:
            return packs.fail(self, e)
        self.report({"INFO"}, f"{len(obj.data.vertices)} vertices, {len(bone_names(own_bones(obj)))} helper bones")
        return {"FINISHED"}


class AM_OT_garment_move(bpy.types.Operator):
    """Gives your selected model the weights and the helper bones of the chosen garment, so it folds as that garment does.
    Best when the two are of a similar shape"""

    bl_idname = "am.garment_move"
    bl_label = "Take its movement"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(chosen(context) and body_skeleton(context)) and len(am.models(context)) == 1

    def execute(self, context):
        obj, name, garment = am.models(context)[0], chosen(context), None
        if obj.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            garment, text = fetch(context, name)
            garment[am.BASE] = True
            packs.packer()
            import drawable_build as db

            extra = bone_names(db.Skeleton.of_text(text)) if text else set()
            names, weights = packs.nearest_weights(context, obj, [garment], extra)
            if obj.data.users > 1:
                obj.data = obj.data.copy()
            packs.put_weights(obj, names, weights)
            bpy.data.objects.remove(garment)
            garment = None
            am.only(context, obj)
            attach(context, obj, name, text)
            packs.hide_like_kind(context)
        except Exception as e:
            return packs.fail(self, e)
        finally:
            if garment:
                bpy.data.objects.remove(garment)
        used = [n for k, n in enumerate(names) if (weights[:, k] > 0).any()]
        self.report({"INFO"}, f"The model moves with {len(used)} bones, {sum(n in extra for n in used)} of them the garment's own")
        return {"FINISHED"}


class AM_OT_move(bpy.types.Operator):
    """Plays a movement of the game on the character; the garment's bones work as in the game"""

    bl_idname = "am.move"
    bl_label = "Play"

    @classmethod
    def poll(cls, context):
        return bool(body_skeleton(context))

    def execute(self, context):
        g, tools = context.scene.am_garments, context.scene.am_packs
        clip = g.clip.strip() if g.move == "OWN" else MOVES[g.move][1 if tools.build[0] == "m" else 2]
        if not clip:
            return packs.fail(self, "Write the clip's name first" if g.move == "OWN" else "The game has no such movement for this character: choose another")
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            frames, working = play_moves(context, clip)
        except Exception as e:
            return packs.fail(self, e)
        if context.screen and not bpy.app.background and not context.screen.is_animation_playing:
            bpy.ops.screen.animation_play()
        self.report({"INFO"}, f"{frames} frames, {working} garment bones work")
        return {"FINISHED"}


class AM_OT_move_stop(bpy.types.Operator):
    """Stops and puts everything back into the pose the model is made in. Do this before changing the model"""

    bl_idname = "am.move_stop"
    bl_label = "Stop"

    def execute(self, context):
        if context.screen and context.screen.is_animation_playing:
            bpy.ops.screen.animation_cancel(restore_frame=False)
        for arm in movers(context):
            clear_pose(arm)
        return {"FINISHED"}


class AM_OT_move_pose(bpy.types.Operator):
    """Works out the garment's bones for the pose the character's skeleton is in now: turn on the bones, pose the body's
    skeleton by hand (or stop at a frame), then press this"""

    bl_idname = "am.move_pose"
    bl_label = "Fold for this pose"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return bool(body_skeleton(context))

    def execute(self, context):
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        R, body = rig_module(), body_skeleton(context)
        try:
            rest, moved = rest_of(body), {}
            for b in body.pose.bones:
                # The rest of the body's bones follow from these.
                if b.name.startswith("SKEL_"):
                    t, q, s = b.matrix_basis.decompose()
                    t0, q0 = rest[b.name]
                    moved[b.name] = {0: t0 + R.qrot(q0, np.array(t)[:, None]), 1: R.qmul(q0, np.array([q.x, q.y, q.z, q.w])[:, None]), 2: np.array(s)[:, None]}
            for arm in movers(context):
                pose = work_out(context, arm, moved, 1)
                clear_pose(arm)
                for name, (t, q, s) in pose.items():
                    b = arm.pose.bones[name]
                    b.rotation_mode = "QUATERNION"
                    b.location, b.rotation_quaternion, b.scale = t[:, 0], q[[3, 0, 1, 2], 0], s[:, 0]
        except Exception as e:
            return packs.fail(self, e)
        return {"FINISHED"}


class AM_UL_garments(bpy.types.UIList):
    def draw_item(self, _context, layout, _data, item, _icon, _active, _name, _index):
        layout.label(text=item.name)


class AM_PT_garments(bpy.types.Panel):
    bl_label = "Garment of the game"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Appearance Menu"
    bl_order = 1

    def draw(self, context):
        g, col = context.scene.am_garments, self.layout.column()
        if not body_skeleton(context):
            col.label(text="Load a character first", icon="INFO")
            return
        row = col.row(align=True)
        row.prop(g, "look_for", text="", icon="VIEWZOOM")
        row.operator("am.garments", text="Find")
        if g.found:
            col.template_list("AM_UL_garments", "", g, "found", g, "at", rows=4)
            col.operator("am.garment_start", icon="MOD_CLOTH")
            col.operator("am.garment_move", icon="MOD_ARMATURE")
        mine = am.models(context)
        if len(mine) == 1 and mine[0].get(GARMENT):
            col.label(text=f"Moves as {mine[0][GARMENT]}", icon="BONE_DATA")
        name = chosen(context)
        if name:
            col.label(text="It has simulated cloth" if has_cloth(name) else "It has no simulated cloth", icon="INFO")


class AM_PT_moves(bpy.types.Panel):
    bl_label = "Movement"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Appearance Menu"
    bl_order = 2

    def draw(self, context):
        g, col = context.scene.am_garments, self.layout.column()
        if not body_skeleton(context):
            col.label(text="Load a character first", icon="INFO")
            return
        col.prop(g, "move", text="")
        if g.move == "OWN":
            col.prop(g, "clip")
        row = col.row(align=True)
        row.operator("am.move", icon="PLAY")
        row.operator("am.move_stop", icon="SNAP_FACE")
        col.prop(g, "bones")
        col.operator("am.move_pose", icon="ARMATURE_DATA")


CLASSES = (AM_Garment, AM_Garments, AM_UL_garments, AM_OT_garments, AM_OT_garment_start, AM_OT_garment_move, AM_OT_move, AM_OT_move_stop,
           AM_OT_move_pose, AM_PT_garments, AM_PT_moves)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.am_garments = bpy.props.PointerProperty(type=AM_Garments)
    packs.forget_tables.also = lambda: setattr(book, "rigs", None)


def unregister():
    del bpy.types.Scene.am_garments
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
