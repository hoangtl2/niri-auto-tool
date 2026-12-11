"""Local page workbench. Sources are read-only, results are published after success."""

import base64
import io
import os
import re
import shutil
import subprocess
import threading
from contextlib import ExitStack
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
COMPRESS = {"none", "screen", "ebook", "printer"}


@dataclass
class PageItem:
    id: str
    kind: str
    source_path: str
    source_page: int
    rotation: int
    label: str
    thumb_data_url: str = ""
    thumb_path: str = ""


def _run(*args, cwd=None):
    try:
        result = subprocess.run(args, capture_output=True, timeout=300, check=True,
                                stdin=subprocess.DEVNULL, cwd=cwd)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Thiếu công cụ {args[0]}. Cài poppler-utils và ghostscript.") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or b"").decode(errors="replace").strip()
        raise ValueError(f"{args[0]}: {detail[:300] or 'Không thể xử lý tài liệu.'}") from exc
    return result.stdout


def _source(raw):
    path = Path(raw).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in IMAGE_TYPES | {".pdf"}:
        raise ValueError(f"Tệp không được hỗ trợ: {path.name}")
    return path


def _image(path, rotation=0):
    from PIL import Image, ImageOps

    with Image.open(path) as source:
        img = ImageOps.exif_transpose(source)
        if img.has_transparency_data:
            rgba = img.convert("RGBA")
            img = Image.new("RGB", rgba.size, "white")
            img.paste(rgba, mask=rgba.getchannel("A"))
        else:
            img = img.convert("RGB")
    return img.rotate(-rotation, expand=True) if rotation else img


def _thumb(data):
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def _notify(emit, current, total):
    if emit:
        emit("progress", dict(current=current, total=total))


def inspect_and_load_files(paths: list[str], *, emit=None, thumb_dir: Path | None = None) -> list[PageItem]:
    if not paths:
        raise ValueError("Chọn ít nhất một tệp.")
    items = []
    with ExitStack() as rollback:
        def disk_target(item):
            target = thumb_dir / f"{item.id}.jpg"
            rollback.callback(target.unlink, missing_ok=True)
            item.thumb_path = str(target)
            item.thumb_data_url = f"niri-thumb://{target.name}"
            return target

        for index, raw in enumerate(paths, 1):
            path = _source(raw)
            if emit:
                emit("stage", f"Đang đọc {path.name}…")
            if path.suffix.lower() == ".pdf":
                with TemporaryDirectory() as tmp:
                    _run("pdftoppm", "-jpeg", "-jpegopt", "quality=76", "-scale-to", "180",
                         path, Path(tmp) / "preview")
                    thumbs = sorted(Path(tmp).glob("preview-*.jpg"),
                                    key=lambda p: int(p.stem.split("-")[-1]))
                    if not thumbs:
                        raise ValueError(f"Không tìm thấy trang trong {path.name}")
                    for number, thumb in enumerate(thumbs, 1):
                        item = PageItem(uuid4().hex, "pdf", str(path), number, 0,
                                        f"{path.name} · tr. {number}")
                        if thumb_dir is None:
                            item.thumb_data_url = _thumb(thumb.read_bytes())
                        else:
                            shutil.copyfile(thumb, disk_target(item))
                        items.append(item)
            else:
                with _image(path) as img:
                    img.thumbnail((180, 180))
                    item = PageItem(uuid4().hex, "image", str(path), 1, 0, path.name)
                    if thumb_dir is None:
                        data = io.BytesIO()
                        img.save(data, "JPEG", quality=76)
                        item.thumb_data_url = _thumb(data.getvalue())
                    else:
                        img.save(disk_target(item), "JPEG", quality=76)
                    items.append(item)
            _notify(emit, index, len(paths))
        rollback.pop_all()
    return items


def _validate(pages):
    if not pages:
        raise ValueError("Chưa có trang để xuất.")
    for item in pages:
        path = _source(item.source_path)
        kind = "pdf" if path.suffix.lower() == ".pdf" else "image"
        if (item.kind != kind or item.rotation not in (0, 90, 180, 270)
                or type(item.source_page) is not int or item.source_page < 1
                or (kind == "image" and item.source_page != 1)):
            raise ValueError("Thông tin trang không hợp lệ.")


def _rotate_extracted(path, degrees):
    # pdfseparate writes a fresh, final page dictionary immediately before xref.
    # Replace only its numeric rotation and padding, keeping every byte offset intact.
    with path.open("r+b") as file:
        file.seek(max(0, path.stat().st_size - 256))
        end = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", file.read())
        if not end:
            raise ValueError("Không đọc được chỉ mục PDF.")
        xref = int(end[1])
        offset = max(0, xref - 4096)
        file.seek(offset)
        tail = file.read(xref - offset)
        match = re.search(rb"/Rotate\s+(-?\d+)\s*(?=>>\s*endobj\s*$)", tail)
        if not match:
            raise ValueError("Không thể xoay trang mà vẫn giữ nguyên nội dung PDF.")
        entry = b"/Rotate %d" % ((int(match[1]) + degrees) % 360)
        if len(entry) > len(match[0]):
            raise ValueError("Không đủ chỗ cho góc xoay PDF.")
        file.seek(offset + match.start())
        file.write(entry.ljust(len(match[0])))


def _extract_pages(pages, folder):
    needed = {}
    for item in pages:
        if item.kind == "pdf":
            needed.setdefault(item.source_path, set()).add(item.source_page)

    extracted = {}
    for index, (source, numbers) in enumerate(needed.items()):
        prefix = f"source-{index}-"
        # Consecutive page numbers have a constant difference from their index.
        for _, group in groupby(enumerate(sorted(numbers)), key=lambda pair: pair[1] - pair[0]):
            run = [number for _, number in group]
            _run("pdfseparate", "-f", str(run[0]), "-l", str(run[-1]),
                 Path(source).absolute(), prefix + "%d.pdf", cwd=folder)
            for number in run:
                extracted[source, number] = folder / f"{prefix}{number}.pdf"
    return extracted


def _image_pdf(item, folder, index, fit):
    from PIL import Image, ImageOps

    path = folder / f"image-{index}.pdf"
    with _image(item.source_path, item.rotation) as img:
        if fit == "a4":
            with Image.new("RGB", (1240, 1754), "white") as sheet:
                scaled = ImageOps.contain(img, (1120, 1634), Image.Resampling.LANCZOS)
                sheet.paste(scaled, ((1240-scaled.width)//2, (1754-scaled.height)//2))
                sheet.save(path, resolution=150., quality=95)
        else:
            img.save(path, resolution=150., quality=95)
    return path


def _candidates(path, *, directory=False):
    yield path
    index = 1
    stem, suffix = (path.name, "") if directory else (path.stem, path.suffix)
    while True:
        yield path.with_name(f"{stem} ({index}){suffix}")
        index += 1


def export_pages_to_pdf(pages: list[PageItem], output_path: str, page_fit="original",
                        compress="none", *, emit=None) -> dict:
    _validate(pages)
    target = Path(output_path).expanduser().absolute()
    if (target.suffix.lower() != ".pdf" or target.is_dir()
            or page_fit not in ("original", "a4") or compress not in COMPRESS):
        raise ValueError("Tên PDF hoặc tùy chọn xuất không hợp lệ.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)
        extracted = _extract_pages(pages, folder)
        parts = []
        total = len(pages) + 1 + int(compress != "none")
        for i, page in enumerate(pages, 1):
            if page.kind == "pdf":
                part = extracted[page.source_path, page.source_page]
                if page.rotation:
                    rotated = folder / f"rotated-{i}.pdf"
                    shutil.copyfile(part, rotated)
                    _rotate_extracted(rotated, page.rotation)
                    part = rotated
            else:
                part = _image_pdf(page, folder, i, page_fit)
            parts.append(part)
            _notify(emit, i, total)
        if emit:
            emit("stage", "Đang ghép PDF…")
        result = folder / "merged.pdf"
        _run("pdfunite", *parts, result)
        _notify(emit, len(parts) + 1, total)
        if compress != "none":
            if emit:
                emit("stage", "Đang nén PDF…")
            compressed = folder / "compressed.pdf"
            _run("gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
                 f"-dPDFSETTINGS=/{compress}", "-dAutoRotatePages=/None",
                 "-sOutputFile=compressed.pdf", "merged.pdf", cwd=folder)
            result = compressed
            _notify(emit, total, total)
        size = result.stat().st_size
        for path in _candidates(target):
            try:
                os.link(result, path)
            except FileExistsError:
                continue
            return dict(path=str(path), name=path.name, pages=len(pages), size_mb=round(size/1048576, 2))


def export_pages_to_images(pages: list[PageItem], output_dir: str, fmt="png",
                           dpi=150, *, emit=None) -> dict:
    _validate(pages)
    if fmt not in ("png", "jpg") or dpi not in (150, 200, 300) or not str(output_dir).strip():
        raise ValueError("Tùy chọn xuất ảnh không hợp lệ.")
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    stem = Path(pages[0].source_path).stem
    with TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp) / "pages"
        folder.mkdir()
        for i, item in enumerate(pages, 1):
            source = Path(item.source_path).absolute()
            if item.kind == "pdf":
                n = str(item.source_page)
                _run("pdftoppm", "-f", n, "-l", n, "-singlefile", "-r", str(dpi),
                     "-png", source, Path(tmp) / "render")
                source = Path(tmp) / "render.png"
            with _image(source, item.rotation) as img:
                img.save(folder / f"page-{i:03}.{fmt}", dpi=(dpi, dpi), quality=95)
            _notify(emit, i, len(pages))
        for target in _candidates(root / stem, directory=True):
            try:
                target.mkdir()
            except FileExistsError:
                continue
            try:
                folder.replace(target)
            except OSError:
                target.rmdir()
                raise
            return dict(dir=str(target), count=len(pages), format=fmt)


class PdfStudioWorker:
    operations = {"load": inspect_and_load_files, "pdf": export_pages_to_pdf,
                  "images": export_pages_to_images}

    def __init__(self, on_event):
        self.emit = on_event
        self.thread = None

    @property
    def is_running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, operation, *args, **kwargs):
        if self.is_running:
            raise ValueError("PDF Studio đang xử lý.")
        work = self.operations[operation]

        def run():
            try:
                if operation != "load":
                    self.emit("stage", "Đang xuất trang…")
                result = work(*args, emit=self.emit, **kwargs)
            except Exception as exc:
                self.emit("error", str(exc))
            else:
                self.emit("complete", result)

        self.thread = threading.Thread(target=run, name="pdf-studio", daemon=False)
        self.thread.start()
