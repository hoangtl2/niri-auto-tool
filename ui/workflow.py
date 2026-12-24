"""Run user-selected pipelines separately from the GTK main loop."""
from concurrent.futures import CancelledError
from pathlib import Path
import threading
from uuid import uuid4

from gi.repository import Gio, GLib, Gtk

from core import workflows
from core.config import save_config
from core.gdrive_pdf import open_saved


class Workflow:
    def __init__(self, win):
        self.win = win
        self.dialogs = Gio.Cancellable()
        self.files = {}
        self.steps = ["pdf"]
        self.is_running = False
        self.cancel = threading.Event()
        self.status = "stateIdle"
        self.detail = ""
        self.path = None

    def push(self):
        if self.win.closing or self.win.active_view != "workflow":
            return
        self.win.emit("workflow", dict(files=[dict(id=k, name=p.name) for k, p in self.files.items()],
                      presets=list(self.win.cfg.workflows), steps=self.steps, status=self.status, detail=self.detail,
                      running=self.is_running, output=self.path))

    def add(self, paths):
        if self.is_running or self.win.closing:
            return
        existing = set(self.files.values())
        for path in paths:
            if path and Path(path).is_absolute() and Path(path) not in existing:
                self.files[uuid4().hex] = Path(path)
                existing.add(Path(path))
        self.push()

    def picked(self, dialog, result):
        try:
            self.add([f.get_path() for f in dialog.open_multiple_finish(result)])
        except GLib.Error as exc:
            if (not self.win.closing and not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED)
                    and not exc.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)):
                self.win.log(str(exc), True)

    def stop(self):
        self.cancel.set()

    def close(self):
        self.dialogs.cancel()
        self.stop()

    def progress(self, i, step):
        self.status = "flow_" + step
        self.detail = f"{i}/{len(self.steps)}"
        self.push()
        return False

    def finish(self, status, data):
        self.is_running = False
        if self.win.closing:
            return False
        self.status, self.detail = status, data.get("error", "")
        if "text" in data:
            if self.cancel.is_set():
                self.status = "flowStopped"
            elif not self.win.vault.add_text(data["text"], source="ocr"):
                self.status = "flowText"
        self.path = data.get("path")
        self.push()
        self.win.log(self.win.tr("Quy trình", "Workflow") + " · " + self.status, self.status != "flowDone")
        return False

    def handle(self, data):
        cmd = data["action"]
        if cmd == "flow_list":
            self.push()
            return
        if cmd == "flow_cancel":
            self.stop()
        if self.is_running:
            return
        if cmd == "flow_pick":
            Gtk.FileDialog().open_multiple(self.win, self.dialogs, self.picked)
        elif cmd == "flow_media":
            self.add(i["path"] for i in self.win.media.queue.values())
        elif cmd == "flow_drop":
            self.add(i["path"] for i in reversed(self.win.drop.server.snapshot()["received"]))
        elif cmd == "flow_clear":
            self.files.clear()
        elif cmd == "flow_remove":
            self.files.pop(data["id"], None)
        elif cmd == "flow_order":
            order = data["ids"]
            if len(order) == len(self.files) and set(order) == self.files.keys():
                self.files = {k: self.files[k] for k in order}
        elif cmd == "flow_steps":
            steps = data["steps"]
            if isinstance(steps, list) and len(steps) <= len(workflows.STEPS) and all(
                    isinstance(s, str) and s in workflows.STEPS for s in steps):
                self.steps = steps
        elif cmd == "flow_open" and self.path:
            open_saved(Path(self.path).parent)
        elif cmd in ("flow_save", "flow_load", "flow_delete"):
            name = str(data.get("name", "")).strip()
            cfg = self.win.cfg
            if cmd == "flow_load" and name in cfg.workflows:
                self.steps = cfg.workflows[name].copy()
            elif cmd in ("flow_save", "flow_delete"):
                old = cfg.workflows.copy()
                if cmd == "flow_delete":
                    cfg.workflows.pop(name, None)
                elif (not self.steps or not 0 < len(name) <= 48 or name in old or len(old) >= 32):
                    self.status, self.detail = "flowBadName", ""
                    self.push()
                    return
                else:
                    cfg.workflows[name] = self.steps.copy()
                try:
                    save_config(cfg)
                except OSError:
                    cfg.workflows = old
                    raise
                self.status, self.detail = "stateIdle", ""
        elif cmd == "flow_run":
            self.run()
        self.push()

    def run(self):
        paths, steps = list(self.files.values()), self.steps.copy()
        try:
            workflows.validate(paths, steps)
        except ValueError as exc:
            self.status, self.detail = str(exc), ""
            return
        lang = self.win.cfg.ocr.lang
        directory = self.win.media.directory if "video" in steps else self.win.studio.directory
        self.cancel.clear()
        self.is_running = True
        self.path = None
        self.progress(1, steps[0])

        def work():
            try:
                result = workflows.run(paths, steps, directory, lang, self.cancel,
                                       lambda i, step: GLib.idle_add(self.progress, i, step))
            except CancelledError:
                GLib.idle_add(self.finish, "flowStopped", {})
            except Exception as exc:
                if str(exc) in ("flowMissing", "flowText"):
                    GLib.idle_add(self.finish, str(exc), {})
                else:
                    GLib.idle_add(self.finish, "flowFailed", {"error": str(exc)[:220]})
            else:
                GLib.idle_add(self.finish, "flowDone", result)

        threading.Thread(target=work, name="local-workflow", daemon=False).start()
