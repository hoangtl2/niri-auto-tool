"""Offline-capable LAN HTTP server and QR session manager for Local Drop."""

from __future__ import annotations

import html
import ipaddress
import json
import math
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.parse
from collections import OrderedDict, deque
from dataclasses import asdict, dataclass
from datetime import datetime
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO, Callable
from uuid import uuid4

from .pdf_studio import IMAGE_TYPES
from .qr import qr_svg_data_url

STUDIO_EXTENSIONS = IMAGE_TYPES | {".pdf"}
PREVIEW_IMAGE_EXTS = IMAGE_TYPES | {".gif"}
PREVIEW_EXTS = PREVIEW_IMAGE_EXTS | {".pdf"}
_THUMB_CACHE_SIZE = 48
_CHUNK_SIZE = 65536
_MAX_NOTES = 30
_MAX_TEXT_CHARS = 65536
_PIN_FAILURE_LIMIT = 5
_PIN_WINDOW_SECONDS = 60
_PIN_FAILURE_BUCKETS_MAX = 256
_CLIENT_TRACKING_MAX = 256
_COOKIE_ATTRIBUTES = "; HttpOnly; SameSite=Strict; Path=/"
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

    entries = _interface_ips()
    return entries[0]["ip"] if entries else "127.0.0.1"


def _interface_ips() -> list[dict]:
    try:
        output = subprocess.check_output(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                                         text=True, timeout=1.5, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    entries = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[2] != "inet":
            continue
        iface = parts[1].partition("@")[0]
        try:
            addr = ipaddress.IPv4Interface(parts[3]).ip
        except ValueError:
            continue
        if addr.is_loopback or addr.is_link_local or addr.is_unspecified or addr.is_multicast:
            continue
        if iface.startswith("wl"):
            rank = 0
        elif iface.startswith(("en", "eth", "usb")):
            rank = 1
        elif iface.startswith(_VIRTUAL_IFACE_PREFIXES):
            rank = 3
        else:
            rank = 2
        entries.append((rank, iface, str(addr)))
    unique = {}
    for _, iface, ip in sorted(entries):
        unique.setdefault(ip, {"ip": ip, "iface": iface})
    return list(unique.values())


def list_lan_ips() -> list[dict]:
    return _interface_ips() or [{"ip": detect_lan_ip(), "iface": ""}]


def valid_http_url(url: str) -> bool:
    if not isinstance(url, str) or re.search(r'[\s\x00-\x1f\x7f\\<>"\x60]', url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        parsed.port  # Reject malformed or out-of-range ports.
        host = parsed.hostname
        if ":" in host:
            ipaddress.IPv6Address(host)
        else:
            labels = host.rstrip(".").encode("idna").decode("ascii").split(".")
            if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label, re.I) for label in labels):
                return False
    except (ValueError, UnicodeError):
        return False
    return True


def extract_first_http_url(text: str) -> str | None:
    for match in re.finditer(r"""\bhttps?://[^\s<>"']+""", text, re.I):
        url = match[0].rstrip(".,;!")
        for left, right in [("(", ")"), ("[", "]")]:
            while url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1]
        if valid_http_url(url):
            return url
    return None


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
    has_preview: bool = False


@dataclass
class ReceivedFile:
    id: str
    name: str
    path: str
    size_bytes: int
    received_at: str
    is_studio_compatible: bool
    has_preview: bool = False


@dataclass
class DropNote:
    id: str
    sender: str
    text: str
    created_at: str
    url: str | None = None


def _render_thumbnail(path: Path) -> bytes | None:
    suffix = path.suffix.lower()
    if suffix in PREVIEW_IMAGE_EXTS:
        try:
            from contextlib import closing
            from PIL import Image, ImageOps
        except ImportError:
            return None

        scaled = image = converted = background = None
        try:
            with closing(Image.open(path)) as source:
                # Decode JPEGs at reduced DCT scale before pixel allocation (up to 64x less RAM).
                if source.format == "JPEG":
                    source.draft("RGB", (320, 320))
                if source.mode in ("1", "I", "I;16", "I;16B", "I;16L", "F"):
                    scaled = source.convert("RGB")
                    target = scaled
                else:
                    target = source
                # Downscale before EXIF transpose and color conversion so heavy photos never
                # allocate multiple full-resolution pixel buffers.
                target.thumbnail((160, 160), Image.Resampling.LANCZOS)
                image = ImageOps.exif_transpose(target)
                if image is target:
                    image = target.copy()
            if image.has_transparency_data:
                if image.mode != "RGBA":
                    converted = image.convert("RGBA")
            elif image.mode != "RGB":
                converted = image.convert("RGB")
            current = converted or image
            if max(current.size) > 160:
                current.thumbnail((160, 160), Image.Resampling.LANCZOS)
            if current.mode == "RGBA":
                background = Image.new("RGB", current.size, "white")
                background.paste(current, mask=current.getchannel("A"))
                current = background
            with BytesIO() as output:
                current.save(output, format="JPEG", quality=76)
                return output.getvalue()
        except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError):
            return None
        finally:
            for stage in (background, converted, image, scaled):
                if stage is not None:
                    stage.close()
    if suffix == ".pdf":
        try:
            with TemporaryDirectory() as tmp:
                output = Path(tmp) / "thumb"
                subprocess.run(
                    ["pdftoppm", "-f", "1", "-l", "1", "-singlefile", "-jpeg",
                     "-jpegopt", "quality=76", "-scale-to", "160", str(path), str(output)],
                    check=True, timeout=5, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return output.with_suffix(".jpg").read_bytes()
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def _render_mobile_html(lang: str, host_label: str, reason: str | None = None) -> str:
    en = lang == "en"
    copy = {
        "title": "Local Drop · Niri Auto Tool",
        "subtitle": f"Connected to {host_label}" if en else f"Đã kết nối với {host_label}",
        "gateTitle": "Public Wi-Fi Protection" if en else "Bảo vệ trên Wi-Fi công cộng",
        "checkingAccess": "Checking access…" if en else "Đang kiểm tra quyền truy cập…",
        "pin_required": "Enter the 6-digit PIN shown on the laptop." if en else "Nhập mã PIN 6 chữ số hiển thị trên laptop.",
        "approval_pending": "Waiting for laptop approval…" if en else "Đang chờ laptop phê duyệt…",
        "approval_denied": "The laptop denied access." if en else "Laptop đã từ chối quyền truy cập.",
        "pinLabel": "PIN" if en else "Mã PIN",
        "pinSubmit": "Unlock" if en else "Mở khóa",
        "pinInvalid": "Incorrect PIN." if en else "Mã PIN không đúng.",
        "pinRetry": "Too many attempts. Try again in {seconds} s." if en else "Quá nhiều lần thử. Hãy thử lại sau {seconds} giây.",
        "accessError": "Connection unavailable. If Local Drop was restarted, scan the new QR code." if en else "Không thể kết nối. Nếu Local Drop đã khởi động lại, hãy quét mã QR mới.",
        "sendTitle": "Send files to Laptop" if en else "Gửi tệp lên Laptop",
        "sendHint": "Original quality · Photos, videos, PDFs, any file" if en else "Giữ nguyên chất lượng gốc · Ảnh, video, PDF, mọi tệp",
        "pickBtn": "Choose files or photos" if en else "Chọn ảnh hoặc tệp",
        "textTitle": "Quick Text / Link" if en else "Gửi nhanh chữ / liên kết",
        "textPh": "Paste a link or short note to send to Laptop…" if en else "Dán liên kết hoặc ghi chú để gửi lên Laptop…",
        "sendText": "Send" if en else "Gửi",
        "clipTitle": "Clipboard Sync" if en else "Đồng bộ Clipboard",
        "clipEmpty": "No clipboard text synced yet." if en else "Chưa có nội dung Clipboard được đồng bộ.",
        "clipCopy": "Copy Laptop Clipboard" if en else "Sao chép từ Laptop",
        "clipSend": "Send Phone Clipboard" if en else "Gửi Clipboard điện thoại",
        "clipPaste": "Paste clipboard text here" if en else "Dán nội dung Clipboard vào đây",
        "clipBlank": "The clipboard contains no text." if en else "Bộ nhớ tạm không có văn bản.",
        "clipCopyError": "Could not copy to the clipboard." if en else "Không thể sao chép vào bộ nhớ tạm.",
        "clipSendError": "Could not sync the clipboard." if en else "Không thể đồng bộ Clipboard.",
        "clipSent": "Clipboard synced." if en else "Đã đồng bộ Clipboard.",
        "fromLaptop": "Files from Laptop" if en else "Tệp từ Laptop",
        "emptyShared": "No files shared from Laptop yet." if en else "Laptop chưa chia sẻ tệp nào.",
        "download": "Download" if en else "Tải về",
        "notesTitle": "Recent Notes" if en else "Ghi chú gần đây",
        "emptyNotes": "No notes yet." if en else "Chưa có ghi chú nào.",
        "openLink": "Open" if en else "Mở",
        "downloadAll": "Download All (.zip)" if en else "Tải tất cả (.zip)",
        "copyBtn": "Copy" if en else "Sao chép",
        "copied": "Copied!" if en else "Đã sao chép!",
        "uploading": "Uploading" if en else "Đang gửi",
        "uploadedOk": "Sent!" if en else "Đã gửi xong!",
        "uploadErr": "Upload failed" if en else "Gửi thất bại",
        "pause": "Pause" if en else "Tạm dừng",
        "resume": "Resume" if en else "Tiếp tục",
        "cancelUpload": "Stop sending" if en else "Dừng gửi",
        "uploadCanceled": "Stopped sending" if en else "Đã dừng gửi",
        "confirmed": "Confirmed by laptop" if en else "Laptop đã xác nhận",
        "remaining": "Remaining" if en else "Còn khoảng",
        "phone": "Phone" if en else "Điện thoại",
        "laptop": "Laptop",
    }
    strings_json = json.dumps(copy, ensure_ascii=False).replace("<", "\\u003c")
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
    --panel: rgba(20,28,39,0.92);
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
  .file-input {{
    position: fixed; top: -9999px; left: -9999px;
    width: 1px; height: 1px; opacity: 0; pointer-events: none;
  }}
  #fileInput:focus-visible + #pickBtn {{ outline: 2px solid var(--accent); outline-offset: 2px; }}
  textarea {{
    width: 100%; min-height: 74px; border-radius: 12px; padding: 11px;
    border: 1px solid var(--border); background: rgba(0,0,0,0.28);
    color: var(--text); font: inherit; resize: vertical;
  }}
  .row {{ display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 10px 0; border-top: 1px solid rgba(255,255,255,0.08); }}
  .row:first-child {{ border-top: 0; padding-top: 2px; }}
  .thumb {{
    width: 44px; height: 44px; flex: none; object-fit: cover;
    border: 1px solid var(--border); border-radius: 10px; background: var(--bg);
  }}
  .meta {{ min-width: 0; flex: 1; }}
  .name {{ font-weight: 600; overflow-wrap: anywhere; }}
  .sub {{ color: var(--muted); font-size: 12px; }}
  .progress-wrap {{ margin-top: 12px; display: grid; gap: 6px; }}
  [hidden] {{ display: none !important; }}
  .track {{ height: 6px; border-radius: 999px; background: rgba(255,255,255,0.1); overflow: hidden; }}
  .bar {{ height: 100%; transform-origin: left; transform: scaleX(0); background: var(--accent); }}
  #cancelUpload {{ margin-top: 12px; color: var(--red); }}
  #progLabel {{ overflow-wrap: anywhere; }}
  .pill {{ display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 999px; background: rgba(112,181,217,0.18); color: var(--accent); margin-right: 6px; }}
  .status-msg {{ margin-top: 8px; font-size: 13px; min-height: 18px; }}
  .clip-preview {{ padding: 10px 12px; border: 1px solid var(--border); border-radius: 12px; background: rgba(0,0,0,.22); }}
  .clip-text {{ margin: 0; max-height: 5.92em; overflow: auto; overflow-wrap: anywhere; white-space: pre-wrap; }}
  .clip-preview .pill {{ margin-bottom: 5px; }}
  .clip-preview .pill.phone {{ color: var(--green); background: rgba(108,196,155,.16); }}
  .clip-actions {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }}
  .clip-actions .btn {{ flex: 1 1 12rem; font-size: 13px; }}
  .clip-actions .btn.primary {{ width: auto; margin-top: 0; }}
  .clip-actions .btn:disabled {{ opacity: .5; cursor: default; }}
  #clipPasteBox {{ margin-top: 10px; }}
  #clipInput {{ margin-top: 4px; }}
  #clipStatus:empty {{ display: none; }}
  .gate {{
    background: linear-gradient(145deg, rgba(112,181,217,.16), var(--panel) 65%);
    box-shadow: inset 0 1px 0 rgba(255,255,255,.12), 0 16px 36px rgba(0,0,0,.22);
  }}
  #pinForm {{ margin-top: 12px; }}
  #pinInput {{
    display: block; width: 100%; margin-top: 4px; padding: 10px 12px;
    border: 1px solid var(--border); border-radius: 12px; background: rgba(0,0,0,.28);
    color: var(--text); font: 600 20px ui-monospace, monospace; letter-spacing: .16em;
  }}
  #pinStatus {{ margin-bottom: 0; color: var(--red); }}
  #pinStatus:empty {{ display: none; }}
</style>
</head>
<body>
<div class="wrap">
  <section class="card">
    <h1>Local Drop</h1>
    <p class="muted">{safe_sub}</p>
  </section>

  <section id="accessGate" class="card gate" aria-labelledby="gateTitle">
    <h2 id="gateTitle">{html.escape(copy["gateTitle"])}</h2>
    <p id="accessStatus" class="muted" role="status">{html.escape(copy[reason or "checkingAccess"])}</p>
    <form id="pinForm"{"" if reason == "pin_required" else " hidden"}>
      <label for="pinInput" class="muted">{html.escape(copy["pinLabel"])}</label>
      <input id="pinInput" type="password" inputmode="numeric" autocomplete="off"
             pattern="[0-9]{{6}}" maxlength="6" required>
      <button id="pinSubmit" class="btn primary" type="submit">{html.escape(copy["pinSubmit"])}</button>
      <p id="pinStatus" class="status-msg" role="status"></p>
    </form>
  </section>

  <div id="dropContent" class="wrap" hidden>
  <section class="card">
    <h2>{html.escape(copy["sendTitle"])}</h2>
    <p class="muted">{html.escape(copy["sendHint"])}</p>
    <input id="fileInput" class="file-input" type="file" multiple>
    <label id="pickBtn" class="btn primary" for="fileInput">{html.escape(copy["pickBtn"])}</label>
    <div id="progWrap" class="progress-wrap" hidden>
      <div class="sub" id="progLabel"></div>
      <div class="track" id="uploadMeter" role="progressbar" aria-labelledby="progLabel" aria-valuenow="0"><div class="bar" id="progBar"></div></div>
      <button id="pauseUpload" class="btn" type="button" hidden></button>
      <button id="cancelUpload" class="btn" type="button">{html.escape(copy["cancelUpload"])}</button>
    </div>
    <div id="uploadMsg" class="status-msg muted" role="status"></div>
  </section>

  <section class="card" aria-labelledby="clipTitle">
    <h2 id="clipTitle">{html.escape(copy["clipTitle"])}</h2>
    <div id="clipPreview" class="clip-preview">
      <span id="clipSender" class="pill" hidden></span>
      <p id="clipText" class="clip-text muted">{html.escape(copy["clipEmpty"])}</p>
    </div>
    <div id="clipPasteBox" hidden>
      <label for="clipInput" class="muted">{html.escape(copy["clipPaste"])}</label>
      <textarea id="clipInput" rows="2"></textarea>
    </div>
    <div class="clip-actions">
      <button id="clipCopyBtn" class="btn" type="button" disabled>{html.escape(copy["clipCopy"])}</button>
      <button id="clipSendBtn" class="btn primary" type="button">{html.escape(copy["clipSend"])}</button>
    </div>
    <div id="clipStatus" class="status-msg muted" role="status"></div>
  </section>

  <section class="card">
    <h2>{html.escape(copy["textTitle"])}</h2>
    <textarea id="noteInput" placeholder="{html.escape(copy["textPh"])}"></textarea>
    <button id="sendNoteBtn" class="btn primary" type="button">{html.escape(copy["sendText"])}</button>
  </section>

  <section class="card">
    <h2>{html.escape(copy["fromLaptop"])}</h2>
    <a id="downloadAll" class="btn sm" href="/api/download-all.zip" hidden>{html.escape(copy["downloadAll"])}</a>
    <div id="sharedList"></div>
  </section>

  <section class="card">
    <h2>{html.escape(copy["notesTitle"])}</h2>
    <div id="notesList"></div>
  </section>
  </div>
</div>
<script>
const T = {strings_json};
const $ = id => document.getElementById(id);
const fmtSize = b => b < 1048576 ? (b / 1024).toFixed(1) + " KB" : (b / 1048576).toFixed(2) + " MB";

async function copyText(text) {{
  try {{
    if (navigator.clipboard?.writeText) {{
      await navigator.clipboard.writeText(text);
      return true;
    }}
  }} catch {{}}
  return fallbackCopy(text);
}}

function fallbackCopy(text) {{
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.readOnly = true;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  const focused = document.activeElement;
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  try {{
    return document.execCommand("copy");
  }} catch {{
    return false;
  }} finally {{
    ta.remove();
    focused?.focus();
  }}
}}

// SubtleCrypto is usually unavailable on HTTP LAN origins.
const SHA_K = [0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
const SHA_K_INT = new Int32Array(SHA_K);
function sha256Block(src, off, w, st, k) {{
  for (let j = 0; j < 16; j++) {{
    const p = off + (j << 2);
    w[j] = (src[p] << 24) | (src[p + 1] << 16) | (src[p + 2] << 8) | src[p + 3];
  }}
  for (let j = 16; j < 64; j++) {{
    const x = w[j - 15], y = w[j - 2];
    const s0 = ((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3);
    const s1 = ((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10);
    w[j] = (w[j - 16] + s0 + w[j - 7] + s1) | 0;
  }}
  let a = st[0], b = st[1], c = st[2], d = st[3], e = st[4], f = st[5], g = st[6], z = st[7];
  for (let j = 0; j < 64; j++) {{
    const s1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
    const t1 = (z + s1 + ((e & f) ^ (~e & g)) + k[j] + w[j]) | 0;
    const s0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
    const t2 = (s0 + ((a & b) ^ (a & c) ^ (b & c))) | 0;
    z = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
  }}
  st[0] = (st[0] + a) | 0; st[1] = (st[1] + b) | 0; st[2] = (st[2] + c) | 0; st[3] = (st[3] + d) | 0;
  st[4] = (st[4] + e) | 0; st[5] = (st[5] + f) | 0; st[6] = (st[6] + g) | 0; st[7] = (st[7] + z) | 0;
}}
function sha256Tail(bytes, full, st, w, k) {{
  const n = bytes.length, rem = n - full, tailLen = rem < 56 ? 64 : 128;
  const tail = new Uint8Array(tailLen);
  if (rem) tail.set(bytes.subarray(full));
  tail[rem] = 0x80;
  const lo = (n << 3) >>> 0, hi = (n >>> 29) >>> 0;
  tail[tailLen - 8] = hi >>> 24; tail[tailLen - 7] = hi >>> 16; tail[tailLen - 6] = hi >>> 8; tail[tailLen - 5] = hi;
  tail[tailLen - 4] = lo >>> 24; tail[tailLen - 3] = lo >>> 16; tail[tailLen - 2] = lo >>> 8; tail[tailLen - 1] = lo;
  sha256Block(tail, 0, w, st, k);
  if (tailLen === 128) sha256Block(tail, 64, w, st, k);
  let out = "";
  for (let j = 0; j < 8; j++) out += (st[j] >>> 0).toString(16).padStart(8, "0");
  return out;
}}
async function sha256Main(bytes) {{
  const st = new Int32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19]);
  const w = new Int32Array(64), full = bytes.length & ~63;
  for (let i = 0; i < full; i += 64) {{
    if (i && (i & 131071) === 0) await new Promise(resolve => setTimeout(resolve, 0));
    sha256Block(bytes, i, w, st, SHA_K_INT);
  }}
  return sha256Tail(bytes, full, st, w, SHA_K_INT);
}}
let shaWorker = null, shaWorkerUrl = "", shaWorkerFailed = false, shaSeq = 0;
const shaPending = new Map();
function revokeShaWorkerUrl() {{
  if (shaWorkerUrl) {{
    try {{ URL.revokeObjectURL(shaWorkerUrl); }} catch {{}}
    shaWorkerUrl = "";
  }}
}}
function failShaWorker() {{
  shaWorkerFailed = true;
  revokeShaWorkerUrl();
  const old = shaWorker;
  shaWorker = null;
  try {{ old?.terminate(); }} catch {{}}
  for (const [, entry] of shaPending) {{
    clearTimeout(entry.timer);
    entry.resolve(null);
  }}
  shaPending.clear();
}}
function getShaWorker() {{
  if (shaWorkerFailed || typeof Worker === "undefined" || typeof URL === "undefined") return null;
  if (shaWorker) return shaWorker;
  try {{
    const code = "const K=new Int32Array(" + JSON.stringify(SHA_K) + ");" +
      sha256Block.toString() + ";" + sha256Tail.toString() + ";" +
      "self.onmessage=e=>{{const b=new Uint8Array(e.data.buf),w=new Int32Array(64)," +
      "st=new Int32Array([0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19])," +
      "full=b.length&~63;for(let i=0;i<full;i+=64)sha256Block(b,i,w,st,K);" +
      "self.postMessage({{id:e.data.id,hex:sha256Tail(b,full,st,w,K)}});}};";
    shaWorkerUrl = URL.createObjectURL(new Blob([code], {{type: "text/javascript"}}));
    shaWorker = new Worker(shaWorkerUrl);
    shaWorker.onmessage = e => {{
      revokeShaWorkerUrl();
      const entry = shaPending.get(e.data.id);
      if (entry) {{
        shaPending.delete(e.data.id);
        clearTimeout(entry.timer);
        entry.resolve(e.data.hex);
      }}
    }};
    shaWorker.onerror = failShaWorker;
    return shaWorker;
  }} catch {{
    failShaWorker();
    return null;
  }}
}}
async function checksum(blob) {{
  const input = await blob.arrayBuffer();
  if (crypto.subtle) {{
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", input));
    return [...digest].map(x => x.toString(16).padStart(2, "0")).join("");
  }}
  const worker = getShaWorker();
  if (worker) {{
    const hex = await new Promise(resolve => {{
      const id = ++shaSeq;
      const timer = setTimeout(() => {{
        if (shaPending.has(id)) failShaWorker();
      }}, 15000);
      shaPending.set(id, {{resolve, timer}});
      try {{
        worker.postMessage({{id, buf: input}}, [input]);
      }} catch {{
        clearTimeout(timer);
        shaPending.delete(id);
        resolve(null);
      }}
    }});
    if (hex) return hex;
    return sha256Main(new Uint8Array(await blob.arrayBuffer()));
  }}
  return sha256Main(new Uint8Array(input));
}}

let batch = null;
function uploadChunk(data, headers, onProgress, onHandle) {{
  return new Promise((resolve, reject) => {{
    const xhr = new XMLHttpRequest();
    onHandle(xhr);
    xhr.open("POST", "/api/chunk");
    for (const [k, v] of Object.entries(headers)) xhr.setRequestHeader(k, String(v));
    xhr.upload.onprogress = e => {{
      if (e.lengthComputable) onProgress(e.loaded);
    }};
    xhr.onload = () => {{
      if (xhr.status >= 200 && xhr.status < 300) {{
        try {{ resolve(JSON.parse(xhr.responseText)); }} catch {{ reject(new Error(T.uploadErr)); }}
      }} else {{
        const err = new Error(T.uploadErr);
        err.status = xhr.status;
        reject(err);
      }}
    }};
    xhr.onerror = () => reject(new Error(T.uploadErr));
    xhr.onabort = () => reject(new DOMException("Canceled", "AbortError"));
    xhr.send(data);
  }});
}}
async function uploadParts(file, idx, count) {{
  const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("");
  const token = batch;
  const start = performance.now();
  let offset = 0;
  const pause = $("pauseUpload");
  pause.hidden = false;
  pause.textContent = T.pause;
  let resume = null;
  function renderChunkProgress(sent) {{
    const clamped = Math.min(file.size, sent);
    const elapsed = performance.now() - start;
    const speed = clamped * 1000 / Math.max(1, elapsed);
    const left = speed > 0 ? Math.ceil((file.size - clamped) / speed) : 0;
    uploadProgress(Math.floor(100 * clamped / file.size));
    $("progLabel").textContent = T.uploading+" ("+(idx+1)+"/"+count+"): "+file.name+
      " · "+fmtSize(clamped)+" / "+fmtSize(file.size)+" · "+fmtSize(speed)+"/s"+
      (elapsed >= 1000 && speed > 0 && left > 0 ? " · "+T.remaining+" "+Math.floor(left/60)+":"+String(left%60).padStart(2,"0") : "");
  }}
  function toggle() {{
    if (token.paused && !resume) {{ token.paused = false; pause.textContent = T.pause; return; }}
    if (resume) {{
      const next = resume;
      resume = null;
      pause.textContent = T.pause;
      next();
    }} else {{
      token.paused = true;
      pause.textContent = T.resume;
      token.xhr?.abort();
    }}
  }}
  pause.onclick = toggle;
  token.cancel = () => {{
    token.xhr?.abort();
    if (resume) toggle();
  }};
  try {{
    while (offset < file.size) {{
      if (token.paused && !token.canceled) {{
        await new Promise(resolve => {{ resume = resolve; }});
        token.paused = false;
      }}
      if (token.canceled) throw new DOMException("Canceled", "AbortError");
      const data = file.slice(offset, offset + 4194304);
      const hash = await checksum(data);
      if (token.canceled || token.paused) continue;
      try {{
        const reply = await uploadChunk(
          data,
          {{"X-Upload-Id":id,"X-Offset":offset,"X-Size":file.size,"X-SHA256":hash,
            "X-File-Name":encodeURIComponent(file.name)}},
          loaded => {{ if (!token.canceled && !token.paused) renderChunkProgress(offset + loaded); }},
          xhr => {{ token.xhr = xhr; }},
        );
        token.xhr = null;
        offset = reply.offset;
        renderChunkProgress(offset);
      }} catch (error) {{
        token.xhr = null;
        if (error?.status === 403) {{
          scheduleConnect(0);
          throw error;
        }}
        if (!token.canceled) {{
          token.paused = true;
          pause.textContent = T.resume;
          if (error.name !== "AbortError") $("progLabel").textContent = T.uploadErr+" · "+file.name;
        }}
      }}
    }}
  }} finally {{
    token.xhr = null;
    pause.hidden = true;
    token.cancel = null;
    if (token.canceled) fetch("/api/chunk",{{method:"POST",headers:{{"X-Upload-Id":id,"X-Cancel":"1"}}}}).catch(()=>{{}});
  }}
}}

let activeUpload = null;
function uploadProgress(pct) {{
  $("progBar").style.transform = `scaleX(${{pct / 100}})`;
  $("uploadMeter").setAttribute("aria-valuenow", pct);
}}

function uploadOne(file, idx, total) {{
  return new Promise((resolve, reject) => {{
    const started = performance.now();
    const xhr = new XMLHttpRequest();
    activeUpload = xhr;
    xhr.open("POST", "/api/upload");
    xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
    xhr.upload.onprogress = e => {{
      if (!e.lengthComputable || !e.total || activeUpload !== xhr) return;
      const elapsed = performance.now() - started;
      const pct = Math.floor((100 * e.loaded) / e.total);
      const speed = e.loaded * 1000 / Math.max(1, elapsed);
      const seconds = Math.ceil((e.total - e.loaded) / speed);
      const eta = elapsed >= 1000 && speed && seconds > 0
        ? ` · ${{T.remaining}} ${{Math.floor(seconds / 60)}}:${{String(seconds % 60).padStart(2, "0")}}` : "";
      uploadProgress(pct);
      $("progLabel").textContent = `${{T.uploading}} (${{idx + 1}}/${{total}}): ${{file.name}} · ${{pct}}% · ${{fmtSize(speed)}}/s${{eta}}`;
    }};
    xhr.onload = () => {{
      if (xhr.status >= 200 && xhr.status < 300) resolve();
      else {{
        if (xhr.status === 403) scheduleConnect(0);
        reject();
      }}
    }};
    xhr.onerror = () => reject();
    xhr.onabort = () => reject(new DOMException("Canceled", "AbortError"));
    xhr.send(file);
  }});
}}

$("cancelUpload").onclick = () => {{
  if (!batch) return;
  batch.canceled = true;
  batch.cancel?.();
  activeUpload?.abort();
}};
$("fileInput").onchange = async () => {{
  const files = [...$("fileInput").files];
  if (batch || !files.length) return;
  batch = {{canceled:false}};
  $("fileInput").disabled = true;
  $("pickBtn").hidden = true;
  $("progWrap").hidden = false;
  $("uploadMsg").textContent = "";
  let ok = 0;
  try {{
    for (let i = 0; i < files.length; i++) {{
      uploadProgress(0);
      $("progLabel").textContent = `${{T.uploading}} (${{i + 1}}/${{files.length}}): ${{files[i].name}}`;
      if (batch.canceled) throw new DOMException("Canceled", "AbortError");
      if (files[i].size > 4194304) await uploadParts(files[i], i, files.length);
      else await uploadOne(files[i], i, files.length);
      ok++;
    }}
    $("uploadMsg").style.color = "var(--green)";
    $("uploadMsg").textContent = `${{T.uploadedOk}} (${{ok}}/${{files.length}})`;
  }} catch (error) {{
    $("uploadMsg").style.color = "var(--red)";
    const reason = error?.name === "AbortError" ? T.uploadCanceled : T.uploadErr;
    $("uploadMsg").textContent = `${{reason}} · ${{T.confirmed}} ${{ok}}/${{files.length}}`;
  }} finally {{
    batch = null;
    activeUpload = null;
    $("progWrap").hidden = true;
    $("fileInput").disabled = false;
    $("pickBtn").hidden = false;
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
    }}
  }} finally {{
    $("sendNoteBtn").disabled = false;
  }}
}};

let syncedClipboard = "";
$("clipCopyBtn").onclick = async () => {{
  if (!syncedClipboard) return;
  $("clipStatus").textContent = await copyText(syncedClipboard) ? T.copied : T.clipCopyError;
}};

$("clipSendBtn").onclick = async () => {{
  const send = $("clipSendBtn");
  const pasteBox = $("clipPasteBox");
  const input = $("clipInput");
  const status = $("clipStatus");
  send.disabled = true;
  status.textContent = "";
  try {{
    let text;
    if (!pasteBox.hidden) {{
      text = input.value;
    }} else {{
      try {{
        text = await navigator.clipboard.readText();
      }} catch {{
        pasteBox.hidden = false;
        input.focus();
        return;
      }}
    }}
    if (!text.trim()) {{
      status.textContent = T.clipBlank;
      return;
    }}
    const res = await fetch("/api/clipboard", {{
      method: "POST",
      headers: {{"Content-Type": "application/json"}},
      body: JSON.stringify({{text}}),
    }});
    if (!res.ok) throw new Error();
    input.value = "";
    pasteBox.hidden = true;
    status.textContent = T.clipSent;
  }} catch {{
    status.textContent = T.clipSendError;
  }} finally {{
    send.disabled = false;
  }}
}};

let lastSharedSig = null, lastNotesSig = null;
function applyState(data) {{
    const clip = data.clipboard;
    syncedClipboard = clip?.text || "";
    const sender = $("clipSender");
    sender.hidden = !syncedClipboard;
    sender.classList.toggle("phone", clip?.sender === "phone");
    sender.textContent = clip?.sender === "phone" ? T.phone : T.laptop;
    const preview = $("clipText");
    preview.classList.toggle("muted", !syncedClipboard);
    preview.textContent = syncedClipboard.length > 360
      ? syncedClipboard.slice(0, 360) + "…" : syncedClipboard || T.clipEmpty;
    $("clipCopyBtn").disabled = !syncedClipboard;

    const shared = data.shared || [];
    $("downloadAll").hidden = shared.length < 2;
    const sharedSig = shared.map(f => `${{f.id}}\\x1f${{f.name}}\\x1f${{f.size_bytes}}\\x1f${{f.has_preview ? 1 : 0}}`).join("\\x1e");
    if (sharedSig !== lastSharedSig) {{
      lastSharedSig = sharedSig;
      const sharedBox = $("sharedList");
      sharedBox.replaceChildren();
      if (!shared.length) {{
        const p = document.createElement("p");
        p.className = "muted";
        p.textContent = T.emptyShared;
        sharedBox.appendChild(p);
      }} else {{
        for (const f of shared) {{
          const row = document.createElement("div");
          row.className = "row";
          if (f.has_preview) {{
            const thumb = document.createElement("img");
            thumb.className = "thumb";
            thumb.loading = "lazy";
            thumb.decoding = "async";
            thumb.alt = "";
            thumb.src = "/api/thumb/shared/" + encodeURIComponent(f.id);
            row.append(thumb);
          }}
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
    }}

    const notes = data.notes || [];
    const notesSig = notes.map(n => `${{n.id}}\\x1f${{n.sender}}\\x1f${{n.text}}\\x1f${{n.url || ""}}`).join("\\x1e");
    if (notesSig !== lastNotesSig) {{
      lastNotesSig = notesSig;
      const notesBox = $("notesList");
      notesBox.replaceChildren();
      if (!notes.length) {{
        const p = document.createElement("p");
        p.className = "muted";
        p.textContent = T.emptyNotes;
        notesBox.appendChild(p);
      }} else {{
        for (const n of notes) {{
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
          btn.onclick = async () => {{
            if (!await copyText(n.text)) return;
            btn.textContent = T.copied;
            setTimeout(() => {{ btn.textContent = T.copyBtn; }}, 1500);
          }};
          row.append(meta, btn);
          if (n.url) {{
            const link = document.createElement("a");
            link.className = "btn sm";
            link.href = n.url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = T.openLink;
            row.appendChild(link);
          }}
          notesBox.appendChild(row);
        }}
      }}
    }}
}}

function showGate(reason) {{
  if (!$("dropContent").hidden) {{
    $("dropContent").hidden = true;
    applyState({{shared: [], notes: []}});
    $("clipStatus").textContent = "";
  }}
  $("accessGate").hidden = false;
  $("accessStatus").textContent = T[reason] || T.accessError;
  $("pinForm").hidden = reason !== "pin_required";
}}

let connectTimer = 0, activeStream = null, streamFailures = 0, connecting = false;
function scheduleConnect(delay = 1500, allowStream = true) {{
  if (connectTimer) {{ clearTimeout(connectTimer); connectTimer = 0; }}
  connectTimer = setTimeout(() => {{
    connectTimer = 0;
    connect(allowStream);
  }}, delay);
}}

$("pinForm").onsubmit = async event => {{
  event.preventDefault();
  const button = $("pinSubmit");
  const input = $("pinInput");
  const status = $("pinStatus");
  button.disabled = true;
  status.textContent = "";
  try {{
    const res = await fetch("/api/pin", {{
      method: "POST",
      headers: {{"Content-Type": "application/json"}},
      body: JSON.stringify({{pin: input.value}}),
    }});
    if (res.ok) {{
      input.value = "";
      scheduleConnect(0, true);
    }} else if (res.status === 429) {{
      const data = await res.json();
      status.textContent = T.pinRetry.replace("{{seconds}}", data.retry_after);
    }} else {{
      status.textContent = res.status === 403 ? T.pinInvalid : T.accessError;
    }}
  }} catch {{
    status.textContent = T.accessError;
  }} finally {{
    button.disabled = false;
  }}
}};

async function connect(allowStream = true) {{
  if (connecting) return;
  connecting = true;
  try {{
    const auth = await fetch("/api/auth/status", {{cache: "no-store"}});
    if (!auth.ok) throw new Error();
    const access = await auth.json();
    if (access.ok) {{
      const res = await fetch("/api/state", {{cache: "no-store"}});
      const state = await res.json();
      if (res.ok) {{
        applyState(state);
        $("accessGate").hidden = true;
        $("dropContent").hidden = false;
        if (allowStream && window.EventSource && streamFailures < 3) {{
          if (activeStream) {{ activeStream.close(); activeStream = null; }}
          const stream = new EventSource("/api/events");
          activeStream = stream;
          let receivedState = false;
          stream.addEventListener("state", ev => {{
            receivedState = true;
            streamFailures = 0;
            applyState(JSON.parse(ev.data));
          }});
          stream.onerror = () => {{
            if (activeStream === stream) activeStream = null;
            stream.close();
            if (!receivedState) streamFailures++;
            // Reconnect quietly on mobile background/picker pauses without hiding active UI.
            scheduleConnect(1200, streamFailures < 3);
          }};
          return;
        }}
      }} else showGate(state.reason);
    }} else showGate(access.reason);
  }} catch {{
    showGate();
  }} finally {{
    connecting = false;
  }}
  scheduleConnect(1500, allowStream);
}}
document.addEventListener("visibilitychange", () => {{
  if (document.visibilityState === "visible" && !activeStream) {{
    streamFailures = 0;
    scheduleConnect(0, true);
  }}
}});
connect();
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
        *,
        require_pin: bool = False,
        approve_clients: bool = False,
    ) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._state_version = 0
        self._event_frame = None
        self._addresses = []
        self._addresses_due = 0
        self._transfers = {}
        self._thumb_cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        self._thumb_inflight: dict[tuple[str, str], list] = {}
        self._thumb_generation = 0
        self._thumb_limit = _THUMB_CACHE_SIZE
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
        self.clipboard_text = ""
        self.clipboard_sender = ""
        self.clipboard_updated_at = ""
        self.connected_clients: set[str] = set()
        self.require_pin = require_pin
        self.approve_clients = approve_clients
        self.pin_code = ""
        self.pin_token = ""
        self.pending_clients: dict[str, dict] = {}
        self.approved_clients: dict[str, dict] = {}
        self.denied_clients: set[str] = set()
        self._pin_failures: OrderedDict[str, deque[float]] = OrderedDict()
        self._httpd: _QuietThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        if require_pin:
            self.regenerate_pin()

    @property
    def is_running(self) -> bool:
        return self._httpd is not None

    def set_save_dir(self, folder: Path) -> None:
        with self._lock:
            self.save_dir = Path(folder).expanduser()

    def _notify_state_changed(self):
        with self._cond:
            self._state_version += 1
            self._event_frame = None
            self._cond.notify_all()

    def set_lang(self, lang: str) -> None:
        with self._lock:
            self.lang = "en" if lang == "en" else "vi"
            self._notify_state_changed()

    def set_security(self, *, require_pin: bool | None = None, approve_clients: bool | None = None) -> None:
        with self._lock:
            if require_pin is not None and require_pin != self.require_pin:
                self.require_pin = require_pin
                if require_pin:
                    self.regenerate_pin()
                else:
                    self.pin_code = self.pin_token = ""
            if approve_clients is not None and approve_clients != self.approve_clients:
                self.approve_clients = approve_clients
                self._clear_clients()
            self._notify_state_changed()

    def regenerate_pin(self) -> None:
        with self._lock:
            if self.is_running or self.require_pin:
                self.pin_code = f"{secrets.randbelow(1_000_000):06d}"
                self.pin_token = secrets.token_urlsafe(32)
                self._notify_state_changed()

    def approve_client(self, client_id: str) -> None:
        with self._lock:
            client = self.pending_clients.pop(client_id, None)
            if client is not None:
                self.approved_clients[client_id] = client
                self._notify_state_changed()

    def deny_client(self, client_id: str) -> None:
        with self._lock:
            if (self.pending_clients.pop(client_id, None) is not None
                    or self.approved_clients.pop(client_id, None) is not None):
                self.denied_clients.add(client_id)
                self._notify_state_changed()

    def _clear_clients(self) -> None:
        self.pending_clients.clear()
        self.approved_clients.clear()
        self.denied_clients.clear()

    def _access_reason(self, client_id: str, pin_cookie: str) -> str | None:
        if self.approve_clients and client_id in self.denied_clients:
            return "approval_denied"
        if self.require_pin and not (self.pin_token and pin_cookie.isascii()
                                     and secrets.compare_digest(pin_cookie, self.pin_token)):
            return "pin_required"
        if self.approve_clients and client_id not in self.approved_clients:
            return "approval_pending"
        return None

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
                    has_preview=p.suffix.lower() in PREVIEW_EXTS,
                )

                existing_paths[resolved] = entry
                added.append(entry)
            if added:
                self.shared_files[:0] = reversed(added)
                self._notify_state_changed()
            return [asdict(entry) for entry in added]

    def unshare_file(self, file_id: str) -> None:
        with self._lock:
            self.shared_files = [item for item in self.shared_files if item.id != file_id]
            self._thumb_cache.pop(("shared", file_id), None)
            self._notify_state_changed()

    def add_text(self, text: str, sender: str = "laptop") -> dict:
        cleaned = str(text).strip()[:_MAX_TEXT_CHARS]
        if not cleaned:
            raise ValueError("Nội dung đang trống.")
        note = DropNote(
            id=uuid4().hex[:12],
            sender="phone" if sender == "phone" else "laptop",
            text=cleaned,
            url=extract_first_http_url(cleaned),
            created_at=datetime.now().strftime("%H:%M:%S"),
        )
        with self._lock:
            self.notes.insert(0, note)
            del self.notes[_MAX_NOTES:]
            self._notify_state_changed()
        return asdict(note)

    def set_clipboard(self, text: str, sender: str = "laptop") -> dict:
        cleaned = str(text)[:_MAX_TEXT_CHARS]
        if not cleaned.strip():
            raise ValueError("Bộ nhớ tạm đang trống.")
        cleaned.encode("utf-8")  # Reject invalid Unicode before it reaches JSON responses or SSE.
        with self._lock:
            self.clipboard_text = cleaned
            self.clipboard_sender = "phone" if sender == "phone" else "laptop"
            self.clipboard_updated_at = datetime.now().strftime("%H:%M:%S")
            self._notify_state_changed()
            return self._clipboard_state()

    def _clipboard_state(self) -> dict:
        with self._lock:
            return {
                "text": self.clipboard_text,
                "sender": self.clipboard_sender,
                "updated_at": self.clipboard_updated_at,
            }

    def clear_shared(self) -> None:
        with self._lock:
            for item in self.shared_files:
                self._thumb_cache.pop(("shared", item.id), None)
            self.shared_files.clear()
            self._notify_state_changed()

    def _remove_item(self, items, item_id):
        with self._lock:
            for i, item in enumerate(items):
                if item.id == item_id:
                    del items[i]
                    self._notify_state_changed()
                    return True
            return False

    def remove_received(self, file_id: str) -> bool:
        with self._lock:
            self._thumb_cache.pop(("received", file_id), None)
            return self._remove_item(self.received_files, file_id)

    def remove_note(self, note_id: str) -> bool:
        return self._remove_item(self.notes, note_id)

    def clear_history(self) -> None:
        with self._lock:
            for item in self.received_files:
                self._thumb_cache.pop(("received", item.id), None)
            self.received_files.clear()
            self.notes.clear()
            self.clipboard_text = self.clipboard_sender = self.clipboard_updated_at = ""
            self._notify_state_changed()

    def get_received(self, file_id: str) -> ReceivedFile | None:
        with self._lock:
            return next((item for item in self.received_files if item.id == file_id), None)

    def set_thumbnail_limit(self, limit):
        with self._lock:
            self._thumb_limit = max(1, limit)
            while len(self._thumb_cache) > self._thumb_limit:
                self._thumb_cache.popitem(last=False)

    def get_thumbnail(self, kind: str, file_id: str) -> bytes | None:
        if kind not in ("shared", "received"):
            return None
        key = (kind, file_id)
        while True:
            with self._lock:
                items = self.shared_files if kind == "shared" else self.received_files
                item = next((item for item in items if item.id == file_id), None)
                if item is None or not item.has_preview:
                    return None
                path = Path(item.path)
                try:
                    exists = path.is_file()
                except OSError:
                    exists = False
                if not exists:
                    self._thumb_cache.pop(key, None)
                    return None
                cached = self._thumb_cache.get(key)
                if cached is not None:
                    self._thumb_cache.move_to_end(key)
                    return cached
                inflight = self._thumb_inflight.get(key)
                if inflight is None:
                    inflight = [threading.Event(), None]
                    self._thumb_inflight[key] = inflight
                    generation = self._thumb_generation
                    break
            inflight[0].wait(timeout=15.0)
            return inflight[1]

        try:
            rendered = _render_thumbnail(path)
            if rendered is None:
                return None

            with self._lock:
                # A render in progress must not repopulate the cache after removal or stop.
                items = self.shared_files if kind == "shared" else self.received_files
                if generation != self._thumb_generation or item not in items:
                    return None
                thumbnail = self._thumb_cache.setdefault(key, rendered)
                self._thumb_cache.move_to_end(key)
                if len(self._thumb_cache) > self._thumb_limit:
                    self._thumb_cache.popitem(last=False)
                inflight[1] = thumbnail
                return thumbnail
        finally:
            with self._lock:
                if self._thumb_inflight.get(key) is inflight:
                    self._thumb_inflight.pop(key, None)
            inflight[0].set()

    def _public_state(self) -> dict:
        with self._lock:
            return {
                "shared": [
                    {"id": f.id, "name": f.name, "size_bytes": f.size_bytes, "added_at": f.added_at,
                     "has_preview": f.has_preview}
                    for f in self.shared_files
                ],
                "received": [
                    {"id": f.id, "name": f.name, "size_bytes": f.size_bytes, "received_at": f.received_at,
                     "has_preview": f.has_preview}
                    for f in self.received_files[:20]
                ],
                "notes": [asdict(n) for n in self.notes],
                "clipboard": self._clipboard_state(),
            }

    def set_lan_ip(self, ip: str) -> dict:
        address = str(ipaddress.IPv4Address(ip))
        with self._lock:
            if not self.is_running:
                raise ValueError("Local Drop is stopped")
            self._set_address(address)
            return self.snapshot()

    def _set_address(self, address):
        url = f"http://{address}:{self.port}/?t={self.token}"
        qr = qr_svg_data_url(url)
        self.lan_ip, self.url, self.qr_data_url = address, url, qr

    def snapshot(self) -> dict:
        with self._lock:
            if self.is_running and time.monotonic() >= self._addresses_due:
                self._addresses = list_lan_ips()
                self._addresses_due = time.monotonic() + 5
            return {
                "running": self.is_running,
                "url": self.url,
                "lan_ip": self.lan_ip,
                "lan_ips": [dict(a) for a in self._addresses] if self.is_running else [],
                "port": self.port,
                "qr_data_url": self.qr_data_url,
                "save_dir": str(self.save_dir),
                "shared": [asdict(f) for f in self.shared_files],
                "received": [asdict(f) for f in self.received_files],
                "notes": [asdict(n) for n in self.notes],
                "clipboard": self._clipboard_state(),
                "transfer": next(reversed(self._transfers.values()), None),
                "connected_clients": len(self.connected_clients),
                "require_pin": self.require_pin,
                "approve_clients": self.approve_clients,
                "pin_code": self.pin_code or None,
                "pending_clients": [dict(client) for client in self.pending_clients.values()],
                "approved_clients": [dict(client) for client in self.approved_clients.values()],
            }

    def start(self, bind_host: str = "0.0.0.0", port: int = 0) -> dict:
        with self._lock:
            if self._httpd is not None:
                return self.snapshot()
            token = secrets.token_urlsafe(12)
            from .drop_chunks import CHUNK, Uploads
            uploads = Uploads()
            server_ref = self

            class Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"
                timeout = 30

                def log_message(self, format, *args) -> None:  # noqa: A002, ARG002
                    return

                def _check_auth(self, *, bootstrap=False, protected=True) -> bool:
                    parsed = urllib.parse.urlsplit(self.path)
                    query_token = urllib.parse.parse_qs(parsed.query).get("t", [""])[0]
                    header_token = self.headers.get("X-Drop-Token", "")
                    cookies = SimpleCookie()
                    try:
                        cookies.load(self.headers.get("Cookie", ""))
                    except CookieError:
                        cookies.clear()

                    def cookie(name):
                        return cookies[name].value if name in cookies else ""

                    def valid(candidate):
                        return bool(candidate and candidate.isascii() and secrets.compare_digest(candidate, token))

                    explicit = valid(query_token) or valid(header_token)
                    self.has_token_cookie = valid(cookie("ld_token"))
                    if not (explicit or self.has_token_cookie):
                        self._forbidden()
                        return False

                    self.ip = str(self.client_address[0])
                    self.pin_cookie = cookie("ld_pin_ok")
                    self.client_id = cookie("ld_client")
                    if not re.fullmatch(r"[0-9a-f]{32}", self.client_id):
                        self.client_id = ""
                    self.new_client_cookie = ""
                    if bootstrap and not self.client_id:
                        self.client_id = self.new_client_cookie = uuid4().hex
                    elif "ld_client" not in cookies and explicit:
                        self.client_id = f"ip:{self.ip}"

                    pending = None
                    with server_ref._lock:
                        live = server_ref._httpd is httpd
                        if live:
                            newly_seen = (len(server_ref.connected_clients) < _CLIENT_TRACKING_MAX
                                          and self.ip not in server_ref.connected_clients)
                            if newly_seen:
                                server_ref.connected_clients.add(self.ip)
                            if (server_ref.approve_clients and self.client_id
                                    and len(server_ref.pending_clients) < _CLIENT_TRACKING_MAX
                                    and self.client_id not in server_ref.pending_clients
                                    and self.client_id not in server_ref.approved_clients
                                    and self.client_id not in server_ref.denied_clients):
                                pending = {"id": self.client_id, "ip": self.ip,
                                           "agent": self.headers.get("User-Agent", "")[:256],
                                           "requested_at": datetime.now().isoformat(timespec="seconds")}
                                server_ref.pending_clients[self.client_id] = pending
                            reason = self._access_reason() if protected else None
                            self.pin_session = server_ref.pin_token
                    if not live:
                        self._forbidden()
                        return False
                    if pending is not None:
                        server_ref._emit("client_pending", dict(pending))
                    elif newly_seen:
                        server_ref._emit("client", {"ip": self.ip})
                    if reason:
                        self._forbidden(reason)
                        return False
                    return True

                def _access_reason(self):
                    return server_ref._access_reason(self.client_id, self.pin_cookie)

                def _forbidden(self, reason=None):
                    # An early POST rejection leaves the request body unread.
                    if self.command == "POST":
                        self.close_connection = True
                    payload = {"error": "Forbidden"}
                    if reason:
                        payload["reason"] = reason
                    self._send_json(HTTPStatus.FORBIDDEN, payload)

                def _cookie_header(self, name, value):
                    return ("Set-Cookie", f"{name}={value}{_COOKIE_ATTRIBUTES}")

                def _bootstrap_headers(self, *, refresh_token=False):
                    headers = []
                    if refresh_token or not self.has_token_cookie:
                        headers.append(self._cookie_header("ld_token", token))
                    if self.new_client_cookie:
                        headers.append(self._cookie_header("ld_client", self.new_client_cookie))
                    return headers

                def _send_json(self, status_code: HTTPStatus, payload: dict, *, headers=()) -> None:
                    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(status_code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    for key, value in headers:
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(raw)

                def _verify_pin(self):
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                    except ValueError:
                        length = 0
                    if not 0 < length <= 1024:
                        self.close_connection = True
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid PIN payload size"})
                        return
                    try:
                        body = json.loads(self.rfile.read(length))
                        pin = body.get("pin") if isinstance(body, dict) else None
                    except (ValueError, RecursionError):
                        pin = None

                    headers = ()
                    with server_ref._lock:
                        if server_ref._httpd is not httpd:
                            status, payload = HTTPStatus.FORBIDDEN, {"error": "Forbidden"}
                        elif not server_ref.require_pin:
                            status, payload = HTTPStatus.OK, {"ok": True}
                        else:
                            now = time.monotonic()
                            cutoff = now - _PIN_WINDOW_SECONDS
                            failures = server_ref._pin_failures
                            while failures and next(iter(failures.values()))[-1] <= cutoff:
                                failures.popitem(last=False)
                            attempts = failures.get(self.ip, deque())
                            while attempts and attempts[0] <= cutoff:
                                attempts.popleft()
                            if len(attempts) >= _PIN_FAILURE_LIMIT:
                                retry = math.ceil(attempts[0] - cutoff)
                                status = HTTPStatus.TOO_MANY_REQUESTS
                                payload = {"error": "Too many PIN attempts", "retry_after": retry}
                                headers = (("Retry-After", str(retry)),)
                            elif (isinstance(pin, str) and re.fullmatch(r"[0-9]{6}", pin)
                                  and secrets.compare_digest(pin, server_ref.pin_code)):
                                failures.pop(self.ip, None)
                                status, payload = HTTPStatus.OK, {"ok": True}
                                headers = (self._cookie_header("ld_pin_ok", server_ref.pin_token),)
                            else:
                                if self.ip not in failures and len(failures) >= _PIN_FAILURE_BUCKETS_MAX:
                                    failures.popitem(last=False)
                                attempts.append(now)
                                failures[self.ip] = attempts
                                failures.move_to_end(self.ip)
                                status = HTTPStatus.FORBIDDEN
                                payload = {"error": "Forbidden", "reason": "pin_required"}
                    self._send_json(status, payload, headers=headers)

                def _events(self):
                    self.close_connection = True
                    self.connection.settimeout(None)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache, no-store")
                    self.send_header("Connection", "close")
                    self.send_header("X-Accel-Buffering", "no")
                    self.end_headers()
                    version = -1
                    try:
                        while True:
                            with server_ref._cond:
                                server_ref._cond.wait_for(
                                    lambda: server_ref._httpd is not httpd or server_ref._state_version != version,
                                    timeout=15.0,
                                )
                                if (server_ref._httpd is not httpd or server_ref.pin_token != self.pin_session
                                        or self._access_reason()):
                                    return
                                frame = b": ping\n\n"
                                if version != server_ref._state_version:
                                    version = server_ref._state_version
                                    if server_ref._event_frame is None:
                                        state = json.dumps(server_ref._public_state(), ensure_ascii=False)
                                        server_ref._event_frame = f"event: state\ndata: {state}\n\n".encode()
                                    frame = server_ref._event_frame
                            self.wfile.write(frame)
                            self.wfile.flush()
                    except OSError:
                        return

                def _stream_file(self, src, dst, direction, name, total, offset=0, full=None):
                    started = last_emit = time.monotonic()
                    transferred = 0

                    def progress(now):
                        state = dict(active=True, direction=direction, name=name, total=full or total,
                                     transferred=offset + transferred, speed_bps=transferred / max(now - started, 0.001))
                        with server_ref._lock:
                            if server_ref._httpd is not httpd:
                                raise ConnectionResetError("Local Drop stopped")
                            server_ref._transfers[self] = state
                            if next(reversed(server_ref._transfers)) is self:
                                server_ref._emit("transfer_progress", state)

                    try:
                        progress(started)
                        while transferred < total:
                            chunk = src.read(min(_CHUNK_SIZE, total - transferred))
                            if not chunk:
                                raise ConnectionResetError("Incomplete transfer")
                            dst.write(chunk)
                            transferred += len(chunk)
                            now = time.monotonic()
                            if now - last_emit >= 0.15 or transferred == total:
                                progress(now)
                                last_emit = now
                    finally:
                        with server_ref._lock:
                            visible = next(reversed(server_ref._transfers), None) is self
                            server_ref._transfers.pop(self, None)
                            if visible:
                                state = next(reversed(server_ref._transfers.values()), {"active": False})
                                server_ref._emit("transfer_progress", state)

                def _download_all(self):
                    with server_ref._lock:
                        items = list(server_ref.shared_files)
                    items = [item for item in items if Path(item.path).is_file()]
                    if not items:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "No shared files"})
                        return
                    with TemporaryDirectory() as tmp:
                        path = Path(tmp) / "bundle.zip"
                        used = set()
                        try:
                            import zipfile

                            with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED, strict_timestamps=False) as archive:
                                for item in items:
                                    base = Path(sanitize_drop_filename(item.name))
                                    name = base.name
                                    index = 0
                                    while name.casefold() in used:
                                        index += 1
                                        name = f"{base.stem} ({index}){base.suffix}"
                                    used.add(name.casefold())
                                    archive.write(item.path, name)
                        except OSError:
                            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Archive unavailable"})
                            return
                        size = path.stat().st_size
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(size))
                        self.send_header("Content-Disposition", 'attachment; filename="local-drop-files.zip"')
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        try:
                            self.connection.settimeout(60)
                            with path.open("rb") as src:
                                self._stream_file(src, self.wfile, "download", "local-drop-files.zip", size)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        finally:
                            try:
                                self.connection.settimeout(self.timeout)
                            except OSError:
                                pass

                def do_GET(self) -> None:  # noqa: N802
                    route = urllib.parse.urlsplit(self.path).path
                    bootstrap = route in ("/", "/api/auth/status")
                    if not self._check_auth(bootstrap=bootstrap, protected=not bootstrap):
                        return
                    if route == "/api/auth/status":
                        with server_ref._lock:
                            live = server_ref._httpd is httpd
                            reason = self._access_reason()
                        if live:
                            self._send_json(HTTPStatus.OK, {"ok": reason is None, "reason": reason},
                                            headers=self._bootstrap_headers())
                        else:
                            self._forbidden()
                        return
                    if route == "/":
                        with server_ref._lock:
                            reason = self._access_reason()
                            lang, host = server_ref.lang, server_ref.lan_ip
                        body = _render_mobile_html(lang, host, reason).encode("utf-8")
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        for key, value in self._bootstrap_headers(refresh_token=True):
                            self.send_header(key, value)
                        self.end_headers()
                        self.wfile.write(body)
                        return

                    if route == "/api/events":
                        return self._events()
                    if route == "/api/download-all.zip":
                        return self._download_all()
                    if route in ("/api/state", "/api/clipboard"):
                        with server_ref._lock:
                            live = server_ref._httpd is httpd
                            reason = self._access_reason()
                            if live and not reason:
                                payload = (server_ref._public_state() if route == "/api/state"
                                           else server_ref._clipboard_state())
                        if live and not reason:
                            self._send_json(HTTPStatus.OK, payload)
                        else:
                            self._forbidden(reason)
                        return

                    thumb_route = re.fullmatch(r"/api/thumb/(shared|received)/([0-9a-f]{12})", route)
                    if thumb_route:
                        body = server_ref.get_thumbnail(*thumb_route.groups())
                        if body is None:
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                            return
                        self.send_response(HTTPStatus.OK)
                        self.send_header("Content-Type", "image/jpeg")
                        self.send_header("Content-Length", str(len(body)))
                        restricted = server_ref.require_pin or server_ref.approve_clients
                        self.send_header("Cache-Control", "no-store" if restricted else "private, max-age=60")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.end_headers()
                        self.wfile.write(body)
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
                            self.connection.settimeout(60)
                            with file_path.open("rb") as src:
                                self._stream_file(src, self.wfile, "download", item.name, size)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        finally:
                            try:
                                self.connection.settimeout(self.timeout)
                            except OSError:
                                pass
                        return

                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

                def _received(self, dest, total, chunked=False):
                    entry = ReceivedFile(
                        id=uuid4().hex[:12],
                        name=dest.name,
                        path=str(dest),
                        size_bytes=total,
                        received_at=datetime.now().strftime("%H:%M:%S"),
                        is_studio_compatible=dest.suffix.lower() in STUDIO_EXTENSIONS,
                        has_preview=dest.suffix.lower() in PREVIEW_EXTS,
                    )
                    payload = asdict(entry)
                    with server_ref._lock:
                        live = server_ref._httpd is httpd
                        reason = self._access_reason()
                        if live and not reason:
                            server_ref.received_files.insert(0, entry)
                            server_ref._notify_state_changed()
                    if not live or reason:
                        dest.unlink(missing_ok=True)
                        self._forbidden(reason)
                        return
                    server_ref._emit("received_file", payload)
                    self._send_json(HTTPStatus.OK, {"offset": total} if chunked else payload)
                    return
                def _chunk(self):
                    self.close_connection = True
                    uid = self.headers.get("X-Upload-Id", "")
                    if not self.client_id or not re.fullmatch("[0-9a-f]{32}", uid):
                        return self._send_json(400, {"error": "Invalid upload"})
                    key = self.client_id, uid
                    if self.headers.get("X-Cancel") == "1":
                        uploads.cancel(key)
                        return self._send_json(200, {"canceled": True})
                    try:
                        length = int(self.headers.get("Content-Length", ""))
                        offset = int(self.headers.get("X-Offset", ""))
                        total = int(self.headers.get("X-Size", ""))
                        if not 0 < length <= CHUNK or not 0 <= offset <= total - length:
                            raise ValueError("Invalid range")
                        name = sanitize_drop_filename(urllib.parse.unquote(self.headers["X-File-Name"] or "file"))
                        with server_ref._lock:
                            folder = server_ref.save_dir
                        data = BytesIO()
                        self.connection.settimeout(60)
                        self._stream_file(self.rfile, data, "upload", name, length, offset, total)
                        with server_ref._lock:
                            if server_ref._httpd is not httpd or self._access_reason():
                                return self._forbidden()
                        pos, dest = uploads.append(key, folder, name, offset, total, data.getvalue(),
                                                   self.headers.get("X-SHA256", ""))
                    except (OSError, ValueError, OverflowError):
                        return self._send_json(400, {"error": "Upload failed"})
                    if dest:
                        return self._received(dest, total, True)
                    self._send_json(200, {"offset": pos})

                def do_POST(self) -> None:  # noqa: N802
                    route = urllib.parse.urlsplit(self.path).path
                    if not self._check_auth(protected=route != "/api/pin"):
                        return
                    if route == "/api/pin":
                        return self._verify_pin()
                    if route == "/api/chunk":
                        return self._chunk()
                    if route == "/api/upload":
                        raw_len = self.headers.get("Content-Length")
                        try:
                            total = int(raw_len or "")
                        except ValueError:
                            self.close_connection = True
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                            return
                        if total < 0:
                            self.close_connection = True
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                            return

                        raw_name = urllib.parse.unquote(self.headers.get("X-File-Name", "file.bin"))
                        safe_name = sanitize_drop_filename(raw_name)
                        with server_ref._lock:
                            folder = server_ref.save_dir

                        dest, stream = _open_unique_file(folder, safe_name)
                        try:
                            self.connection.settimeout(60)
                            with stream:
                                self._stream_file(self.rfile, stream, "upload", dest.name, total)
                        except Exception as exc:
                            dest.unlink(missing_ok=True)
                            self.close_connection = True
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                            return
                        finally:
                            try:
                                self.connection.settimeout(self.timeout)
                            except OSError:
                                pass

                        self._received(dest, total)
                        return

                    if route in ("/api/text", "/api/clipboard"):
                        raw_len = self.headers.get("Content-Length")
                        try:
                            total = int(raw_len or "0")
                        except ValueError:
                            self.close_connection = True
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
                            return
                        if not 0 < total <= 131072:
                            self.close_connection = True
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid text payload size"})
                            return
                        raw_body = self.rfile.read(total)
                        if len(raw_body) != total:
                            self.close_connection = True
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Incomplete payload"})
                            return
                        try:
                            data = json.loads(raw_body.decode("utf-8"))
                            if not isinstance(data, dict):
                                raise ValueError("Expected a JSON object")
                            with server_ref._lock:
                                live = server_ref._httpd is httpd
                                reason = self._access_reason()
                                if live and not reason:
                                    if route == "/api/clipboard":
                                        payload = server_ref.set_clipboard(data.get("text", ""), sender="phone")
                                        server_ref._emit("clipboard_sync", payload)
                                    else:
                                        payload = server_ref.add_text(data.get("text", ""), sender="phone")
                                        server_ref._emit("received_text", payload)
                            if not live or reason:
                                self._forbidden(reason)
                                return
                        except (ValueError, RecursionError) as exc:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                            return
                        self._send_json(HTTPStatus.OK, payload)
                        return

                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

            httpd = _QuietThreadingHTTPServer((bind_host, port), Handler)
            httpd.uploads = uploads
            self._httpd = httpd
            self.token = token
            self.regenerate_pin()
            self.port = int(httpd.server_address[1])
            self._set_address(detect_lan_ip() if bind_host == "0.0.0.0" else bind_host)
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
            self.clipboard_text = self.clipboard_sender = self.clipboard_updated_at = ""
            self._event_frame = None
            self._addresses_due = 0
            self._addresses.clear()
            self._thumb_cache.clear()
            self._thumb_generation += 1
            transfers = tuple(self._transfers)
            if transfers:
                self._transfers.clear()
                self._emit("transfer_progress", {"active": False})
            self._cond.notify_all()
            self._thread = None
            self.token = ""
            self.url = ""
            self.qr_data_url = ""
            self.port = 0
            self.connected_clients.clear()
            self._clear_clients()
            self._pin_failures.clear()
            self.pin_code = self.pin_token = ""
        # Unblock handlers waiting for a stalled peer, including partial uploads.
        for handler in transfers:
            try:
                handler.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # Peer already disconnected.
        if httpd is not None:
            try:
                httpd.uploads.close()
                httpd.shutdown()
            except Exception:
                pass
            finally:
                try:
                    httpd.server_close()
                except Exception:
                    pass
            if thread is not None and thread.is_alive():
                thread.join(timeout=1.5)
            self._emit("stopped", {})
