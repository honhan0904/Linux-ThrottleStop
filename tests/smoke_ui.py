#!/usr/bin/env python3
"""Smoke test for the Material 3 UI: builds every screen against a simulated i7-8750H, runs the
monitor, opens every page and fires every button / switch / slider / dropdown handler.
Uses the real Flet when it is installed (CI), otherwise tests/fake_flet.py."""
import os
import sys
import tempfile
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "ui")]
os.environ["TSLINUX_SIMULATE"] = "1"
os.environ["TSLINUX_CONFIG"] = os.path.join(tempfile.mkdtemp(), "config.json")

try:
    import flet as ft
    REAL = True
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import fake_flet as ft
    sys.modules["flet"] = ft
    REAL = False

import tslinux as ts  # noqa: E402
import main as uimain  # noqa: E402

ts.Bench.SIZES = dict((k, 1) for k in ts.Bench.SIZES)  # tiny bench workload


class Window:
    width = height = min_width = min_height = 0
    always_on_top = minimized = prevent_close = False
    on_event = None

    def destroy(self):
        pass

    def to_front(self):
        pass


class StubPage:
    def __init__(self):
        self.window = Window()
        self.controls = []
        self.opened = []
        self.appbar = None
        self.title = ""

    def add(self, *c):
        self.controls.extend(c)

    def update(self, *a):
        pass

    def open(self, c):
        self.opened.append(c)

    def close(self, c):
        pass


def children(c):
    try:
        kids = c._get_children() or []
    except Exception:
        kids = []
    for key in ("actions", "destinations"):  # not always reported as children
        v = getattr(c, key, None)
        if isinstance(v, list):
            kids = kids + [k for k in v if k not in kids]
    return kids


def walk(c, seen):
    if c is None or id(c) in seen:
        return
    seen.add(id(c))
    yield c
    for k in children(c):
        yield from walk(k, seen)


def handlers(c):
    for name in ("on_change", "on_change_end", "on_click"):
        try:
            h = getattr(c, name, None)
        except Exception:
            h = None
        if callable(h):
            yield name, h


def label(c):
    for k in ("text", "label", "tooltip", "value"):
        v = getattr(c, k, None)
        if isinstance(v, str) and v:
            return v
    return type(c).__name__


def fire(ui, page, roots, skip=("Thoát TSLinux",)):
    n = 0
    seen = set()
    for root in roots:
        for c in list(walk(root, seen)):
            if label(c) in skip:
                continue
            for name, h in handlers(c):
                if type(c).__name__ == "Switch" and getattr(c, "value", None) is None:
                    c.value = False
                h(types.SimpleNamespace(control=c, data=str(getattr(c, "value", "")), page=page))
                n += 1
        while page.opened:  # answer dialogs with their last action ("Đồng ý")
            dlg = page.opened.pop(0)
            acts = getattr(dlg, "actions", None) or []
            if acts:
                acts[-1].on_click(types.SimpleNamespace(control=acts[-1], data="", page=page))
                n += 1
    return n


THREAD_ERRORS = []


def serialize(roots):
    """Run Flet's own serialisation (before_update checks included) on every control tree."""
    if not REAL:
        return 0
    n = 0
    for root in roots:
        if root is not None:
            n += len(root._build_add_commands(indent=0, index=None, added_controls=[]))
    return n


def main():
    import threading
    threading.excepthook = lambda a: THREAD_ERRORS.append("%s: %s" % (a.exc_type.__name__, a.exc_value))
    page = StubPage()
    ctl = ts.CPUControl(simulate=True)
    ui = uimain.UI(page, ctl, True, start_loop=False)
    ui.c.opts["turned_on"] = False
    ui.c.toggle_on()
    for _ in range(3):
        time.sleep(0.25)
        ui.refresh(ui.c.tick())
    fired = 0
    for i in range(len(ui.views)):
        ui.on_nav(types.SimpleNamespace(control=types.SimpleNamespace(selected_index=i)))
        time.sleep(0.2)
        ui.refresh(ui.c.tick())
        fired += fire(ui, page, [ui.views[i]])
    fired += fire(ui, page, [page.appbar] + page.controls)
    cmds = serialize([page.appbar] + page.controls + ui.views)
    if ui.c.bench:
        while ui.c.bench.running:
            time.sleep(0.1)
        time.sleep(0.5)
    ui.o["more_data"] = True
    ui.on_nav(types.SimpleNamespace(control=types.SimpleNamespace(selected_index=0)))
    for _ in range(2):
        time.sleep(0.25)
        ui.refresh(ui.c.tick())
    cmds += serialize([page.appbar] + page.controls + ui.views)
    assert len(ui.table.columns) == 12 and all(len(r.cells) == 12 for r in ui.table.rows), "table shape"
    ui.c.switch_profile(2, "smoke")
    assert uimain.first(ui.profile_seg.selected) == "2", ui.profile_seg.selected
    ui.exit_app()
    assert not THREAD_ERRORS, "errors in background threads: %s" % THREAD_ERRORS
    print("smoke test OK (%s flet): %d views, %d handlers fired, %d controls serialised, status: %s" % (
        "real" if REAL else "fake", len(ui.views), fired, cmds, ui.status_text.value))


if __name__ == "__main__":
    main()
