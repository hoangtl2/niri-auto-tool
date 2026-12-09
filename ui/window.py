"""Native GTK4 + Libadwaita GUI for Niri Auto Tool (Vesktop Auto Chat + Focused Auto Click)."""

from __future__ import annotations

import datetime
import shutil
import subprocess
import threading
from pathlib import Path
from concurrent.futures import Future, TimeoutError

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .hero import Hero
from .telemetry import preview
from core.ipc import IPCServer, status
from core.autoclick import AutoClickWorker, detect_click_backend  # noqa: E402
from core.config import AppConfig, ChatConfig, ClickConfig, Preset, load_config, save_config  # noqa: E402
from core.vesktop_cdp import (  # noqa: E402
    AutoChatWorker,
    discover_vesktop_target,
    render_message_template,
    send_vesktop_message,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SETUP_AUTOCLICK_SCRIPT = PROJECT_ROOT / "scripts" / "setup-autoclick.sh"


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="Niri Auto Tool")
        self.set_default_size(620, 740)

        self.cfg: AppConfig = load_config()
        self.testing = self.loading = self.closing = False
        self.workers = {}
        self.sessions = {"chat": 0, "click": 0}
        for key, worker_type in (("chat", AutoChatWorker), ("click", AutoClickWorker)):
            self.workers[key] = worker_type(
                on_log=lambda msg: GLib.idle_add(self._append_log, msg),
                on_event=lambda event, value, k=key: GLib.idle_add(self._event, k, event, value),
                on_stopped=lambda k=key: GLib.idle_add(self._event, k, "stopped", self.sessions[k]),
            )
        self.chat_worker = self.workers["chat"]
        self.click_worker = self.workers["click"]
        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self._refresh_click_backend_ui()

        self.ipc = None
        try:
            self.ipc = IPCServer(self._dispatch)
            self.ipc.start()
        except OSError as exc:
            self._append_log(f"[IPC] {exc}")
            self._unread()

    def _dispatch(self, command: str) -> dict:
        result = Future()

        def execute():
            if not result.set_running_or_notify_cancel():
                return False
            try:
                if self.ipc is None:
                    raise RuntimeError("Window closed")
                if command == "toggle-chat":
                    self._on_toggle_chat(None)
                elif command == "toggle-click":
                    self._on_toggle_click(None)
                elif command == "stop-all":
                    self.chat_worker.stop()
                    self.click_worker.stop()
                result.set_result(status(self.chat_worker, self.click_worker))
            except Exception as exc:
                result.set_exception(exc)
            return False

        GLib.idle_add(execute)
        try:
            return result.result(timeout=2)
        except TimeoutError:
            result.cancel()
            raise

    def _build_ui(self):
        provider = Gtk.CssProvider()
        provider.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        toolbar = Adw.ToolbarView()
        self.set_content(toolbar)
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)
        self.stack = Adw.ViewStack(vexpand=True)
        header.set_title_widget(Adw.ViewSwitcher(stack=self.stack))
        self.drawer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_UP)
        self.drawer.set_child(self._build_log_panel())
        self.log_button = Gtk.ToggleButton(icon_name="view-list-symbolic", tooltip_text="Nhật ký (Ctrl+L)")
        self.log_button.connect("toggled", self._toggle_log)
        header.pack_start(self.log_button)
        self._menus(header)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        toolbar.set_content(outer)
        outer.append(self.preset_bar)
        outer.append(self.stack)
        outer.append(self.drawer)
        self.heroes = {
            "chat": Hero(self._on_toggle_chat, self._on_send_test_chat),
            "click": Hero(self._on_toggle_click),
        }
        self.chat_test_btn = self.heroes["chat"].test
        for key, title, icon, page in (
            ("chat", "Auto Chat", "mail-send-symbolic", self._build_chat_tab()),
            ("click", "Auto Click", "input-mouse-symbolic", self._build_click_tab()),
        ):
            tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            tab.append(self.heroes[key])
            page.set_vexpand(True)
            tab.append(page)
            self.stack.add_titled_with_icon(tab, key, title, icon)
        self._refresh_presets()
        self.timer = None

    def _action(self, name, callback, shortcut=None):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: callback())
        self.add_action(action)
        if shortcut:
            self.get_application().set_accels_for_action("win." + name, ["<Control>" + shortcut])
        return action

    def _menus(self, header):
        menu = Gio.Menu()
        background = Gio.SimpleAction.new_stateful("background", None, GLib.Variant("b", self.cfg.background))
        background.connect("change-state", self._background)
        self.add_action(background)
        menu.append("Chạy ngầm khi đóng cửa sổ", "win.background")
        self._action("keys", self._shortcuts)
        menu.append("Phím tắt", "win.keys")
        self._action("quit", self._quit, "q")
        menu.append("Thoát hẳn (Ctrl+Q)", "win.quit")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))
        self._action("chat", lambda: self.stack.set_visible_child_name("chat"), "1")
        self._action("click", lambda: self.stack.set_visible_child_name("click"), "2")
        self._action("logs", lambda: self.log_button.set_active(not self.log_button.get_active()), "l")
        self._action("toggle", self._toggle_current, "Return")

        self.preset_bar = Gtk.Box(spacing=8, css_classes=["presets"])
        self.preset_bar.append(Gtk.Label(label="Preset", css_classes=["heading"]))
        self.selector = Gtk.DropDown(hexpand=True, tooltip_text="Chọn preset")
        self.selector.connect("notify::selected", self._switch)
        self.preset_bar.append(self.selector)
        presets = Gio.Menu()
        self.preset_actions = {}
        for key, title in (("duplicate", "Lưu preset mới / Nhân bản"), ("rename", "Đổi tên"), ("delete", "Xóa")):
            self.preset_actions[key] = self._action(key, lambda k=key, t=title: self._dialog(k, t))
            presets.append(title, "win." + key)
        self.preset_bar.append(Gtk.MenuButton(icon_name="view-more-symbolic", menu_model=presets,
                                             tooltip_text="Quản lý preset"))

    def _background(self, action, value):
        action.set_state(value)
        self.cfg.background = value.get_boolean()
        self._persist_current_config()

    def _toggle_current(self):
        button = self.heroes[self.stack.get_visible_child_name()].button
        if button.get_sensitive():
            button.emit("clicked")

    def _toggle_log(self, button):
        self.drawer.set_reveal_child(button.get_active())
        button.remove_css_class("unread")
        button.set_icon_name("view-list-symbolic")

    def _shortcuts(self):
        dialog = Adw.AlertDialog(heading="Phím tắt", body=(
            "Ctrl+1   Auto Chat\nCtrl+2   Auto Click\nCtrl+Enter   Bắt đầu / Dừng\n"
            "Ctrl+L   Nhật ký\nCtrl+Q   Thoát hẳn"
        ))
        dialog.add_response("close", "Đóng")
        dialog.present(self)

    def _busy(self):
        return any(worker.is_running for worker in self.workers.values())

    def _lock_presets(self):
        available = not self._busy() and not self.testing
        self.preset_bar.set_sensitive(available)
        for key, action in self.preset_actions.items():
            action.set_enabled(available and (key != "delete" or len(self.cfg.presets) > 1))

    def _refresh_presets(self):
        self.loading = True
        names = list(self.cfg.presets)
        self.selector.set_model(Gtk.StringList.new(names))
        self.selector.set_selected(names.index(self.cfg.active_preset))
        self.loading = False
        self._lock_presets()

    def _switch(self, selector, _prop):
        if self.loading or not selector.get_selected_item():
            return
        name = selector.get_selected_item().get_string()
        if name != self.cfg.active_preset:
            self._persist_current_config()
            self.cfg.active_preset = name
            self._load_fields()
            save_config(self.cfg)

    def _load_fields(self):
        chat, click = self.cfg.chat, self.cfg.click
        self.msg_view.get_buffer().set_text("\n".join(chat.messages))
        self.chat_random_row.set_active(chat.random_order)
        self.click_btn_row.set_selected(("left", "right", "middle").index(click.button))
        for row, value in (
            (self.cdp_port_row, chat.cdp_port), (self.chat_interval_row, chat.interval_sec),
            (self.chat_jitter_row, chat.jitter_sec), (self.chat_max_row, chat.max_count),
            (self.chat_duration, chat.max_duration_min), (self.click_duration, click.max_duration_min),
            (self.click_interval_row, click.interval_ms), (self.click_jitter_row, click.jitter_ms),
            (self.click_max_row, click.max_clicks), (self.click_delay_row, click.start_delay_sec),
        ):
            row.set_value(value)
        for hero in self.heroes.values():
            hero.error = False
            hero.state("idle")
        self.heroes["chat"].show_channel("")
        self.cdp_status_row.set_subtitle("Chưa kiểm tra")

    def _dialog(self, key, title):
        source = self.cfg.active_preset
        dialog = Adw.AlertDialog(heading=title, body=source)
        dialog.add_response("cancel", "Hủy")
        deleting = key == "delete"
        dialog.add_response("ok", "Xóa" if deleting else "Lưu")
        dialog.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE if deleting
                                       else Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response("cancel")
        if not deleting:
            entry = Gtk.Entry(placeholder_text="Tên preset mới", max_length=48, activates_default=True)
            dialog.set_extra_child(entry)
            dialog.set_default_response("ok")
            dialog.set_response_enabled("ok", False)

            def validate(widget):
                name = widget.get_text().strip()
                dialog.set_response_enabled("ok", bool(name) and name not in self.cfg.presets)
                dialog.set_body("Tên đã tồn tại" if name in self.cfg.presets else source)

            entry.connect("changed", validate)

        def respond(_dialog, response):
            if response != "ok" or self._busy() or self.testing or source != self.cfg.active_preset:
                return
            self._persist_current_config()
            if deleting:
                self.cfg.delete_preset(source)
                self._load_fields()
            elif key == "rename":
                self.cfg.rename_preset(source, entry.get_text().strip())
            else:
                name = entry.get_text().strip()
                self.cfg.duplicate_preset(source, name)
                self.cfg.active_preset = name
            self._refresh_presets()
            save_config(self.cfg)

        dialog.connect("response", respond)
        dialog.present(self)

    def _editor(self, group):
        chips = Gtk.Box(spacing=6)
        for token in ("{count}", "{time}", "{date}", "{rand:a|b|c}"):
            chip = Gtk.Button(label=token, css_classes=["pill", "token", "monospace", "caption"])
            chip.connect("clicked", self._insert_token)
            chips.append(chip)
        group.add(chips)
        self.preview = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                 css_classes=["dim-label", "preview", "numbers"])
        group.add(self.preview)
        buf = self.msg_view.get_buffer()
        buf.connect("changed", self._preview)
        self._preview(buf)

    def _insert_token(self, button):
        self.msg_view.get_buffer().insert_at_cursor(button.get_label(), -1)
        self.msg_view.grab_focus()

    def _preview(self, buf):
        text = buf.get_text(*buf.get_bounds(), False)
        self.preview.set_label("Xem trước   " + preview(text))

    def _build_chat_tab(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        # Group 1: Vesktop CDP Connection
        conn_group = Adw.PreferencesGroup(
            title="Kết nối Vesktop",
            description="Nếu Vesktop đang mở sẵn, hãy thoát hẳn (Quit) rồi bấm Mở Vesktop (CDP).",
        )
        page.add(conn_group)

        self.cdp_port_row = Adw.SpinRow.new_with_range(1024, 65535, 1)
        self.cdp_port_row.set_title("Cổng CDP")
        self.cdp_port_row.set_subtitle("Mặc định: 9222")
        self.cdp_port_row.set_value(self.cfg.chat.cdp_port)
        conn_group.add(self.cdp_port_row)

        self.cdp_status_row = Adw.ActionRow(
            title="Trạng thái kết nối",
            subtitle="Chưa kiểm tra",
        )
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_valign(Gtk.Align.CENTER)

        launch_btn = Gtk.Button(label="Mở Vesktop (CDP)")
        launch_btn.connect("clicked", self._on_launch_vesktop)
        btn_box.append(launch_btn)

        check_btn = Gtk.Button(label="Kiểm tra")
        check_btn.connect("clicked", self._on_check_cdp)
        btn_box.append(check_btn)

        self.cdp_status_row.add_suffix(btn_box)
        conn_group.add(self.cdp_status_row)

        # Group 2: Messages & Schedule
        msg_group = Adw.PreferencesGroup(
            title="Tin nhắn và lịch gửi",
            description="Mỗi dòng là một tin nhắn.",
        )
        page.add(msg_group)

        text_frame = Gtk.Frame()
        text_frame.set_margin_bottom(10)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_min_content_height(110)
        scrolled.set_max_content_height(160)
        self.msg_view = Gtk.TextView()
        self.msg_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.msg_view.set_top_margin(8)
        self.msg_view.set_bottom_margin(8)
        self.msg_view.set_left_margin(10)
        self.msg_view.set_right_margin(10)
        self.msg_view.get_buffer().set_text("\n".join(self.cfg.chat.messages))
        scrolled.set_child(self.msg_view)
        text_frame.set_child(scrolled)
        msg_group.add(text_frame)
        self._editor(msg_group)

        self.chat_interval_row = Adw.SpinRow.new_with_range(1.0, 3600.0, 1.0)
        self.chat_interval_row.set_digits(1)
        self.chat_interval_row.set_title("Khoảng cách gửi (giây)")
        self.chat_interval_row.set_subtitle("Khuyên dùng: 15 giây trở lên")
        self.chat_interval_row.set_value(self.cfg.chat.interval_sec)
        msg_group.add(self.chat_interval_row)

        self.chat_jitter_row = Adw.SpinRow.new_with_range(0.0, 120.0, 0.5)
        self.chat_jitter_row.set_digits(1)
        self.chat_jitter_row.set_title("Độ lệch ngẫu nhiên ± (giây)")
        self.chat_jitter_row.set_subtitle("Giúp nhịp gửi tự nhiên hơn (vd: 15s ± 2s)")
        self.chat_jitter_row.set_value(self.cfg.chat.jitter_sec)
        msg_group.add(self.chat_jitter_row)

        self.chat_random_row = Adw.SwitchRow(
            title="Chọn câu ngẫu nhiên",
            subtitle="Tắt = gửi lần lượt từ trên xuống dưới",
        )
        self.chat_random_row.set_active(self.cfg.chat.random_order)
        msg_group.add(self.chat_random_row)

        self.chat_max_row = Adw.SpinRow.new_with_range(0, 100000, 1)
        self.chat_max_row.set_title("Giới hạn số tin gửi")
        self.chat_max_row.set_subtitle("0 = gửi liên tục đến khi bấm Dừng")
        self.chat_max_row.set_value(self.cfg.chat.max_count)
        msg_group.add(self.chat_max_row)
        self.chat_duration = Adw.SpinRow.new_with_range(0, 1000000, 1)
        self.chat_duration.set_title("Tự dừng sau (phút, 0 = không giới hạn)")
        self.chat_duration.set_value(self.cfg.chat.max_duration_min)
        msg_group.add(self.chat_duration)

        return page

    # ------------------------------------------------------------------
    # Tab 2: Auto Click (Focused)
    # ------------------------------------------------------------------
    def _build_click_tab(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        # Group 1: Backend status
        backend_group = Adw.PreferencesGroup(
            title="Công cụ Click (Wayland / Niri)",
            description="Auto Click hoạt động tại vị trí con trỏ chuột trên cửa sổ đang focus.",
        )
        page.add(backend_group)

        self.click_backend_row = Adw.ActionRow(
            title="Trạng thái công cụ",
            subtitle="Đang kiểm tra...",
        )
        backend_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        backend_btns.set_valign(Gtk.Align.CENTER)

        self.copy_setup_btn = Gtk.Button(label="Copy lệnh cài")
        self.copy_setup_btn.connect("clicked", self._on_copy_setup_cmd)
        backend_btns.append(self.copy_setup_btn)

        recheck_btn = Gtk.Button(label="Kiểm tra lại")
        recheck_btn.connect("clicked", lambda _b: self._refresh_click_backend_ui())
        backend_btns.append(recheck_btn)

        self.click_backend_row.add_suffix(backend_btns)
        backend_group.add(self.click_backend_row)

        # Group 2: Click settings
        cfg_group = Adw.PreferencesGroup(title="Cấu hình Auto Click")
        page.add(cfg_group)

        btn_model = Gtk.StringList.new(["Chuột trái (Left)", "Chuột phải (Right)", "Chuột giữa (Middle)"])
        self.click_btn_row = Adw.ComboRow(title="Nút chuột")
        self.click_btn_row.set_model(btn_model)
        btn_idx = {"left": 0, "right": 1, "middle": 2}.get(self.cfg.click.button, 0)
        self.click_btn_row.set_selected(btn_idx)
        cfg_group.add(self.click_btn_row)

        self.click_interval_row = Adw.SpinRow.new_with_range(10, 60000, 10)
        self.click_interval_row.set_title("Khoảng cách mỗi click (ms)")
        self.click_interval_row.set_subtitle("100 ms = 10 click/giây")
        self.click_interval_row.set_value(self.cfg.click.interval_ms)
        cfg_group.add(self.click_interval_row)

        self.click_jitter_row = Adw.SpinRow.new_with_range(0, 5000, 5)
        self.click_jitter_row.set_title("Độ lệch ngẫu nhiên ± (ms)")
        self.click_jitter_row.set_value(self.cfg.click.jitter_ms)
        cfg_group.add(self.click_jitter_row)

        self.click_delay_row = Adw.SpinRow.new_with_range(0, 30, 1)
        self.click_delay_row.set_title("Đếm ngược trước khi chạy (giây)")
        self.click_delay_row.set_subtitle("Thời gian để bạn chuyển focus sang cửa sổ cần click")
        self.click_delay_row.set_value(self.cfg.click.start_delay_sec)
        cfg_group.add(self.click_delay_row)

        self.click_max_row = Adw.SpinRow.new_with_range(0, 1000000, 10)
        self.click_max_row.set_title("Số lần click tối đa")
        self.click_max_row.set_subtitle("0 = click liên tục đến khi bấm Dừng")
        self.click_max_row.set_value(self.cfg.click.max_clicks)
        cfg_group.add(self.click_max_row)
        self.click_duration = Adw.SpinRow.new_with_range(0, 1000000, 1)
        self.click_duration.set_title("Tự dừng sau (phút, 0 = không giới hạn)")
        self.click_duration.set_value(self.cfg.click.max_duration_min)
        cfg_group.add(self.click_duration)

        return page

    # ------------------------------------------------------------------
    # Log Panel
    # ------------------------------------------------------------------
    def _build_log_panel(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        lbl = Gtk.Label(label="Nhật ký hoạt động", xalign=0)
        lbl.add_css_class("heading")
        lbl.set_hexpand(True)
        top.append(lbl)

        clear_btn = Gtk.Button(label="Xóa log")
        clear_btn.add_css_class("flat")
        clear_btn.connect("clicked", lambda _b: self.log_view.get_buffer().set_text(""))
        top.append(clear_btn)
        box.append(top)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_min_content_height(115)
        scrolled.set_max_content_height(140)
        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.add_css_class("monospace")
        self.log_view.add_css_class("log")
        scrolled.set_child(self.log_view)
        box.append(scrolled)
        return box

    def _append_log(self, msg: str) -> bool:
        now = datetime.datetime.now().strftime("%H:%M:%S")
        buf = self.log_view.get_buffer()
        end_iter = buf.get_end_iter()
        buf.insert(end_iter, f"[{now}] {msg}\n")
        if buf.get_line_count() > 500:
            buf.delete(buf.get_start_iter(), buf.get_iter_at_line(1)[1])
        mark = buf.get_insert()
        buf.move_mark(mark, buf.get_end_iter())
        self.log_view.scroll_to_mark(mark, 0.0, False, 0.0, 0.0)
        return False

    # ------------------------------------------------------------------
    # Config helpers
    # ------------------------------------------------------------------
    def _read_chat_config(self) -> ChatConfig:
        buf = self.msg_view.get_buffer()
        raw_text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        return ChatConfig(
            cdp_host=self.cfg.chat.cdp_host,
            cdp_port=int(self.cdp_port_row.get_value()),
            messages=lines,
            interval_sec=float(self.chat_interval_row.get_value()),
            jitter_sec=float(self.chat_jitter_row.get_value()),
            random_order=bool(self.chat_random_row.get_active()),
            max_duration_min=int(self.chat_duration.get_value()),
            max_count=int(self.chat_max_row.get_value()),
        )

    def _read_click_config(self) -> ClickConfig:
        btn_map = {0: "left", 1: "right", 2: "middle"}
        return ClickConfig(
            button=btn_map.get(self.click_btn_row.get_selected(), "left"),
            interval_ms=int(self.click_interval_row.get_value()),
            jitter_ms=int(self.click_jitter_row.get_value()),
            start_delay_sec=int(self.click_delay_row.get_value()),
            max_duration_min=int(self.click_duration.get_value()),
            max_clicks=int(self.click_max_row.get_value()),
        )

    def _persist_current_config(self) -> None:
        preset = Preset(self._read_chat_config(), self._read_click_config())
        self.cfg.save_preset(self.cfg.active_preset, preset)
        save_config(self.cfg)

    # ------------------------------------------------------------------
    # Auto Chat Handlers
    # ------------------------------------------------------------------
    def _on_launch_vesktop(self, _btn: Gtk.Button) -> None:
        port = int(self.cdp_port_row.get_value())
        if shutil.which("flatpak"):
            cmd = ["flatpak", "run", "dev.vencord.Vesktop", f"--remote-debugging-port={port}"]
        elif shutil.which("vesktop"):
            cmd = ["vesktop", f"--remote-debugging-port={port}"]
        else:
            self._error("chat", "Không tìm thấy Vesktop (flatpak hoặc binary) trên hệ thống.")
            return

        try:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._append_log(f"Đang khởi chạy Vesktop với cổng CDP {port}...")
            self.cdp_status_row.set_subtitle("Đang khởi chạy Vesktop... Hãy bấm Kiểm tra sau vài giây.")
        except Exception as exc:
            self._error("chat", str(exc))

    def _on_check_cdp(self, _btn: Gtk.Button) -> None:
        port = int(self.cdp_port_row.get_value())
        host = self.cfg.chat.cdp_host
        self.cdp_status_row.set_subtitle(f"Đang kiểm tra cổng {port}...")

        def _worker() -> None:
            try:
                target = discover_vesktop_target(host=host, port=port)
                GLib.idle_add(self._event, "chat", "channel", target.title)
                GLib.idle_add(
                    self.cdp_status_row.set_subtitle,
                    f"Đã kết nối: {target.title}",
                )
                GLib.idle_add(
                    self._append_log,
                    f"[CDP] Kết nối thành công -> {target.title} ({target.url})",
                )
            except Exception as exc:
                GLib.idle_add(self.cdp_status_row.set_subtitle, f"Chưa kết nối ({exc})")
                GLib.idle_add(self._error, "chat", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_send_test_chat(self, _btn: Gtk.Button) -> None:
        cfg = self._read_chat_config()
        self._persist_current_config()
        if not cfg.messages:
            self._error("chat", "Hãy nhập ít nhất 1 dòng tin nhắn để gửi thử.")
            return
        sample = render_message_template(cfg.messages[0], 1)
        self.testing = True
        self._lock_presets()
        self.chat_test_btn.set_sensitive(False)

        def _worker() -> None:
            try:
                channel = send_vesktop_message(sample, host=cfg.cdp_host, port=cfg.cdp_port)
                GLib.idle_add(self._event, "chat", "channel", channel)
                GLib.idle_add(self._append_log, f"[Gửi thử] Thành công -> ({channel}): {sample}")
            except Exception as exc:
                GLib.idle_add(self._error, "chat", str(exc))
            finally:
                GLib.idle_add(self._test_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_click_backend_ui(self) -> None:
        info = detect_click_backend()
        self.click_backend_row.set_subtitle(info.detail)
        self.copy_setup_btn.set_visible(not info.available)

    def _on_copy_setup_cmd(self, _btn: Gtk.Button) -> None:
        cmd = f"bash {SETUP_AUTOCLICK_SCRIPT}"
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(cmd)
        self._append_log(f"Đã copy lệnh cài đặt vào clipboard: {cmd}")

    def _on_toggle_chat(self, button):
        self._toggle("chat", button)

    def _on_toggle_click(self, button):
        self._toggle("click", button)

    def _toggle(self, key, button):
        worker, hero = self.workers[key], self.heroes[key]
        if worker.is_running:
            worker.stop()
            hero.button.set_sensitive(False)
            return
        self._persist_current_config()
        cfg = self.cfg.chat if key == "chat" else self.cfg.click
        self.sessions[key] += 1
        try:
            worker.start(cfg)
        except Exception as exc:
            self._error(key, str(exc))
            if button is None:
                raise
            return
        hero.begin(cfg)
        if self.timer is None:
            self.timer = GLib.timeout_add(100, self._tick)
        self._lock_presets()

    def _tick(self):
        if not self._busy():
            self.timer = None
            return False
        for key, worker in self.workers.items():
            if worker.is_running:
                self.heroes[key].tick(worker.count)
        return True

    def _error(self, key, message):
        hero = self.heroes[key]
        hero.error = True
        hero.state("error")
        self._append_log(f"[{key}] Lỗi: {message}")
        self._unread()

    def _unread(self):
        if not self.drawer.get_reveal_child():
            self.log_button.add_css_class("unread")
            self.log_button.set_icon_name("dialog-warning-symbolic")

    def _event(self, key, event, value):
        if self.closing:
            return
        hero = self.heroes[key]
        if event == "channel":
            hero.show_channel(value)
            hero.error = False
            if not self.workers[key].is_running:
                hero.state("idle")
        elif event == "interval":
            hero.interval(value)
        elif event in ("failure", "error"):
            hero.error = True
            hero.state("error")
            self._unread()
            if event == "failure" and value == 3:
                self._notify(key, "Gửi thất bại 3 lần liên tiếp. Đang thử lại.")
        elif event == "complete":
            reason = "Đã đạt giới hạn" if value == "count" else "Đã hết thời gian"
            self._notify(key, f"{reason} · {self.workers[key].count} {hero.unit}")
        elif event == "stopped":
            if value != self.sessions[key]:
                return
            if self.workers[key].is_running:
                GLib.timeout_add(20, self._event, key, event, value)
                return
            hero.finish(self.workers[key].count)
            self._lock_presets()

    def _notify(self, key, body):
        notification = Gio.Notification.new("Auto Chat" if key == "chat" else "Auto Click")
        notification.set_body(body)
        self.get_application().send_notification(key, notification)

    def _test_done(self):
        self.testing = False
        self.chat_test_btn.set_sensitive(True)
        self._lock_presets()

    def _quit(self):
        self._shutdown()
        self.get_application().quit()

    def _shutdown(self):
        if self.closing:
            return
        self.closing = True
        if self.timer is not None:
            GLib.source_remove(self.timer)
        for worker in self.workers.values():
            worker.stop()
        if self.ipc:
            self.ipc.stop()
            self.ipc = None
        self._persist_current_config()

    def _on_close_request(self, _win):
        if self.cfg.background and self._busy():
            self._persist_current_config()
            self.set_visible(False)
            return True
        self._shutdown()
        return False


class NiriAutoToolApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id="dev.local.NiriAutoTool")
        self.win: MainWindow | None = None

    def do_activate(self) -> None:
        if self.win is None:
            self.win = MainWindow(self)
        self.win.present()
