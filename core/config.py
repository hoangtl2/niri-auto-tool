"""Configuration persistence for Niri Auto Tool."""

from __future__ import annotations

import json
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


@dataclass
class ClickConfig:
    button: str = "left"  # left | right | middle
    interval_ms: int = 100
    jitter_ms: int = 0
    start_delay_sec: int = 3
    max_clicks: int = 0  # 0 = unlimited


@dataclass
class AppConfig:
    chat: ChatConfig = field(default_factory=ChatConfig)
    click: ClickConfig = field(default_factory=ClickConfig)


def load_config(path: Path = CONFIG_FILE) -> AppConfig:
    """Load saved configuration or return defaults if missing/corrupt."""
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        chat_data = raw.get("chat", {})
        click_data = raw.get("click", {})
        chat = ChatConfig(
            cdp_host=str(chat_data.get("cdp_host", "127.0.0.1")),
            cdp_port=int(chat_data.get("cdp_port", 9222)),
            messages=[str(m) for m in chat_data.get("messages", ["Xin chào mọi người!"])],
            interval_sec=max(1.0, float(chat_data.get("interval_sec", 15.0))),
            jitter_sec=max(0.0, float(chat_data.get("jitter_sec", 2.0))),
            random_order=bool(chat_data.get("random_order", False)),
            max_count=max(0, int(chat_data.get("max_count", 0))),
        )
        click = ClickConfig(
            button=str(click_data.get("button", "left"))
            if click_data.get("button") in {"left", "right", "middle"}
            else "left",
            interval_ms=max(10, int(click_data.get("interval_ms", 100))),
            jitter_ms=max(0, int(click_data.get("jitter_ms", 0))),
            start_delay_sec=max(0, int(click_data.get("start_delay_sec", 3))),
            max_clicks=max(0, int(click_data.get("max_clicks", 0))),
        )
        return AppConfig(chat=chat, click=click)
    except Exception:
        return AppConfig()


def save_config(cfg: AppConfig, path: Path = CONFIG_FILE) -> None:
    """Persist configuration to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(asdict(cfg), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
