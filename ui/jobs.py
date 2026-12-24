"""Job controls and opt-in restoration of interrupted local file queues."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from gi.repository import GLib


class Jobs:
    def __init__(self, window, folder=None):
        self.win = window
        self.path = (folder or Path.home() / ".local/state/niri-auto-tool") / "unfinished.json"
        self.pending = self.path.exists()
        self.source = 0
        self.saved = None

    def changed(self):
        if not self.pending and not self.source and not self.win.closing:
            self.source = GLib.timeout_add(450, self.save)

    def save(self):
        self.source = 0
        studio = self.win.studio
        pdf = list(dict.fromkeys(studio.sources[e["id"]].source_path for e in studio.layout
                                 if e["id"] in studio.sources and studio.sources[e["id"]].source_path))
        media = [item["path"] for item in self.win.media.queue.values()]
        state = {"studio": pdf, "media": media}
        if self.pending or state == self.saved:
            return False
        tmp = None
        try:
            if pdf or media:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with NamedTemporaryFile("w", dir=self.path.parent, delete=False) as stream:
                    tmp = Path(stream.name)
                    json.dump(state, stream)
                os.replace(tmp, self.path)
            else:
                self.path.unlink(missing_ok=True)
            self.saved = state
        except OSError as exc:
            self.win.log(str(exc), True)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
        return False

    def close(self):
        if self.source:
            GLib.source_remove(self.source)
            self.source = 0
        if not self.pending:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                self.win.log(str(exc), True)

    def resolve(self, restore):
        w = self.win
        if not self.pending:
            return
        if restore:
            if w.studio.operation or w.media.operation:
                raise ValueError(w.tr("Hãy đợi tác vụ hiện tại.", "Wait for current jobs."))
            try:
                data = json.loads(self.path.read_text())
                if not isinstance(data, dict):
                    raise ValueError("Invalid recovery payload")
                raw_studio = data.get("studio", [])
                raw_media = data.get("media", [])
                if not isinstance(raw_studio, list) or not isinstance(raw_media, list):
                    raise ValueError("Invalid recovery lists")
            except (OSError, ValueError):
                self.pending = False
                self.saved = None
                self.path.unlink(missing_ok=True)
                w.emit("notice", w.tr("Tệp khôi phục bị lỗi và đã được dọn.", "Corrupted recovery file cleared."))
                return
            def existing(items):
                return [p for p in items if isinstance(p, str) and Path(p).is_absolute() and Path(p).is_file()]
            pdf, media = existing(raw_studio), existing(raw_media)
            if len(pdf) + len(media) < len(raw_studio) + len(raw_media):
                w.emit("notice", w.tr("Đã bỏ qua tệp bị thiếu.", "Missing files skipped."))
            if media:
                w.media.add_paths(media)
            if pdf:
                w.studio.load(pdf)
        self.pending = False
        self.saved = None
        self.changed()

    def handle(self, data):
        w = self.win
        if data["action"] == "jobs_recover":
            self.resolve(data.get("restore") is True)
        workers = {**w.workers, "drive": w.drive, "drop": w.drop.server, "workflow": w.workflow,
                   "studio": w.studio.worker, "media": w.media.worker, "ocr": w.ocr.worker}
        active = [name for name, worker in workers.items() if worker.is_running]
        if data["action"] == "jobs_stop":
            key = data["key"]
            if key in active:
                worker = workers[key]
                if key == "studio":
                    worker.cancel(notify=True)
                elif key in ("media", "ocr"):
                    worker.cancel()
                else:
                    worker.stop()
                active = [name for name, worker in workers.items() if worker.is_running]
        w.emit("jobs", dict(active=active, recovery=self.pending))
