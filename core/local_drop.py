"""Offline-capable LAN HTTP server and QR session manager for Local Drop."""

from __future__ import annotations

import html
import ipaddress
import json
import re
import secrets
import shutil
import socket
import subprocess
import threading
import urllib.parse
from dataclasses import asdict, dataclass
from datetime import datetime
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import BinaryIO, Callable
from uuid import uuid4

from .pdf_studio import IMAGE_TYPES
from .qr import qr_svg_data_url

STUDIO_EXTENSIONS = IMAGE_TYPES | {".pdf"}
_CHUNK_SIZE = 65536
_MAX_NOTES = 30
_MAX_TEXT_CHARS = 65536
_VIRTUAL_IFACE_PREFIXES = ("lo", "docker", "virbr", "br-", "veth", "tailscale", "wg", "tun", "zt")


def detect_lan_ip() -> str:
    """Return the machine's active LAN/hotspot IPv4 address, working even without Internet."""
    for probe in (("192.168.0.1", 80), ("10.255.255.255", 1), ("1.1.1.1", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(probe)
            ip = sock.getsockname()[0]
            addr = ipaddress.ip_address(ip)
            if addr.version == 4 and not addr.is_loopback and not addr.is_link_local:
                return ip
        except OSError:
            pass
        finally:
            sock.close()

    if shutil.which("ip"):
        try:
            out = subprocess.check_output(
                ["ip", "-4", "-o", "addr", "show", "scope", "global"],
                text=True,
                timeout=1.5,
                stderr=subprocess.DEVNULL,
            )
            candidates: list[tuple[int, str]] = []
            for line in out.splitlines():
                parts = line.split()
                if len(parts) < 4:
                    continue
                iface = parts[1]
                ip_str = parts[3].split("/", 1)[0]
                try:
                    addr = ipaddress.ip_address(ip_str)
                except ValueError:
                    continue
                if addr.is_loopback or addr.is_link_local:
                    continue
                if iface.startswith(("wl", "wlan")):
                    prio = 0
                elif iface.startswith(("en", "eth", "usb")):
                    prio = 1
                elif iface.startswith(_VIRTUAL_IFACE_PREFIXES):
                    prio = 3
                else:
                    prio = 2
                candidates.append((prio, ip_str))
            if candidates:
                candidates.sort(key=lambda item: item[0])
                return candidates[0][1]
        except (OSError, subprocess.SubprocessError):
            pass

    return "127.0.0.1"


def sanitize_drop_filename(raw: str) -> str:
    """Sanitize a client-supplied filename while keeping Unicode readable."""
    base = Path(str(raw).replace("\\", "/")).name
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "_", base).strip().lstrip(".")
    if not cleaned or cleaned in (".", ".."):
        return "file.bin"
    parsed = Path(cleaned)
    suffix = parsed.suffix[:24]
    stem = (parsed.stem if suffix else cleaned).strip(" .")
    if not stem:
        stem = "file"
    max_stem_bytes = max(16, 225 - len(suffix.encode("utf-8")))
    stem_encoded = stem.encode("utf-8")[:max_stem_bytes].decode("utf-8", errors="ignore") or "file"
    return f"{stem_encoded}{suffix}"


def _open_unique_file(folder: Path, filename: str) -> tuple[Path, BinaryIO]:
    folder.mkdir(parents=True, exist_ok=True)
    parsed = Path(filename)
    stem = parsed.stem if parsed.suffix else parsed.name
    suffix = parsed.suffix
    candidate = folder / filename
    index = 0
    while True:
        try:
            stream = candidate.open("xb")
            return candidate, stream
        except FileExistsError:
            index += 1
            candidate = folder / f"{stem} ({index}){suffix}"


def _content_disposition(filename: str) -> str:
    ascii_fallback = re.sub(r'[^A-Za-z0-9._ -]+', "_", filename).strip() or "download.bin"
    encoded = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


@dataclass
class SharedFile:
    id: str
    name: str
    path: str
    size_bytes: int
    added_at: str


@dataclass
class ReceivedFile:
    id: str
    name: str
    path: str
    size_bytes: int
    received_at: str
    is_studio_compatible: bool


@dataclass
class DropNote:
    id: str
    sender: str
    text: str
    created_at: str


def _render_mobile_html(lang: str, host_label: str) -> str:
    en = lang == "en"
    copy = {
        "title": "Local Drop · Niri Auto Tool",
        "subtitle": f"Connected to {host_label}",
        "sendTitle": "Send files to Laptop" if en else "Gửi tệp lên Laptop",
        "sendHint": "Original quality · Photos, videos, PDFs, any file" if en else "Giữ nguyên chất lượng gốc · Ảnh, video, PDF, mọi tệp",
        "pickBtn": "Choose files or photos" if en else "Chọn ảnh hoặc tệp",
        "textTitle": "Quick Text / Link" if en else "Gửi nhanh chữ / liên kết",
        "textPh": "Paste a link or short note to send to Laptop…" if en else "Dán liên kết hoặc ghi chú để gửi lên Laptop…",
        "sendText": "Send" if en else "Gửi",
        "fromLaptop": "Files from Laptop" if en else "Tệp từ Laptop",
        "emptyShared": "No files shared from Laptop yet." if en else "Laptop chưa chia sẻ tệp nào.",
        "download": "Download" if en else "Tải về",
        "notesTitle": "Recent Notes" if en else "Ghi chú gần đây",
        "emptyNotes": "No notes yet." if en else "Chưa có ghi chú nào.",
        "copyBtn": "Copy" if en else "Sao chép",
        "copied": "Copied!" if en else "Đã sao chép!",
        "uploading": "Uploading" if en else "Đang gửi",
        "uploadedOk": "Sent!" if en else "Đã gửi xong!",
        "uploadErr": "Upload failed" if en else "Gửi thất bại",
        "phone": "Phone" if en else "Điện thoại",
        "laptop": "Laptop",
    }
    strings_json = json.dumps(copy, ensure_ascii=False)
    safe_title = html.escape(copy["title"])
    safe_sub = html.escape(copy["subtitle"])
    return f"""<!doctype html>
<html lang="{"en" if en else "vi"}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{safe_title}</title>
<style>
  :root {{
    color-scheme: dark;
    --bg: #0c1118;
    --panel: rgba(255,255,255,0.065);
    --border: rgba(255,255,255,0.14);
    --text: #eef3f9;
    --muted: #9cb0c7;
    --accent: #70b5d9;
    --accent-fg: #07141f;
    --green: #6cc49b;
    --red: #e57a84;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 16px;
    font: 15px/1.48 system-ui, -apple-system, Roboto, sans-serif;
    color: var(--text);
    background: radial-gradient(circle at 15% 5%, rgba(112,181,217,.22), transparent 46%),
                radial-gradient(circle at 85% 90%, rgba(108,196,155,.15), transparent 44%), var(--bg);
    min-height: 100vh;
  }}
  .wrap {{ max-width: 540px; margin: 0 auto; display: grid; gap: 14px; }}
  .card {{
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 18px; padding: 16px;
    backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px);
  }}
  h1 {{ margin: 0 0 4px; font-size: 20px; letter-spacing: -0.02em; }}
  h2 {{ margin: 0 0 10px; font-size: 15px; }}
  .muted {{ color: var(--muted); font-size: 13px; margin: 0; }}
  .btn {{
    display: inline-flex; align-items: center; justify-content: center;
    min-height: 46px; padding: 11px 18px; border-radius: 999px;
    border: 1px solid var(--border); background: rgba(255,255,255,0.09);
    color: var(--text); font: inherit; font-weight: 600; cursor: pointer;
    text-decoration: none;
  }}
  .btn.primary {{ width: 100%; margin-top: 12px; background: var(--accent); color: var(--accent-fg); border-color: transparent; }}
  .btn.sm {{ min-height: 36px; padding: 6px 13px; font-size: 13px; }}
  input[type=file] {{ display: none; }}
  textarea {{
    width: 100%; min-height: 74px; border-radius: 12px; padding: 11px;
    border: 1px solid var(--border); background: rgba(0,0,0,0.28);
    color: var(--text); font: inherit; resize: vertical;
  }}
  .row {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 0; border-top: 1px solid rgba(255,255,255,0.08); }}
  .row:first-child {{ border-top: 0; padding-top: 2px; }}
  .meta {{ min-width: 0; flex: 1; }}
  .name {{ font-weight: 600; overflow-wrap: anywhere; }}
  .sub {{ color: var(--muted); font-size: 12px; }}
  .progress-wrap {{ margin-top: 12px; display: grid; gap: 6px; }}
  .progress-wrap[hidden] {{ display: none; }}
  .track {{ height: 6px; border-radius: 999px; background: rgba(255,255,255,0.1); overflow: hidden; }}
  .bar {{ height: 100%; width: 0%; background: var(--accent); transition: width 0.12s linear; }}
  .pill {{ display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 999px; background: rgba(112,181,217,0.18); color: var(--accent); margin-right: 6px; }}
  .status-msg {{ margin-top: 8px; font-size: 13px; min-height: 18px; }}
</style>
</head>
<body>
<div class="wrap">
  <section class="card">
    <h1>Local Drop</h1>
    <p class="muted">{safe_sub}</p>
  </section>

  <section class="card">
    <h2>{html.escape(copy["sendTitle"])}</h2>
    <p class="muted">{html.escape(copy["sendHint"])}</p>
    <input id="fileInput" type="file" multiple>
    <button id="pickBtn" class="btn primary" type="button">{html.escape(copy["pickBtn"])}</button>
    <div id="progWrap" class="progress-wrap" hidden>
      <div class="sub" id="progLabel"></div>
      <div class="track"><div class="bar" id="progBar"></div></div>
    </div>
    <div id="uploadMsg" class="status-msg muted"></div>
  </section>

  <section class="card">
    <h2>{html.escape(copy["textTitle"])}</h2>
    <textarea id="noteInput" placeholder="{html.escape(copy["textPh"])}"></textarea>
    <button id="sendNoteBtn" class="btn primary" type="button">{html.escape(copy["sendText"])}</button>
  </section>

  <section class="card">
    <h2>{html.escape(copy["fromLaptop"])}</h2>
    <div id="sharedList"></div>
  </section>

  <section class="card">
    <h2>{html.escape(copy["notesTitle"])}</h2>
    <div id="notesList"></div>
  </section>
</div>
<script>
const T = {strings_json};
const $ = id => document.getElementById(id);
const fmtSize = b => b < 1048576 ? (b / 1024).toFixed(1) + " KB" : (b / 1048576).toFixed(2) + " MB";

function copyText(text, btn) {{
  const done = () => {{
    const old = btn.textContent;
    btn.textContent = T.copied;
    setTimeout(() => {{ btn.textContent = old; }}, 1500);
  }};
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
  }} else {{
    fallbackCopy(text, done);
  }}
}}

function fallbackCopy(text, done) {{
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  try {{ document.execCommand("copy"); done(); }} catch {{}}
  ta.remove();
}}

function uploadOne(file, idx, total) {{
  return new Promise((resolve, reject) => {{
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
    xhr.upload.onprogress = e => {{
      if (!e.lengthComputable) return;
      const pct = Math.round((100 * e.loaded) / e.total);
      $("progBar").style.width = pct + "%";
      $("progLabel").textContent = `${{T.uploading}} (${{idx + 1}}/${{total}}): ${{file.name}} · ${{pct}}%`;
    }};
    xhr.onload = () => xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error(xhr.statusText || "HTTP " + xhr.status));
    xhr.onerror = () => reject(new Error("Network error"));
    xhr.send(file);
  }});
}}

$("pickBtn").onclick = () => $("fileInput").click();
$("fileInput").onchange = async () => {{
  const files = [...$("fileInput").files];
  if (!files.length) return;
  $("progWrap").hidden = false;
  $("uploadMsg").textContent = "";
  let ok = 0;
  try {{
    for (let i = 0; i < files.length; i++) {{
      $("progBar").style.width = "0%";
      $("progLabel").textContent = `${{T.uploading}} (${{i + 1}}/${{files.length}}): ${{files[i].name}}`;
      await uploadOne(files[i], i, files.length);
      ok++;
    }}
    $("progBar").style.width = "100%";
    $("uploadMsg").style.color = "var(--green)";
    $("uploadMsg").textContent = `${{T.uploadedOk}} (${{ok}}/${{files.length}})`;
    loadState();
  }} catch (err) {{
    $("uploadMsg").style.color = "var(--red)";
    $("uploadMsg").textContent = `${{T.uploadErr}}: ${{err.message}}`;
  }} finally {{
    $("fileInput").value = "";
  }}
}};

$("sendNoteBtn").onclick = async () => {{
  const text = $("noteInput").value.trim();
  if (!text) return;
  $("sendNoteBtn").disabled = true;
  try {{
    const res = await fetch("/api/text", {{
      method: "POST",
      headers: {{"Content-Type": "application/json"}},
      body: JSON.stringify({{text}}),
    }});
    if (res.ok) {{
      $("noteInput").value = "";
      loadState();
    }}
  }} finally {{
    $("sendNoteBtn").disabled = false;
  }}
}};

async function loadState() {{
  try {{
    const res = await fetch("/api/state", {{cache: "no-store"}});
    if (!res.ok) return;
    const data = await res.json();
    const sharedBox = $("sharedList");
    sharedBox.replaceChildren();
    if (!data.shared.length) {{
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = T.emptyShared;
      sharedBox.appendChild(p);
    }} else {{
      for (const f of data.shared) {{
        const row = document.createElement("div");
        row.className = "row";
        const meta = document.createElement("div");
        meta.className = "meta";
        const name = document.createElement("div");
        name.className = "name";
        name.textContent = f.name;
        const sub = document.createElement("div");
        sub.className = "sub";
        sub.textContent = fmtSize(f.size_bytes);
        meta.append(name, sub);
        const a = document.createElement("a");
        a.className = "btn sm";
        a.href = "/api/download/" + encodeURIComponent(f.id);
        a.textContent = T.download;
        row.append(meta, a);
        sharedBox.appendChild(row);
      }}
    }}

    const notesBox = $("notesList");
    notesBox.replaceChildren();
    if (!data.notes.length) {{
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = T.emptyNotes;
      notesBox.appendChild(p);
    }} else {{
      for (const n of data.notes) {{
        const row = document.createElement("div");
        row.className = "row";
        const meta = document.createElement("div");
        meta.className = "meta";
        const who = document.createElement("span");
        who.className = "pill";
        who.textContent = n.sender === "phone" ? T.phone : T.laptop;
        const body = document.createElement("span");
        body.className = "name";
        body.textContent = n.text;
        meta.append(who, body);
        const btn = document.createElement("button");
        btn.className = "btn sm";
        btn.type = "button";
        btn.textContent = T.copyBtn;
        btn.onclick = () => copyText(n.text, btn);
        row.append(meta, btn);
        notesBox.appendChild(row);
      }}
    }}
  }} catch {{}}
}}

loadState();
setInterval(loadState, 1500);
</script>
</body>
</html>"""


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:  # noqa: ARG002
        return


class LocalDropServer:
    """Thread-safe local Wi-Fi HTTP server with per-session token authentication."""

    def __init__(
        self,
        save_dir: Path,
        on_event: Callable[[str, dict], None] | None = None,
        lang: str = "vi",
    ) -> None:
        self._lock = threading.RLock()
        self.save_dir = Path(save_dir).expanduser()
        self._emit = on_event or (lambda _event, _payload: None)
        self.lang = "en" if lang == "en" else "vi"
        self.token = ""
        self.lan_ip = ""
        self.port = 0
        self.url = ""
        self.qr_data_url = ""
        self.shared_files: list[SharedFile] = []
        self.received_files: list[ReceivedFile] = []
        self.notes: list[DropNote] = []
        self.connected_clients: set[str] = set()
        self._httpd: _QuietThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._httpd is not None

    def set_save_dir(self, folder: Path) -> None:
        with self._lock:
            self.save_dir = Path(folder).expanduser()

    def set_lang(self, lang: str) -> None:
        with self._lock:
            self.lang = "en" if lang == "en" else "vi"

    def share_files(self, paths: list[str]) -> list[dict]:
        with self._lock:
            existing_paths = {item.path: item for item in self.shared_files}
            added = []
            for raw in paths:
                resolved = str(Path(raw).expanduser().resolve(strict=True))
                p = Path(resolved)
                if not p.is_file():
                    raise ValueError(f"Không tìm thấy tệp: {p.name}")
                if resolved in existing_paths:
                    continue
                entry = SharedFile(
                    id=uuid4().hex[:12],
                    name=p.name,
                    path=resolved,
                    size_bytes=p.stat().st_size,
                    added_at=datetime.now().strftime("%H:%M:%S"),
                )
                self.shared_files.insert(0, entry)
                existing_paths[resolved] = entry
                added.append(asdict(entry))
            return added

    def unshare_file(self, file_id: str) -> None:
        with self._lock:
            self.shared_files = [item for item in self.shared_files if item.id != file_id]

    def add_text(self, text: str, sender: str = "laptop") -> dict:
        cleaned = str(text).strip()[:_MAX_TEXT_CHARS]
        if not cleaned:
            raise ValueError("Nội dung đang trống.")
        note = DropNote(
            id=uuid4().hex[:12],
            sender="phone" if sender == "phone" else "laptop",
            text=cleaned,
            created_at=datetime.now().strftime("%H:%M:%S"),
        )
        with self._lock:
            self.notes.insert(0, note)
            del self.notes[_MAX_NOTES:]
        return asdict(note)

    def clear_history(self) -> None:
        with self._lock:
            self.received_files.clear()
            self.notes.clear()

    def get_received(self, file_id: str) -> ReceivedFile | None:
        with self._lock:
            return next((item for item in self.received_files if item.id == file_id), None)

    def _public_state(self) -> dict:
        with self._lock:
            return {
                "shared": [
                    {"id": f.id, "name": f.name, "size_bytes": f.size_bytes, "added_at": f.added_at}
                    for f in self.shared_files
                ],
                "received": [
                    {"id": f.id, "name": f.name, "size_bytes": f.size_bytes, "received_at": f.received_at}
                    for f in self.received_files[:20]
                ],
                "notes": [asdict(n) for n in self.notes],
            }

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "running": self.is_running,
                "url": self.url,
                "lan_ip": self.lan_ip,
                "port": self.port,
                "qr_data_url": self.qr_data_url,
                "save_dir": str(self.save_dir),
                "shared": [asdict(f) for f in self.shared_files],
                "received": [asdict(f) for f in self.received_files],
                "notes": [asdict(n) for n in self.notes],
                "connected_clients": len(self.connected_clients),
            }

    def start(self, bind_host: str = "0.0.0.0", port: int = 0) -> dict:
        with self._lock:
            if self._httpd is not None:
                return self.snapshot()
            token = secrets.token_urlsafe(12)
            server_ref = self

            class Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, format, *args) -> None:  # noqa: A002, ARG002
                    return

                def _check_auth(self) -> bool:
                    parsed = urllib.parse.urlsplit(self.path)
                    query_token = urllib.parse.parse_qs(parsed.query).get("t", [""])[0]
                    header_token = self.headers.get("X-Drop-Token", "")
                    cookie_token = ""
                    raw_cookie = self.headers.get("Cookie", "")
                    if raw_cookie:
                        jar = SimpleCookie()
                        try:
                            jar.load(raw_cookie)
                            if "ld_token" in jar:
                                cookie_token = jar["ld_token"].value
                        except Exception:
                            cookie_token = ""
                    for candidate in (query_token, header_token, cookie_token):
                        if candidate and secrets.compare_digest(candidate, token):
                            ip = str(self.client_address[0])
                            with server_ref._lock:
                                newly_seen = ip not in server_ref.connected_clients
                                server_ref.connected_clients.add(ip)
                            if newly_seen:
                                server_ref._emit("client", {"ip": ip})
                            return True
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                    return False

                def _send_json(self, status_code: HTTPStatus, payload: dict) -> None:
                    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(status_code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(raw)

                def do_GET(self) -> None:  # noqa: N802
                    if not self._check_auth():
                        return
                    route = urllib.parse.urlsplit(self.path).path
                    if route == "/":
                        body = _render_mobile_html(server_ref.lang, server_ref.lan_ip).encode("utf-8")
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Set-Cookie", f"ld_token={token}; HttpOnly; SameSite=Strict; Path=/")
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if route == "/api/state":
                        self._send_json(HTTPStatus.OK, server_ref._public_state())
                        return

                    if route.startswith("/api/download/"):
                        fid = urllib.parse.unquote(route.removeprefix("/api/download/"))
                        with server_ref._lock:
                            item = next((f for f in server_ref.shared_files if f.id == fid), None)
                        if item is None:
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                            return
                        file_path = Path(item.path)
                        if not file_path.is_file():
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Missing file"})
                            return
                        size = file_path.stat().st_size
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Length", str(size))
                        self.send_header("Content-Disposition", _content_disposition(item.name))
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        try:
                            with file_path.open("rb") as src:
                                while chunk := src.read(_CHUNK_SIZE):
                                    self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        return

                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

                def do_POST(self) -> None:  # noqa: N802
                    if not self._check_auth():
                        return
                    route = urllib.parse.urlsplit(self.path).path
                    if route == "/api/upload":
                        raw_len = self.headers.get("Content-Length")
                        try:
                            total = int(raw_len or "")
                        except ValueError:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                            return
                        if total < 0:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                            return

                        raw_name = urllib.parse.unquote(self.headers.get("X-File-Name", "file.bin"))
                        safe_name = sanitize_drop_filename(raw_name)
                        with server_ref._lock:
                            folder = server_ref.save_dir

                        dest, stream = _open_unique_file(folder, safe_name)
                        remaining = total
                        written = 0
                        try:
                            with stream:
                                while remaining > 0:
                                    chunk = self.rfile.read(min(_CHUNK_SIZE, remaining))
                                    if not chunk:
                                        raise ConnectionResetError("Incomplete upload")
                                    stream.write(chunk)
                                    remaining -= len(chunk)
                                    written += len(chunk)
                        except Exception as exc:
                            dest.unlink(missing_ok=True)
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                            return

                        entry = ReceivedFile(
                            id=uuid4().hex[:12],
                            name=dest.name,
                            path=str(dest),
                            size_bytes=written,
                            received_at=datetime.now().strftime("%H:%M:%S"),
                            is_studio_compatible=dest.suffix.lower() in STUDIO_EXTENSIONS,
                        )
                        payload = asdict(entry)
                        with server_ref._lock:
                            server_ref.received_files.insert(0, entry)
                        server_ref._emit("received_file", payload)
                        self._send_json(HTTPStatus.OK, payload)
                        return

                    if route == "/api/text":
                        raw_len = self.headers.get("Content-Length")
                        try:
                            total = int(raw_len or "0")
                        except ValueError:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                            return
                        if not 0 < total <= 131072:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid text payload size"})
                            return
                        raw_body = self.rfile.read(total)
                        try:
                            data = json.loads(raw_body.decode("utf-8"))
                            note = server_ref.add_text(data.get("text", ""), sender="phone")
                        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                            return
                        server_ref._emit("received_text", note)
                        self._send_json(HTTPStatus.OK, note)
                        return

                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            httpd = _QuietThreadingHTTPServer((bind_host, port), Handler)
            self._httpd = httpd
            self.token = token
            self.port = int(httpd.server_address[1])
            self.lan_ip = "127.0.0.1" if bind_host == "127.0.0.1" else detect_lan_ip()
            self.url = f"http://{self.lan_ip}:{self.port}/?t={token}"
            self.qr_data_url = qr_svg_data_url(self.url)
            self.connected_clients.clear()
            thread = threading.Thread(
                target=httpd.serve_forever,
                kwargs={"poll_interval": 0.25},
                name="local-drop-http",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return self.snapshot()

    def stop(self) -> None:
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
            self.token = ""
            self.url = ""
            self.qr_data_url = ""
            self.port = 0
            self.connected_clients.clear()
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=1.5)
            self._emit("stopped", {})
