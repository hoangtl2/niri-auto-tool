"""Niri Wayland compositor snapshot, safe window/workspace actions, and quick macros."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .niri_ipc import Reader

MACROS_FILE = Path.home() / ".config" / "niri-auto-tool" / "niri_macros.json"
MAX_MACROS = 100
ALLOWED_NIRI_ACTIONS = (
    "toggle-overview",
    "center-column",
    "maximize-column",
    "fullscreen-window",
    "focus-workspace-up",
    "focus-workspace-down",
)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _run_niri_json(command: str, timeout: float = 2.0):
    try:
        result = subprocess.run(
            ["niri", "msg", "-j", command],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("niri binary was not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"niri msg -j {command} timed out.") from exc
    except OSError as exc:
        raise RuntimeError(str(exc)) from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(detail or f"niri msg -j {command} failed.")
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise RuntimeError(f"Invalid JSON from niri msg -j {command}.") from exc


def _run_niri_action(*args: str, timeout: float = 2.0) -> None:
    try:
        result = subprocess.run(
            ["niri", "msg", "action", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("niri binary was not found on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"niri action {' '.join(args)} timed out.") from exc
    except OSError as exc:
        raise RuntimeError(str(exc)) from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(detail or f"niri action {' '.join(args)} failed.")


def _validate_window_id(window_id) -> int:
    if isinstance(window_id, bool):
        raise ValueError("Invalid window ID.")
    try:
        wid = int(window_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid window ID.") from exc
    if wid < 0:
        raise ValueError("Invalid window ID.")
    return wid


def _validate_workspace_ref(ref) -> str:
    if isinstance(ref, bool):
        raise ValueError("Invalid workspace reference.")
    if isinstance(ref, int):
        if ref < 1:
            raise ValueError("Workspace index must be positive.")
        return str(ref)
    if not isinstance(ref, str):
        raise ValueError("Invalid workspace reference.")
    clean = ref.replace("\0", "").strip()[:80]
    if not clean or "\n" in clean or "\r" in clean or clean.startswith("-"):
        raise ValueError("Invalid workspace reference.")
    return clean


def query_niri_snapshot(timeout: float = 2.0) -> dict:
    """Fetch normalized outputs, workspaces, and open windows from Niri IPC."""
    try:
        if os.environ.get("NIRI_SOCKET"):
            with Reader(timeout) as ipc:
                raw_workspaces = ipc.request("Workspaces")
                raw_windows = ipc.request("Windows")
                raw_outputs = ipc.request("Outputs")
        else:
            raw_workspaces = _run_niri_json("workspaces", timeout=timeout)
            raw_windows = _run_niri_json("windows", timeout=timeout)
            raw_outputs = _run_niri_json("outputs", timeout=timeout)
        if (not isinstance(raw_workspaces, list) or not isinstance(raw_windows, list)
                or not isinstance(raw_outputs, dict)
                or any(not isinstance(w, dict) or type(w.get("id")) is not int
                       or type(w.get("workspace_id", 0)) not in (int, type(None))
                       for w in raw_windows + raw_workspaces)):
            raise RuntimeError("Invalid Niri snapshot.")
    except RuntimeError as exc:
        return {
            "available": False,
            "error": str(exc),
            "outputs": [],
            "workspaces": [],
            "windows": [],
            "focused_window_id": None,
            "focused_workspace_id": None,
        }


    outputs = []
    if isinstance(raw_outputs, dict):
        for name, info in raw_outputs.items():
            if not isinstance(info, dict):
                continue
            current_mode = info.get("current_mode")
            raw_modes = info.get("modes")
            modes = raw_modes if isinstance(raw_modes, list) else []
            mode_label = ""
            if (
                isinstance(current_mode, int)
                and not isinstance(current_mode, bool)
                and 0 <= current_mode < len(modes)
            ):
                m = modes[current_mode]
                if isinstance(m, dict):
                    mode_label = f"{m.get('width', '')}x{m.get('height', '')}"
            outputs.append({
                "name": str(info.get("name") or name),
                "make": str(info.get("make") or ""),
                "model": str(info.get("model") or ""),
                "mode": mode_label,
            })

    win_counts: dict[int, int] = {}
    for w in raw_windows:
        if isinstance(w, dict) and w.get("workspace_id") is not None:
            ws_id = w["workspace_id"]
            win_counts[ws_id] = win_counts.get(ws_id, 0) + 1

    ws_map: dict[int, dict] = {}
    workspaces = []
    focused_ws_id = None
    for ws in raw_workspaces:
        if not isinstance(ws, dict):
            continue
        ws_id = ws.get("id")
        raw_idx = ws.get("idx")
        idx = raw_idx if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else 0
        item = {
            "id": ws_id,
            "idx": idx,
            "name": str(ws.get("name") or ""),
            "output": str(ws.get("output") or ""),
            "is_active": bool(ws.get("is_active")),
            "is_focused": bool(ws.get("is_focused")),
            "is_urgent": bool(ws.get("is_urgent")),
            "active_window_id": ws.get("active_window_id"),
            "window_count": win_counts.get(ws_id, 0),
        }
        workspaces.append(item)
        if ws_id is not None:
            ws_map[ws_id] = item
        if item["is_focused"]:
            focused_ws_id = ws_id
    workspaces.sort(key=lambda w: (w["output"], w["idx"]))

    windows = []
    focused_win_id = None
    for w in raw_windows:
        if not isinstance(w, dict):
            continue
        ws_id = w.get("workspace_id")
        ws_info = ws_map.get(ws_id, {})
        item = {
            "id": w.get("id"),
            "title": str(w.get("title") or ""),
            "app_id": str(w.get("app_id") or ""),
            "pid": w.get("pid"),
            "workspace_id": ws_id,
            "workspace_idx": ws_info.get("idx", 0),
            "workspace_name": ws_info.get("name", ""),
            "output": ws_info.get("output", ""),
            "is_focused": bool(w.get("is_focused")),
            "is_floating": bool(w.get("is_floating")),
            "is_urgent": bool(w.get("is_urgent")),
        }
        windows.append(item)
        if item["is_focused"]:
            focused_win_id = item["id"]
    windows.sort(
        key=lambda win: (
            not win["is_focused"],
            win["workspace_idx"],
            win["app_id"].casefold(),
            win["title"].casefold(),
        )
    )

    return {
        "available": True,
        "error": "",
        "outputs": outputs,
        "workspaces": workspaces,
        "windows": windows,
        "focused_window_id": focused_win_id,
        "focused_workspace_id": focused_ws_id,
    }


def focus_window(window_id: int) -> None:
    wid = _validate_window_id(window_id)
    _run_niri_action("focus-window", "--id", str(wid))


def close_window(window_id: int) -> None:
    wid = _validate_window_id(window_id)
    _run_niri_action("close-window", "--id", str(wid))


def toggle_window_floating(window_id: int) -> None:
    wid = _validate_window_id(window_id)
    _run_niri_action("toggle-window-floating", "--id", str(wid))


def focus_workspace(ref: str | int) -> None:
    clean = _validate_workspace_ref(ref)
    _run_niri_action("focus-workspace", clean)


def move_window_to_workspace(window_id: int, ref: str | int) -> None:
    clean = _validate_workspace_ref(ref)
    focus_window(window_id)
    _run_niri_action("move-window-to-workspace", clean)


def set_workspace_name(name: str = "") -> None:
    if not isinstance(name, str):
        raise ValueError("Workspace name must be text.")
    clean = name.replace("\0", "").strip()[:80]
    if not clean:
        _run_niri_action("unset-workspace-name")
        return
    if "\n" in clean or "\r" in clean or clean.startswith("-"):
        raise ValueError("Invalid workspace name.")
    _run_niri_action("set-workspace-name", clean)


def run_niri_action(action: str) -> None:
    if not isinstance(action, str) or action not in ALLOWED_NIRI_ACTIONS:
        raise ValueError(f"Unsupported Niri action: {action!r}")
    _run_niri_action(action)


@dataclass
class NiriMacro:
    id: str
    name: str
    workspace: str = ""
    app_id: str = ""
    command: str = ""
    updated_at: str = ""


class NiriMacroStore:
    """Thread-safe persistent store for quick Niri focus-or-launch macros."""

    def __init__(self, path: Path = MACROS_FILE) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.macros: list[NiriMacro] = []
        self.load()

    def load(self) -> None:
        with self._lock:
            self.macros.clear()
            if not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            if not isinstance(raw, dict):
                return
            macros_entries = raw.get("macros")
            if not isinstance(macros_entries, list):
                return
            for entry in macros_entries:
                parsed = self._parse(entry)
                if parsed and len(self.macros) < MAX_MACROS:
                    self.macros.append(parsed)

    @staticmethod
    def _parse(entry) -> NiriMacro | None:
        if not isinstance(entry, dict):
            return None
        try:
            clean = NiriMacroStore._validate_fields(
                str(entry.get("name") or ""),
                str(entry.get("workspace") or ""),
                str(entry.get("app_id") or ""),
                str(entry.get("command") or ""),
            )
        except ValueError:
            return None
        mid = entry.get("id")
        if not isinstance(mid, str) or not mid.strip():
            mid = uuid4().hex[:12]
        return NiriMacro(
            id=mid,
            name=clean[0],
            workspace=clean[1],
            app_id=clean[2],
            command=clean[3],
            updated_at=str(entry.get("updated_at") or _now_str())[:32],
        )

    @staticmethod
    def _validate_fields(name: str, workspace: str, app_id: str, command: str) -> tuple[str, str, str, str]:
        if not all(isinstance(v, str) for v in (name, workspace, app_id, command)):
            raise ValueError("Macro fields must be strings.")
        clean_name = name.replace("\0", "").strip()[:80]
        clean_ws = _validate_workspace_ref(workspace) if workspace.strip() else ""
        clean_app = app_id.replace("\0", "").strip()[:120]
        clean_cmd = command.replace("\0", "").strip()[:512]
        if not clean_name:
            raise ValueError("Macro name is required.")
        if clean_cmd:
            argv = shlex.split(clean_cmd)
            if not argv:
                clean_cmd = ""
        if not (clean_ws or clean_app or clean_cmd):
            raise ValueError("Specify at least one target: workspace, app_id, or command.")
        return clean_name, clean_ws, clean_app, clean_cmd

    def save(self) -> None:
        with self._lock:
            parent = self.path.parent
            if not parent.exists():
                parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            encoded = json.dumps(
                {"version": 1, "macros": [asdict(m) for m in self.macros]},
                ensure_ascii=False,
                indent=2,
            )
            with TemporaryDirectory(dir=parent) as tmp:
                staged = Path(tmp) / "niri_macros.json"
                staged.write_text(encoded, encoding="utf-8")
                os.chmod(staged, 0o600)
                staged.replace(self.path)

    def add_macro(self, name: str, *, workspace: str = "", app_id: str = "", command: str = "") -> NiriMacro:
        clean = self._validate_fields(name, workspace, app_id, command)
        with self._lock:
            if len(self.macros) >= MAX_MACROS:
                raise ValueError(f"Maximum of {MAX_MACROS} macros reached.")
            macro = NiriMacro(
                id=uuid4().hex[:12],
                name=clean[0],
                workspace=clean[1],
                app_id=clean[2],
                command=clean[3],
                updated_at=_now_str(),
            )
            self.macros.insert(0, macro)
            self.save()
            return macro

    def update_macro(
        self,
        macro_id: str,
        name: str,
        *,
        workspace: str = "",
        app_id: str = "",
        command: str = "",
    ) -> NiriMacro | None:
        clean = self._validate_fields(name, workspace, app_id, command)
        with self._lock:
            macro = next((m for m in self.macros if m.id == macro_id), None)
            if macro is None:
                return None
            macro.name, macro.workspace, macro.app_id, macro.command = clean
            macro.updated_at = _now_str()
            self.save()
            return macro

    def get_macro(self, macro_id: str) -> NiriMacro | None:
        with self._lock:
            return next((m for m in self.macros if m.id == macro_id), None)

    def remove_macro(self, macro_id: str) -> bool:
        with self._lock:
            before = len(self.macros)
            self.macros = [m for m in self.macros if m.id != macro_id]
            changed = len(self.macros) != before
            if changed:
                self.save()
            return changed

    def list_macros(self) -> list[dict]:
        with self._lock:
            return [asdict(m) for m in self.macros]


def execute_macro(macro: NiriMacro, snapshot: dict | None = None) -> dict:
    """Focus workspace, focus existing matching app_id window, or spawn command safely."""
    snap = snapshot if snapshot is not None else query_niri_snapshot()
    if not snap.get("available") and (macro.workspace or macro.app_id):
        raise RuntimeError("Niri is unavailable.")
    if macro.workspace:
        focus_workspace(macro.workspace)
    if macro.app_id:
        needle = macro.app_id.casefold()
        windows = snap.get("windows", [])
        matches = [
            w for w in windows
            if needle in str(w.get("app_id", "")).casefold()
            or needle in str(w.get("title", "")).casefold()
        ]
        if macro.workspace and matches:
            ws_ref = macro.workspace.casefold()
            matches.sort(
                key=lambda w: (
                    str(w.get("workspace_name", "")).casefold() != ws_ref
                    and str(w.get("workspace_idx", "")) != macro.workspace,
                    not w.get("is_focused"),
                )
            )
        if matches:
            target = matches[0]
            focus_window(target["id"])
            return {"action": "focused", "window_id": target["id"], "title": target["title"]}
    if macro.command:
        try:
            argv = shlex.split(macro.command)
        except ValueError as exc:
            raise ValueError(f"Invalid macro command: {exc}") from exc
        if not argv:
            return {"action": "workspace", "workspace": macro.workspace}
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise RuntimeError(f"Could not launch {argv[0]}: {exc}") from exc
        threading.Thread(target=proc.wait, daemon=True).start()
        return {"action": "launched", "command": argv[0]}
    return {"action": "workspace", "workspace": macro.workspace}
