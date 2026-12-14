"""Local page workbench. Sources are read-only, results are published after success."""

import base64
import io
import os
import re
import shutil
import subprocess
import threading
import unicodedata
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .resources import budget, decoded_mib, page_mib

IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
COMPRESS = {"none", "screen", "ebook", "printer"}
SCAN_FILTERS = {"none", "grayscale", "clean_scan"}
A4_150 = (1240, 1754)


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
    fingerprint: str = ""
    blank_hint: bool = False

    def classify_thumb(self):
        import hashlib
        from PIL import Image
        try:
            with Image.open(self.thumb_path) as img, closing(img.convert("RGB")) as rgb:
                self.fingerprint = hashlib.sha256(rgb.tobytes()).hexdigest()
                self.blank_hint = all(low >= 245 for low, high in rgb.getextrema())
        except OSError:
            # Suggestions are optional for unreadable thumbnails.
            return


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


def _image_cost(path):
    from PIL import Image

    with closing(Image.open(path)) as source:
        return decoded_mib(source.size, 16)


def _image(path, rotation=0):
    from PIL import Image, ImageOps

    # A decoded RGB page already owns the required pixels. Transfer it to
    # the caller directly when there is no orientation transform.
    img = Image.open(path)
    try:
        img.load()
        if img.getexif().get(274, 1) in range(2, 9):
            oriented = ImageOps.exif_transpose(img)
            if oriented is not img:
                img.close()
                img = oriented
        if img.has_transparency_data:
            with ExitStack() as stack:
                rgba = img if img.mode == "RGBA" else stack.enter_context(closing(img.convert("RGBA")))
                alpha = stack.enter_context(closing(rgba.getchannel("A")))
                rgb = Image.new("RGB", rgba.size, "white")
                try:
                    rgb.paste(rgba, mask=alpha)
                except BaseException:
                    rgb.close()
                    raise
            img.close()
            img = rgb
        elif img.mode != "RGB":
            rgb = img.convert("RGB")
            img.close()
            img = rgb
        if rotation:
            rotated = img.rotate(-rotation, expand=True)
            img.close()
            img = rotated
        return img
    except BaseException:
        img.close()
        raise


def _blank_image(rotation: int, size=A4_150):
    from PIL import Image

    return Image.new("RGB", size[::-1] if rotation in (90, 270) else size, "white")


def _validate_scan_filter(scan_filter: str):
    if not isinstance(scan_filter, str) or scan_filter not in SCAN_FILTERS:
        raise ValueError("Bộ lọc bản quét không hợp lệ.")


def _validate_pdf_password(password: str, *, required: bool = False) -> str:
    if (not isinstance(password, str) or len(password) > 64
            or any(not 32 <= ord(char) <= 126 for char in password)):
        raise ValueError("Mật khẩu PDF phải gồm tối đa 64 ký tự ASCII in được.")
    if required and not password:
        raise ValueError("Nhập mật khẩu PDF.")
    return password


def _apply_scan_filter(img, scan_filter: str, *, consume=False):
    from PIL import ImageEnhance, ImageOps

    _validate_scan_filter(scan_filter)
    if scan_filter == "none":
        return img if img.mode == "RGB" else img.convert("RGB")
    with closing(ImageOps.grayscale(img)) as gray:
        if consume:
            img.close()
        if scan_filter == "grayscale":
            return gray.convert("RGB")
        stretched = ImageOps.autocontrast(gray, cutoff=2)
    with closing(stretched):
        enhanced = ImageEnhance.Contrast(stretched).enhance(1.35)
    with closing(enhanced):
        sharpened = ImageEnhance.Sharpness(enhanced).enhance(1.4)
    with closing(sharpened):
        binary = sharpened.point(lambda p: 255 if p > 225 else p)
    with closing(binary):
        return binary.convert("RGB")


def _thumb(data):
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def _check_cancelled(event):
    if event is not None and event.is_set():
        raise CancelledError


def _notify(emit, current, total):
    if emit:
        emit("progress", dict(current=current, total=total))


def inspect_and_load_files(paths: list[str], *, emit=None, cancel_event=None, thumb_dir: Path | None = None) -> list[PageItem]:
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
            _check_cancelled(cancel_event)
            path = _source(raw)
            if emit:
                emit("stage", f"Đang đọc {path.name}…")
            if path.suffix.lower() == ".pdf":
                with budget.reserve(decoded_mib((180, 180)), cancel_event), TemporaryDirectory(dir=thumb_dir) as tmp:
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
                            thumb.replace(disk_target(item))
                            item.classify_thumb()
                        items.append(item)
            else:
                with budget.reserve(_image_cost(path), cancel_event), closing(_image(path)) as img:
                    img.thumbnail((180, 180))
                    item = PageItem(uuid4().hex, "image", str(path), 1, 0, path.name)
                    if thumb_dir is None:
                        data = io.BytesIO()
                        img.save(data, "JPEG", quality=76)
                        item.thumb_data_url = _thumb(data.getvalue())
                    else:
                        img.save(disk_target(item), "JPEG", quality=76)
                        item.classify_thumb()
                    items.append(item)
            _notify(emit, index, len(paths))
            _check_cancelled(cancel_event)
        rollback.pop_all()
    return items


def render_page_preview(page: PageItem, output_path: Path, max_dim: int = 1400) -> Path:
    if max_dim <= 0:
        raise ValueError("Kích thước xem trước không hợp lệ.")
    cost = _image_cost(page.source_path) if page.kind == "image" else decoded_mib((max_dim, max_dim))
    with budget.reserve(cost), TemporaryDirectory(dir=output_path.parent) as tmp:
        jpeg = Path(tmp) / "page.jpg"
        if page.kind == "pdf":
            source = _source(page.source_path)
            number = str(page.source_page)
            _run("pdftoppm", "-f", number, "-l", number, "-singlefile", "-jpeg",
                 "-jpegopt", "quality=86", "-scale-to", str(max_dim), source, jpeg.with_suffix(""))
        elif page.kind in ("image", "blank"):
            # Studio applies the layout rotation to the unrotated preview.
            img = _blank_image(0) if page.kind == "blank" else _image(_source(page.source_path))
            with closing(img):
                img.thumbnail((max_dim, max_dim))
                img.save(jpeg, "JPEG", quality=86)
        else:
            raise ValueError("Loại trang không hợp lệ.")
        os.replace(jpeg, output_path)
    return output_path


def _validate(pages):
    if not pages:
        raise ValueError("Chưa có trang để xuất.")
    for item in pages:
        if item.kind == "blank":
            kind = "blank"
        else:
            path = _source(item.source_path)
            kind = "pdf" if path.suffix.lower() == ".pdf" else "image"
        if (item.kind != kind or item.rotation not in (0, 90, 180, 270)
                or type(item.source_page) is not int or item.source_page < 1
                or (kind != "pdf" and item.source_page != 1)
                or (kind == "blank" and item.source_path != "")):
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


def _image_pdf(item, folder, index, fit, scan_filter="none"):
    from PIL import Image, ImageOps

    path = folder / f"image-{index}.pdf"
    with closing(_image(item.source_path, item.rotation)) as source, closing(
        _apply_scan_filter(source, scan_filter, consume=True)
    ) as img:
        if fit == "a4":
            with closing(Image.new("RGB", A4_150, "white")) as sheet, closing(
                ImageOps.contain(img, (1120, 1634), Image.Resampling.LANCZOS)
            ) as scaled:
                sheet.paste(scaled, ((sheet.width - scaled.width) // 2, (sheet.height - scaled.height) // 2))
                sheet.save(path, resolution=150., quality=95)
        else:
            img.save(path, resolution=150., quality=95)
    return path


def _blank_pdf(folder, index, rotation):
    path = folder / f"blank-{index}.pdf"
    with closing(_blank_image(rotation)) as img:
        img.save(path, resolution=150.0, quality=92)
    return path


def _render_page_image(item, png, dpi):
    if item.kind == "blank":
        size = tuple(round(dimension * dpi / 150) for dimension in A4_150)
        return _blank_image(item.rotation, size)
    source = Path(item.source_path).absolute()
    if item.kind == "image":
        return _image(source, item.rotation)
    number = str(item.source_page)
    try:
        _run("pdftoppm", "-f", number, "-l", number, "-singlefile", "-r", str(dpi),
             "-png", source, png.with_suffix(""))
        return _image(png, item.rotation)
    finally:
        png.unlink(missing_ok=True)


def _clean_scan_pdf_page(item, folder, index):
    path = folder / f"clean-{index}.pdf"
    with closing(_render_page_image(item, path.with_suffix(".png"), 200)) as source:
        with closing(_apply_scan_filter(source, "clean_scan", consume=True)) as img:
            img.save(path, resolution=200.0, quality=92)
    return path


def _nup_pdf(pages, folder, index, nup, scan_filter):
    from PIL import Image, ImageOps

    size, rows = (A4_150[::-1], 1) if nup == 2 else (A4_150, 2)
    margin, gap = 40, 32
    cell_width = (size[0] - 2 * margin - gap) // 2
    cell_height = (size[1] - 2 * margin - (rows - 1) * gap) // rows
    path = folder / f"nup-{index}.pdf"
    with closing(Image.new("RGB", size, "white")) as sheet:
        for slot, item in enumerate(pages):
            row, column = divmod(slot, 2)
            with ExitStack() as stack:
                img = stack.enter_context(closing(_render_page_image(item, path.with_suffix(".png"), 150)))
                if scan_filter != "none":
                    img = stack.enter_context(closing(_apply_scan_filter(img, scan_filter, consume=True)))
                with closing(ImageOps.contain(img, (cell_width, cell_height), Image.Resampling.LANCZOS)) as scaled:
                    x = margin + column * (cell_width + gap) + (cell_width - scaled.width) // 2
                    y = margin + row * (cell_height + gap) + (cell_height - scaled.height) // 2
                    sheet.paste(scaled, (x, y))
        sheet.save(path, resolution=150.0, quality=92)
    return path


def _candidates(path, *, directory=False):
    yield path
    index = 1
    stem, suffix = (path.name, "") if directory else (path.stem, path.suffix)
    while True:
        yield path.with_name(f"{stem} ({index}){suffix}")
        index += 1


def _sanitize_stamp_text(text: str, max_len: int = 64) -> str:
    normalized = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    ascii_text = "".join(" " if c.isspace() else c for c in normalized
                         if c.isspace() or 32 <= ord(c) <= 126)
    return " ".join(ascii_text.split())[:max_len].rstrip()


def _ps_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_stamp_postscript(*, page_numbers: bool, watermark: str, total_pages: int,
                            start_page: int = 1) -> str:
    # Global VM retains the counter across the PDF interpreter's page restores.
    setup = f"currentglobal true setglobal /StudioCounter 1 dict def setglobal StudioCounter /n {int(start_page)} put"
    commands = ["currentpagedevice /PageSize get aload pop /H exch def /W exch def"]
    mark = _sanitize_stamp_text(watermark)
    if mark:
        commands.append(f"""gsave W 2 div H 2 div translate 45 rotate
            /mark ({_ps_escape(mark)}) def /Helvetica-Bold 1 selectfont
            /Helvetica-Bold W 0.8 mul mark stringwidth pop div H 0.18 mul min selectfont
            0.16 .setfillconstantalpha 0.35 setgray
            mark stringwidth pop -2 div 0 moveto mark show grestore""")
    if page_numbers:
        commands.append(f"""/Helvetica 10 selectfont 0.42 setgray
            /num StudioCounter /n get 12 string cvs def /suffix (  /  {int(total_pages)}) def
            W num stringwidth pop sub suffix stringwidth pop sub 2 div 18 moveto
            num show suffix show StudioCounter /n StudioCounter /n get 1 add put""")
    body = "\n".join(commands)
    return f"{setup}\n<< /EndPage {{ exch pop 0 eq {{ gsave initgraphics 8 dict begin\n{body}\nend grestore true }} {{ false }} ifelse }} >> setpagedevice"


def _finalize_pdf(src: Path, dst: Path, *, compress: str, page_numbers: bool, watermark: str,
                  total_pages: int, start_page: int, cwd: Path, scan_filter: str = "none",
                  user_password: str = "", owner_password: str = "") -> Path:
    user_password = _validate_pdf_password(user_password)
    owner_password = _validate_pdf_password(owner_password)
    watermark = _sanitize_stamp_text(watermark)
    if compress == "none" and not (page_numbers or watermark or scan_filter == "grayscale" or user_password):
        return src
    args = ["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite"]
    if compress != "none":
        args.append(f"-dPDFSETTINGS=/{compress}")
    if scan_filter == "grayscale":
        args.extend(["-sColorConversionStrategy=Gray", "-dProcessColorModel=/DeviceGray"])
    if user_password:
        args.extend([f"-sOwnerPassword={owner_password or user_password}", f"-sUserPassword={user_password}",
                     "-dEncryptionR=3", "-dKeyLength=128", "-dPermissions=-3904"])
    args.extend(["-dAutoRotatePages=/None", f"-sOutputFile={dst.relative_to(cwd)}"])
    if watermark:
        args.append("-dALLOWPSTRANSPARENCY")
    if page_numbers or watermark:
        args.extend(["-c", _build_stamp_postscript(page_numbers=page_numbers, watermark=watermark,
                                                   total_pages=total_pages, start_page=start_page)])
    try:
        _run(*args, "-f", src, cwd=cwd)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        if user_password:
            raise ValueError("Không thể tạo PDF được bảo vệ bằng mật khẩu.") from None
        raise
    return dst


def _publish_directory(folder, base):
    for target in _candidates(base, directory=True):
        try:
            target.mkdir()
        except FileExistsError:
            continue
        try:
            folder.replace(target)
        except OSError:
            target.rmdir()
            raise
        return target


def _ocr_sheet(sheet, folder, index, lang, cancel_event):
    # Render the composed sheet so rotations, scan filters and n-up survive OCR.
    from .media_studio import _run_auxiliary

    stem = folder / f"ocr-{index}"
    png = stem.with_suffix(".png")
    try:
        with budget.reserve(page_mib(240) + 80, cancel_event):
            _run_auxiliary(["pdftoppm", "-singlefile", "-scale-to", "3000", "-png", sheet, stem],
                           120, cancel_event)
            _run_auxiliary(["tesseract", png, stem, "-l", lang, "pdf"], 300, cancel_event)
    except FileNotFoundError as exc:
        raise RuntimeError("Install poppler-utils and tesseract for OCR") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"OCR failed: {exc.stderr[:240]}") from exc
    finally:
        png.unlink(missing_ok=True)
    return stem.with_suffix(".pdf")


def export_pages_to_pdf(pages: list[PageItem], output_path: str, page_fit="original",
                        compress="none", *, split_every: int = 0, page_numbers: bool = False,
                        watermark: str = "", scan_filter: str = "none", user_password: str = "",
                        owner_password: str = "", nup: int = 1, ocr_lang: str = "",
                        emit=None, cancel_event=None) -> dict:
    if ocr_lang not in ("", "eng", "vie", "vie+eng"):
        raise ValueError("Invalid OCR language")
    user_password = _validate_pdf_password(user_password)
    owner_password = _validate_pdf_password(owner_password)
    _validate(pages)
    _validate_scan_filter(scan_filter)
    if (type(split_every) is not int or not 0 <= split_every <= 10000
            or type(nup) is not int or nup not in (1, 2, 4)
            or not isinstance(page_numbers, bool) or not isinstance(watermark, str)):
        raise ValueError("Tùy chọn xuất PDF không hợp lệ.")
    watermark = _sanitize_stamp_text(watermark)
    target = Path(output_path).expanduser().absolute()
    if (target.suffix.lower() != ".pdf" or target.is_dir()
            or page_fit not in ("original", "a4") or compress not in COMPRESS):
        raise ValueError("Tên PDF hoặc tùy chọn xuất không hợp lệ.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)
        sheet_count = (len(pages) + nup - 1) // nup
        parts = []
        step = split_every or sheet_count
        chunks = (sheet_count + step - 1) // step
        finalize = bool(compress != "none" or page_numbers or watermark or scan_filter == "grayscale"
                        or user_password)
        total = sheet_count * (2 if ocr_lang else 1) + chunks * (1 + int(finalize))
        _check_cancelled(cancel_event)
        if nup == 1:
            clean_scan = scan_filter == "clean_scan"
            extracted = {} if clean_scan else _extract_pages(pages, folder)
            for i, page in enumerate(pages, 1):
                _check_cancelled(cancel_event)
                if page.kind == "blank":
                    part = _blank_pdf(folder, i, page.rotation)
                elif page.kind == "image":
                    with budget.reserve(_image_cost(page.source_path), cancel_event):
                        part = _image_pdf(page, folder, i, page_fit, scan_filter)
                elif clean_scan:
                    with budget.reserve(page_mib(200, scan_filter), cancel_event):
                        part = _clean_scan_pdf_page(page, folder, i)
                else:
                    part = extracted[page.source_path, page.source_page]
                    if page.rotation:
                        rotated = folder / f"rotated-{i}.pdf"
                        shutil.copyfile(part, rotated)
                        _rotate_extracted(rotated, page.rotation)
                        part = rotated
                parts.append(part)
                _notify(emit, i, total)
        else:
            for i, start in enumerate(range(0, len(pages), nup), 1):
                sheet = pages[start:start + nup]
                cost = max(_image_cost(p.source_path) if p.kind == "image" else page_mib(150, scan_filter)
                           for p in sheet)
                with budget.reserve(cost + decoded_mib(A4_150, 4), cancel_event):
                    parts.append(_nup_pdf(sheet, folder, i, nup, scan_filter))
                _notify(emit, i, total)
        if ocr_lang:
            if emit:
                emit("stage", f"OCR · {ocr_lang}")
            for i, part in enumerate(parts):
                _check_cancelled(cancel_event)
                parts[i] = _ocr_sheet(part, folder, i, ocr_lang, cancel_event)
                _notify(emit, sheet_count + i + 1, total)
        if emit:
            emit("stage", "Đang ghép PDF…")
        split_dir = folder / "split"
        if split_every:
            split_dir.mkdir()
        names = []
        total_bytes = 0
        done = len(parts) * (2 if ocr_lang else 1)
        for idx, start in enumerate(range(0, len(parts), step), 1):
            _check_cancelled(cancel_event)
            chunk = parts[start:start + step]
            if split_every and len(chunk) == 1:
                merged = chunk[0]
            else:
                merged = folder / f"merged-{idx}.pdf"
                _run("pdfunite", *chunk, merged)
            done += 1
            _notify(emit, done, total)
            _check_cancelled(cancel_event)
            if compress != "none" and emit:
                emit("stage", "Đang nén PDF…")
            result = _finalize_pdf(merged, folder / f"final-{idx}.pdf", compress=compress,
                                   page_numbers=page_numbers, watermark=watermark, total_pages=len(parts),
                                   start_page=start + 1, cwd=folder, scan_filter=scan_filter,
                                   user_password=user_password, owner_password=owner_password)
            if finalize:
                done += 1
                _notify(emit, done, total)
            if split_every:
                name = f"{target.stem}-part-{idx:0{max(2, len(str(chunks)))}d}.pdf"
                os.link(result, split_dir / name)
                names.append(name)
                total_bytes += result.stat().st_size
                if result != merged:
                    result.unlink(missing_ok=True)
                if len(chunk) > 1:
                    merged.unlink(missing_ok=True)
        _check_cancelled(cancel_event)
        if split_every:
            published = _publish_directory(split_dir, target.parent / target.stem)
            return dict(dir=str(published), paths=[str(published / name) for name in names],
                        files=len(names), pages=len(parts), size_mb=round(total_bytes/1048576, 2))
        size = result.stat().st_size
        for path in _candidates(target):
            try:
                os.link(result, path)
            except FileExistsError:
                continue
            return dict(path=str(path), name=path.name, pages=sheet_count, size_mb=round(size/1048576, 2))


def unlock_pdf(input_path: str, output_dir: str, password: str, *, emit=None, cancel_event=None) -> dict:
    source = _source(input_path)
    if source.suffix.lower() != ".pdf":
        raise ValueError("Chọn tệp PDF để gỡ mật khẩu.")
    password = _validate_pdf_password(password, required=True)
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    if emit:
        emit("stage", "Đang gỡ mật khẩu PDF…")
    _notify(emit, 0, 1)
    with TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp)
        dst = folder / "unlocked.pdf"
        try:
            # Ghostscript can otherwise exit successfully after a decryption error.
            _run("gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-dPDFSTOPONERROR", "-sDEVICE=pdfwrite",
                 f"-sPDFPassword={password}", f"-sOutputFile={dst.name}", "-f", source, cwd=folder)
        except (ValueError, OSError, subprocess.TimeoutExpired):
            raise ValueError("Mật khẩu PDF không đúng hoặc không thể mở khóa tệp.") from None
        pages = 0
        if shutil.which("pdfinfo"):
            info = _run("pdfinfo", dst)
            count = re.search(rb"^Pages:[ \t]+(\d+)", info, re.MULTILINE)
            if count:
                pages = int(count[1])
        _check_cancelled(cancel_event)
        size = dst.stat().st_size
        for path in _candidates(root / f"{source.stem}-unlocked.pdf"):
            try:
                os.link(dst, path)
            except FileExistsError:
                continue
            _notify(emit, 1, 1)
            return dict(path=str(path), name=path.name, pages=pages,
                        size_mb=round(size/1048576, 2), unlocked=True)


def export_pages_to_images(pages: list[PageItem], output_dir: str, fmt="png",
                           dpi=150, *, scan_filter: str = "none", emit=None,
                           max_workers: int | None = None, cancel_event=None) -> dict:
    _validate(pages)
    _validate_scan_filter(scan_filter)
    if fmt not in ("png", "jpg") or dpi not in (150, 200, 300) or not str(output_dir).strip():
        raise ValueError("Tùy chọn xuất ảnh không hợp lệ.")
    if max_workers is not None and (type(max_workers) is not int or max_workers < 1):
        raise ValueError("Tùy chọn xuất ảnh không hợp lệ.")
    workers = budget.workers(len(pages), max_workers)
    cancelled = cancel_event or threading.Event()
    pad = max(3, len(str(len(pages))))
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    name = next((Path(page.source_path).stem for page in pages if page.kind != "blank"), "blank-pages")
    with TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp) / "pages"
        folder.mkdir()

        def _render_one(i, item):
            png = Path(tmp) / f"render-{i:0{pad}d}.png"
            cost = _image_cost(item.source_path) if item.kind == "image" else page_mib(dpi, scan_filter)
            with (budget.reserve(cost, cancelled, requested=max_workers),
                  closing(_render_page_image(item, png, dpi)) as img,
                  closing(_apply_scan_filter(img, scan_filter, consume=True)) as filtered):
                if cancelled.is_set():
                    raise CancelledError
                filtered.save(folder / f"page-{i:0{pad}d}.{fmt}", dpi=(dpi, dpi), quality=95)

        with ThreadPoolExecutor(max_workers=workers) as executor:
            remaining = iter(enumerate(pages, 1))
            pending = set()
            completed = 0
            try:
                while completed < len(pages):
                    if cancelled.is_set():
                        raise CancelledError
                    while len(pending) < workers and (entry := next(remaining, None)):
                        pending.add(executor.submit(_render_one, *entry))
                    finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for future in finished:
                        future.result()
                        completed += 1
                        _notify(emit, completed, len(pages))
            except BaseException:
                cancelled.set()
                for future in pending:
                    future.cancel()
                raise
        if cancelled.is_set():
            raise CancelledError
        target = _publish_directory(folder, root / name)
        return dict(dir=str(target), count=len(pages), format=fmt)


class PdfStudioWorker:
    operations = {"load": inspect_and_load_files, "pdf": export_pages_to_pdf,
                  "images": export_pages_to_images, "unlock": unlock_pdf}

    def __init__(self, on_event):
        self.emit = on_event
        self.thread = None
        self._cancel = threading.Event()

    def cancel(self, *, notify=False):
        self._notify_cancel = notify
        self._cancel.set()

    @property
    def is_running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, operation, *args, **kwargs):
        if self.is_running:
            raise ValueError("PDF Studio đang xử lý.")
        work = self.operations[operation]
        self._notify_cancel = False
        self._cancel.clear()
        kwargs["cancel_event"] = self._cancel

        def run():
            try:
                if operation in ("pdf", "images"):
                    self.emit("stage", "Đang xuất trang…")
                result = work(*args, emit=self.emit, **kwargs)
            except CancelledError:
                if self._notify_cancel:
                    self.emit("cancelled", None)
                return
            except Exception as exc:
                self.emit("error", str(exc))
            else:
                self.emit("complete", result)

        self.thread = threading.Thread(target=run, name="pdf-studio", daemon=False)
        self.thread.start()
