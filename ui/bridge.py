"""JSON boundaries between the local WebKit document and native workers."""

import json
import math
from dataclasses import asdict

from core.autoclick import KEY_NAME_ALIASES, YDOTOOL_KEY_CODES, normalize_key_name
from core.config import CLICK_MODES, AppConfig

LIMITS = {
    "cdp_port": (1024, 65535), "interval_sec": (1, 3600), "jitter_sec": (0, 120),
    "max_count": (0, 100000), "max_duration_min": (0, 1000000),
    "interval_ms": (10, 60000), "jitter_ms": (0, 5000),
    "start_delay_sec": (0, 30), "max_clicks": (0, 1000000),
    "hold_duration_ms": (20, 10000),
}


def form_state(cfg: AppConfig) -> dict:
    chat = asdict(cfg.chat)
    chat.update(chat["rules"][0])  # Legacy form fields
    return dict(names=list(cfg.presets), active=cfg.active_preset,
                chat=chat, gdrive=asdict(cfg.gdrive), click=asdict(cfg.click),
                click_key_names={**{name: name for name in YDOTOOL_KEY_CODES}, **KEY_NAME_ALIASES},
                studio=asdict(cfg.studio), drop=asdict(cfg.drop),
                media=asdict(cfg.media), ocr=asdict(cfg.ocr), vault=asdict(cfg.vault),
                performance_profile=cfg.performance_profile, heavy_workers=cfg.heavy_workers,
                background=cfg.background, glass=cfg.glass, theme=cfg.theme, lang=cfg.lang)


def script(event: str, payload) -> str:
    return f"window.receive({json.dumps(event)}, {json.dumps(payload, allow_nan=False)})"


def edit(cfg, section, key, value, rid=None):
    if section == "app" and key in ("performance_profile", "heavy_workers"):
        from core.resources import PROFILES
        if key == "performance_profile" and isinstance(value, str) and value in PROFILES:
            cfg.performance_profile = value
        elif key == "heavy_workers" and type(value) is int and value in (0, 1, 2, 4):
            cfg.heavy_workers = value
        else:
            raise ValueError("Invalid performance setting")
        return
    if section in ("media", "ocr", "vault"):
        getattr(cfg, section).update(key, value)
        return
    obj = {"chat": cfg.chat, "click": cfg.click, "app": cfg, "gdrive": cfg.gdrive}[section]
    if section == "chat" and key not in (
        "sequential", "cdp_port", "max_duration_min", "stop_guard_enabled", "stop_keywords", "target_channel_lock",
    ):
        obj = next((r for r in cfg.chat.rules if r.id == rid), None) if rid else cfg.chat.rules[0]
        if obj is None:
            raise ValueError("Không tìm thấy kịch bản")
    if key not in vars(obj) and key not in ("background", "glass", "theme", "lang"):
        raise ValueError("Trường không hợp lệ")
    if section == "gdrive" and key == "output_dir":
        value = str(value)
    elif section == "gdrive" and key == "scale_factor" and value in (1, 2):
        value = int(value)
    elif section == "chat" and key in ("stop_guard_enabled", "sequential"):
        value = bool(value)
    elif section == "chat" and key == "stop_keywords":
        value = str(value).split("\n")[:50]
    elif section == "chat" and key == "target_channel_lock":
        value = str(value).strip()[:120]
    elif section == "chat" and key == "name":
        value = str(value)[:80]
    elif section == "chat" and key == "enabled":
        value = bool(value)
    elif section == "app" and key in ("background", "glass"):
        value = bool(value)
    elif section == "app" and key == "theme" and value in range(5):
        value = int(value)
    elif section == "app" and key == "lang" and value in ("vi", "en"):
        value = str(value)
    elif section == "chat" and key == "messages":
        value = str(value).split("\n")
    elif section == "chat" and key == "random_order":
        value = bool(value)
    elif section == "click" and key == "window_lock_enabled":
        value = bool(value)
    elif section == "click" and key == "window_lock_app_id":
        value = str(value).strip()[:120]
    elif section == "click" and key == "button" and value in ("left", "right", "middle"):
        pass
    elif section == "click" and key == "mode" and value in CLICK_MODES:
        pass
    elif section == "click" and key == "key_name":
        value = normalize_key_name(str(value))
    elif key in LIMITS:
        lo, hi = LIMITS[key]
        value = float(value)
        if not math.isfinite(value) or not lo <= value <= hi:
            raise ValueError(f"Giá trị phải từ {lo} đến {hi}")
        if key not in ("interval_sec", "jitter_sec"):
            value = int(value)
    else:
        raise ValueError("Giá trị không hợp lệ")
    setattr(obj, key, value)


def studio_pages(sources, order):
    """Resolve a WebKit selection without accepting replacement source paths."""
    from dataclasses import replace
    from uuid import uuid4

    pages = []
    for entry in order:
        source = sources.get(entry["id"])
        rotation = entry["rotation"]
        if source is None or type(rotation) is not int or rotation not in (0, 90, 180, 270):
            raise ValueError("Trang hoặc góc xoay không hợp lệ.")
        pages.append(replace(source, id=uuid4().hex, rotation=rotation))
    return pages
