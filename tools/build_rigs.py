#!/usr/bin/env python3
"""build_rigs -- the programs that move garments and bodies, from your own copy of the game, for the preview in Blender.

A step of make_data.py; writes rigs.zip.

Holds the table of rig sets and those programs that grown peds and their garments use to deform (rig_play.GROUPS).
It is game data: never commit or share it. The places are of the game's first release; if they
don't fit, this says so.
"""
from __future__ import annotations
import json
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gamedata  # noqa: E402
import rig_play  # noqa: E402

DICTIONARIES = ("anim.rpf@105b45010", "anim.rpf@105b03010", "anim.rpf@105af8010")     # generated, canonical, legacy
SETS = "anim.rpf@106b5f000"
WORK = os.path.join(HERE, "_work", "rigs")             # make_data.py chooses another


def main() -> None:
    pages = []
    for i in DICTIONARIES:
        path = os.path.join(WORK, "raw", "anim", f"unnamed_{i.split('@')[1]}.rsc")
        if not os.path.exists(path):
            gamedata.sixng("extract", "anim.rpf", "--id", i, "--raw", "--tex", "none", "--force", "-o", WORK)
        pages.append(open(path, "rb").read())
    table = os.path.join(WORK, "rbf", "anim", SETS.split("@")[1] + ".xml")
    if not os.path.exists(table):
        gamedata.sixng("rbf", "anim.rpf", "--id", SETS, "-o", WORK)
    book = rig_play.RigBook.of_game(pages, table)
    # Kids and animals aren't dressed here.
    sets = {k: [e for e in v if e[0] in rig_play.GROUPS and not re.search(r"/(kid|infant|toddler)", e[2], re.I)] for k, v in book.sets.items() if "/human/" in book.names[k]
            and not re.search(r"/(kid|infant)", book.names[k], re.I)}
    sets = {k: v for k, v in sets.items() if v}
    wanted = {e[2] for v in sets.values() for e in v}
    there = {p: book.blob(p) for p in wanted}
    unknown = sorted(p for p, b in there.items() if b and rig_play.Rig(b).unknown)
    out = os.path.join(gamedata.folder, "rigs.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("sets.json", json.dumps({str(k): [book.names[k], v] for k, v in sets.items()}))
        for p, b in sorted(there.items()):
            if b:
                z.writestr(f"{rig_play.joaat(p):08x}", b)
    print(f"{len(sets)} sets, {sum(bool(b) for b in there.values())} of {len(wanted)} programs, {len(unknown)} not understood, {os.path.getsize(out)} B")
