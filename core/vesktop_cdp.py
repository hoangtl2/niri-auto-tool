"""Vesktop (Electron/Chromium) background Auto Chat via Chrome DevTools Protocol (CDP).

Sends Unicode/Vietnamese text and Enter directly into Discord's Slate.js editor
over CDP without stealing window focus or moving the user's pointer on Niri/Wayland.
"""

from __future__ import annotations

import json
import random
import re
from datetime import datetime
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, replace
from copy import deepcopy
from functools import lru_cache
from time import monotonic
from typing import Callable

from .duration import Duration
from .chat_plan import next_item, validate
from .config import ChatConfig, ChatRule


def _asyncio():
    mod = globals().get("asyncio")
    if mod is None:
        import asyncio as mod
        globals()["asyncio"] = mod
    return mod


def _websockets():
    mod = globals().get("websockets")
    if mod is None:
        import websockets as mod
        globals()["websockets"] = mod
    return mod


def _ws_exception():
    exc = globals().get("WebSocketException")
    if exc is None:
        from websockets.exceptions import WebSocketException as exc
        globals()["WebSocketException"] = exc
    return exc


def __getattr__(name: str):
    if name == "asyncio":
        return _asyncio()
    if name == "websockets":
        return _websockets()
    if name == "WebSocketException":
        return _ws_exception()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def render_message_template(template: str, count: int, now: datetime | None = None) -> str:
    now = now or datetime.now()
    values = {"count": str(count), "time": now.strftime("%H:%M:%S"), "date": now.date().isoformat()}

    def replace(match: re.Match) -> str:
        options = match.group(2)
        if options is not None:
            return random.choice(options.split("|"))
        if match.group(3) is not None:
            lo, hi = sorted((int(match.group(3)), int(match.group(4))))
            return str(random.randint(lo, hi))
        return values[match.group(1)]

    return re.sub(r"\{(count|time|date|rand:([^{}]+)|rand_num:(-?\d+)-(-?\d+))\}", replace, template)


_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff\u00ad]")
_STOP_REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}


def _is_stop_regex_marker(pattern: str) -> bool:
    return pattern[:3].lower() == "re:" or pattern.startswith("/")


def parse_stop_regex(pattern: str) -> tuple[str, int] | None:
    """Extract a regex body and flags from a Stop Guard rule."""
    pattern = pattern.strip()
    flags = 0
    if pattern[:3].lower() == "re:":
        expr = pattern[3:]
        flags = re.IGNORECASE
    elif pattern.startswith("/"):
        expr, delimiter, suffix = pattern[1:].rpartition("/")
        if not delimiter or any(flag not in _STOP_REGEX_FLAGS for flag in suffix):
            return None
        for flag in suffix:
            flags |= _STOP_REGEX_FLAGS[flag]
    else:
        return None
    return (expr, flags) if 0 < len(expr) <= 200 else None


@lru_cache(maxsize=64)
def _compile_stop_regex(expr: str, flags: int) -> re.Pattern:
    return re.compile(expr, flags)


def find_invalid_stop_patterns(keywords: list[str]) -> list[str]:
    """Return malformed or uncompilable regex rules in input order."""
    invalid = []
    for keyword in keywords:
        raw = str(keyword).strip()
        if not _is_stop_regex_marker(raw):
            continue
        parsed = parse_stop_regex(raw)
        if parsed is None:
            invalid.append(raw)
            continue
        try:
            _compile_stop_regex(*parsed)
        except (re.error, OverflowError, RecursionError):
            invalid.append(raw)
    return invalid


def match_stop_keyword(text: str, keywords: list[str]) -> str | None:
    """Return the first matching Stop Guard rule, or None."""
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    if not cleaned.strip():
        return None
    haystack = " ".join(cleaned.lower().split())
    for kw in keywords:
        raw = str(kw).strip()
        if not raw:
            continue
        if _is_stop_regex_marker(raw):
            if parsed := parse_stop_regex(raw):
                try:
                    regex = _compile_stop_regex(*parsed)
                except (re.error, OverflowError, RecursionError):
                    continue
                if regex.search(cleaned):
                    return raw
            continue
        needle = " ".join(_ZERO_WIDTH_RE.sub("", raw).lower().split())
        if needle and needle in haystack:
            return raw
    return None


@dataclass
class CdpTarget:
    target_id: str
    title: str
    url: str
    ws_url: str


class CdpError(RuntimeError):
    """Raised when CDP discovery or command execution fails."""


class ChannelMismatchError(CdpError):
    pass


def channel_matches_lock(current_title: str, lock: str, current_url: str = "") -> bool:
    expected = lock.strip().casefold()
    return not expected or expected in current_title.casefold() or expected in current_url.casefold()


def discover_vesktop_target(host: str = "127.0.0.1", port: int = 9222, timeout: float = 3.0) -> CdpTarget:
    """Query the Chromium remote debugging endpoint and pick the Discord/Vesktop page."""
    url = f"http://{host}:{port}/json/list"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            targets = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
    except urllib.error.URLError as exc:
        raise CdpError(
            f"Không kết nối được Vesktop CDP tại {host}:{port}. "
            "Hãy mở Vesktop với cờ --remote-debugging-port=9222."
        ) from exc
    except Exception as exc:
        raise CdpError(f"Lỗi đọc danh sách tab CDP: {exc}") from exc

    if not isinstance(targets, list):
        raise CdpError("Phản hồi danh sách tab CDP không hợp lệ.")
    pages = [
        t for t in targets
        if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")
    ]
    if not pages:
        raise CdpError("Đã kết nối cổng CDP nhưng không tìm thấy trang Vesktop nào đang mở.")

    # Prefer Discord web app page inside Vesktop
    def _score(t: dict) -> int:
        page_url = (t.get("url") or "").lower()
        title = (t.get("title") or "").lower()
        if "discord.com/channels" in page_url:
            return 100
        if "discord.com" in page_url:
            return 80
        if "discord" in title or "vesktop" in title:
            return 60
        return 10

    best = max(pages, key=_score)
    if _score(best) < 60:
        raise CdpError("Không tìm thấy trang Vesktop trên cổng CDP.")
    return CdpTarget(
        target_id=str(best.get("id", "")),
        title=str(best.get("title", "Vesktop")),
        url=str(best.get("url", "")),
        ws_url=str(best["webSocketDebuggerUrl"]),
    )


def restart_vesktop_with_cdp(port: int = 9222, wait_timeout: float = 15.0) -> CdpTarget:
    """Reuse a live endpoint or restart the installed local Vesktop instance."""
    if not 1024 <= port <= 65535:
        raise CdpError("Cổng CDP phải từ 1024 đến 65535.")
    try:
        return discover_vesktop_target(port=port)
    except CdpError:
        pass

    app = "dev.vencord.Vesktop"

    def run(*args):
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3, check=False)

    try:
        flatpak = shutil.which("flatpak") and run("flatpak", "info", app).returncode == 0
        if flatpak:
            command = ["flatpak", "run", app]
            run("flatpak", "kill", app)

            def running():
                return app in run("flatpak", "ps", "--columns=application").stdout.split()
        elif shutil.which("vesktop"):
            command = ["vesktop"]
            names = ("vesktop.bin", "vesktop")
            for name in names:
                run("pkill", "-x", name)

            def running():
                return any(run("pgrep", "-x", name).returncode == 0 for name in names)
        else:
            raise CdpError("Không tìm thấy Vesktop. Hãy cài Vesktop trước.")
        deadline = time.monotonic() + 3
        while running():
            if time.monotonic() >= deadline:
                raise CdpError("Vesktop chưa thoát. Hãy thoát hẳn rồi thử lại.")
            time.sleep(0.1)
        proc = subprocess.Popen(
            [*command, f"--remote-debugging-port={port}"], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=proc.wait, daemon=True).start()
    except (OSError, subprocess.SubprocessError) as exc:
        raise CdpError(f"Không thể khởi động lại Vesktop: {exc}") from exc

    deadline = time.monotonic() + wait_timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            return discover_vesktop_target(port=port, timeout=min(remaining, 1))
        except CdpError:
            time.sleep(max(0, min(0.5, deadline - time.monotonic())))
    raise CdpError(f"Vesktop chưa sẵn sàng trên cổng {port} sau {wait_timeout:g} giây.")


class _CdpSession:
    """Minimal async JSON-RPC client for Chrome DevTools Protocol."""

    def __init__(self, ws_url: str) -> None:
        self._ws_url = ws_url
        self._msg_id = 0
        self._ws = None

    async def __aenter__(self) -> "_CdpSession":
        self._ws = await _websockets().connect(self._ws_url, max_size=4 * 1024 * 1024)
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                if exc_type is None:
                    raise

    async def call(self, method: str, params: dict | None = None, timeout: float = 8.0) -> dict:
        if self._ws is None:
            raise CdpError("CDP session chưa được mở.")
        self._msg_id += 1
        req_id = self._msg_id
        payload = {"id": req_id, "method": method}
        if params:
            payload["params"] = params
        await self._ws.send(json.dumps(payload))

        async def _wait_response() -> dict:
            while True:
                raw = await self._ws.recv()
                data = json.loads(raw)
                if data.get("id") == req_id:
                    if "error" in data:
                        raise CdpError(f"CDP {method} lỗi: {data['error'].get('message', data['error'])}")
                    return data.get("result", {})

        return await _asyncio().wait_for(_wait_response(), timeout=timeout)


_FOCUS_TEXTBOX_JS = r"""
(() => {
  const el =
    document.querySelector('[role="textbox"][data-slate-editor="true"]') ||
    document.querySelector('[role="textbox"][contenteditable="true"]');
  if (!el) {
    return { ok: false, reason: 'Không tìm thấy ô nhập chat. Hãy mở một kênh chat trong Vesktop.' };
  }
  el.focus();
  try {
    const range = document.createRange();
    range.selectNodeContents(el);
    range.collapse(false);
    const sel = window.getSelection();
    if (sel) {
      sel.removeAllRanges();
      sel.addRange(range);
    }
  } catch (e) {}
  return {
    ok: true,
    channel: document.title || '',
    url: window.location.href || '',
    beforeLen: (el.innerText || '').trim().length,
  };
})()
"""

_CHECK_AND_PASTE_FALLBACK_JS = r"""
((text) => {
  const el =
    document.querySelector('[role="textbox"][data-slate-editor="true"]') ||
    document.querySelector('[role="textbox"][contenteditable="true"]');
  if (!el) return { ok: false, fallbackUsed: false };
  const current = (el.innerText || '').trim();
  if (current.length > 0) {
    return { ok: true, fallbackUsed: false };
  }
  // Fallback for occluded Chromium windows: synthetic paste into Slate.js
  el.focus();
  const dt = new DataTransfer();
  dt.setData('text/plain', text);
  const ev = new ClipboardEvent('paste', {
    clipboardData: dt,
    bubbles: true,
    cancelable: true,
  });
  el.dispatchEvent(ev);
  return { ok: true, fallbackUsed: true };
})
"""


_READ_RECENT_MESSAGES_JS = r"""
(() => {
  const items = [...document.querySelectorAll('li[id^="chat-messages-"]')].slice(-25);
  const messages = [];
  for (const li of items) {
    const m = li.id.match(/(\d+)$/);
    if (!m) continue;
    const parts = [];
    for (const el of li.querySelectorAll('[id^="message-content-"], [id^="message-accessories-"]')) {
      const t = (el.innerText || '').trim();
      if (t) parts.push(t);
    }
    const text = parts.length ? parts.join('\n') : (li.innerText || '').trim();
    if (text) messages.push({ id: m[1], text });
  }
  return { channel: document.title || '', messages };
})()
"""


async def read_vesktop_recent_messages_async(
    host: str = "127.0.0.1",
    port: int = 9222,
) -> tuple[str, list[tuple[int, str]]]:
    """Read recent message IDs and text (including bot embeds) from the active Vesktop channel."""
    target = discover_vesktop_target(host=host, port=port, timeout=2.0)
    async with _CdpSession(target.ws_url) as cdp:
        return await _read_recent_on_session(cdp, target.title)


async def _read_recent_on_session(cdp, target_title):
    eval_res = await cdp.call(
        "Runtime.evaluate",
        {"expression": _READ_RECENT_MESSAGES_JS, "returnByValue": True},
    )
    val = eval_res.get("result", {}).get("value") or {}
    channel = str(val.get("channel") or target_title)
    out: list[tuple[int, str]] = []
    for entry in val.get("messages") or []:
        if not isinstance(entry, dict):
            continue
        raw_id = str(entry.get("id", ""))
        text = str(entry.get("text", "")).strip()
        if raw_id.isdigit() and text:
            out.append((int(raw_id), text))
    return channel, out


def read_vesktop_recent_messages(
    host: str = "127.0.0.1",
    port: int = 9222,
) -> tuple[str, list[tuple[int, str]]]:
    """Synchronous wrapper around read_vesktop_recent_messages_async."""
    if client := _active_client(host, port):
        return client.read_recent()
    return _asyncio().run(read_vesktop_recent_messages_async(host=host, port=port))


async def send_vesktop_message_async(
    message: str,
    host: str = "127.0.0.1",
    port: int = 9222,
    expected_channel: str = "",
) -> str:
    """Send a single chat message to the active Discord channel in Vesktop without stealing OS focus.

    Returns the channel/page title where the message was sent.
    """
    text = message.strip()
    if not text:
        raise CdpError("Nội dung tin nhắn đang trống.")

    target = discover_vesktop_target(host=host, port=port)
    async with _CdpSession(target.ws_url) as cdp:
        return await _send_on_session(cdp, target.title, text, expected_channel)


async def _send_on_session(cdp, target_title, text, expected_channel: str = ""):
    eval_res = await cdp.call(
        "Runtime.evaluate",
        {"expression": _FOCUS_TEXTBOX_JS, "returnByValue": True},
    )
    val = eval_res.get("result", {}).get("value") or {}
    if not val.get("ok"):
        raise CdpError(val.get("reason", "Không thể truy cập ô chat trong Vesktop."))
    channel = str(val.get("channel") or target_title)
    url = str(val.get("url") or "")
    if expected_channel and not channel_matches_lock(channel, expected_channel, url):
        raise ChannelMismatchError(f"Đang chờ kênh {expected_channel!r} (kênh hiện tại: {channel!r}).")

    # Primary method: native Chromium Input.insertText (handles Vietnamese Unicode cleanly)
    asyncio = _asyncio()
    await cdp.call("Input.insertText", {"text": text})
    await asyncio.sleep(0.06)

    # Verify Slate.js received the text; if not, trigger paste fallback
    fallback_expr = f"({_CHECK_AND_PASTE_FALLBACK_JS})({json.dumps(text, ensure_ascii=False)})"
    await cdp.call("Runtime.evaluate", {"expression": fallback_expr, "returnByValue": True})
    await asyncio.sleep(0.06)

    # Press Enter (keyDown + keyUp) to submit the message
    await cdp.call(
        "Input.dispatchKeyEvent",
        {
            "type": "rawKeyDown",
            "key": "Enter",
            "code": "Enter",
            "windowsVirtualKeyCode": 13,
            "nativeVirtualKeyCode": 13,
        },
    )
    await cdp.call(
        "Input.dispatchKeyEvent",
        {
            "type": "keyUp",
            "key": "Enter",
            "code": "Enter",
            "windowsVirtualKeyCode": 13,
            "nativeVirtualKeyCode": 13,
        },
    )
    return channel


def send_vesktop_message(
    message: str, host: str = "127.0.0.1", port: int = 9222, expected_channel: str = "",
) -> str:
    """Synchronous wrapper around send_vesktop_message_async."""
    if client := _active_client(host, port):
        return client.send(message, expected_channel=expected_channel)
    return _asyncio().run(send_vesktop_message_async(
        message=message, host=host, port=port, expected_channel=expected_channel,
    ))


class PersistentCdpClient:
    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.runner = _asyncio().Runner()
        self.target = self.session = None

    async def _disconnect(self):
        session, self.session = self.session, None
        self.target = None
        if session is not None:
            try:
                await session.__aexit__(None, None, None)
            except (OSError, _ws_exception()):
                pass

    async def _invoke(self, operation, *args):
        for attempt in range(2):
            try:
                if self.session is None:
                    self.target = discover_vesktop_target(host=self.host, port=self.port)
                    self.session = _CdpSession(self.target.ws_url)
                    await self.session.__aenter__()
                return await operation(self.session, self.target.title, *args)
            except ChannelMismatchError:
                raise
            except (OSError, _ws_exception(), CdpError):
                await self._disconnect()
                if attempt:
                    raise

    def send(self, message, expected_channel: str = ""):
        text = message.strip()
        if not text:
            raise CdpError("Nội dung tin nhắn đang trống.")
        return self.runner.run(self._invoke(_send_on_session, text, expected_channel))

    def read_recent(self):
        return self.runner.run(self._invoke(_read_recent_on_session))

    def close(self):
        try:
            if self.session is not None:
                self.runner.run(self._disconnect())
        finally:
            self.runner.close()


_cdp_local = threading.local()


def _active_client(host, port):
    client = getattr(_cdp_local, "client", None)
    if client and (client.host, client.port) == (host, port):
        return client


@contextmanager
def _persistent_cdp_context(host, port):
    previous = getattr(_cdp_local, "client", None)
    client = _cdp_local.client = PersistentCdpClient(host, port)
    try:
        yield
    finally:
        _cdp_local.client = previous
        client.close()


def compute_next_delay(interval_sec: float, jitter_sec: float) -> float:
    """Compute next sleep delay in seconds with symmetric jitter, clamped to >= 1.0s."""
    base = max(1.0, float(interval_sec))
    jitter = max(0.0, float(jitter_sec))
    if jitter == 0.0:
        return base
    return max(1.0, base + random.uniform(-jitter, jitter))


_SEND_LOCK = threading.Lock()


def send_rule_test(rule: ChatRule, host="127.0.0.1", port=9222):
    lines = rule.lines()
    if not lines:
        raise ValueError("Hãy nhập nội dung tin nhắn.")
    with _SEND_LOCK:
        return send_vesktop_message(render_message_template(lines[0], 1), host=host, port=port)


@dataclass
class Schedule:
    rule: ChatRule
    lines: list[str]
    next_run_at: float
    delay: float
    sent_count: int = 0

    @property
    def done(self):
        return 0 < self.rule.max_count <= self.sent_count

    def snapshot(self, now, earliest):
        return dict(id=self.rule.id, name=self.rule.name, sent_count=self.sent_count,
                    next_in_sec=0 if self.done else max(0, self.next_run_at - now, earliest - now),
                    delay=self.delay, done=self.done)


class _ScheduleSignal:
    """One waiter. Stop is persistent, pause/resume just interrupt a wait."""

    def __init__(self):
        self._stop = threading.Event()
        self._wake = threading.Event()

    def is_set(self):
        return self._stop.is_set()

    def clear(self):
        self._stop.clear()
        self._wake.clear()

    def set(self):
        self._stop.set()
        self.interrupt()

    def interrupt(self):
        self._wake.set()

    def wait(self, seconds):
        if not self.is_set():
            self._wake.wait(seconds)
            self._wake.clear()
        return self.is_set()


class AutoChatWorker:
    """Background thread worker that sends messages on schedule via Vesktop CDP."""

    def __init__(
        self,
        on_log: Callable[[str], None] | None = None,
        on_status: Callable[[str, int], None] | None = None,
        on_stopped: Callable[[], None] | None = None,
        on_event: Callable[[str, object], None] | None = None,
    ) -> None:
        self._on_log = on_log or (lambda _msg: None)
        self._on_status = on_status or (lambda _state, _count: None)
        self._event = on_event or (lambda name, value: None)
        self._on_stopped = on_stopped or (lambda: None)
        self._stop_event = _ScheduleSignal()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._sent_count = 0

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_paused(self) -> bool:
        return self.is_running and self._pause_event.is_set()

    @property
    def count(self) -> int:
        return self._sent_count

    def start(self, cfg: ChatConfig) -> None:
        if self.is_running:
            return
        validate(cfg)
        self._stop_event.clear()
        self._pause_event.clear()
        self._sent_count = 0
        self._thread = threading.Thread(target=self._run_loop, args=(deepcopy(cfg),),
                                        name="vesktop-autochat", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def pause(self) -> None:
        if self.is_running and not self._stop_event.is_set():
            self._pause_event.set()
            self._stop_event.interrupt()

    def resume(self) -> None:
        self._pause_event.clear()
        self._stop_event.interrupt()

    def toggle_pause(self) -> bool:
        if self.is_paused:
            self.resume()
        else:
            self.pause()
        return self.is_paused

    def _run_loop(self, cfg: ChatConfig, messages=None) -> None:
        with _persistent_cdp_context(cfg.cdp_host, cfg.cdp_port):
            self._run_schedule(cfg, messages)

    def _run_schedule(self, cfg, messages):
        while cfg.start_at and (remaining := cfg.start_at - time.time()) > 0:
            if self._stop_event.wait(min(10, remaining)):
                self._on_status("Đã dừng", self.count)
                self._on_stopped()
                return
        duration = Duration(cfg.max_duration_min)

        def ended():
            return bool(cfg.stop_at and time.time() >= cfg.stop_at)

        start = monotonic()
        rules = [replace(cfg.rules[0], messages=messages)] if messages is not None else cfg.rules
        schedules = []
        for rule in rules:
            if rule.enabled and (lines := rule.lines()):
                offset = len(schedules) * .5
                schedules.append(Schedule(rule, lines, start + offset, offset))
        failures = 0
        lock_warned = False
        send_options = dict(host=cfg.cdp_host, port=cfg.cdp_port)
        if cfg.target_channel_lock:
            send_options["expected_channel"] = cfg.target_channel_lock
        earliest = start
        stop_keywords = cfg.active_stop_keywords()
        seen_id: int | None = None
        last_guard_check = 0.0
        guarded_stop = False

        def check_guard() -> dict | None:
            nonlocal seen_id
            if not stop_keywords:
                return None
            try:
                channel_title, recent = read_vesktop_recent_messages(host=cfg.cdp_host, port=cfg.cdp_port)
            except Exception:
                return None
            if seen_id is None:
                seen_id = max((mid for mid, _ in recent), default=0)
                return None
            for mid, body in recent:
                if mid <= seen_id:
                    continue
                seen_id = max(seen_id, mid)
                hit = match_stop_keyword(body, stop_keywords)
                if hit:
                    return dict(
                        keyword=hit,
                        snippet=" ".join(body.split())[:140],
                        channel=channel_title,
                    )
            return None

        def trigger_guard(hit: dict) -> None:
            nonlocal guarded_stop
            guarded_stop = True
            self._on_log(
                f'[AutoChat · Dừng an toàn] Phát hiện "{hit["keyword"]}" tại {hit["channel"]}: {hit["snippet"]}'
            )
            self._event("guard_stop", hit)

        if stop_keywords and not ended():
            check_guard()
            last_guard_check = monotonic()

        def wall_deadline(delay=None):
            # Recheck civil time after clock adjustments or system suspend.
            if not cfg.stop_at:
                return delay
            remaining = min(10, max(0, cfg.stop_at - time.time()))
            return remaining if delay is None else min(delay, remaining)

        def publish():
            now = monotonic()
            current = next_item(schedules, cfg.sequential)
            self._event("rules", {"total": self.count, "rules": [
                dict(item.snapshot(now, earliest), queued=cfg.sequential and item is not current and not item.done)
                for item in schedules
            ]})

        self._on_log(f"[AutoChat] Bắt đầu {len(schedules)} kịch bản.")
        try:
            while not self._stop_event.is_set() and not ended():
                if self._pause_event.is_set():
                    pause_started = monotonic()
                    self._event("paused", True)
                    self._on_status("Tạm dừng", self.count)
                    self._on_log("[AutoChat] Đã tạm dừng.")
                    while self._pause_event.is_set() and not self._stop_event.is_set() and not ended():
                        self._stop_event.wait(wall_deadline())
                    if self._stop_event.is_set():
                        break
                    paused_delta = monotonic() - pause_started
                    if duration.end != float("inf"):
                        duration.end += paused_delta
                    earliest += paused_delta
                    for schedule in schedules:
                        schedule.next_run_at += paused_delta
                    self._event("paused", False)
                    publish()
                    self._on_status("Đang chạy", self.count)
                    self._on_log("[AutoChat] Đã tiếp tục.")
                    continue
                item = next_item(schedules, cfg.sequential)
                if item is None:
                    break
                wait = max(item.next_run_at, earliest) - monotonic()
                if wait > 0:
                    if stop_keywords:
                        wait = min(wait, max(0, last_guard_check + 1.5 - monotonic()))
                    finished = duration.wait(self._stop_event, wall_deadline(wait))
                    if self._pause_event.is_set():
                        continue
                    if finished:
                        break
                    if stop_keywords and monotonic() - last_guard_check >= 1.5:
                        last_guard_check = monotonic()
                        if (hit := check_guard()) is not None:
                            trigger_guard(hit)
                            break
                    continue
                rule = item.rule
                text = (random.choice(item.lines) if rule.random_order
                        else item.lines[item.sent_count % len(item.lines)])
                msg = render_message_template(text, item.sent_count + 1)
                channel = None
                try:
                    with _SEND_LOCK:
                        if self._pause_event.is_set():
                            continue
                        if self._stop_event.is_set() or duration.expired():
                            break
                        if (hit := check_guard()) is not None:
                            trigger_guard(hit)
                            break
                        if self._pause_event.is_set() or self._stop_event.is_set():
                            continue
                        if ended() or (stop_keywords and duration.expired()):
                            break
                        channel = send_vesktop_message(msg, **send_options)
                except ChannelMismatchError as exc:
                    self._event("channel_locked", {"expected": cfg.target_channel_lock, "detail": str(exc)})
                    if not lock_warned:
                        self._on_log(f"[AutoChat] {exc}")
                        lock_warned = True
                    now = monotonic()
                    item.delay = 2.0
                    item.next_run_at = now + 2.0
                    earliest = now + .35
                    publish()
                    continue
                except Exception as exc:
                    failures += 1
                    self._event("failure", failures)
                    self._on_log(f"[{rule.name}] Lỗi liên tiếp {failures}: {exc}. Sẽ thử lại.")
                else:
                    lock_warned = False
                    if failures:
                        self._on_log(f"[AutoChat] Đã kết nối lại sau {failures} lần lỗi.")
                    failures = 0
                    self._sent_count += 1
                    item.sent_count += 1
                    self._on_log(f"[{rule.name}] #{item.sent_count} → {channel}: {msg[:45]}")
                now = monotonic()
                earliest = now + .35
                item.delay = 0 if item.done else compute_next_delay(rule.interval_sec, rule.jitter_sec)
                item.next_run_at = now + item.delay
                publish()
                if channel is not None:
                    self._event("channel", channel)
                if all(s.done for s in schedules):
                    break
                self._on_status("Đang chạy", self.count)
            if not self._stop_event.is_set() and not guarded_stop:
                self._event("complete", "count" if all(s.done for s in schedules) else "duration")
        finally:
            self._on_status("Đã dừng", self.count)
            self._on_stopped()
