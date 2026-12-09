"""Configuration persistence for Niri Auto Tool."""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "niri-auto-tool"
CONFIG_FILE = CONFIG_DIR / "config.json"


@dataclass
class ChatConfig:
    cdp_host: str = "127.0.0.1"
    cdp_port: int = 9222
    messages: list[str] = field(default_factory=lambda: ["Xin chào mọi người!"])
    interval_sec: float = 15.0
    jitter_sec: float = 2.0
    random_order: bool = False
    max_count: int = 0  # 0 = unlimited
    max_duration_min: int = 0


@dataclass
class ClickConfig:
    button: str = "left"  # left | right | middle
    interval_ms: int = 100
    jitter_ms: int = 0
    start_delay_sec: int = 3
    max_clicks: int = 0  # 0 = unlimited
    max_duration_min: int = 0


@dataclass
class Preset:
    chat: ChatConfig = field(default_factory=ChatConfig)
    click: ClickConfig = field(default_factory=ClickConfig)


@dataclass(init=False)
class AppConfig:
    presets: dict[str, Preset]
    active_preset: str
    background: bool = False
    glass: bool = True
    theme: int = 0

    def __init__(self, chat=None, click=None, *, presets=None, active_preset="Default"):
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
    chat = ChatConfig(
        cdp_host=str(chat_data.get("cdp_host", "127.0.0.1")),
        cdp_port=int(chat_data.get("cdp_port", 9222)),
        messages=[str(m) for m in chat_data.get("messages", ["Xin chào mọi người!"])],
        interval_sec=max(1.0, float(chat_data.get("interval_sec", 15.0))),
        jitter_sec=max(0.0, float(chat_data.get("jitter_sec", 2.0))),
        random_order=bool(chat_data.get("random_order", False)),
        max_duration_min=max(0, int(chat_data.get("max_duration_min", 0))),
        max_count=max(0, int(chat_data.get("max_count", 0))),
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
    )
    return Preset(chat, click)


def load_config(path: Path = CONFIG_FILE) -> AppConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if "presets" not in raw:
            return AppConfig(presets={"Default": _parse_preset(raw)})
        presets = {name: _parse_preset(data) for name, data in raw["presets"].items()
                   if name.strip()}
        cfg = AppConfig(presets=presets, active_preset=raw.get("active_preset"))
        cfg.background = raw.get("background") is True
        cfg.glass = raw.get("glass") is not False
        theme = raw.get("theme")
        cfg.theme = theme if type(theme) is int and 0 <= theme < 5 else 0
        return cfg
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        return AppConfig()


def save_config(cfg: AppConfig, path: Path = CONFIG_FILE) -> None:
    """Persist configuration to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"version": 2, **asdict(cfg)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
