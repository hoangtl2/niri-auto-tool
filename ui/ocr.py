"""Native Screen OCR commands, capture history and tool bridges."""

import re
import shutil
import threading
from dataclasses import asdict
from datetime import datetime
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk

from core.config import save_config
from core.screen_ocr import (
    OCR_IMAGE_EXTENSIONS, OcrOptions, ScreenOcrWorker, list_ocr_languages,
)

CAPTURE_STATUS = {"snip": "ocrSelecting", "fullscreen": "ocrCapturing", "clipboard": "ocrReading"}
HISTORY_LIMIT = 20


class ScreenOcrController:
    def __init__(self, window):
        self.window = window
        self.worker = ScreenOcrWorker(
            lambda event, value: GLib.idle_add(self.on_worker_event, event, value)
        )
        self._temp = None
        self._closed = False
        self._dialogs = Gio.Cancellable()
        self._checking_languages = False
        self.languages = []
        self._language_cache = {}
        self.history = []
        self.current = None
        self.last_image_path = None
        self.operation = None
        self._capture_path = None
        self._source_path = None
        self.status = "stateIdle"
        self.error = ""

    @property
    def config(self):
        return self.window.cfg.ocr

    @property
    def is_running(self):
        return self.operation is not None or self.worker.is_running

    def _directory(self):
        if self._temp is None:
            self._temp = TemporaryDirectory(prefix="niri-auto-ocr-")
        return Path(self._temp.name)

    def resolve_thumb_path(self, name):
        if self._temp is None or not re.fullmatch(r"[0-9a-f]{32}\.jpg", name):
            return None
        path = Path(self._temp.name) / name
        return path if not path.is_symlink() and path.is_file() else None

    def refresh_languages(self):
        if self._closed or self._checking_languages:
            return

        def deliver(languages):
            self._checking_languages = False
            if not self._closed and languages != self.languages:
                self.languages = languages
                self.push_state()
            return False

        self._checking_languages = True
        threading.Thread(
            target=lambda: GLib.idle_add(deliver, list_ocr_languages(self._language_cache)),
            name="ocr-languages", daemon=False,
        ).start()

    def push_state(self):
        if self._closed or getattr(self.window, "hibernated", False) is True:
            return
        self.window.emit("ocr", dict(
            settings=asdict(self.config), languages=self.languages,
            operation=self.operation, status=self.status, error=self.error,
            result=self.current,
            history=[{key: entry[key] for key in ("id", "name", "preview", "time", "chars", "capture")}
                     for entry in self.history],
        ))

    def notice(self, key):
        self.window.emit("ocr_notice", key)

    def _start(self, mode, path=None):
        if self.is_running:
            self.notice("ocrBusy")
            return
        cfg = self.config
        options = OcrOptions(cfg.lang, cfg.psm, cfg.preprocess, cfg.join_lines)
        capture_path = self._directory() / f"{uuid4().hex}.png" if mode in CAPTURE_STATUS else None
        source_path = str(Path(path).resolve()) if path is not None else None
        self.worker.start(mode, options, capture_dst=capture_path, src_path=path,
                          preview_path=self._directory() / f"{uuid4().hex}.jpg")
        self._capture_path = capture_path
        self._source_path = source_path
        self.operation = mode
        self.status = CAPTURE_STATUS.get(mode, "ocrRecognizing")
        self.error = ""
        self.push_state()

    def add_paths(self, paths):
        if isinstance(paths, (list, tuple)):
            for raw in paths:
                if isinstance(raw, str) and "\0" not in raw:
                    path = Path(raw)
                    if path.is_absolute() and path.suffix.lower() in OCR_IMAGE_EXTENSIONS and path.is_file():
                        self._start("file", path)
                        return
        self.notice("ocrNoFile")

    def pick(self, folder):
        title = (self.window.tr("Chọn thư mục lưu ảnh chụp", "Choose a snip folder") if folder
                 else self.window.tr("Mở ảnh để nhận dạng", "Open an image for OCR"))
        dialog = Gtk.FileDialog(title=title)
        if folder:
            directory = Path(self.config.save_dir).expanduser()
            if directory.is_dir():
                dialog.set_initial_folder(Gio.File.new_for_path(str(directory)))
            dialog.select_folder(self.window, self._dialogs, self._picked, True)
        else:
            filters = Gio.ListStore.new(Gtk.FileFilter)
            images = Gtk.FileFilter()
            images.set_name(self.window.tr("Ảnh", "Images"))
            for suffix in sorted(OCR_IMAGE_EXTENSIONS):
                images.add_suffix(suffix[1:])
            filters.append(images)
            dialog.set_filters(filters)
            dialog.open(self.window, self._dialogs, self._picked, False)

    def _picked(self, dialog, result, folder):
        if self._closed:
            return
        try:
            if folder:
                path = dialog.select_folder_finish(result).get_path()
                if not path:
                    self.notice("ocrNoFolder")
                    return
                self.config.update("save_dir", path)
                save_config(self.window.cfg)
                self.push_state()
            else:
                self.add_paths([dialog.open_finish(result).get_path()])
        except GLib.Error as exc:
            if (not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    and not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)):
                self.window.log(exc.message, True)
        except (OSError, ValueError) as exc:
            self.window.log(str(exc), True)

    def _save_snip(self, image, timestamp):
        directory = Path(self.config.save_dir).expanduser()
        directory.mkdir(parents=True, exist_ok=True)
        stem = f"Snip-{timestamp:%Y%m%d-%H%M%S}"
        with image.open("rb") as src:
            for index in count():
                name = f"{stem}-{index}.png" if index else f"{stem}.png"
                path = directory / name
                try:
                    target = path.open("xb")
                except FileExistsError:
                    continue
                try:
                    with target:
                        shutil.copyfileobj(src, target)
                except OSError:
                    path.unlink(missing_ok=True)
                    raise
                return

    def _temp_capture(self, path):
        if path and self._temp is not None:
            image = Path(path)
            if image.suffix == ".png" and image.parent == Path(self._temp.name).resolve():
                return image
        return None

    def _remove_unused_capture(self, path):
        image = self._temp_capture(path)
        if image is None or path in (self.last_image_path, self._source_path):
            return
        if self.current and self.current["image_path"] == path:
            return
        if any(entry["image_path"] == path for entry in self.history):
            return
        image.unlink(missing_ok=True)

    def _cleanup_entry_files(self, entry):
        thumb = self.resolve_thumb_path(f"{entry['id']}.jpg")
        if thumb:
            thumb.unlink(missing_ok=True)
        self._remove_unused_capture(entry["image_path"])

    def _complete(self, value, mode):
        image = Path(value["image_path"])
        preview = value.pop("preview_path")
        entry_id = preview.stem
        now = datetime.now()
        if error := value.pop("preview_error", ""):
            self.window.log(error, True)
            url = ""
        else:
            url = f"niri-thumb://ocr/{preview.name}"
        captured = mode in CAPTURE_STATUS
        label = mode if captured else None
        if not captured and self.current and str(image) == self.last_image_path:
            label = self.current["capture"]
        entry = {**value, "id": entry_id, "preview": url, "name": image.name, "capture": label,
                 "time": now.strftime("%H:%M:%S")}
        previous = self.current
        self.current = entry
        self.last_image_path = str(image)
        # The active result can outlive a cleared history.
        if previous and previous not in self.history:
            self._cleanup_entry_files(previous)
        self.history.insert(0, entry)
        if len(self.history) > HISTORY_LIMIT:
            self._cleanup_entry_files(self.history.pop())

        if self.config.auto_copy and value["text"]:
            try:
                self.window.get_clipboard().set(value["text"])
            except (TypeError, GLib.Error) as exc:
                self.window.log(str(exc), True)
        if captured and self.config.save_snips:
            try:
                self._save_snip(image, now)
            except (OSError, RuntimeError) as exc:
                self.window.log(str(exc), True)
                self.notice("ocrSaveFailed")

    def on_worker_event(self, event, value):
        if self._closed:
            return False
        if event == "stage":
            if value == "Recognizing text…" and self.status != "ocrCancelling":
                self.status = "ocrRecognizing"
        else:
            capture_path, self._capture_path = self._capture_path, None
            source_path, self._source_path = self._source_path, None
            mode, self.operation = self.operation, None
            if event == "complete":
                self.status = "ocrDone" if value["text"] else "ocrNoText"
                self._complete(value, mode)
            else:
                if capture_path:
                    capture_path.unlink(missing_ok=True)
                if event == "error":
                    self.status, self.error = "ocrFailed", value
                else:
                    self.status = "ocrCancelled"
            self._remove_unused_capture(source_path)
        self.push_state()
        return False

    def _bridge_image(self, path):
        image = self._temp_capture(path)
        if image is None:
            return path
        # Receiving tools may read the file after OCR history evicts it.
        folder = image.parent / "shared"
        folder.mkdir(exist_ok=True)
        target = folder / image.name
        if not target.exists():
            target.hardlink_to(image)
        return str(target)

    def _image_action(self, action):
        if not self.last_image_path or not Path(self.last_image_path).is_file():
            self.notice("ocrNoImage")
            return
        path = self.last_image_path
        if action == "ocr_reocr":
            self._start("file", path)
            return
        try:
            path = self._bridge_image(path)
        except OSError as exc:
            self.window.log(str(exc), True)
            return
        if action == "ocr_send_snip_to_drop":
            self.window.drop.share_dropped_paths([path])
        elif action == "ocr_send_to_media":
            self.window.media.add_paths([path])
            self.window.emit("ocr_show", "media")
        elif action == "ocr_send_to_studio":
            self.window.studio.load([path])

    def handle(self, data):
        action = data["action"]
        mode = action.removeprefix("ocr_")
        if mode in CAPTURE_STATUS:
            self._start(mode)
        elif action in ("ocr_pick_file", "ocr_pick_dir"):
            self.pick(folder=action == "ocr_pick_dir")
        elif action == "ocr_add_paths":
            self.add_paths(data.get("paths"))
        elif action == "ocr_cancel" and self.operation:
            self.worker.cancel()
            self.status = "ocrCancelling"
            self.push_state()
        elif action in ("ocr_copy", "ocr_send_to_drop"):
            text = data.get("text", self.current["text"] if self.current else "")
            if not isinstance(text, str) or not text.strip():
                self.notice("ocrNothingToCopy")
            elif action == "ocr_copy":
                self.window.get_clipboard().set(text)
                self.notice("ocrCopied")
            else:
                self.window.drop.server.add_text(text, sender="laptop")
                self.window.drop.push_state(show=True)
        elif action in ("ocr_reocr", "ocr_send_snip_to_drop", "ocr_send_to_media", "ocr_send_to_studio"):
            self._image_action(action)
        elif action == "ocr_select_history":
            entry = next((item for item in self.history if item["id"] == data.get("id")), None)
            if entry:
                self.current = entry
                self.last_image_path = entry["image_path"]
                self.push_state()
        elif action == "ocr_clear_history":
            history, self.history = self.history, []
            for entry in history:
                if entry is not self.current:
                    self._cleanup_entry_files(entry)
            self.push_state()

    def cleanup(self):
        if self._closed:
            return
        self._closed = True
        self._dialogs.cancel()
        self.worker.cancel()
        temp, self._temp = self._temp, None
        if temp is None:
            return
        job = self.worker.thread
        if job and job.is_alive():
            # Captures can still be writing after cancellation. Keep the directory
            # alive until the worker exits without blocking the GTK thread.
            def clean_after_capture():
                job.join()
                try:
                    temp.cleanup()
                except OSError:
                    pass

            threading.Thread(target=clean_after_capture, name="ocr-cleanup", daemon=False).start()
        else:
            try:
                temp.cleanup()
            except OSError:
                pass
