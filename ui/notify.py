"""Desktop popup notifications over Freedesktop D-Bus with CLI and portal fallbacks."""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

APP_ID = "dev.local.NiriAutoTool"
APP_NAME = "Niri Auto Tool"
_INSTALLED_ICON = Path.home() / ".local/share/icons/hicolor/256x256/apps/dev.local.NiriAutoTool.png"
_REPO_ICON = Path(__file__).resolve().parent.parent / "assets/dev.local.NiriAutoTool.png"


def _resolve_icon() -> str:
    for candidate in (_INSTALLED_ICON, _REPO_ICON):
        if candidate.is_file():
            return str(candidate)
    return APP_ID


def send_desktop_notification(
    title: str,
    body: str,
    *,
    urgent: bool = False,
    timeout_ms: int | None = None,
    app=None,
    notification_id: str | None = None,
) -> bool:
    """Display a visible desktop popup notification, returning True if dispatched."""
    expire = (0 if urgent else 6000) if timeout_ms is None else int(timeout_ms)
    icon = _resolve_icon()

    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        hints = {
            "urgency": GLib.Variant("y", 2 if urgent else 1),
            "desktop-entry": GLib.Variant("s", APP_ID),
        }
        params = GLib.Variant(
            "(susssasa{sv}i)",
            (APP_NAME, 0, icon, str(title), str(body), [], hints, expire),
        )
        bus.call_sync(
            "org.freedesktop.Notifications",
            "/org/freedesktop/Notifications",
            "org.freedesktop.Notifications",
            "Notify",
            params,
            GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE,
            800,
            None,
        )
        return True
    except Exception:
        pass

    if shutil.which("notify-send"):
        try:
            proc = subprocess.Popen(
                [
                    "notify-send",
                    "-a", APP_NAME,
                    "-i", icon,
                    "-u", "critical" if urgent else "normal",
                    "-t", str(expire),
                    str(title),
                    str(body),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            threading.Thread(target=proc.wait, daemon=True).start()
            return True
        except OSError:
            pass

    if app is not None:
        try:
            note = Gio.Notification.new(str(title))
            note.set_body(str(body))
            if urgent:
                note.set_priority(Gio.NotificationPriority.URGENT)
            app.send_notification(notification_id, note)
            return True
        except Exception:
            pass

    return False
