"""Native GTK4 + Libadwaita GUI for Niri Auto Tool (Vesktop Auto Chat + Focused Auto Click)."""

from __future__ import annotations

import datetime
import shutil
import subprocess
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from core.autoclick import AutoClickWorker, detect_click_backend  # noqa: E402
from core.config import AppConfig, ChatConfig, ClickConfig, load_config, save_config  # noqa: E402
from core.vesktop_cdp import (  # noqa: E402
    AutoChatWorker,
    discover_vesktop_target,
    send_vesktop_message,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SETUP_AUTOCLICK_SCRIPT = PROJECT_ROOT / "scripts" / "setup-autoclick.sh"


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title="Niri Auto Tool")
        self.set_default_size(620, 740)

        self.cfg: AppConfig = load_config()
        self.chat_worker = AutoChatWorker(
            on_log=lambda m: GLib.idle_add(self._append_log, m),
            on_status=lambda s, c: GLib.idle_add(self._update_chat_status, s, c),
            on_stopped=lambda: GLib.idle_add(self._on_chat_stopped),
        )
        self.click_worker = AutoClickWorker(
            on_log=lambda m: GLib.idle_add(self._append_log, m),
            on_status=lambda s, c: GLib.idle_add(self._update_click_status, s, c),
            on_stopped=lambda: GLib.idle_add(self._on_click_stopped),
        )

        self._build_ui()
        self.connect("close-request", self._on_close_request)
        self._refresh_click_backend_ui()

    def _build_ui(self) -> None:
        toolbar_view = Adw.ToolbarView()
        self.set_content(toolbar_view)

        header = Adw.HeaderBar()
        toolbar_view.add_top_bar(header)

        self.stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher()
        switcher.set_stack(self.stack)
        switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)

        # Tab 1: Auto Chat (Vesktop CDP)
        chat_page = self._build_chat_tab()
        self.stack.add_titled_with_icon(
            chat_page, "chat", "Auto Chat (Vesktop)", "mail-send-symbolic"
        )

        # Tab 2: Auto Click (Focused)
        click_page = self._build_click_tab()
        self.stack.add_titled_with_icon(
            click_page, "click", "Auto Click (Focus)", "input-mouse-symbolic"
        )

        # Main vertical container: ViewStack + Compact Activity Log
        outer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.stack.set_vexpand(True)
        outer_box.append(self.stack)

        outer_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        outer_box.append(self._build_log_panel())

        toolbar_view.set_content(outer_box)

    # ------------------------------------------------------------------
    # Tab 1: Auto Chat (Vesktop CDP)
    # ------------------------------------------------------------------
    def _build_chat_tab(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        # Group 1: Vesktop CDP Connection
        conn_group = Adw.PreferencesGroup(
            title="Kết nối Vesktop (Chạy ngầm không cần focus)",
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
        check_btn.add_css_class("suggested-action")
        check_btn.connect("clicked", self._on_check_cdp)
        btn_box.append(check_btn)

        self.cdp_status_row.add_suffix(btn_box)
        conn_group.add(self.cdp_status_row)

        # Group 2: Messages & Schedule
        msg_group = Adw.PreferencesGroup(
            title="Nội dung & Chu kỳ gửi",
            description="Mỗi dòng là 1 câu chat (hỗ trợ đầy đủ tiếng Việt có dấu).",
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

        # Group 3: Controls
        ctrl_group = Adw.PreferencesGroup()
        page.add(ctrl_group)

        self.chat_live_row = Adw.ActionRow(
            title="Trạng thái Auto Chat",
            subtitle="Đã dừng | Đã gửi: 0 tin",
        )
        ctrl_group.add(self.chat_live_row)

        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        actions_box.set_halign(Gtk.Align.CENTER)
        actions_box.set_margin_top(10)

        self.chat_test_btn = Gtk.Button(label="Gửi thử 1 tin")
        self.chat_test_btn.add_css_class("pill")
        self.chat_test_btn.connect("clicked", self._on_send_test_chat)
        actions_box.append(self.chat_test_btn)

        self.chat_toggle_btn = Gtk.Button(label="Bắt đầu Auto Chat")
        self.chat_toggle_btn.add_css_class("pill")
        self.chat_toggle_btn.add_css_class("suggested-action")
        self.chat_toggle_btn.connect("clicked", self._on_toggle_chat)
        actions_box.append(self.chat_toggle_btn)

        ctrl_group.add(actions_box)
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

        # Group 3: Controls
        ctrl_group = Adw.PreferencesGroup()
        page.add(ctrl_group)

        self.click_live_row = Adw.ActionRow(
            title="Trạng thái Auto Click",
            subtitle="Đã dừng | Tổng số click: 0",
        )
        ctrl_group.add(self.click_live_row)

        btn_wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_wrap.set_halign(Gtk.Align.CENTER)
        btn_wrap.set_margin_top(10)

        self.click_toggle_btn = Gtk.Button(label="Bắt đầu Auto Click")
        self.click_toggle_btn.add_css_class("pill")
        self.click_toggle_btn.add_css_class("suggested-action")
        self.click_toggle_btn.connect("clicked", self._on_toggle_click)
        btn_wrap.append(self.click_toggle_btn)

        ctrl_group.add(btn_wrap)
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
        scrolled.set_child(self.log_view)
        box.append(scrolled)
        return box

    def _append_log(self, msg: str) -> bool:
        now = datetime.datetime.now().strftime("%H:%M:%S")
        buf = self.log_view.get_buffer()
        end_iter = buf.get_end_iter()
        buf.insert(end_iter, f"[{now}] {msg}\n")
        mark = buf.create_mark(None, buf.get_end_iter(), False)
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
            cdp_host="127.0.0.1",
            cdp_port=int(self.cdp_port_row.get_value()),
            messages=lines,
            interval_sec=float(self.chat_interval_row.get_value()),
            jitter_sec=float(self.chat_jitter_row.get_value()),
            random_order=bool(self.chat_random_row.get_active()),
            max_count=int(self.chat_max_row.get_value()),
        )

    def _read_click_config(self) -> ClickConfig:
        btn_map = {0: "left", 1: "right", 2: "middle"}
        return ClickConfig(
            button=btn_map.get(self.click_btn_row.get_selected(), "left"),
            interval_ms=int(self.click_interval_row.get_value()),
            jitter_ms=int(self.click_jitter_row.get_value()),
            start_delay_sec=int(self.click_delay_row.get_value()),
            max_clicks=int(self.click_max_row.get_value()),
        )

    def _persist_current_config(self) -> None:
        self.cfg = AppConfig(chat=self._read_chat_config(), click=self._read_click_config())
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
            self._append_log("Không tìm thấy Vesktop (flatpak hoặc binary) trên hệ thống.")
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
            self._append_log(f"Lỗi mở Vesktop: {exc}")

    def _on_check_cdp(self, _btn: Gtk.Button) -> None:
        port = int(self.cdp_port_row.get_value())
        self.cdp_status_row.set_subtitle(f"Đang kiểm tra cổng {port}...")

        def _worker() -> None:
            try:
                target = discover_vesktop_target(port=port)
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
                GLib.idle_add(self._append_log, f"[CDP] {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_send_test_chat(self, _btn: Gtk.Button) -> None:
        cfg = self._read_chat_config()
        self._persist_current_config()
        if not cfg.messages:
            self._append_log("[AutoChat] Hãy nhập ít nhất 1 dòng tin nhắn để gửi thử.")
            return
        sample = cfg.messages[0]
        self.chat_test_btn.set_sensitive(False)

        def _worker() -> None:
            try:
                channel = send_vesktop_message(sample, host=cfg.cdp_host, port=cfg.cdp_port)
                GLib.idle_add(self._append_log, f"[Gửi thử] Thành công -> ({channel}): {sample}")
            except Exception as exc:
                GLib.idle_add(self._append_log, f"[Gửi thử] Lỗi: {exc}")
            finally:
                GLib.idle_add(self.chat_test_btn.set_sensitive, True)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_toggle_chat(self, _btn: Gtk.Button) -> None:
        if self.chat_worker.is_running:
            self.chat_worker.stop()
            self.chat_toggle_btn.set_sensitive(False)
            self._append_log("[AutoChat] Đang dừng...")
            return

        cfg = self._read_chat_config()
        self._persist_current_config()
        try:
            self.chat_worker.start(cfg)
        except Exception as exc:
            self._append_log(f"[AutoChat] Không thể bắt đầu: {exc}")
            return

        self.chat_toggle_btn.set_label("Dừng Auto Chat")
        self.chat_toggle_btn.remove_css_class("suggested-action")
        self.chat_toggle_btn.add_css_class("destructive-action")

    def _update_chat_status(self, state: str, count: int) -> bool:
        self.chat_live_row.set_subtitle(f"{state} | Đã gửi: {count} tin")
        return False

    def _on_chat_stopped(self) -> bool:
        self.chat_toggle_btn.set_sensitive(True)
        self.chat_toggle_btn.set_label("Bắt đầu Auto Chat")
        self.chat_toggle_btn.remove_css_class("destructive-action")
        self.chat_toggle_btn.add_css_class("suggested-action")
        return False

    # ------------------------------------------------------------------
    # Auto Click Handlers
    # ------------------------------------------------------------------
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

    def _on_toggle_click(self, _btn: Gtk.Button) -> None:
        if self.click_worker.is_running:
            self.click_worker.stop()
            self.click_toggle_btn.set_sensitive(False)
            self._append_log("[AutoClick] Đang dừng...")
            return

        cfg = self._read_click_config()
        self._persist_current_config()
        try:
            self.click_worker.start(cfg)
        except Exception as exc:
            self._append_log(f"[AutoClick] Không thể bắt đầu: {exc}")
            self._refresh_click_backend_ui()
            return

        self.click_toggle_btn.set_label("Dừng Auto Click")
        self.click_toggle_btn.remove_css_class("suggested-action")
        self.click_toggle_btn.add_css_class("destructive-action")

    def _update_click_status(self, state: str, count: int) -> bool:
        self.click_live_row.set_subtitle(f"{state} | Tổng số click: {count}")
        return False

    def _on_click_stopped(self) -> bool:
        self.click_toggle_btn.set_sensitive(True)
        self.click_toggle_btn.set_label("Bắt đầu Auto Click")
        self.click_toggle_btn.remove_css_class("destructive-action")
        self.click_toggle_btn.add_css_class("suggested-action")
        return False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _on_close_request(self, _win: Gtk.Window) -> bool:
        self._persist_current_config()
        self.chat_worker.stop()
        self.click_worker.stop()
        return False


class NiriAutoToolApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id="dev.local.NiriAutoTool")
        self.win: MainWindow | None = None

    def do_activate(self) -> None:
        if self.win is None:
            self.win = MainWindow(self)
        self.win.present()
