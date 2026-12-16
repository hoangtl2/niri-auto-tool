"""Native application lifecycle and local-only WebKit bridge."""

import json
import shlex
import threading
import time
from collections import deque
from concurrent.futures import Future, TimeoutError
from copy import deepcopy
from dataclasses import asdict, replace
from uuid import uuid4
from core import chat_plan
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("WebKit", "6.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, WebKit

from core.autoclick import AutoClickWorker, detect_click_backend, list_niri_windows
from core.gdrive_pdf import GDRIVE_QUEUE_SEPARATOR, GDriveDownloadWorker, extract_gdrive_file_id, open_saved
from core.config import ChatRule, load_config, save_config
from core.ipc import IPCServer, status
from core.vesktop_cdp import (
    AutoChatWorker, discover_vesktop_target, send_rule_test,
    restart_vesktop_with_cdp,
)
from .studio import Studio
from .jobs import Jobs
from .workflow import Workflow
from .drop import LocalDropController
from .media import MediaStudioController
from .ocr import ScreenOcrController
from .vault import ClipboardVaultController
from .niri_hub import NiriHubController
from .bridge import edit, form_state, script
from .notify import send_desktop_notification
from .telemetry import preview, progress, clock

UI = Path(__file__).resolve().parent
INDEX = (UI / "web/index.html").as_uri()
IDLE_HIBERNATE_SECONDS = 180
THEME_BG = ("#0c1118", "#0a100e", "#151311", "#0a0a0c", "#eef2ea")
_THUMB_RENDER_SLOTS = threading.Semaphore(2)


def _finish_thumb_request(request, result, failed=False):
    try:
        if failed:
            raise FileNotFoundError
        if isinstance(result, bytes):
            stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(result))
            length = len(result)
        elif isinstance(result, Path):
            stream = Gio.File.new_for_path(str(result)).read(None)
            length = -1
        else:
            raise FileNotFoundError
    except (OSError, GLib.Error):
        try:
            request.finish_error(GLib.Error.new_literal(Gio.io_error_quark(), "Thumbnail unavailable",
                                                        Gio.IOErrorEnum.NOT_FOUND))
        except GLib.Error:
            pass
        return False
    try:
        request.finish(stream, length, "image/jpeg")
    except GLib.Error:
        pass
    return False


def build_low_memory_webview(message_handler, policy_handler, recover_handler, thumb_resolver=None,
                             *, software_webkit=False):
    """Create an ephemeral WebKitGTK 6.0 WebView tuned for minimal RAM footprint."""
    pressure = WebKit.MemoryPressureSettings.new()
    pressure.set_memory_limit(140)
    pressure.set_strict_threshold(0.80)
    pressure.set_conservative_threshold(0.55)
    pressure.set_kill_threshold(0.0)
    pressure.set_poll_interval(5.0)

    context = WebKit.WebContext(memory_pressure_settings=pressure)
    def serve_thumb(request):
        if not thumb_resolver:
            _finish_thumb_request(request, None, failed=True)
            return
        uri = request.get_uri()
        if uri.startswith("niri-thumb://drop/"):
            def worker():
                with _THUMB_RENDER_SLOTS:
                    try:
                        result = thumb_resolver(uri)
                    except (OSError, GLib.Error):
                        GLib.idle_add(_finish_thumb_request, request, None, True)
                        return
                GLib.idle_add(_finish_thumb_request, request, result, False)

            threading.Thread(target=worker, name="niri-drop-thumb", daemon=True).start()
            return
        try:
            result = thumb_resolver(uri)
        except (OSError, GLib.Error):
            _finish_thumb_request(request, None, failed=True)
            return
        _finish_thumb_request(request, result, False)

    context.register_uri_scheme("niri-thumb", serve_thumb)
    context.set_cache_model(WebKit.CacheModel.DOCUMENT_VIEWER)
    context.set_spell_checking_enabled(False)

    session = WebKit.NetworkSession.new_ephemeral()
    session.set_memory_pressure_settings(pressure)

    settings = WebKit.Settings(
        enable_page_cache=False,
        enable_offline_web_application_cache=False,
        enable_dns_prefetching=False,
        enable_webgl=False,
        enable_webaudio=False,
        enable_webrtc=False,
        enable_media=False,
        enable_mediasource=False,
        enable_media_stream=False,
        enable_encrypted_media=False,
        enable_site_specific_quirks=False,
        enable_2d_canvas_acceleration=False,
    )

    if software_webkit and hasattr(settings, "set_hardware_acceleration_policy"):
        settings.set_hardware_acceleration_policy(WebKit.HardwareAccelerationPolicy.NEVER)

    manager = WebKit.UserContentManager()
    manager.register_script_message_handler("niriBridge", None)
    web = WebKit.WebView(
        web_context=context,
        network_session=session,
        user_content_manager=manager,
        settings=settings,
    )
    signals = (
        (manager, manager.connect("script-message-received::niriBridge", message_handler)),
        (web, web.connect("decide-policy", policy_handler)),
        (web, web.connect("web-process-terminated", recover_handler)),
    )
    return web, context, session, manager, signals


class MainWindow(Adw.ApplicationWindow):
    _sleep_ticket = None
    _sleep_timeout = 0
    _session = None

    def __init__(self, app):
        super().__init__(application=app, title="Niri Auto Tool")
        self.set_default_size(1220, 800)
        self.cfg = app.config or load_config()
        self._software_webkit = app.software_webkit
        self.ready = self.closing = self.testing = self.connecting = self.hibernated = False
        self._window_active = True
        self.active_view = "chat"
        self._show_drop_on_ready = False
        self._last_state = None
        self.logs = deque(maxlen=500)
        self.channel = ""
        self.probe = 0
        self.pending = 0
        self.timer = 0
        self._idle_hibernate = 0
        self.poll = 0
        self.runs = {}
        self.download = {"running": False}
        self.drive = GDriveDownloadWorker(lambda e, v: GLib.idle_add(self.drive_event, e, v))
        self.workers = {}
        for key, kind in (("chat", AutoChatWorker), ("click", AutoClickWorker)):
            self.workers[key] = kind(
                on_log=lambda text: GLib.idle_add(self.log, text),
                on_event=lambda event, value, k=key: GLib.idle_add(self.event, k, event, value),
                on_stopped=lambda: GLib.idle_add(self.publish),
            )
        self.backend = detect_click_backend()
        self.ipc = None
        try:
            self.ipc = IPCServer(self._dispatch)
            self.ipc.start()
        except OSError as exc:
            self.log(str(exc), True)

        css = Gtk.CssProvider()
        css.load_from_path(str(UI / "style.css"))
        Gtk.StyleContext.add_provider_for_display(self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.add_css_class("niri")
        self.web = self._web_context = self._network_session = self._user_content_manager = None
        self._web_signals = ()
        self.studio = Studio(self)
        self.drop = LocalDropController(self)
        self.media = MediaStudioController(self)
        self.ocr = ScreenOcrController(self)
        self.vault = ClipboardVaultController(self)
        self.niri_hub = NiriHubController(self)
        self.jobs = Jobs(self)
        self.workflow = Workflow(self)
        self._apply_policy()
        self._mount_webview()
        self.connect("notify::is-active", self._on_active_changed)
        self.connect("close-request", self.close_request)
        self.poll = GLib.timeout_add_seconds(self._poll_seconds(), self.refresh)

    def _resolve_thumb(self, uri: str) -> bytes | Path | None:
        name = uri.split("?", 1)[0].removeprefix("niri-thumb://")
        if name.startswith("ocr/"):
            return self.ocr.resolve_thumb_path(name.removeprefix("ocr/"))
        name = name.removesuffix("/")
        if name.startswith("drop/"):
            return self.drop.resolve_thumb_bytes(name)
        return self.studio.resolve_thumb_path(name)

    def _mount_webview(self):
        self.web, self._web_context, self._network_session, self._user_content_manager, self._web_signals = (
            build_low_memory_webview(self.message, self.policy, self.recover, self._resolve_thumb,
                                     software_webkit=self._software_webkit)
        )
        self.appearance()
        self.set_content(self.web)
        self.studio.attach_view(self.web)
        self.web.load_uri(INDEX)

    def _ensure_tick(self):
        if not self.timer and not self.hibernated and not self.closing:
            self.timer = GLib.timeout_add(250, self.tick)

    def _cancel_idle_hibernate(self):
        if getattr(self, "_idle_hibernate", 0):
            GLib.source_remove(self._idle_hibernate)
            self._idle_hibernate = 0

    def _poll_seconds(self):
        return 15 if self.cfg.performance_profile == "eco" else 6

    def _sleep_seconds(self):
        return {"eco": 60, "performance": 420}.get(self.cfg.performance_profile, IDLE_HIBERNATE_SECONDS)

    def _apply_policy(self):
        from core.resources import budget
        profile = self.cfg.performance_profile
        budget.configure(profile, self.cfg.heavy_workers)
        self.drop.server.set_thumbnail_limit({"eco": 16, "balanced": 48, "performance": 96}[profile])
        if self.poll:
            GLib.source_remove(self.poll)
            self.poll = GLib.timeout_add_seconds(self._poll_seconds(), self.refresh)
        if self._idle_hibernate:
            self._cancel_idle_hibernate()
            self._idle_hibernate = GLib.timeout_add_seconds(self._sleep_seconds(), self._hibernate_if_idle)

    def _on_active_changed(self, *_args):
        if self.closing:
            return
        active = bool(self.is_active())
        self._window_active = active
        self.emit("active", active)
        if active:
            self._cancel_sleep_request()
            self._cancel_idle_hibernate()
            if self.hibernated:
                self.wake_ui()
            if not self.poll:
                self.poll = GLib.timeout_add_seconds(self._poll_seconds(), self.refresh)
        elif self.cfg.background and not self.hibernated and not getattr(self, "_idle_hibernate", 0):
            self._idle_hibernate = GLib.timeout_add_seconds(self._sleep_seconds(), self._hibernate_if_idle)

    def _hibernate_if_idle(self):
        self._idle_hibernate = 0
        if not (self.closing or self.hibernated or self.is_active()) and self.cfg.background:
            self.hibernate_ui()
        return False

    def _cancel_sleep_request(self):
        self._sleep_ticket = None
        if self._sleep_timeout:
            GLib.source_remove(self._sleep_timeout)
            self._sleep_timeout = 0

    def _retry_sleep(self):
        self._sleep_timeout = 0
        self._sleep_ticket = None
        if not self.closing and self.cfg.background and not self.is_active():
            self._cancel_idle_hibernate()
            self._idle_hibernate = GLib.timeout_add_seconds(self._sleep_seconds(), self._hibernate_if_idle)
        return False

    def hibernate_ui(self):
        self._cancel_idle_hibernate()
        if self.hibernated or self.closing or self._sleep_ticket:
            return
        if not self.ready or self._session is not None or self.studio.operation == "load":
            self._retry_sleep()
            return
        # Keep the live view until it has acknowledged all transient edits.
        self._sleep_ticket = uuid4().hex
        self._sleep_timeout = GLib.timeout_add_seconds(5, self._retry_sleep)
        self.emit("suspend", self._sleep_ticket)

    def _suspended(self, data):
        if not self._sleep_ticket or data.get("ticket") != self._sleep_ticket:
            return
        self._cancel_sleep_request()
        session = data.get("session")
        if (not isinstance(session, dict) or not isinstance(session.get("current"), str)
                or self.studio.operation == "load"):
            self._retry_sleep()
            return
        self._session = session
        self._last_state = None
        self.studio.close_preview()
        if self.connecting == "poll":
            self.probe += 1
            self.connecting = False
        if getattr(self, "active_view", "") == "niri":
            self.niri_hub.watch(False)
        self.hibernated = True
        self.ready = False
        for attr in ("timer", "poll"):
            source = getattr(self, attr, 0)
            if source:
                GLib.source_remove(source)
                setattr(self, attr, 0)
        for obj, handler_id in self._web_signals:
            try:
                obj.disconnect(handler_id)
            except Exception:
                pass
        self._web_signals = ()
        web = self.web
        self.web = None
        self.set_content(None)
        if web is not None:
            web.terminate_web_process()
        self._web_context = None
        self._network_session = None
        self._user_content_manager = None

    def wake_ui(self):
        self._cancel_sleep_request()
        self._cancel_idle_hibernate()
        if self.closing:
            return
        if not self.hibernated and self.web is not None:
            return
        self._last_state = None
        self.hibernated = False
        self._mount_webview()
        if not self.poll:
            self.poll = GLib.timeout_add_seconds(self._poll_seconds(), self.refresh)
        if self.busy():
            self._ensure_tick()

    def tr(self, vi: str, en: str) -> str:
        return en if self.cfg.lang == "en" else vi

    def recover(self, view, reason):
        if not self.closing and not self.hibernated and view is self.web:
            self._cancel_sleep_request()
            self.ready = False
            view.load_uri(INDEX)

    def policy(self, view, decision, kind):
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            if decision.get_navigation_action().get_request().get_uri() != INDEX:
                decision.ignore()
                return True
        return False

    def appearance(self):
        if self.cfg.glass:
            self.add_css_class("glass")
        else:
            self.remove_css_class("glass")
        if self.web is None:
            return
        idx = self.cfg.theme if 0 <= self.cfg.theme < len(THEME_BG) else 0
        color = Gdk.RGBA()
        color.parse("transparent" if self.cfg.glass else THEME_BG[idx])
        self.web.set_background_color(color)

    def emit(self, name, payload):
        if (getattr(self, "ready", False) and not getattr(self, "closing", False)
                and not getattr(self, "hibernated", False) and getattr(self, "web", None) is not None):
            self.web.evaluate_javascript(script(name, payload), -1, None, None, None, None, None)

    def log(self, text, error=False):
        if getattr(self, "closing", False):
            return False
        item = [datetime.now().strftime("%H:%M:%S"), text, error]
        self.logs.append(item)
        self.emit("log", item)
        if error:
            self.emit("notice", text)
        return False

    def form(self):
        data = form_state(self.cfg)
        for rule in data["chat"]["rules"]:
            rule["preview"] = preview("\n".join(rule["messages"]))
        self.emit("form", data)

    def message(self, manager, value):
        if self.web is not None and self.web.get_uri() == INDEX:
            GLib.idle_add(self._deliver_message, manager, value.to_string())

    def _deliver_message(self, manager, raw):
        if manager is self._user_content_manager and not self.closing and not self.hibernated:
            self.handle(raw)
        return False

    def handle(self, raw):
        if self.closing:
            return False
        data = {}
        try:
            data = raw if isinstance(raw, dict) else json.loads(raw)
            action = data["action"]
            if action.startswith("flow_"):
                self.workflow.handle(data)
                return False
            if action.startswith("jobs_"):
                self.jobs.handle(data)
                return False
            if action == "restored":
                self._session = None
                return False
            if action == "suspended":
                self._suspended(data)
                return False
            if action in ("ready", "init"):
                self.studio.close_preview()
                session = self._session
                self.active_view = session["current"] if session else "chat"
                self._last_state = None
                self.ready = True
                self.emit("active", bool(self.is_active()))
                self.studio.send("directory", str(self.studio.directory))
                payload = self.studio.restore_payload()
                if not session:
                    # A fresh view after a crash has no undo references.
                    obsolete = self.studio.sources.keys() - {page["id"] for page in payload}
                    if obsolete:
                        self.studio.handle({"action": "pdf_release", "ids": obsolete})
                    if payload:
                        self.studio.send("append", payload)
                self.form()
                self.emit("history", list(self.logs))
                if getattr(getattr(self, "jobs", None), "pending", False):
                    self.jobs.handle({"action": "jobs_list"})
                self.drop.push_state(show=self._show_drop_on_ready)
                self.media.push_state()
                self.ocr.push_state()
                if self.active_view == "ocr":
                    self.ocr.refresh_languages()
                self.vault.reset_view()
                self.vault.push_state()
                self.niri_hub.push_state()
                if self.active_view == "niri":
                    self.niri_hub.watch(True)
                    self.niri_hub.refresh_async()
                if session:
                    self.emit("restore", dict(session=session, pages=payload, showDrop=self._show_drop_on_ready))
                if self.studio.operation:
                    self.studio.send("start", self.studio.operation)
                elif session and self.studio.result:
                    self.studio.send("complete", self.studio.result)
                self._show_drop_on_ready = False
                if not session:  # restore navigates, which already triggers refresh
                    self.refresh()
                if self.busy():
                    self._ensure_tick()
            elif action == "view":
                self.active_view = data["view"]
                if self.active_view == "workflow":
                    self.workflow.push()
                if self.active_view == "vault":
                    self.vault.push_state()
                self.niri_hub.watch(self.active_view == "niri")
                if self.active_view == "niri":
                    self.niri_hub.refresh_async()
                elif self.active_view == "ocr":
                    self.ocr.refresh_languages()
                self.refresh()
            elif action.startswith("pdf_"):
                self.studio.handle(data)
                return False
            elif action.startswith("drop_"):
                self.drop.handle(data)
                return False
            elif action.startswith("media_"):
                self.media.handle(data)
                return False
            elif action.startswith("ocr_"):
                self.ocr.handle(data)
                return False
            elif action.startswith("vault_"):
                self.vault.handle(data)
                return False
            elif action.startswith("niri_"):
                self.niri_hub.handle(data)
                return False
            elif action in ("drive", "cancel", "identify", "open", "paste"):
                self.drive_action(data)
            elif action == "chat_plan":
                self.chat_plan_action(data)
            elif action == "rule":
                self.change_rule(data["op"], data.get("id"))
            elif action == "reroll_preview":
                rid = data.get("id")
                rule = next((r for r in self.cfg.chat.rules if r.id == rid), None)
                if rule is not None:
                    lines = [line.strip() for line in rule.messages if line.strip()]
                    if rule.random_order and len(lines) > 1:
                        import random
                        sample = random.choice(lines)
                    else:
                        sample = "\n".join(lines)
                    self.emit("preview", [rid, preview(sample)])
                return False
            elif action == "edit":
                edit(self.cfg, data["section"], data["key"], data["value"], data.get("id"))
                if data["section"] == "app" and data["key"] in ("performance_profile", "heavy_workers"):
                    self._apply_policy()
                if data["section"] == "media":
                    self.media.push_state()
                elif data["section"] == "ocr":
                    self.ocr.push_state()
                elif data["section"] == "vault":
                    self.vault.apply_settings()
                if data["key"] == "background" and not self.cfg.background:
                    self._cancel_idle_hibernate()
                    self._cancel_sleep_request()
                if data["key"] == "messages":
                    self.emit("preview", [data.get("id"), preview(data["value"])])
                if data["key"] in ("glass", "theme"):
                    self.appearance()
                if data["section"] == "app" and data["key"] == "lang":
                    self.drop.set_lang(self.cfg.lang)
                if data["key"] == "cdp_port":
                    self.channel = ""
                if data["section"] == "chat" and data["key"] in ("stop_guard_enabled", "stop_keywords"):
                    self.runs.get("chat", {}).pop("guard_stop", None)
                if data["section"] == "chat" and data["key"] == "target_channel_lock":
                    self.runs.get("chat", {}).pop("channel_locked", None)
                if self.pending:
                    GLib.source_remove(self.pending)
                self.pending = GLib.timeout_add(400, self.save)
            elif action == "preset":
                self.preset(data["op"], data["name"])
            elif action == "toggle":
                if data["key"] == "chat" and not self.workers["chat"].is_running:
                    self.toggle("chat", data)
                else:
                    self.toggle(data["key"])
            elif action == "pause_chat":
                worker = self.workers["chat"]
                if worker.is_running:
                    paused = worker.toggle_pause()
                    self._set_chat_paused(self.runs["chat"], paused, time.monotonic())
            elif action in ("restart", "check", "test"):
                self.connect_cdp(action, data.get("id"))
            elif action == "backend":
                self.backend = detect_click_backend()
            elif action == "list_niri_windows":
                self.scan_niri_windows()
                return False
            elif action == "clear":
                self.logs.clear()
                self.emit("history", [])
            elif action == "copy":
                self.get_clipboard().set(data["text"])
                self.emit("notice", self.tr("Đã sao chép", "Copied"))
            elif action == "setup":
                path = UI.parent / "scripts/setup-autoclick.sh"
                self.get_clipboard().set("bash " + shlex.quote(str(path)))
                self.emit("notice", self.tr("Đã sao chép lệnh cài đặt", "Setup command copied"))
            elif action == "test_notify":
                send_desktop_notification(
                    self.tr("Niri Auto Tool · Thử thông báo", "Niri Auto Tool · Test Alert"),
                    self.tr(
                        "Thông báo màn hình đã sẵn sàng khi Auto Chat tự dừng.",
                        "Desktop alerts are ready when Auto Chat stops.",
                    ),
                    urgent=True,
                    timeout_ms=5000,
                    app=self.get_application(),
                    notification_id="test",
                )
                self.emit("notice", self.tr("Đã gửi thông báo thử", "Test notification sent"))
            elif action == "close":
                self.close()
            elif action == "quit":
                self.shutdown()
                self.get_application().quit()
            self.publish()
        except Exception as exc:
            if isinstance(data, dict) and data.get("action") in ("chat_plan", "toggle"):
                self.emit("notice", str(exc))
            self.log(str(exc), True)
            self.publish()
        return False

    def chat_plan_action(self, data):
        if self.workers["chat"].is_running:
            return
        cfg = self.cfg.chat
        op = data["op"]
        if op == "preview":
            snapshot = deepcopy(cfg)
            snapshot.start_at, snapshot.stop_at = data["start"], data["end"]
            self.emit("chat_timeline", chat_plan.simulate(snapshot, self.cfg.lang))
            return
        if op == "export":
            self.emit("chat_json", chat_plan.encode_rules(cfg.rules))
            return
        rules = cfg.rules
        if op == "import":
            try:
                rows = chat_plan.decode_rules(data["raw"])
            except (ValueError, RecursionError) as exc:
                raise ValueError(self.tr("JSON không hợp lệ", "Invalid JSON") + f" · {exc}") from exc
            if len(rows) + len(rules) > 200:
                raise ValueError(self.tr("Tối đa 200 kịch bản", "Maximum 200 rules"))
            for row in rows:
                row.enabled = False
            rules.extend(rows)
        elif op == "forget":
            cfg.templates.pop(data["name"], None)
        else:
            rule = next(r for r in rules if r.id == data["id"])
            if op == "move":
                index = data["index"]
                if type(index) is not int or not 0 <= index < len(rules):
                    return
                rules.remove(rule)
                rules.insert(index, rule)
            elif op == "save":
                name = data["name"].strip()
                if not name or len(name) > 80 or name in cfg.templates or not rule.lines():
                    raise ValueError(self.tr("Cần tên mẫu mới và nội dung.", "Enter a unique name and message."))
                cfg.templates[name] = rule.messages.copy()
            elif op == "insert":
                rules.append(ChatRule(name=data["name"], messages=cfg.templates[data["name"]].copy(), enabled=False))
        save_config(self.cfg)
        if op == "move":
            self.emit("rule_order", [r.id for r in rules])
        else:
            self.form()

    def scan_niri_windows(self):
        def deliver(windows):
            if not self.closing:
                self.emit("niri_windows", windows)
            return False

        def work():
            windows = list_niri_windows()
            if not self.closing:
                GLib.idle_add(deliver, windows)

        threading.Thread(target=work, daemon=True).start()

    def change_rule(self, op, rid):
        if self.workers["chat"].is_running:
            raise ValueError(self.tr("Dừng Auto Chat trước khi thay đổi kịch bản.",
                                     "Stop Auto Chat before editing rules."))
        rules = self.cfg.chat.rules
        if op == "add":
            name = self.tr(f"Tin nhắn {len(rules)+1}", f"Message {len(rules)+1}")
            rules.append(ChatRule(name=name, messages=[""]))
        else:
            rule = next(r for r in rules if r.id == rid)
            if op == "duplicate":
                suffix = self.tr(" · Bản sao", " · Copy")
                rules.append(replace(rule, id=uuid4().hex, name=rule.name + suffix,
                                     messages=rule.messages.copy()))
            elif op == "delete" and len(rules) > 1:
                rules.remove(rule)
        save_config(self.cfg)
        self.form()

    def drive_action(self, data):
        action = data["action"]
        if action == "identify":
            valid_ids = {}
            invalid = 0
            for token in GDRIVE_QUEUE_SEPARATOR.split(data["raw"]):
                if not token:
                    continue
                try:
                    valid_ids[extract_gdrive_file_id(token)] = None
                except ValueError:
                    invalid += 1
            self.emit("fileId", dict(count=len(valid_ids), first=next(iter(valid_ids), ""), invalid=invalid))
        elif action == "paste":
            self.get_clipboard().read_text_async(None, self.pasted)
        elif action == "open":
            item = self.cfg.gdrive.recent_downloads[data["index"]]
            path = Path(item["path"])
            if path.suffix.lower() != ".pdf" or not path.is_file():
                raise ValueError(self.tr("Không tìm thấy PDF đã lưu.", "Saved PDF not found."))
            open_saved(path.parent if data["folder"] else path)
        elif action == "cancel":
            self.drive.stop()
            self.download["stage"] = self.tr("Đang hủy…", "Cancelling…")
        elif not self.download["running"]:
            if not self.cfg.gdrive.output_dir.strip():
                raise ValueError(self.tr("Chọn thư mục lưu.", "Select an output folder."))
            self.drive.start(data["raw"], deepcopy(self.cfg.gdrive), data["filename"],
                             page_range=str(data.get("page_range", "")))
            self.download = dict(running=True, stage=self.tr("Mở liên kết…", "Opening link…"))

    def pasted(self, clipboard, result):
        if self.closing or self.hibernated:
            return
        try:
            self.emit("paste", clipboard.read_text_finish(result) or "")
        except GLib.Error as exc:
            self.log(str(exc), True)

    def drive_event(self, event, value):
        if self.closing:
            return False
        saved_text = ""
        if event == "item_complete" or (event == "complete" and "path" in value):
            recent = self.cfg.gdrive.recent_downloads
            recent.insert(0, value)
            del recent[10:]
            save_config(self.cfg)
            self.emit("recent", recent)
            saved_text = self.tr("Đã lưu ", "Saved ") + value["name"]

        if event == "progress":
            self.download.update(value)
        elif event == "stage":
            self.download["stage"] = value
        elif event == "item_complete":
            self.log(saved_text)
        elif event == "item_error":
            self.download["queue_failed"] = self.download.get("queue_failed", 0) + 1
            self.log(value, True)
        else:
            self.download.update(running=False, result=event)
            if event == "complete" and "items" in value:
                name, failed = value["name"], value["failed"]
                self.download["queue_failed"] = failed
                text = self.tr(f"Đã lưu {name} · {failed} lỗi", f"Saved {name} · {failed} failed")
            else:
                text = saved_text or value or self.tr("Đã hủy tải PDF.", "PDF download cancelled.")
            self.download["stage"] = text
            self.log(text, event == "error")
            if event != "cancelled":
                send_desktop_notification(
                    self.tr("Tải Drive", "Drive PDF"),
                    text,
                    urgent=(event == "error"),
                    app=self.get_application(),
                    notification_id="drive",
                )
        self.publish()
        return False

    def save(self):
        self.pending = 0
        save_config(self.cfg)
        return False

    def busy(self):
        return self.testing or any(w.is_running for w in self.workers.values())

    def preset(self, op, name):
        if self.busy() or self.connecting not in (False, "poll"):
            raise ValueError(self.tr("Hãy chờ tác vụ hoàn tất trước khi đổi hồ sơ.",
                                     "Wait for active tasks to finish before switching presets."))
        old = self.cfg.active_preset
        name = name.strip()
        if op == "rename":
            self.cfg.rename_preset(old, name)
        elif op == "delete":
            self.cfg.delete_preset(old)
        elif op == "duplicate":
            self.cfg.duplicate_preset(old, name)
            self.cfg.active_preset = name
        elif op == "switch" and name in self.cfg.presets:
            self.cfg.active_preset = name
        if op in ("switch", "delete"):
            self.runs.clear()
        save_config(self.cfg)
        self.form()
        if op in ("switch", "delete"):
            self.channel = ""
            self.refresh()

    def refresh(self):
        if getattr(self, "closing", False) or getattr(self, "hibernated", False):
            return False
        if not getattr(self, "_window_active", True) and not (
            self.workers["chat"].is_running or self.connecting or self.testing
        ):
            return True
        if self.active_view == "click":
            self.backend = detect_click_backend()
            self.publish()
        if self.active_view != "chat" and not (self.workers["chat"].is_running or self.connecting or self.testing):
            return True
        if self.connecting in (False, "poll") and not self.testing:
            self.connect_cdp("poll")
        return True

    def connect_cdp(self, action, rid=None):
        if self.connecting not in (False, "poll") or self.testing:
            return
        host, port = self.cfg.chat.cdp_host, self.cfg.chat.cdp_port
        if action == "poll":
            if self.connecting or (getattr(self, "_probe_endpoint", None) == (host, port)
                                   and time.monotonic() < self._probe_due):
                return
        cfg = deepcopy(self.cfg.chat) if action == "test" else None
        if action == "test" and self.workers["chat"].is_running:
            raise ValueError(self.tr("Dừng Auto Chat trước khi gửi thử.", "Stop Auto Chat before sending a test."))
        if action == "restart" and self.workers["chat"].is_running:
            raise ValueError(self.tr("Dừng Auto Chat trước khi khởi động lại Vesktop.",
                                     "Stop Auto Chat before restarting Vesktop."))
        self.probe += 1
        probe = self.probe
        self.connecting = False
        if action == "test":
            self.testing = True
        else:
            self.connecting = action
        if action != "poll":
            self._ensure_tick()

        def work():
            try:
                if action == "test":
                    rule = next(r for r in cfg.rules if r.id == rid)
                    title = send_rule_test(rule, host, port)
                elif action == "restart":
                    title = restart_vesktop_with_cdp(port).title
                else:
                    title = discover_vesktop_target(host, port, timeout=1).title
                GLib.idle_add(done, title, None)
            except Exception as exc:
                GLib.idle_add(done, "", str(exc))

        def done(title, error):
            if probe != self.probe or self.closing:
                return
            self.testing = self.connecting = False
            if (host, port) == (self.cfg.chat.cdp_host, self.cfg.chat.cdp_port):
                if getattr(self, "_probe_endpoint", None) != (host, port):
                    self._probe_failures = 0
                self._probe_endpoint = host, port
                self._probe_failures = min(4, self._probe_failures + 1) if error else 0
                delay = min(60, 6 * 2 ** self._probe_failures)
                self._probe_due = time.monotonic() + delay

                self.channel = title
                if action != "poll":
                    label = self.tr("Đã gửi thử", "Test sent") if action == "test" else self.tr("Đã kết nối", "Connected")
                    self.log(error or f"{label} · {title}", bool(error))
                    if not error:
                        self.emit("notice", label)
            self.publish()

        threading.Thread(target=work, daemon=True).start()

    def toggle(self, key, plan=None):
        worker = self.workers[key]
        if key == "click":
            self.runs.get("click", {}).pop("window_paused", None)
        if worker.is_running:
            worker.stop()
            if key == "chat":
                self.runs.get("chat", {}).pop("channel_locked", None)
                self.publish()
            return
        if key == "chat" and self.testing:
            raise ValueError(self.tr("Đang gửi thử tin nhắn.", "Test message is still sending."))
        if key == "chat" and self.connecting == "restart":
            raise ValueError(self.tr("Vesktop đang khởi động lại.", "Vesktop is restarting."))
        cfg = deepcopy(getattr(self.cfg, key))
        save_config(self.cfg)
        if key == "chat" and plan:
            cfg.start_at, cfg.stop_at = plan.get("start", 0), plan.get("end", 0)
            chat_plan.validate(cfg, self.cfg.lang)
        worker.start(cfg)
        now = time.monotonic()
        self.runs[key] = dict(start=now, since=now, delay=getattr(cfg, "start_delay_sec", 0),
                              duration=cfg.max_duration_min * 60, limit=getattr(cfg, "max_clicks", 0),
                              error=False)
        if key == "chat":
            self.runs[key]["scheduled"] = cfg.start_at
            self.runs[key]["start"] += max(0, cfg.start_at - time.time())
        self._ensure_tick()
        self.publish()

    def _set_chat_paused(self, run, paused, now):
        if paused:
            run.setdefault("paused_at", now)
        elif (paused_at := run.pop("paused_at", None)) is not None:
            run["paused_total"] = run.get("paused_total", 0) + now - paused_at
            if "sampled" in run:
                run["sampled"] += now - max(paused_at, run["sampled"])

    def event(self, key, event, value):
        if self.closing:
            return False
        run = self.runs.setdefault(
            key, dict(start=time.monotonic(), since=time.monotonic(), delay=0, duration=0, limit=0, error=False)
        )
        title = "Auto Chat" if key == "chat" else "Auto Click"
        desktop_body = None
        urgent = False
        if event == "rules":
            run.update(rules=value["rules"], sampled=time.monotonic())
        elif key == "chat" and event == "paused":
            # A queued worker event can arrive after another toggle in the UI.
            paused = getattr(self.workers["chat"], "is_paused", None)
            if not isinstance(paused, bool) or paused is value:
                self._set_chat_paused(run, value, time.monotonic())
        elif key == "click" and event == "window_paused":
            run["window_paused"] = bool(value)
        elif event == "interval":
            run.update(since=time.monotonic(), delay=value)
        elif event == "channel":
            self.channel = value
            run["error"] = False
            run.pop("channel_locked", None)
        elif event == "channel_locked":
            run["channel_locked"] = value
            run["error"] = False
        elif event == "guard_stop":
            run["guard_stop"] = value
            run["error"] = False
            self.emit("unread", True)
            title = self.tr("Auto Chat · Đã tự dừng an toàn", "Auto Chat · Safety Stop")
            kw = value.get("keyword", "")
            ch = value.get("channel", "")
            snip = value.get("snippet", "")
            header = self.tr(
                f'Phát hiện "{kw}"' + (f' tại {ch}' if ch else ''),
                f'Detected "{kw}"' + (f' in {ch}' if ch else ''),
            )
            desktop_body = f"{header}\n{snip}" if snip else header
            notice = self.tr(
                f'Đã tự dừng Auto Chat vì phát hiện "{kw}".',
                f'Auto Chat stopped: detected "{kw}".',
            )
            self.emit("notice", notice)
            urgent = True
        elif event in ("failure", "error"):
            run["errors"] = run.get("errors", 0) + 1
            run["error"] = True
            self.emit("unread", True)
            if event == "error":
                desktop_body = str(value or self.tr("Đã dừng do lỗi.", "Stopped due to an error."))
                urgent = True
            elif value == 3:
                desktop_body = self.tr(
                    "Gửi thất bại 3 lần liên tiếp. Đang thử lại.",
                    "Failed 3 times in a row. Retrying.",
                )
                urgent = True
        elif event == "complete":
            desktop_body = (
                self.tr("Đã đạt giới hạn", "Limit reached")
                if value == "count"
                else self.tr("Đã hết thời gian", "Timer finished")
            )
        if desktop_body:
            send_desktop_notification(
                title, desktop_body, urgent=urgent, app=self.get_application(), notification_id=key
            )
        self.publish()
        return False

    def tick(self):
        if self.hibernated or self.closing:
            self.timer = 0
            return False
        active = self.busy()
        if active or getattr(self, "was_busy", False):
            self.publish()
        if not active:
            self.timer = 0
            return False
        return True

    def publish(self):
        if getattr(self, "closing", False):
            return False
        self.was_busy = self.busy()
        if not (
            getattr(self, "ready", False)
            and not getattr(self, "closing", False)
            and not getattr(self, "hibernated", False)
            and getattr(self, "web", None) is not None
        ):
            return False
        state = status(self.workers["chat"], self.workers["click"], self.drop)
        state.update(channel=self.channel, backend=asdict(self.backend), ipc=bool(self.ipc),
                     testing=self.testing, connecting=False if self.connecting == "poll" else self.connecting, busy=self.was_busy)
        now = time.monotonic()
        for key, run in self.runs.items():
            elapsed = now - run["start"]
            if key == "chat":
                if state[key]["paused"]:
                    self._set_chat_paused(run, True, now)
                elif not state[key]["running"]:
                    self._set_chat_paused(run, False, now)
                paused_at = run.get("paused_at", now)
                elapsed = max(0, elapsed - run.get("paused_total", 0) - (now - paused_at))
            wait = now - run["since"]
            left = max(0, run["delay"] - wait)
            duration = run["duration"]
            fraction = progress(elapsed, duration) if duration else progress(state[key]["count"], run["limit"])
            state[key].update(error=run["error"], remaining=round(left, 1),
                              timer=clock(duration - elapsed if duration else elapsed),
                              progress=progress(wait, run["delay"]) if left else fraction)
        state["click"]["window_paused"] = bool(
            state["click"]["running"] and self.runs.get("click", {}).get("window_paused")
        )
        chat = state["chat"]
        run = self.runs.get("chat", {})
        if not chat["running"]:
            run.pop("channel_locked", None)
        if "channel_locked" in run:
            chat["channel_locked"] = run["channel_locked"]
        if "guard_stop" in run:
            chat["guard_stop"] = run["guard_stop"]
        countdown_elapsed = max(0, run.get("paused_at", now) - run.get("sampled", now))
        chat["rules"] = [dict(r, next_in_sec=max(0, r["next_in_sec"] - countdown_elapsed))
                         for r in run.get("rules", [])]
        chat["errors"] = run.get("errors", 0)
        chat["waiting"] = max(0, run.get("scheduled", 0) - time.time()) if chat["running"] else 0
        pending = [r for r in chat["rules"] if not r["done"] and not r.get("queued")]
        if chat["waiting"]:
            chat.update(remaining=chat["waiting"], upcoming=self.tr("Bắt đầu sau", "Starts in"), progress=0)
        if pending and chat["running"]:
            upcoming = min(pending, key=lambda r: r["next_in_sec"])
            left = upcoming["next_in_sec"]
            chat.update(remaining=left, upcoming=upcoming["name"],
                        progress=progress(upcoming["delay"] - left, upcoming["delay"]))
        state["gdrive"] = self.download
        if self.ready and not self.closing and not self.hibernated and self.web is not None:
            payload = script("state", state)
            if payload != self._last_state:
                self.web.evaluate_javascript(payload, -1, None, None, None, None, None)
                self._last_state = payload
        return False

    def _dispatch(self, command: str, args=None) -> dict:
        result = Future()

        def execute():
            if not result.set_running_or_notify_cancel():
                return False
            try:
                if self.closing or self.ipc is None:
                    raise RuntimeError("Window closed")
                if command == "toggle-chat":
                    self.toggle("chat")
                elif command == "toggle-click":
                    self.toggle("click")
                elif command == "toggle-drop":
                    self.drop.handle({"action": "drop_toggle"})
                elif command == "ocr-snip":
                    self.ocr.handle({"action": "ocr_snip"})
                elif command == "share-drop":
                    if not isinstance(args, list) or not args or not all(
                        isinstance(path, str) and Path(path).is_absolute() for path in args
                    ):
                        raise ValueError("share-drop requires absolute file paths")
                    self.drop.share_paths(args, switch_tab=True)
                    self._show_drop_on_ready = not self.ready
                    self.wake_ui()
                    self.present()
                elif command == "stop-all":
                    self.workers["chat"].stop()
                    self.workers["click"].stop()
                    self.drive.stop()
                result.set_result(status(self.workers["chat"], self.workers["click"], self.drop))
            except Exception as exc:
                result.set_exception(exc)
            return False

        GLib.idle_add(execute)
        try:
            return result.result(timeout=2)
        except TimeoutError:
            result.cancel()
            raise

    def shutdown(self):
        self._cancel_sleep_request()
        self._session = None
        self._cancel_idle_hibernate()
        if self.closing:
            return
        self.closing = True
        if self.ipc:
            self.ipc.stop()
            self.ipc = None
        if hasattr(self, "jobs"):
            self.jobs.close()
        if hasattr(self, "workflow"):
            self.workflow.close()
        self.studio.cleanup()
        self.media.cleanup()
        self.ocr.cleanup()
        self.vault.cleanup()
        self.niri_hub.cleanup()
        self.drive.stop()
        self.drop.stop()
        for source in (self.timer, self.poll, self.pending):
            if source:
                GLib.source_remove(source)
        self.timer = self.poll = self.pending = 0
        for worker in self.workers.values():
            worker.stop()
        for obj, handler_id in self._web_signals:
            try:
                obj.disconnect(handler_id)
            except Exception:
                pass
        self._web_signals = ()
        if self.web is not None:
            self.set_content(None)
            self.web.terminate_web_process()
            self.web = None
        self._web_context = self._network_session = self._user_content_manager = None
        self.save()

    def close_request(self, _window):
        if self.cfg.background and (
            self.studio.operation or self.media.operation or self.drive.is_running
            or self.drop.is_running or self.ocr.is_running
            or getattr(getattr(self, "workflow", None), "is_running", False)
            or self.vault.watcher.is_running or self.busy()
        ):
            save_config(self.cfg)
            self.set_visible(False)
            self.hibernate_ui()
            return True
        self.shutdown()
        return False


class NiriAutoToolApp(Adw.Application):
    def __init__(self, *, software_webkit=False, config=None) -> None:
        self.config = config
        self.software_webkit = software_webkit
        super().__init__(application_id="dev.local.NiriAutoTool")
        self.win: MainWindow | None = None

    def do_activate(self) -> None:
        if self.win is None:
            self.win = MainWindow(self)
        else:
            self.win.wake_ui()
        self.win.present()
