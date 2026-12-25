"""A permissive stand-in for the `flet` package, used only when Flet is not installed, so the UI
logic can be exercised anywhere. CI runs the same smoke test against the real Flet."""
import types


class _Meta(type):
    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return "%s.%s" % (cls.__name__, name)


class Control(metaclass=_Meta):
    def __init__(self, *args, **kw):
        self.__dict__.update(kw)
        if args:
            a = args[0]
            if isinstance(a, list):
                self.__dict__.setdefault("controls", a)
            elif isinstance(a, str):
                self.__dict__.setdefault("value", a)
                self.__dict__.setdefault("text", a)
            else:
                self.__dict__.setdefault("content", a)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return None

    def update(self):
        pass

    def _get_children(self):
        out = []
        for key in ("controls", "actions", "destinations", "segments", "columns", "rows", "cells", "tabs", "data_series"):
            v = self.__dict__.get(key)
            if isinstance(v, list):
                out += v
        for key in ("content", "title", "leading", "trailing", "subtitle", "label", "icon"):
            v = self.__dict__.get(key)
            if isinstance(v, Control):
                out.append(v)
        return out


class Colors(Control):
    @staticmethod
    def with_opacity(op, color):
        return "%s@%s" % (color, op)


class Page(Control):
    pass


dropdown = types.SimpleNamespace(Option=type("Option", (Control,), {}))
padding = types.SimpleNamespace(all=lambda v: v, symmetric=lambda **k: k, only=lambda **k: k)
margin = padding
border = types.SimpleNamespace(all=lambda *a: a, only=lambda **k: k)
alignment = types.SimpleNamespace(center="center")


def app(target=None, **kw):
    raise RuntimeError("fake flet cannot open a window")


def __getattr__(name):
    if name.startswith("__"):
        raise AttributeError(name)
    cls = type(name, (Control,), {})
    globals()[name] = cls
    return cls
