"""Select graphics policy once, before importing Gtk. No desktop-wide changes."""
from contextlib import contextmanager
import os


@contextmanager
def renderer():
    """Yield whether to request software WebKit compositing for this session."""
    requested = os.environ.get("NIRI_AUTO_RENDERER", "system")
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
    if set_cairo:
        os.environ["GSK_RENDERER"] = "cairo"
    try:
        yield not any(key in os.environ for key in (
            "WEBKIT_DISABLE_COMPOSITING_MODE", "WEBKIT_FORCE_COMPOSITING_MODE",
            "WEBKIT_DISABLE_DMABUF_RENDERER",
        ))
    finally:
        if set_cairo:
            os.environ.pop("GSK_RENDERER", None)
