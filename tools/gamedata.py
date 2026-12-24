"""gamedata -- where the packer's tables made from the game are, and SixNG, which gets them out.

The tables (make_data.py makes them) are derived from the game: every user makes their own, they are never shared.
"""
from __future__ import annotations
import json
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ("kinds.json", "garments.json", "volumes.json", "rigs.zip", "template_ped_standard.sys.bin")
VERSION = 1                             # counts up when older tables no longer do
STAMP = "version.json"

folder = os.environ.get("AM_DATA") or os.path.join(HERE, "data")       # the add-on puts its own here
sixng_exe = os.environ.get("AM_SIXNG") or os.path.join(HERE, "..", "external", "SixNG", "target", "release", "sixng.exe")
work = os.environ.get("SIXNG_WORK") or os.path.join(HERE, "..", "work")     # SixNG's indexes


class DataError(Exception):
    pass


def path(name: str) -> str:
    """The table in the chosen folder, or the one beside the packer if only that is there."""
    own, beside = os.path.join(folder, name), os.path.join(HERE, "data", name)
    return beside if not os.path.exists(own) and os.path.exists(beside) else own


def missing() -> list[str]:
    """What has to be made; all of it if the tables in the folder are of an older kind."""
    if os.path.exists(os.path.join(folder, "kinds.json")) and folder != os.path.join(HERE, "data"):
        try:
            with open(os.path.join(folder, STAMP)) as f:
                if json.load(f)["version"] != VERSION:
                    return list(FILES)
        except (OSError, ValueError, KeyError):
            return list(FILES)
    return [f for f in FILES if not os.path.exists(path(f))]


def sixng(*args: str) -> dict:
    """Runs SixNG and returns its JSON answer."""
    exe = os.path.abspath(sixng_exe)
    if not os.path.isfile(exe):
        raise DataError("sixng.exe isn't there")
    r = subprocess.run([exe, *args, "--work", os.path.abspath(work), "--quiet"], cwd=os.path.dirname(exe), capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        answer = json.loads(r.stdout.decode("utf-8", "replace"))
    except ValueError:
        raise DataError(f"SixNG {args[0]}: " + (r.stderr.decode("utf-8", "replace").strip()[-300:] or f"code {r.returncode}"))
    if isinstance(answer, dict) and answer.get("ok") is False:
        raise DataError(f"SixNG {args[0]}: {str(answer.get('error', ''))[:300]}")
    return answer
