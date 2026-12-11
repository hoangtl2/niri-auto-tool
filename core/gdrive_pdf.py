"""Render accessible Google Drive preview pages into a local PDF."""

import asyncio
import base64
import io
import os
import re
import subprocess
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from .config import GDriveConfig
from .pdf_studio import _candidates, _run

MERGE_CHUNK_SIZE = 64

PAGE = ".ndfHFb-c4YZDc-cYSp0e-DARUcf"
EXTRACT = """([selector, index]) => {
    const image = document.querySelectorAll(selector)[index]?.querySelector('img');
    if (!image?.complete || !image.naturalWidth || !image.naturalHeight) return null;
    const canvas = document.createElement('canvas');
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0);
    return canvas.toDataURL('image/jpeg', 0.92).split(',')[1];
}"""


def extract_gdrive_file_id(raw: str) -> str:
    value = raw.strip()
    url = urlsplit(value)
    if url.scheme in ("http", "https") and url.hostname == "drive.google.com":
        match = re.fullmatch(r"/file/d/([^/]+)(?:/(?:view|preview))?/?", url.path)
        value = match[1] if match else parse_qs(url.query).get("id", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", value):
        raise ValueError("Liên kết hoặc ID Google Drive không hợp lệ.")
    return value


def sanitize_pdf_filename(name: str) -> str:
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "", name).strip()
    stem = re.sub(r"(?i)(\.pdf)+$", "", stem).strip(" .")
    return (stem.encode()[:225].decode(errors="ignore") or "gdrive-document") + ".pdf"


def open_saved(path):
    process = subprocess.Popen(["xdg-open", str(Path(path).resolve())], start_new_session=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Thread(target=process.wait, daemon=True).start()


def dependencies():
    try:
        from playwright.async_api import async_playwright
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError("Thiếu Playwright hoặc Pillow. Hãy cài cả hai để tải PDF.") from exc
    return async_playwright, Image


class GDriveDownloadWorker:
    def __init__(self, on_event):
        self.emit = on_event
        self._stop = threading.Event()
        self._thread = None
        self._reading = None

    @property
    def is_running(self):
        return bool(self._thread and self._thread.is_alive())

    def start(self, raw: str, cfg: GDriveConfig, filename=""):
        if self.is_running:
            raise ValueError("Đang tải tài liệu khác.")
        file_id = extract_gdrive_file_id(raw)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(file_id, cfg, filename),
                                        name="drive-pdf", daemon=False)
        self._thread.start()

    def stop(self):
        self._stop.set()
        task = self._reading
        if task is not None:
            try:
                task.get_loop().call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # The event loop finished before cancellation was delivered.

    def _check(self):
        if self._stop.is_set():
            raise asyncio.CancelledError()

    def _run(self, file_id, cfg, filename):
        try:
            result = asyncio.run(self._download(file_id, cfg, filename))
        except asyncio.CancelledError:
            self.emit("cancelled", None)
        except Exception as exc:
            if self._stop.is_set():
                self.emit("cancelled", None)
                return
            message = str(exc)
            if "timeout" in message.lower() or isinstance(exc, TimeoutError):
                message = "Quá thời gian tải. Kiểm tra mạng và quyền xem tài liệu."
            elif "Executable doesn't exist" in message:
                message = "Thiếu Chromium. Chạy python3 -m playwright install chromium."
            self.emit("error", "Không thể tải PDF. " + message[:300])
        else:
            self.emit("complete", result)

    async def _download(self, file_id, cfg, filename):
        playwright, image = dependencies()
        self.emit("stage", "Mở liên kết…")
        folder = Path(cfg.output_dir).expanduser().resolve()
        folder.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            workdir = Path(tmp)
            async with playwright() as pw:
                browser = await pw.chromium.launch(
                    headless=True,
                    args=["--disable-dev-shm-usage", "--disable-gpu", "--disable-extensions"],
                )
                try:
                    self._check()
                    self._reading = asyncio.create_task(
                        self._read_pages(browser, file_id, cfg, image, workdir, filename)
                    )
                    name, parts = await self._reading
                finally:
                    self._reading = None
                    await browser.close()
            self._check()
            self.emit("stage", "Đang ghép file PDF…")
            return self._save(parts, workdir, folder / name)

    async def _read_pages(self, browser, file_id, cfg, image, workdir, filename):
        page = await browser.new_page(viewport={"width": 1920, "height": 1080},
                                      device_scale_factor=cfg.scale_factor)
        await page.goto(f"https://drive.google.com/file/d/{file_id}/preview",
                        wait_until="domcontentloaded", timeout=30000)
        self._check()
        if urlsplit(page.url).hostname == "accounts.google.com":
            raise ValueError("Tài liệu yêu cầu đăng nhập Google.")
        pages = page.locator(PAGE)
        try:
            await pages.first.wait_for(state="attached", timeout=15000)
        except Exception as exc:
            raise ValueError("Không tìm thấy trang. Tài liệu có thể yêu cầu đăng nhập Google.") from exc
        # Drive inserts its page containers in batches after the viewer appears.
        total = await pages.count()
        for _ in range(10):
            await asyncio.sleep(.25)
            count = await pages.count()
            if count == total:
                break
            total = count
        if not total:
            raise ValueError("Tài liệu trống hoặc yêu cầu đăng nhập Google.")
        title = (await page.title()).removesuffix(" - Google Drive").strip()
        name = sanitize_pdf_filename(filename.strip() or title)
        self.emit("progress", dict(current_page=0, total_pages=total, doc_name=title))
        parts = []
        for index in range(total):
            self._check()
            self.emit("stage", f"Đang tải trang {index + 1}/{total}…")
            await pages.nth(index).scroll_into_view_if_needed(timeout=10000)
            for _ in range(60):
                self._check()
                data = await page.evaluate(EXTRACT, [PAGE, index])
                if data:
                    break
                await asyncio.sleep(.25)
            else:
                raise TimeoutError()
            part = workdir / f"page-{index:05d}.pdf"
            with (
                closing(image.open(io.BytesIO(base64.b64decode(data)))) as source,
                closing(source.convert("RGB")) as rgb,
            ):
                rgb.save(part, format="PDF", resolution=150.0, quality=92)
            del data
            parts.append(part)
            self.emit("progress", dict(current_page=index + 1, total_pages=total, doc_name=title))
        return name, parts

    def _save(self, parts, workdir, target):
        total = len(parts)
        level = 0
        while len(parts) > 1:
            merged = []
            for offset in range(0, len(parts), MERGE_CHUNK_SIZE):
                self._check()
                chunk = parts[offset:offset + MERGE_CHUNK_SIZE]
                if len(chunk) == 1:
                    merged.append(chunk[0])
                    continue
                output = workdir / f"merge-{level}-{offset}.pdf"
                _run("pdfunite", *chunk, output)
                merged.append(output)
                for part in chunk:
                    part.unlink()
            parts = merged
            level += 1
        result = parts[0]
        size = result.stat().st_size
        for path in _candidates(target):
            self._check()
            try:
                os.link(result, path)
            except FileExistsError:
                continue
            return dict(path=str(path), name=path.name, pages=total,
                        size_mb=round(size / 1048576, 2),
                        timestamp=datetime.now().isoformat(timespec="seconds"))
