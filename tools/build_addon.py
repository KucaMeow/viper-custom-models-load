#!/usr/bin/env python3
"""build_addon -- puts the Blender add-on together with the packer it uses.

    build_addon.py            blender/build/appearance_menu_tools/ and .zip, WITH data made from the
                              game (tools/data) and this computer's paths: for this computer only, never share it
    build_addon.py --public   without that data; the add-on then makes it from the user's own copy of the game
"""
from __future__ import annotations
import argparse
import json
import os
import shutil
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
BLENDER = os.path.join(HERE, "..", "blender")
NAME = "appearance_menu_tools"
# What pack_model needs to write and check a pack, and make_data to make its tables.
PACKER = ("pack_model.py", "glb_model.py", "images.py", "texture_build.py", "ttpf_build.py", "drawable_build.py", "cloth_build.py", "net_build.py", "groom_build.py", "rpf9_pack.py", "rpf9_flat.py",
          "gamedata.py", "make_data.py", "build_kinds.py", "build_rigs.py",
          "pso_build.py", "pso_read.py", "rig_play.py", "gfx10_swizzle.py", "pso_schemas.json")
DATA = ("kinds.json", "garments.json", "volumes.json", "rigs.zip", "template_ped_standard.sys.bin")

START = '''# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender add-on for Appearance Menu: main.py changes models of the game, packs.py makes own items,
garments.py starts them from garments of the game and moves them, extras.py gives them fur and cloth of their own,
gamedata_ui.py makes the tables they need from the user's copy of the game."""

{info}

from . import extras, gamedata_ui, garments, main, packs


def register():
    main.register()
    extras.register()
    packs.register()
    garments.register()
    gamedata_ui.register()


def unregister():
    gamedata_ui.unregister()
    garments.unregister()
    packs.unregister()
    extras.unregister()
    main.unregister()
'''


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--public", action="store_true")
    public = ap.parse_args().public
    source = open(os.path.join(BLENDER, NAME + ".py"), encoding="utf-8").read()
    info = source[source.index("bl_info = {"):]
    info = info[:info.index("\n}") + 2]             # Blender reads it from the text of __init__.py
    files = {"__init__.py": START.format(info=info).encode(), "main.py": source.encode()}
    for name, path in (("packs.py", "am_packs.py"), ("garments.py", "am_garments.py"), ("extras.py", "am_extras.py"), ("gamedata_ui.py", "am_gamedata.py"), ("pieces.json", "pieces.json"), ("people.json", "people.json")):
        p = os.path.join(BLENDER, path)
        if os.path.exists(p):
            files[name] = open(p, "rb").read()
        else:
            print(f"note: no {path}")
    for f in PACKER:
        files["packer/" + f] = open(os.path.join(HERE, f), "rb").read()
    if not public:
        for f in DATA:
            files["packer/data/" + f] = open(os.path.join(HERE, "data", f), "rb").read()
        paths = {"sixng": os.path.abspath(os.path.join(HERE, "..", "external", "SixNG", "target", "release", "sixng.exe")),
                 "game": os.environ.get("SIXNG_GAME", "")}
        files["paths.json"] = json.dumps(paths).encode()
        if not paths["game"]:
            print("note: SIXNG_GAME is not set, so the game's folder must be chosen in the add-on's preferences")
    out = os.path.join(BLENDER, "build", "public" if public else "private")
    folder = os.path.join(out, NAME)
    if os.path.isdir(folder):
        shutil.rmtree(folder)                       # our own build
    for name, data in files.items():
        p = os.path.join(folder, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
    with zipfile.ZipFile(os.path.join(out, NAME + ".zip"), "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            z.writestr(f"{NAME}/{name}", data)
    print(f"{len(files)} files in {os.path.normpath(folder)}" + ("" if public else "  (has game data: don't share)"))


if __name__ == "__main__":
    main()
