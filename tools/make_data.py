#!/usr/bin/env python3
"""make_data -- makes the packer's tables from your own copy of the game. Needs only SixNG.

    make_data.py --game "<game folder>" --sixng "<sixng.exe>" [--work <SixNG's work folder>] [--out <folder>]

The add-on runs this in the background and reads the lines "STEP <n> <of> <what>" from it. It can be stopped and
started again: what is there is used. The tables are derived from the game: never share or commit them.
"""
from __future__ import annotations
import argparse
import glob
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_kinds  # noqa: E402
import build_rigs  # noqa: E402
import drawable_build as db  # noqa: E402
import gamedata  # noqa: E402
from rpf9_pack import PackError  # noqa: E402


def index(archive: str) -> None:
    # SixNG keeps the index and only looks whether it is still right.
    gamedata.sixng("index", archive)


def template() -> None:
    """The first page of a simple mask, which every model of ours starts from."""
    out = os.path.join(build_kinds.WORK, "template")
    gamedata.sixng("extract", "packs", "--name", f"^{db.TEMPLATE_NAME}$", "--rtype", "dr", "--raw", "--tex", "none", "--force", "-o", out)
    entries = json.load(open(os.path.join(gamedata.work, "index", "packs.json"), encoding="utf-8"))["entries"]
    # Three files share the name: for close up, the ordinary one, for far away.
    three = sorted((e for e in entries if e.get("name") == db.TEMPLATE_NAME), key=lambda e: e["off"])
    page = glob.glob(os.path.join(out, "raw", "packs", f"*_{three[1]['off']:x}.rsc")) if len(three) == 3 else []
    if not page:
        raise PackError("the model all others start from isn't there: another version of the game?")
    entry = three[1]
    with open(os.path.join(gamedata.folder, db.TEMPLATE), "wb") as f:
        f.write(open(page[0], "rb").read()[:entry["streams"][0][2]])


STEPS = (("Reading the models", lambda: index("packs.rpf")), ("Reading the movements", lambda: index("anim.rpf")),
         ("A model to start from", template), ("Clothes, cloth and fur", build_kinds.main), ("How clothes move", build_rigs.main))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--game", default=os.environ.get("SIXNG_GAME", ""))
    ap.add_argument("--sixng", default=gamedata.sixng_exe)
    ap.add_argument("--work", default=gamedata.work)
    ap.add_argument("--out", default=gamedata.folder)
    a = ap.parse_args()
    if a.game:
        os.environ["SIXNG_GAME"] = a.game
    gamedata.sixng_exe, gamedata.work, final = a.sixng, os.path.abspath(a.work), os.path.abspath(a.out)
    # Only whole tables get to their place: a run that stops half-way leaves the old ones.
    gamedata.folder = os.path.join(final, "_making")
    build_kinds.WORK, build_rigs.WORK = os.path.join(gamedata.folder, "kinds"), os.path.join(gamedata.folder, "rigs")
    os.makedirs(build_kinds.WORK, exist_ok=True)
    os.makedirs(build_rigs.WORK, exist_ok=True)
    for n, (what, run) in enumerate(STEPS, 1):
        print(f"STEP {n} {len(STEPS)} {what}", flush=True)
        start = time.time()
        run()
        print(f"{time.time() - start:.0f} s", flush=True)
    for f in gamedata.FILES:
        os.replace(os.path.join(gamedata.folder, f), os.path.join(final, f))
    with open(os.path.join(final, gamedata.STAMP), "w") as f:
        json.dump({"version": gamedata.VERSION}, f)
    shutil.rmtree(gamedata.folder, ignore_errors=True)      # made by this run
    print("DONE", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (PackError, gamedata.DataError, OSError, KeyError, ValueError) as e:
        print(f"FAILED {type(e).__name__ + ': ' if isinstance(e, (KeyError, ValueError)) else ''}{e}", flush=True)
        sys.exit(1)
