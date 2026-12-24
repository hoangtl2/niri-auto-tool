"""Render accessible Google Drive preview pages into a local PDF."""

import base64
import io
import os
import re
import subprocess
import threading
from contextlib import asynccontextmanager, closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from .config import GDriveConfig
from .pdf_studio import _candidates, _run


def _asyncio():
    mod = globals().get("asyncio")
    if mod is None:
        import asyncio as mod
        globals()["asyncio"] = mod
    return mod


def __getattr__(name: str):
    if name == "asyncio":
        return _asyncio()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

MERGE_CHUNK_SIZE = 64
GDRIVE_QUEUE_SEPARATOR = re.compile(r"[,\s]+")
INVALID_DRIVE_LINK = "Liên kết hoặc ID Google Drive không hợp lệ."

PAGE = ".ndfHFb-c4YZDc-cYSp0e-DARUcf"
PROBE_END = """nodes => {
    const last = nodes[nodes.length - 1];
    if (!last) return 0;
    last.scrollIntoView({block: 'end', behavior: 'instant'});
    const container = last.closest('[data-page-count]');
    return Math.max(0, Number(last.getAttribute('aria-setsize')) || 0,
                    Number(container?.getAttribute('data-page-count')) || 0);
}"""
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
        match = re.fullmatch(r"(?:/u/\d+)?/file/d/([^/]+)(?:/(?:view|preview|edit))?/?", url.path)
        value = match[1] if match else parse_qs(url.query).get("id", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", value):
        raise ValueError(INVALID_DRIVE_LINK)
    return value


def extract_gdrive_queue(raw: str) -> list[str]:
    try:
        file_ids = dict.fromkeys(
            extract_gdrive_file_id(token) for token in GDRIVE_QUEUE_SEPARATOR.split(raw) if token
        )
    except ValueError as exc:
        raise ValueError(INVALID_DRIVE_LINK) from exc
    if not file_ids:
        raise ValueError(INVALID_DRIVE_LINK)
    return list(file_ids)


def parse_page_range(spec: str, total: int) -> list[int]:
    if not spec.strip():
        return list(range(total))
    selected = set()
    for token in re.split(r"[,;\s]+", spec):
        if not token:
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", token)
        if not match:
            raise ValueError("Khoảng trang không hợp lệ.")
        start, end = int(match[1]), int(match[2] or match[1])
        if not start or not end:
            raise ValueError("Khoảng trang không hợp lệ.")
        lo, hi = sorted((start, end))
        selected.update(range(lo - 1, min(hi, total)))
    if not selected:
        raise ValueError("Không có trang nào nằm trong phạm vi đã chọn.")
    return sorted(selected)


def sanitize_pdf_filename(name: str) -> str:
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "", name).strip()
    stem = re.sub(r"(?i)(\.pdf)+$", "", stem).strip(" .")
    return (stem.encode()[:225].decode(errors="ignore") or "gdrive-document") + ".pdf"


def open_saved(path):
    process = subprocess.Popen(["xdg-open", str(Path(path).resolve())], start_new_session=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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

    def start(self, raw: str, cfg: GDriveConfig, filename="", page_range="", max_page_retries: int = 3):
        if self.is_running:
            raise ValueError("Đang tải tài liệu khác.")
        file_ids = extract_gdrive_queue(raw)
        self._stop.clear()
        target, source = (self._run, file_ids[0]) if len(file_ids) == 1 else (self._run_queue, file_ids)
        self._thread = threading.Thread(target=target, args=(source, cfg, filename, page_range, max_page_retries),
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
            raise _asyncio().CancelledError()

    def _run(self, file_id, cfg, filename, page_range="", max_page_retries: int = 3):
        self._finish(self._download(file_id, cfg, filename, page_range, max_page_retries))

    def _run_queue(self, file_ids, cfg, filename, page_range, max_page_retries):
        self._finish(self._download_queue(file_ids, cfg, page_range, max_page_retries))

    def _finish(self, download):
        asyncio = _asyncio()
        try:
            event, value = asyncio.run(download)
        except asyncio.CancelledError:
            self.emit("cancelled", None)
        except Exception as exc:
            if self._stop.is_set():
                self.emit("cancelled", None)
            else:
                self.emit("error", self._error_message(exc))
        else:
            self.emit(event, value)

    @staticmethod
    def _error_message(exc):
        message = str(exc)
        if "timeout" in message.lower() or isinstance(exc, TimeoutError):
            message = "Quá thời gian tải. Kiểm tra mạng và quyền xem tài liệu."
        elif "Executable doesn't exist" in message:
            message = "Thiếu Chromium. Chạy python3 -m playwright install chromium."
        return "Không thể tải PDF. " + (message.splitlines() or [type(exc).__name__])[0][:300]

    @asynccontextmanager
    async def _browser(self):
        playwright, image = dependencies()
        async with playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--disable-dev-shm-usage", "--disable-gpu", "--disable-extensions"],
            )
            failed = False
            try:
                self._check()
                yield browser, image
            except BaseException:
                failed = True
                raise
            finally:
                try:
                    await browser.close()
                except Exception:
                    if not (failed or self._stop.is_set()):
                        raise

    @staticmethod
    def _output_folder(cfg):
        folder = Path(cfg.output_dir).expanduser().resolve()
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    async def _download(self, file_id, cfg, filename, page_range="", max_page_retries=3):
        self.emit("stage", "Mở liên kết…")
        folder = self._output_folder(cfg)
        with TemporaryDirectory(dir=folder) as tmp:
            workdir = Path(tmp)
            async with self._browser() as (browser, image):
                name, parts = await self._read_item(
                    browser, file_id, cfg, image, workdir, filename, page_range, max_page_retries,
                )
            return "complete", self._save_item(parts, workdir, folder / name)

    async def _download_queue(self, file_ids, cfg, page_range, max_page_retries):
        folder = self._output_folder(cfg)
        saved, failed = [], []
        total = len(file_ids)
        async with self._browser() as (browser, image):
            for index, file_id in enumerate(file_ids, 1):
                self._check()
                queue = dict(queue_index=index, queue_total=total, queue_failed=len(failed))
                self.emit("progress", dict(current_page=0, total_pages=0, doc_name="", **queue))
                self.emit("stage", "Mở liên kết…")
                try:
                    with TemporaryDirectory(dir=folder) as tmp:
                        workdir = Path(tmp)
                        name, parts = await self._read_item(
                            browser, file_id, cfg, image, workdir, "", page_range, max_page_retries,
                            queue=queue,
                        )
                        result = self._save_item(parts, workdir, folder / name)
                except Exception as exc:
                    self._check()
                    message = f"#{index}/{total} · {self._error_message(exc)}"
                    failed.append(message)
                    self.emit("item_error", message)
                else:
                    saved.append(result)
                    self.emit("item_complete", result)
        self._check()
        if not saved and failed:
            return "error", failed[-1]
        return "complete", dict(queue_total=total, saved=len(saved), failed=len(failed),
                                items=saved, name=f"{len(saved)}/{total} PDF")

    async def _read_item(self, *args, **kwargs):
        self._check()
        self._reading = _asyncio().create_task(self._read_pages(*args, **kwargs))
        try:
            return await self._reading
        finally:
            self._reading = None

    def _save_item(self, parts, workdir, target):
        self._check()
        self.emit("stage", "Đang ghép file PDF…")
        return self._save(parts, workdir, target)

    async def _discover_pages(self, pages):
        """Drive can append batches only after the current last page is visible."""
        asyncio = _asyncio()
        total = await pages.count()
        stable = expected = 0
        for _ in range(240):
            self._check()
            expected = max(expected, await pages.evaluate_all(PROBE_END))
            await asyncio.sleep(.25)
            self._check()
            count = await pages.count()
            if count < total:
                raise ValueError("Danh sách trang đã thay đổi. Hãy tải lại tài liệu.")
            stable = stable + 1 if count == total else 0
            total = count
            if total and total >= expected and stable >= (16 if total == 1 else 8):
                return total
        raise ValueError(f"Chưa tải đủ danh sách trang ({total}/{expected or '?'}). Hãy thử lại.")

    async def _read_pages(self, browser, file_id, cfg, image, workdir, filename,
                          page_range: str = "", max_page_retries: int = 3, *, queue=None):
        page = await browser.new_page(viewport={"width": 1920, "height": 1080},
                                      device_scale_factor=cfg.scale_factor)
        try:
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
            self.emit("stage", "Đang kiểm tra số trang…")
            asyncio = _asyncio()
            total = await self._discover_pages(pages)
            selected_indices = parse_page_range(page_range, total)
            title = (await page.title()).removesuffix(" - Google Drive").strip()
            name = sanitize_pdf_filename(filename.strip() or title)
            progress = dict(total_pages=len(selected_indices), doc_name=title, **(queue or {}))
            self.emit("progress", dict(current_page=0, **progress))
            parts = []
            attempts = max(1, max_page_retries)
            for pos, index in enumerate(selected_indices, 1):
                self.emit("stage", f"Đang tải trang {index + 1}/{total}…")
                for attempt in range(1, attempts + 1):
                    self._check()
                    try:
                        await pages.nth(index).scroll_into_view_if_needed(timeout=10000)
                        for _ in range(60):
                            self._check()
                            data = await page.evaluate(EXTRACT, [PAGE, index])
                            if data:
                                break
                            await asyncio.sleep(.25)
                        else:
                            raise TimeoutError()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        self._check()
                        if attempt == attempts:
                            raise
                        self.emit("stage", f"Đang thử lại trang {index + 1}/{total} ({attempt + 1}/{attempts})…")
                        await asyncio.sleep(.5 * attempt)
                    else:
                        break
                part = workdir / f"page-{index:05d}.pdf"
                with (
                    closing(image.open(io.BytesIO(base64.b64decode(data)))) as source,
                    closing(source.convert("RGB")) as rgb,
                ):
                    rgb.save(part, format="PDF", resolution=150.0, quality=92)
                del data
                parts.append(part)
                # More pages may arrive while waiting for the last image.
                if pos == len(selected_indices) and await pages.count() != total:
                    total = await self._discover_pages(pages)
                    updated = parse_page_range(page_range, total)
                    if updated[:pos] != selected_indices:
                        raise ValueError("Danh sách trang đã thay đổi. Hãy tải lại tài liệu.")
                    selected_indices.extend(updated[pos:])
                    progress["total_pages"] = len(selected_indices)
                self.emit("progress", dict(current_page=pos, **progress))
            return name, parts
        finally:
            await page.close()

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
