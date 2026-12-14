"""Configuration persistence for Niri Auto Tool."""

from __future__ import annotations

import json
import math
import os
import re
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from copy import deepcopy
from dataclasses import asdict, dataclass, field

from .autoclick import normalize_key_name
from .clipboard_vault import DEFAULT_MAX_ITEMS, MAX_ITEMS_LIMIT, MIN_MAX_ITEMS
from .media_studio import IMAGE_FORMATS, MEDIA_PRESETS
from .screen_ocr import OcrOptions
from .resources import PROFILES

CONFIG_DIR = Path.home() / ".config" / "niri-auto-tool"
CONFIG_FILE = CONFIG_DIR / "config.json"
CLICK_MODES = ("single", "double", "hold", "key")


@dataclass
class ChatRule:
    id: str = field(default_factory=lambda: uuid4().hex)
    name: str = "Tin nhắn 1"
    enabled: bool = True
    messages: list[str] = field(default_factory=lambda: ["Xin chào mọi người!"])
    interval_sec: float = 15.0
    jitter_sec: float = 2.0
    random_order: bool = False
    max_count: int = 0

    def __post_init__(self):
        self.name = str(self.name).strip() or "Tin nhắn 1"
        self.interval_sec = min(3600., max(1., float(self.interval_sec)))
        self.jitter_sec = min(120., max(0., float(self.jitter_sec)))
        self.max_count = max(0, int(self.max_count))
        if not isinstance(self.messages, list):
            raise ValueError("Danh sách tin nhắn không hợp lệ")
        self.messages = [str(m) for m in self.messages]

    def lines(self):
        return [m.strip() for m in self.messages if m.strip()]


@dataclass(init=False)
class ChatConfig:
    cdp_host: str
    cdp_port: int
    max_duration_min: int
    stop_guard_enabled: bool
    stop_keywords: list[str]
    target_channel_lock: str
    rules: list[ChatRule]
    sequential: bool
    templates: dict[str, list[str]]
    # Runtime only, never persisted in presets.
    start_at = 0.
    stop_at = 0.

    def __init__(self, cdp_host="127.0.0.1", cdp_port=9222, messages=None,
                 interval_sec=15., jitter_sec=2., random_order=False, max_count=0,
                 max_duration_min=0, *, rules=None, sequential=False, templates=None,
                 stop_guard_enabled=False, stop_keywords=None, target_channel_lock: str = ""):
        self.sequential = sequential is True
        self.templates = {k: v for k, v in templates.items()
                          if isinstance(k, str) and isinstance(v, list) and all(isinstance(m, str) for m in v)
                          } if isinstance(templates, dict) else {}
        self.cdp_host = cdp_host
        self.cdp_port = cdp_port
        self.max_duration_min = max(0, int(max_duration_min))
        self.stop_guard_enabled = bool(stop_guard_enabled)
        self.stop_keywords = [str(k) for k in (stop_keywords or [])][:50]
        self.target_channel_lock = str(target_channel_lock).strip()[:120]
        self.rules = rules or [ChatRule(
            id="rule-1", messages=["Xin chào mọi người!"] if messages is None else messages,
            interval_sec=interval_sec, jitter_sec=jitter_sec,
            random_order=random_order, max_count=max_count,
        )]
        seen = set()
        for rule in self.rules:
            if not isinstance(rule.id, str) or not rule.id.strip() or rule.id in seen:
                rule.id = uuid4().hex
            seen.add(rule.id)

    def active_stop_keywords(self) -> list[str]:
        if not self.stop_guard_enabled:
            return []
        return [k.strip() for k in self.stop_keywords if k.strip()]

    # Legacy callers address the first schedule through the original fields.
    def _first(key):
        return property(lambda self: getattr(self.rules[0], key),
                        lambda self, value: setattr(self.rules[0], key, value))

    messages = _first("messages")
    interval_sec = _first("interval_sec")
    jitter_sec = _first("jitter_sec")
    random_order = _first("random_order")
    max_count = _first("max_count")


@dataclass
class GDriveConfig:
    output_dir: str = field(default_factory=lambda: str(Path.home() / "Downloads"))
    scale_factor: int = 2
    recent_downloads: list[dict] = field(default_factory=list)


@dataclass
class StudioConfig:
    output_dir: str = field(default_factory=lambda: str(Path.home() / "Downloads"))


MEDIA_LIMITS = {
    "image_quality": (1, 100),
    "max_width": (0, 16384),
    "max_height": (0, 16384),
    "media_crf": (0, 51),
}
MEDIA_CHOICES = {
    "image_format": IMAGE_FORMATS,
    "media_preset": MEDIA_PRESETS,
    "media_max_height": (0, 480, 720, 1080),
}


@dataclass
class MediaConfig:
    output_dir: str = field(default_factory=lambda: str(Path.home() / "Downloads" / "MediaStudio"))
    image_format: str = "webp"
    image_quality: int = 85
    max_width: int = 0
    max_height: int = 0
    strip_exif: bool = True
    media_preset: str = "mp4"
    media_crf: int = 26
    media_max_height: int = 0
    audio_bitrate: str = "128k"

    def update(self, key, value):
        if key in MEDIA_LIMITS:
            lo, hi = MEDIA_LIMITS[key]
            value = _config_integer(value)
            if not lo <= value <= hi:
                raise ValueError(f"{key}: {lo}–{hi}")
        elif key in MEDIA_CHOICES:
            if key == "media_max_height":
                value = _config_integer(value)
            if not isinstance(value, (str, int)) or value not in MEDIA_CHOICES[key]:
                raise ValueError(key)
        elif key == "output_dir":
            if not isinstance(value, str) or not value.strip() or "\0" in value:
                raise ValueError(key)
        elif key == "audio_bitrate":
            if not isinstance(value, str) or not re.fullmatch(r"0*[1-9][0-9]{0,5}[kKmM]", value):
                raise ValueError(key)
        elif key != "strip_exif" or type(value) is not bool:
            raise ValueError(key)
        setattr(self, key, value)


def _config_integer(value):
    if type(value) not in (int, float, str):
        raise ValueError("Expected an integer")
    try:
        number = int(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Expected an integer") from exc
    if isinstance(value, float) and (not math.isfinite(value) or number != value):
        raise ValueError("Expected an integer")
    return number


@dataclass
class OcrConfig:
    lang: str = "vie+eng"
    psm: int = 3
    preprocess: bool = True
    auto_copy: bool = True
    join_lines: bool = False
    save_snips: bool = False
    save_dir: str = field(default_factory=lambda: str(Path.home() / "Pictures" / "NiriSnips"))

    def update(self, key, value):
        if key == "lang":
            OcrOptions(lang=value).validate()
        elif key == "psm":
            value = _config_integer(value)
            OcrOptions(psm=value).validate()
        elif key == "save_dir":
            if not isinstance(value, str) or not value.strip() or "\0" in value:
                raise ValueError(key)
        elif key not in ("preprocess", "auto_copy", "join_lines", "save_snips") or type(value) is not bool:
            raise ValueError(key)
        setattr(self, key, value)


@dataclass
class VaultConfig:
    watch_clipboard: bool = False
    max_items: int = DEFAULT_MAX_ITEMS
    ignore_sensitive: bool = True
    retention_days: int = 0

    def update(self, key, value):
        if key == "retention_days":
            value = _config_integer(value)
            if value not in (0, 1, 7, 30):
                raise ValueError("Invalid retention")
        elif key == "max_items":
            value = _config_integer(value)
            if not MIN_MAX_ITEMS <= value <= MAX_ITEMS_LIMIT:
                raise ValueError(f"max_items: {MIN_MAX_ITEMS}–{MAX_ITEMS_LIMIT}")
        elif key not in ("watch_clipboard", "ignore_sensitive") or type(value) is not bool:
            raise ValueError(key)
        setattr(self, key, value)


@dataclass
class DropConfig:
    save_dir: str = field(default_factory=lambda: str(Path.home() / "Downloads" / "LocalDrop"))
    require_pin: bool = False
    approve_clients: bool = False


@dataclass
class ClickConfig:
    button: str = "left"  # left | right | middle
    interval_ms: int = 100
    jitter_ms: int = 0
    start_delay_sec: int = 3
    max_clicks: int = 0  # 0 = unlimited
    max_duration_min: int = 0
    window_lock_enabled: bool = False
    window_lock_app_id: str = ""
    mode: str = "single"
    key_name: str = "space"
    hold_duration_ms: int = 200

    def __post_init__(self):
        self.window_lock_enabled = bool(self.window_lock_enabled)
        self.window_lock_app_id = str(self.window_lock_app_id).strip()[:120]
        if self.mode not in CLICK_MODES:
            self.mode = "single"
        try:
            self.key_name = normalize_key_name(str(self.key_name))
        except ValueError:
            self.key_name = "space"
        try:
            self.hold_duration_ms = min(10000, max(20, int(self.hold_duration_ms)))
        except (TypeError, ValueError, OverflowError):
            self.hold_duration_ms = 200


@dataclass
class Preset:
    chat: ChatConfig = field(default_factory=ChatConfig)
    click: ClickConfig = field(default_factory=ClickConfig)


@dataclass(init=False)
class AppConfig:
    presets: dict[str, Preset]
    active_preset: str
    performance_profile: str = "balanced"
    heavy_workers: int = 0
    workflows: dict[str, list[str]] = field(default_factory=dict)
    background: bool = False
    glass: bool = True
    theme: int = 0
    lang: str = "vi"
    gdrive: GDriveConfig = field(default_factory=GDriveConfig)
    studio: StudioConfig = field(default_factory=StudioConfig)
    drop: DropConfig = field(default_factory=DropConfig)
    media: MediaConfig = field(default_factory=MediaConfig)
    ocr: OcrConfig = field(default_factory=OcrConfig)
    vault: VaultConfig = field(default_factory=VaultConfig)

    def __init__(self, chat=None, click=None, *, presets=None, active_preset="Default",
                 gdrive=None, studio=None, drop=None, media=None, ocr=None, vault=None):
        self.workflows = {}
        self.gdrive = gdrive or GDriveConfig()
        self.studio = studio if studio is not None else StudioConfig()
        self.drop = drop if drop is not None else DropConfig()
        self.media = media if media is not None else MediaConfig()
        self.ocr = ocr if ocr is not None else OcrConfig()
        self.vault = vault if vault is not None else VaultConfig()
        self.presets = presets or {"Default": Preset(chat or ChatConfig(), click or ClickConfig())}
        self.active_preset = active_preset if active_preset in self.presets else next(iter(self.presets))

    @property
    def chat(self) -> ChatConfig:
        return self.presets[self.active_preset].chat

    @property
    def click(self) -> ClickConfig:
        return self.presets[self.active_preset].click

    def save_preset(self, name: str, preset: Preset) -> None:
        if not name.strip():
            raise ValueError("Empty preset name")
        self.presets[name] = deepcopy(preset)

    def duplicate_preset(self, source: str, name: str) -> None:
        if name in self.presets:
            raise ValueError("Preset already exists")
        self.save_preset(name, self.presets[source])

    def rename_preset(self, source: str, name: str) -> None:
        self.duplicate_preset(source, name)
        if self.active_preset == source:
            self.active_preset = name
        del self.presets[source]

    def delete_preset(self, name: str) -> None:
        if len(self.presets) == 1:
            raise ValueError("Keep at least one preset")
        del self.presets[name]
        if self.active_preset == name:
            self.active_preset = next(iter(self.presets))


def _parse_preset(raw: dict) -> Preset:
    chat_data = raw.get("chat", {})
    click_data = raw.get("click", {})
    rules = []
    for item in chat_data.get("rules") or []:
        if isinstance(item, dict):
            try:
                rules.append(ChatRule(**{k: v for k, v in item.items() if k in ChatRule.__annotations__}))
            except (TypeError, ValueError, OverflowError):
                continue
    raw_stop_keywords = chat_data.get("stop_keywords")
    stop_keywords = [str(k) for k in raw_stop_keywords][:50] if isinstance(raw_stop_keywords, list) else []
    chat = ChatConfig(
        rules=rules, sequential=chat_data.get("sequential"), templates=chat_data.get("templates"),
        cdp_host=str(chat_data.get("cdp_host", "127.0.0.1")),
        cdp_port=int(chat_data.get("cdp_port", 9222)),
        messages=[str(m) for m in chat_data.get("messages", ["Xin chào mọi người!"])],
        interval_sec=max(1.0, float(chat_data.get("interval_sec", 15.0))),
        jitter_sec=max(0.0, float(chat_data.get("jitter_sec", 2.0))),
        random_order=bool(chat_data.get("random_order", False)),
        max_duration_min=max(0, int(chat_data.get("max_duration_min", 0))),
        max_count=max(0, int(chat_data.get("max_count", 0))),
        stop_guard_enabled=bool(chat_data.get("stop_guard_enabled", False)),
        stop_keywords=stop_keywords,
        target_channel_lock=chat_data.get("target_channel_lock", ""),
    )
    click = ClickConfig(
        button=str(click_data.get("button", "left"))
        if click_data.get("button") in {"left", "right", "middle"}
        else "left",
        interval_ms=max(10, int(click_data.get("interval_ms", 100))),
        jitter_ms=max(0, int(click_data.get("jitter_ms", 0))),
        start_delay_sec=max(0, int(click_data.get("start_delay_sec", 3))),
        max_duration_min=max(0, int(click_data.get("max_duration_min", 0))),
        max_clicks=max(0, int(click_data.get("max_clicks", 0))),
        window_lock_enabled=click_data.get("window_lock_enabled", False),
        window_lock_app_id=click_data.get("window_lock_app_id", ""),
        mode=click_data.get("mode", "single"),
        key_name=click_data.get("key_name", "space"),
        hold_duration_ms=click_data.get("hold_duration_ms", 200),
    )
    return Preset(chat, click)


def load_config(path: Path = CONFIG_FILE) -> AppConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if "presets" in raw:
            presets = {name: _parse_preset(data) for name, data in raw["presets"].items()
                       if name.strip()}
            cfg = AppConfig(presets=presets, active_preset=raw.get("active_preset"))
        else:
            cfg = AppConfig(presets={"Default": _parse_preset(raw)})
        flows = raw.get("workflows")
        if isinstance(flows, dict) and flows:
            from .workflows import STEPS
            for name, steps in flows.items():
                if (0 < len(name.strip()) <= 48 and isinstance(steps, list) and 0 < len(steps) <= len(STEPS)
                        and all(isinstance(step, str) and step in STEPS for step in steps)):
                    cfg.workflows[name] = steps
                    if len(cfg.workflows) == 32:
                        break
        studio = raw.get("studio", {})
        output_dir = studio.get("output_dir") if isinstance(studio, dict) else None
        if isinstance(output_dir, str) and output_dir.strip():
            cfg.studio.output_dir = output_dir
        drop = raw.get("drop", {})
        if isinstance(drop, dict):
            save_dir = drop.get("save_dir")
            if isinstance(save_dir, str) and save_dir.strip():
                cfg.drop.save_dir = save_dir
            cfg.drop.require_pin = drop.get("require_pin") is True
            cfg.drop.approve_clients = drop.get("approve_clients") is True
        for section in ("media", "ocr", "vault"):
            settings = raw.get(section)
            if not isinstance(settings, dict):
                continue
            for key, value in settings.items():
                try:
                    getattr(cfg, section).update(key, value)
                except ValueError:
                    continue
        if "presets" not in raw:
            return cfg
        profile = raw.get("performance_profile")
        if isinstance(profile, str) and profile in PROFILES:
            cfg.performance_profile = profile
        workers = raw.get("heavy_workers")
        if type(workers) is int and workers in (0, 1, 2, 4):
            cfg.heavy_workers = workers
        cfg.background = raw.get("background") is True
        cfg.glass = raw.get("glass") is not False
        theme = raw.get("theme")
        cfg.theme = theme if type(theme) is int and 0 <= theme < 5 else 0
        cfg.lang = "en" if raw.get("lang") == "en" else "vi"
        drive = raw.get("gdrive", {})
        if isinstance(drive, dict):
            cfg.gdrive.output_dir = str(drive.get("output_dir") or cfg.gdrive.output_dir)
            cfg.gdrive.scale_factor = 1 if drive.get("scale_factor") == 1 else 2
            recent = drive.get("recent_downloads")
            if isinstance(recent, list):
                cfg.gdrive.recent_downloads = [r for r in recent if isinstance(r, dict)
                                               and isinstance(r.get("path"), str)][:10]
        cfg._persisted = (_file_stamp(path), raw)
        return cfg
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        return AppConfig()


_save_lock = threading.Lock()


def _file_stamp(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if info.st_mode & 0o777 != 0o600 or path.is_symlink():
        return None
    return path.absolute(), info.st_dev, info.st_ino, info.st_ctime_ns


def save_config(cfg: AppConfig, path: Path = CONFIG_FILE) -> None:
    """Serialize the latest live state under one lock, including delayed UI saves."""
    with _save_lock:
        payload = {"version": 2, **asdict(cfg)}
        stamp = _file_stamp(path)
        if stamp and getattr(cfg, "_persisted", None) == (stamp, payload):
            return
        parent = path.parent
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        with TemporaryDirectory(dir=parent) as tmp:
            staged = Path(tmp) / path.name
            staged.write_text(encoded, encoding="utf-8")
            os.chmod(staged, 0o600)
            staged.replace(path)
        cfg._persisted = (_file_stamp(path), payload)
