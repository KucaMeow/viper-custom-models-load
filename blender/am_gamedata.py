# SPDX-License-Identifier: GPL-3.0-or-later
"""The tables Own items needs, made from the user's own copy of the game by `packer/make_data.py`.

It runs apart from Blender for some minutes, on Blender's own Python. What it has reached is read from its log."""

import os
import subprocess
import sys
import textwrap

import bpy

from . import main as am
from . import packs

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Job:
    """The run there is, or how the last one ended."""
    process, log, step, steps, what, wrong = None, "", 0, 1, "", ""


def data():
    """The packer's module that knows where the tables are."""
    packs.packer()
    import gamedata

    return gamedata


def missing():
    return data().missing()


def read_log():
    """Takes over what the run has written; returns its last line."""
    try:
        with open(Job.log, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return ""
    for line in lines:
        if line.startswith("STEP "):
            _, n, of, Job.what = line.split(" ", 3)
            Job.step, Job.steps = int(n), int(of)
    return lines[-1] if lines else ""


def start(context):
    python = os.path.join(sys.prefix, "bin", "python.exe" if os.name == "nt" else "python3")
    if not os.path.isfile(python):
        raise RuntimeError("Blender's own Python isn't where it should be: " + python)
    folder, game = am.data_folder(context), am.game_folder(context)
    os.makedirs(folder, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ("AM_DATA", "SIXNG_WORK")}
    words = [python, "-E", "-s", "-X", "utf8", data().HERE + os.sep + "make_data.py", "--sixng", am.sixng_path(context),
             "--work", am.sixng_work(context), "--out", folder, *(["--game", game] if game else [])]
    Job.log, Job.step, Job.what, Job.wrong = os.path.join(folder, "making.log"), 0, "Starting", ""
    with open(Job.log, "w") as f:
        Job.process = subprocess.Popen(words, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, env=env, creationflags=HIDDEN)


def stop():
    """Ends the run and the SixNG it has started; what it made is used the next time."""
    p, Job.process = Job.process, None
    if p is None or p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=HIDDEN)
    else:
        p.kill()
    p.wait(10)


def finish():
    """After the run has ended: is all there?"""
    code, last = Job.process.returncode, read_log()
    Job.process = None
    if code:
        Job.wrong = last.removeprefix("FAILED ") or f"It ended with code {code}"
    else:
        packs.forget_tables()
        left = missing()
        Job.wrong = "Still missing: " + ", ".join(left) if left else ""


def draw(layout, context):
    """Under the paths, while tables are missing or being made."""
    col = layout.column()
    if Job.process:
        col.label(text=Job.what, icon="TIME")
        col.progress(factor=max(Job.step - 1, 0) / Job.steps, text=f"Step {max(Job.step, 1)} of {Job.steps}")
        col.operator("am.data_stop", icon="CANCEL")
        return
    try:
        lack = missing()
    except Exception as e:
        col.label(text=str(e)[:120], icon="ERROR")
        return
    if Job.wrong:
        for n, line in enumerate(textwrap.wrap(Job.wrong, 32)[:6]):
            col.label(text=line, icon="BLANK1" if n else "ERROR")
    if lack:
        col.label(text="No game data yet", icon="INFO")
        col.label(text="Once, about 5 minutes")
    if lack or Job.wrong:
        col.operator("am.data_make", icon="PLAY")


class AM_OT_data_make(bpy.types.Operator):
    """Has SixNG read your copy of the game and makes the tables Own items needs. Blender stays free meanwhile"""

    bl_idname = "am.data_make"
    bl_label = "Make the data"

    timer = None

    @classmethod
    def poll(cls, context):
        return Job.process is None and not am.setup_problem(context)

    def execute(self, context):
        try:
            start(context)
        except (RuntimeError, OSError) as e:
            Job.wrong = str(e)
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.timer = context.window_manager.event_timer_add(0.5, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == "VIEW_3D":
                    area.tag_redraw()
        if Job.process is None:                     # stopped
            return self.end(context, {"CANCELLED"})
        if Job.process.poll() is None:
            read_log()
            return {"PASS_THROUGH"}
        finish()
        self.report({"ERROR"} if Job.wrong else {"INFO"}, Job.wrong or "The data is ready")
        return self.end(context, {"FINISHED"})

    def end(self, context, how):
        context.window_manager.event_timer_remove(self.timer)
        return how

    def cancel(self, context):
        """Another file was opened, or Blender closes."""
        stop()
        context.window_manager.event_timer_remove(self.timer)


class AM_OT_data_stop(bpy.types.Operator):
    """Stops it. What is made so far is used the next time"""

    bl_idname = "am.data_stop"
    bl_label = "Stop"

    def execute(self, context):
        stop()
        return {"FINISHED"}


CLASSES = (AM_OT_data_make, AM_OT_data_stop)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    am.draw_data = draw
    try:
        if missing():
            am.AM_PT_setup.bl_options = set()
    except Exception as e:                          # the panel says it
        print("Appearance Menu Tools:", e)


def unregister():
    stop()
    am.draw_data = None
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
