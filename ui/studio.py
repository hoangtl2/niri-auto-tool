"""Native PDF Studio file selection, drop handling and worker lifecycle."""

import gc
from dataclasses import asdict
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk

from core.gdrive_pdf import open_saved, sanitize_pdf_filename
from core.pdf_studio import IMAGE_TYPES, PdfStudioWorker
from .bridge import studio_pages
from .notify import send_desktop_notification


class Studio:
    def __init__(self, window):
        self.window = window
        self.directory = Path.home() / "Downloads"
        self.sources = {}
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

    def restore_payload(self):
        if self.layout:
            return [
                dict(asdict(self.sources[entry["id"]]),
                     rotation=entry["rotation"],
                     selected=bool(entry.get("selected")))
                for entry in self.layout if entry["id"] in self.sources
            ]
        return [asdict(p) for p in self.sources.values()]

    def send(self, event, data=None):
        self.window.emit("studio", [event, data])

    def drop(self, _target, files, _x, _y):
        self.load([f.get_path() for f in files.get_files()])
        return True

    def load(self, paths):
        if not paths or any(not p or not Path(p).is_absolute() for p in paths):
            self.send("error", "Chỉ hỗ trợ tệp cục bộ.")
            return
        self.send("show")
        self.start("load", paths)

    def start(self, operation, *args):
        if self.operation:
            self.window.emit("notice", "PDF Studio đang xử lý.")
            return
        self.worker.start(operation, *args)
        self.operation = operation
        self.send("start", operation)

    def pick(self, folder):
        dialog = Gtk.FileDialog(title="Chọn thư mục lưu" if folder else "Thêm PDF hoặc ảnh")
        if folder:
            dialog.set_initial_folder(Gio.File.new_for_path(str(self.directory)))
            dialog.select_folder(self.window, None, self.picked, True)
        else:
            filters = Gio.ListStore.new(Gtk.FileFilter)
            allowed = Gtk.FileFilter()
            allowed.set_name("PDF · PNG · JPG · WebP · BMP")
            for suffix in IMAGE_TYPES | {".pdf"}:
                allowed.add_suffix(suffix[1:])
            filters.append(allowed)
            dialog.set_filters(filters)
            dialog.open_multiple(self.window, None, self.picked, False)

    def picked(self, dialog, result, folder):
        try:
            if folder:
                path = dialog.select_folder_finish(result).get_path()
                if path:
                    self.directory = Path(path)
                    self.send("directory", path)
            else:
                self.load([f.get_path() for f in dialog.open_multiple_finish(result)])
        except GLib.Error as exc:
            if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self.send("error", exc.message)

    def handle(self, data):
        action = data["action"]
        try:
            if action == "pdf_pick_files":
                self.pick(False)
            elif action == "pdf_pick_output_dir":
                self.pick(True)
            elif action == "pdf_add_paths":
                self.load(data["paths"])
            elif action == "pdf_sync":
                synced = []
                for entry in data.get("pages", []):
                    pid = entry.get("id")
                    rotation = entry.get("rotation", 0)
                    if pid in self.sources and type(rotation) is int and rotation in (0, 90, 180, 270):
                        synced.append(dict(id=pid, rotation=rotation, selected=bool(entry.get("selected"))))
                self.layout = synced
            elif action == "pdf_release":
                released = set(data["ids"])
                for key in released:
                    self.sources.pop(key, None)
                self.layout = [e for e in self.layout if e["id"] not in released]
                if not self.sources:
                    self.layout.clear()
                    gc.collect()
            elif action == "pdf_open_path" and self.result:
                path = Path(self.result.get("path") or self.result["dir"])
                open_saved(path.parent if data.get("parent") else path)
            elif action == "pdf_send_to_drop":
                if self.result and self.result.get("path") and Path(self.result["path"]).is_file():
                    self.window.drop.share_paths([self.result["path"]], switch_tab=True)
                else:
                    raise ValueError(self.window.tr("Chưa có tệp PDF để gửi.", "No exported PDF to share."))
            elif action in ("pdf_export_pdf", "pdf_export_images"):
                pages = studio_pages(self.sources, data["order"])
                directory = Path(data["directory"]).expanduser()
                if not directory.is_absolute():
                    raise ValueError("Chọn đường dẫn thư mục tuyệt đối.")
                self.directory = directory
                if action == "pdf_export_pdf":
                    name = sanitize_pdf_filename(data["filename"] or "merged-document.pdf")
                    self.start("pdf", pages, str(directory / name), data["fit"], data["compress"])
                else:
                    self.start("images", pages, str(directory), data["format"], data["dpi"])
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.send("error", str(exc))

    def event(self, event, value):
        if self.window.closing:
            return
        operation = self.operation
        if event in ("complete", "error"):
            self.operation = None
        if event == "complete" and operation == "load":
            self.sources.update((item.id, item) for item in value)
            self.layout.extend(dict(id=item.id, rotation=item.rotation, selected=False) for item in value)
            self.send("append", [asdict(item) for item in value])
            return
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
            self.window.log(f"[PDF Studio] {value}", True)
        self.send(event, value)
