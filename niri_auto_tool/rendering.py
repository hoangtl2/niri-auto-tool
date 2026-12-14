"""Select graphics policy once, before importing Gtk. No desktop-wide changes."""
from contextlib import contextmanager
import os


@contextmanager
def renderer(profile="balanced"):
    """Yield whether to request software WebKit compositing for this session."""
    requested = os.environ.get("NIRI_AUTO_RENDERER", "low-memory" if profile == "eco" else "system")
    if requested != "low-memory":
        yield False
        return

    # Leave explicit GTK and WebKit choices independent. GTK also falls back
    # to its default renderer if it cannot realize the requested backend.
    set_cairo = "GSK_RENDERER" not in os.environ
    if set_cairo:
        import gi
        gi.require_version("Gsk", "4.0")
        from gi.repository import Gsk
        set_cairo = hasattr(Gsk, "CairoRenderer")
    software = not any(key in os.environ for key in (
        "WEBKIT_DISABLE_COMPOSITING_MODE", "WEBKIT_FORCE_COMPOSITING_MODE",
        "WEBKIT_DISABLE_DMABUF_RENDERER",
    ))
    # GDK can initialize both graphics APIs even with a Cairo surface.
    # Only opt out when we own both rendering choices.
    disable_gpu = set_cairo and software and "GDK_DISABLE" not in os.environ
    try:
        if set_cairo:
            os.environ["GSK_RENDERER"] = "cairo"
        if disable_gpu:
            os.environ["GDK_DISABLE"] = "gl:vulkan"
        yield software
    finally:
        if disable_gpu:
            os.environ.pop("GDK_DISABLE", None)
        if set_cairo:
            os.environ.pop("GSK_RENDERER", None)
