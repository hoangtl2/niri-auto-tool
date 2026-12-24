"""Native queue, file dialogs and worker events for Image / Media Studio."""

import threading
from concurrent.futures import CancelledError
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from core.config import save_config
from core.gdrive_pdf import open_saved
from core.media_studio import (
    AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, MEDIA_EXTENSIONS, ImageOptions, MediaStudioWorker,
    MediaTranscodeOptions, probe_media_info,
)
from core.pdf_studio import IMAGE_TYPES


class MediaStudioController:
    def __init__(self, window):
        self.window = window
        self.worker = MediaStudioWorker(
            lambda event, value: GLib.idle_add(self.on_worker_event, event, value)
        )
        self.queue = {}
        self.result = None
        self.operation = None
        self.status = "stateIdle"
        self.progress = (0, 0)
        self.error = ""
        self._probing = False
        self._closed = False
        self._probe_stop = threading.Event()
        self._dialogs = Gio.Cancellable()

    @property
    def config(self):
        return self.window.cfg.media

    @property
    def directory(self):
        return Path(self.config.output_dir).expanduser()

    def push_state(self):
        if self._closed or getattr(self.window, "hibernated", False) is True:
            return
        self.window.emit("media", dict(
            queue=[item.copy() for item in self.queue.values()], settings=asdict(self.config),
            operation=self.operation, status=self.status, progress=self.progress,
            result=self.result, error=self.error,
        ))

    def notice(self, key):
        self.window.emit("media_notice", key)

    def add_paths(self, paths):
        existing = {item["path"] for item in self.queue.values()}
        initial_count = len(existing)
        for raw in paths:
            if not raw:
                continue
            path = Path(raw)
            suffix = path.suffix.lower()
            if not path.is_absolute() or suffix not in MEDIA_EXTENSIONS or not path.is_file():
                continue
            if str(path) in existing:
                continue
            existing.add(str(path))
            kind = "image" if suffix in IMAGE_EXTENSIONS else "audio" if suffix in AUDIO_EXTENSIONS else "video"
            item_id = uuid4().hex
            self.queue[item_id] = dict(id=item_id, path=str(path), name=path.name, kind=kind, probing=True)
        if len(existing) > initial_count:
            if hasattr(self.window, "jobs"):
                self.window.jobs.changed()
            self.push_state()
            self._probe_next()
        elif not existing:
            self.notice("mediaNoFiles")

    def _probe_next(self):
        if self._closed or self._probing:
            return
        item = next((item for item in self.queue.values() if item["probing"]), None)
        if item is None:
            return
        self._probing = True
        item_id, path = item["id"], item["path"]

        def probe():
            try:
                info = probe_media_info(path, cancel_event=self._probe_stop)
            except CancelledError:
                return
            except (OSError, RuntimeError, ValueError) as exc:
                info = {"probe_error": str(exc)}
            GLib.idle_add(self._probed, item_id, info)

        threading.Thread(target=probe, name="media-probe", daemon=False).start()

    def _probed(self, item_id, info):
        self._probing = False
        if self._closed:
            return False
        if item_id in self.queue:
            item = self.queue[item_id]
            # Keep the queued path and extension-based mode if probing follows a symlink.
            item.update({key: value for key, value in info.items() if key not in ("path", "name", "kind")})
            item["probing"] = False
            self.push_state()
        self._probe_next()
        return False

    def pick(self, folder):
        title = self.window.tr("Chọn thư mục lưu", "Choose output folder") if folder else self.window.tr(
            "Thêm ảnh, video hoặc âm thanh", "Add images, video or audio"
        )
        dialog = Gtk.FileDialog(title=title)
        if folder:
            if self.directory.is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(str(self.directory)))
            dialog.select_folder(self.window, self._dialogs, self.picked, True)
        else:
            filters = Gio.ListStore.new(Gtk.FileFilter)
            allowed = Gtk.FileFilter()
            allowed.set_name(title)
            for suffix in sorted(MEDIA_EXTENSIONS):
                allowed.add_suffix(suffix[1:])
            filters.append(allowed)
            dialog.set_filters(filters)
            dialog.open_multiple(self.window, self._dialogs, self.picked, False)

    def picked(self, dialog, result, folder):
        if self._closed:
            return
        try:
            if folder:
                path = dialog.select_folder_finish(result).get_path()
                if not path:
                    self.notice("mediaNoLocalFolder")
                    return
                self.config.output_dir = path
                save_config(self.window.cfg)
                self.push_state()
            else:
                self.add_paths([file.get_path() for file in dialog.open_multiple_finish(result)])
        except GLib.Error as exc:
            if (not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    and not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)):
                self.window.log(exc.message, True)
        except OSError as exc:
            self.window.log(str(exc), True)

    def run(self, data):
        if self.operation or self.worker.is_running:
            self.notice("mediaBusy")
            return
        mode = data.get("mode")
        cfg = self.config
        if mode == "images":
            source = [item["path"] for item in self.queue.values() if item["kind"] == "image"]
            if not source:
                self.notice("mediaNoImages")
                return
            options = ImageOptions(cfg.image_format, cfg.image_quality, cfg.max_width,
                                   cfg.max_height, cfg.strip_exif)
        elif mode == "media":
            item = self.queue.get(data.get("id"))
            if item is None or item["kind"] == "image":
                self.notice("mediaNoClip")
                return
            source = item["path"]
            options = MediaTranscodeOptions(
                encoder=data.get("encoder", "cpu"), target_mib=data.get("target_mib", 0),
                preset=cfg.media_preset, crf=cfg.media_crf, max_height=cfg.media_max_height,
                audio_bitrate=cfg.audio_bitrate, start_time=data.get("start", ""),
                end_time=data.get("end", ""), mute=data.get("mute", False),
            )
        else:
            raise ValueError("Invalid media mode")
        try:
            options.validate()
        except ValueError as exc:
            self.error = str(exc)
            self.status = "mediaFailed"
            self.progress = (0, 0)
        else:
            self.worker.start(mode, source, self.directory, options)
            self.operation = mode
            self.status = "mediaWorking"
            self.progress = (0, 0)
            self.error = ""
        self.push_state()

    def on_worker_event(self, event, value):
        if self._closed or event == "stage":
            return False
        if event == "progress":
            self.progress = value
        else:
            self.operation = None
            if event == "complete":
                self.result = value if "items" in value else {**value, "items": [value], "errors": []}
                self.status = "mediaDone"
                if self.result["errors"]:
                    self.status = "mediaPartial" if self.result["items"] else "mediaFailed"
            elif event == "error":
                self.status, self.error = "mediaFailed", value
            elif event == "cancelled":
                self.status = "mediaCancelled"
        self.push_state()
        return False

    def send_files(self, to_studio):
        def eligible(paths):
            return list(dict.fromkeys(
                path for path in paths if Path(path).is_file()
                and (not to_studio or Path(path).suffix.lower() in IMAGE_TYPES)
            ))

        outputs = self.result["items"] if self.result else []
        paths = eligible(item["output"] for item in outputs) or eligible(
            item["path"] for item in self.queue.values()
        )
        if not paths:
            self.notice("mediaNoStudioImages" if to_studio else "mediaNothingToShare")
        elif to_studio:
            self.window.studio.load(paths)
        else:
            self.window.drop.share_dropped_paths(paths)

    def handle(self, data):
        action = data["action"]
        if action in ("media_pick_files", "media_pick_dir"):
            self.pick(action == "media_pick_dir")
        elif action == "media_remove":
            self.queue.pop(data["id"], None)
            if hasattr(self.window, "jobs"):
                self.window.jobs.changed()
            self.push_state()
        elif action == "media_clear":
            self.queue.clear()
            if hasattr(self.window, "jobs"):
                self.window.jobs.changed()
            self.push_state()
        elif action == "media_run":
            self.run(data)
        elif action == "media_cancel":
            if self.operation:
                self.worker.cancel()
                self.status = "mediaCancelling"
                self.push_state()
        elif action == "media_open_dir":
            directory = self.directory
            directory.mkdir(parents=True, exist_ok=True)
            open_saved(directory)
        elif action in ("media_send_to_drop", "media_send_to_studio"):
            self.send_files(action == "media_send_to_studio")

    def cleanup(self):
        self._closed = True
        self._probe_stop.set()
        self._dialogs.cancel()
        self.worker.cancel()
