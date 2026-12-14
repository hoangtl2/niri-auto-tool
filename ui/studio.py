"""Native PDF Studio file selection, drop handling and worker lifecycle."""

import re
import subprocess
import threading
from contextlib import closing
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from core.config import AppConfig, save_config
from core.gdrive_pdf import open_saved, sanitize_pdf_filename
from core.pdf_studio import (
    IMAGE_TYPES, PageItem, PdfStudioWorker, _blank_image, _validate_pdf_password, render_page_preview,
)
from .bridge import studio_pages
from .notify import send_desktop_notification


class Studio:
    def __init__(self, window):
        self.window = window
        cfg = getattr(window, "cfg", None)
        output_dir = cfg.studio.output_dir if isinstance(cfg, AppConfig) else ""
        self.directory = Path(output_dir) if output_dir.strip() else Path.home() / "Downloads"
        self._unlock_source = None
        self.sources = {}
        self._thumbs = None
        self._dialogs = Gio.Cancellable()
        self._preview_seq = 0
        self._preview_thread = self._pending_preview = None
        self._preview_lock = threading.Lock()
        self._render_lock = threading.Lock()
        self._layout_synced = False
        self.layout = []
        self.result = None
        self.operation = None
        self.worker = PdfStudioWorker(lambda event, data: GLib.idle_add(self.event, event, data))
        if getattr(window, "web", None) is not None:
            self.attach_view(window.web)

    def attach_view(self, view):
        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        target.connect("drop", self.drop)
        view.add_controller(target)

    def resolve_thumb_path(self, name: str) -> Path | None:
        if not self._thumbs:
            return None
        if name == "preview.jpg":
            path = Path(self._thumbs.name) / name
            return path if path.is_file() and not path.is_symlink() else None
        if not re.fullmatch(r"[0-9a-f]{32}\.jpg", name):
            return None
        item = self.sources.get(name[:-4])
        path = Path(self._thumbs.name) / name
        return path if item and item.thumb_path == str(path) and path.is_file() else None

    def preview(self, page_id, token):
        if self.window.closing:
            return
        source = self.sources.get(page_id)
        if source is None or type(token) is not int:
            return
        if self._thumbs is None:
            self._thumbs = TemporaryDirectory(prefix="niri-auto-thumbs-")
        target = Path(self._thumbs.name) / "preview.jpg"
        with self._preview_lock:
            self._preview_seq += 1
            seq = self._preview_seq

        def deliver(event, payload):
            if seq == self._preview_seq and not self.window.closing:
                self.send(event, dict(id=page_id, token=token, **payload))
            return False

        def render():
            with self._render_lock:
                if seq != self._preview_seq or self.window.closing or not target.parent.is_dir():
                    return
                try:
                    # Keep staging under the owned directory so shutdown can remove
                    # temporary files even while Poppler is rendering.
                    with TemporaryDirectory(dir=target.parent) as tmp:
                        jpeg = render_page_preview(source, Path(tmp) / "preview.jpg")
                        with self._preview_lock:
                            if seq != self._preview_seq or self.window.closing:
                                return
                            jpeg.replace(target)
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                    if not self.window.closing:
                        GLib.idle_add(deliver, "preview_error", {})
                    return
                if not self.window.closing:
                    GLib.idle_add(deliver, "preview", {"url": f"niri-thumb://preview.jpg?v={seq}"})

        def render_and_prune():
            render()
            if seq != self._preview_seq and not self.sources and not self.window.closing:
                GLib.idle_add(self._prune_thumbs)

        # The active decode can finish. Keep only the newest pending request
        # while the user is paging quickly through the lightbox.
        with self._preview_lock:
            self._pending_preview = render_and_prune
            if self._preview_thread is None:
                self._preview_thread = threading.Thread(target=self._render_previews,
                                                        name="studio-preview", daemon=False)
                self._preview_thread.start()

    def _render_previews(self):
        try:
            while True:
                with self._preview_lock:
                    render, self._pending_preview = self._pending_preview, None
                    if render is None:
                        self._preview_thread = None
                        return
                render()
        finally:
            with self._preview_lock:
                if self._preview_thread is threading.current_thread():
                    self._preview_thread = None

    def close_preview(self):
        with self._preview_lock:
            self._pending_preview = None
            self._preview_seq += 1
            if self._thumbs:
                (Path(self._thumbs.name) / "preview.jpg").unlink(missing_ok=True)

    def _prune_thumbs(self):
        if self._thumbs is None:
            return False
        if not self.sources:
            self.close_preview()
        # A load writes thumbnails before its sources are registered.
        if self.operation == "load":
            return False
        keep = {item.thumb_path for item in self.sources.values()}
        for path in Path(self._thumbs.name).glob("*.jpg"):
            if (path.name != "preview.jpg" and str(path) not in keep
                    and (path.is_symlink() or path.is_file())):
                path.unlink(missing_ok=True)
        if not self.sources and self._render_lock.acquire(blocking=False):
            try:
                self._thumbs.cleanup()
                self._thumbs = None
            finally:
                self._render_lock.release()
        return False

    def _tr(self, vi: str, en: str) -> str:
        translate = getattr(self.window, "tr", None)
        label = translate(vi, en) if callable(translate) else None
        return label if isinstance(label, str) else vi

    def cleanup(self):
        self._dialogs.cancel()
        self.worker.cancel()
        self.close_preview()
        thumbs = self._thumbs
        if thumbs is None:
            return
        writers = [t for t in (self.worker.thread, self._preview_thread) if t and t.is_alive()]
        if writers:
            self._thumbs = None

            def finish():
                for thread in writers:
                    thread.join()
                thumbs.cleanup()

            threading.Thread(target=finish, name="studio-cleanup", daemon=False).start()
            return
        acquired = self._render_lock.acquire(timeout=1.5)
        try:
            try:
                thumbs.cleanup()
            except OSError:
                pass
            if self._thumbs is thumbs:
                self._thumbs = None
        finally:
            if acquired:
                self._render_lock.release()

    @staticmethod
    def page_payload(page):
        return dict(id=page.id, kind=page.kind, source_page=page.source_page,
                    rotation=page.rotation, label=page.label, thumb_data_url=page.thumb_data_url,
                    fingerprint=page.fingerprint, blank_hint=page.blank_hint or page.kind == "blank")

    def restore_payload(self):
        if self.layout or self._layout_synced:
            return [
                dict(self.page_payload(self.sources[entry["id"]]),
                     rotation=entry["rotation"],
                     selected=bool(entry.get("selected")))
                for entry in self.layout if entry["id"] in self.sources
            ]
        return [self.page_payload(p) for p in self.sources.values()]

    def send(self, event, data=None):
        self.window.emit("studio", [event, data])

    def drop(self, _target, files, _x, _y):
        paths = [f.get_path() for f in files.get_files()]
        if self.window.active_view == "workflow":
            self.window.workflow.add(paths)
            return True
        if self.window.active_view == "drop":
            self.window.drop.share_dropped_paths(paths, switch_tab=False)
        elif self.window.active_view == "media":
            self.window.media.add_paths(paths)
        elif self.window.active_view == "ocr":
            self.window.ocr.add_paths(paths)
        else:
            self.load(paths)
        return True

    def load(self, paths):
        if not paths or any(not p or not Path(p).is_absolute() for p in paths):
            self.send("error", "Chỉ hỗ trợ tệp cục bộ.")
            return
        self.send("show")
        self.start("load", paths)

    def start(self, operation, *args, **kwargs):
        if self.operation:
            self.window.emit("notice", "PDF Studio đang xử lý.")
            return
        if operation == "load":
            if self._thumbs is None:
                self._thumbs = TemporaryDirectory(prefix="niri-auto-thumbs-")
            self.worker.start(operation, *args, thumb_dir=Path(self._thumbs.name))
        else:
            self.worker.start(operation, *args, **kwargs)
        self.operation = operation
        self.send("start", operation)

    def pick(self, folder):
        dialog = Gtk.FileDialog(
            title=self._tr("Chọn thư mục lưu", "Choose output folder")
            if folder
            else self._tr("Thêm PDF hoặc ảnh", "Add PDFs or images")
        )
        if folder:
            dialog.set_initial_folder(Gio.File.new_for_path(str(self.directory)))
            dialog.select_folder(self.window, self._dialogs, self.picked, True)
        else:
            filters = Gio.ListStore.new(Gtk.FileFilter)
            allowed = Gtk.FileFilter()
            allowed.set_name("PDF · PNG · JPG · WebP · BMP · TIFF")
            for suffix in IMAGE_TYPES | {".pdf"}:
                allowed.add_suffix(suffix[1:])
            filters.append(allowed)
            dialog.set_filters(filters)
            dialog.open_multiple(self.window, self._dialogs, self.picked, False)

    def _persist_directory(self):
        cfg = getattr(self.window, "cfg", None)
        if isinstance(cfg, AppConfig):
            cfg.studio.output_dir = str(self.directory)
            save_config(cfg)

    def pick_unlock(self):
        dialog = Gtk.FileDialog(title=self._tr("Chọn PDF để gỡ mật khẩu", "Choose a PDF to unlock"))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        allowed = Gtk.FileFilter()
        allowed.set_name("PDF")
        allowed.add_suffix("pdf")
        filters.append(allowed)
        dialog.set_filters(filters)
        dialog.open(self.window, self._dialogs, self.picked_unlock)

    def picked_unlock(self, dialog, result):
        if self.window.closing:
            return
        try:
            path = dialog.open_finish(result).get_path()
            if not path:
                raise ValueError("Chỉ hỗ trợ tệp cục bộ.")
            self._unlock_source = Path(path)
            self.send("unlock_source", {"path": path, "name": self._unlock_source.name})
        except GLib.Error as exc:
            if (not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    and not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)):
                self.send("error", exc.message)
        except ValueError as exc:
            self.send("error", str(exc))

    def picked(self, dialog, result, folder):
        if self.window.closing:
            return
        try:
            if folder:
                path = dialog.select_folder_finish(result).get_path()
                if path:
                    self.directory = Path(path)
                    self.send("directory", path)
                    self._persist_directory()
            else:
                self.load([f.get_path() for f in dialog.open_multiple_finish(result)])
        except GLib.Error as exc:
            if (not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    and not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)):
                self.send("error", exc.message)
        except OSError as exc:
            self.send("error", str(exc))

    def add_blank(self):
        if self.operation:
            return
        if self._thumbs is None:
            self._thumbs = TemporaryDirectory(prefix="niri-auto-thumbs-")
        label = self._tr("Trang trắng", "Blank page")
        page_id = uuid4().hex
        thumb = Path(self._thumbs.name) / f"{page_id}.jpg"
        with closing(_blank_image(0, (128, 180))) as image:
            image.save(thumb, "JPEG")
        item = PageItem(page_id, "blank", "", 1, 0, label,
                        thumb_data_url=f"niri-thumb://{thumb.name}", thumb_path=str(thumb))
        self.sources[item.id] = item
        self.layout.append(dict(id=item.id, rotation=item.rotation, selected=False))
        self.send("append", [self.page_payload(item)])

    def handle(self, data):
        action = data["action"]
        try:
            if action == "pdf_preview":
                self.preview(data["id"], data["token"])
            elif action == "pdf_preview_close":
                self.close_preview()
            elif action == "pdf_pick_files":
                self.pick(False)
            elif action == "pdf_add_blank":
                self.add_blank()
            elif action == "pdf_pick_output_dir":
                self.pick(True)
            elif action == "pdf_pick_unlock":
                self.pick_unlock()
            elif action == "pdf_unlock":
                selected = data.get("path") or self._unlock_source
                if not selected:
                    raise ValueError("Chọn tệp PDF để gỡ mật khẩu.")
                source = Path(selected).expanduser()
                if not source.is_absolute() or source.suffix.lower() != ".pdf" or not source.is_file():
                    raise ValueError("Chọn tệp PDF cục bộ hợp lệ.")
                directory = Path(data["directory"]).expanduser()
                if not directory.is_absolute() or (directory.exists() and not directory.is_dir()):
                    raise ValueError("Chọn đường dẫn thư mục tuyệt đối hợp lệ.")
                password = _validate_pdf_password(str(data.get("password", "")), required=True)
                self.directory = directory
                self._persist_directory()
                self.start("unlock", str(source), str(directory), password)
            elif action == "pdf_add_paths":
                self.load(data["paths"])
            elif action == "pdf_sync":
                synced = []
                for entry in data.get("pages", []):
                    pid = entry.get("id")
                    rotation = entry.get("rotation", 0)
                    if pid in self.sources and type(rotation) is int and rotation in (0, 90, 180, 270):
                        synced.append(dict(id=pid, rotation=rotation, selected=bool(entry.get("selected"))))
                self._layout_synced = True
                self.layout = synced
                if hasattr(self.window, "jobs"):
                    self.window.jobs.changed()
            elif action == "pdf_release":
                released = set(data["ids"])
                for key in released:
                    if self.operation == "load":
                        path = self.resolve_thumb_path(f"{key}.jpg")
                        if path:
                            path.unlink(missing_ok=True)
                    self.sources.pop(key, None)
                self.layout = [e for e in self.layout if e["id"] not in released]
                self._prune_thumbs()
                if not self.sources:
                    self.layout.clear()
            elif action == "pdf_open_path" and self.result:
                path = Path(self.result.get("path") or self.result["dir"])
                open_saved(path.parent if data.get("parent") and self.result.get("path") else path)
            elif action == "pdf_send_to_drop":
                result = self.result or {}
                paths = [result["path"]] if result.get("path") else result.get("paths", [])
                if paths and all(Path(path).is_file() for path in paths):
                    self.window.drop.share_paths(paths, switch_tab=True)
                else:
                    raise ValueError(self.window.tr("Chưa có tệp PDF để gửi.", "No exported PDF to share."))
            elif action in ("pdf_export_pdf", "pdf_export_images"):
                if action == "pdf_export_pdf":
                    raw_nup = data.get("nup", 1)
                    if type(raw_nup) not in (int, str):
                        raise ValueError("Bố cục trang PDF không hợp lệ.")
                    nup = int(raw_nup)
                    if nup not in (1, 2, 4):
                        raise ValueError("Bố cục trang PDF không hợp lệ.")
                pages = studio_pages(self.sources, data["order"])
                scan_filter = str(data.get("scan_filter", "none"))
                directory = Path(data["directory"]).expanduser()
                if not directory.is_absolute():
                    raise ValueError("Chọn đường dẫn thư mục tuyệt đối.")
                self.directory = directory
                self._persist_directory()
                if action == "pdf_export_pdf":
                    name = sanitize_pdf_filename(data["filename"] or "merged-document.pdf")
                    self.start("pdf", pages, str(directory / name), data["fit"], data["compress"],
                               split_every=data.get("split_every", 0), page_numbers=bool(data.get("page_numbers", False)),
                               watermark=str(data.get("watermark", "")), scan_filter=scan_filter,
                               user_password=str(data.get("password", "")), nup=nup,
                               ocr_lang=data.get("ocr_lang", ""))
                else:
                    self.start("images", pages, str(directory), data["format"], data["dpi"],
                               scan_filter=scan_filter)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.send("error", str(exc))

    def event(self, event, value):
        if self.window.closing:
            return False
        operation = self.operation
        if event == "cancelled":
            self.operation = None
            self._prune_thumbs()
            self.send("error", self._tr("Đã hủy.", "Cancelled."))
            return False
        if event in ("complete", "error"):
            self.operation = None
        if event == "complete" and operation == "load":
            self.sources.update((item.id, item) for item in value)
            self.layout.extend(dict(id=item.id, rotation=item.rotation, selected=False) for item in value)
            self._prune_thumbs()
            if hasattr(self.window, "jobs"):
                self.window.jobs.changed()
            self.send("append", [self.page_payload(item) for item in value])
            return False
        if event == "complete":
            self.result = value
            text = value.get("path") or value["dir"]
            send_desktop_notification(
                "PDF Studio · Xuất thành công",
                text,
                app=self.window.get_application(),
                notification_id="studio",
            )
            self.window.log(f"[PDF Studio] {text}")
        elif event == "error":
            if operation == "load":
                self._prune_thumbs()
            self.window.log(f"[PDF Studio] {value}", True)
        self.send(event, value)
        return False
