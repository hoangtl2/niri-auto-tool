"""Batch image conversion with atomic, non-clobbering output."""

import os
import subprocess
import threading
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .pdf_studio import _candidates

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".avif"}
IMAGE_FORMATS = {"png", "jpg", "webp", "avif"}
_ORIENTATION = 0x0112
_PNG_MODES = {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16", "I;16B"}


@dataclass
class ImageOptions:
    fmt: str = "webp"
    quality: int = 85
    max_width: int = 0
    max_height: int = 0
    strip_exif: bool = True
    suffix: str = ""

    def validate(self) -> None:
        if not isinstance(self.fmt, str) or self.fmt not in IMAGE_FORMATS:
            raise ValueError(f"Unsupported image format: {self.fmt}")
        if type(self.quality) is not int or not 1 <= self.quality <= 100:
            raise ValueError("Image quality must be an integer from 1 to 100.")
        if any(type(limit) is not int or limit < 0 for limit in (self.max_width, self.max_height)):
            raise ValueError("Image dimensions must be non-negative integers.")


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError("Image processing cancelled.")


def _ffmpeg(*args) -> None:
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300, check=True,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg is required for AVIF processing.") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip()
        raise ValueError(f"ffmpeg: {detail or 'Could not process AVIF image.'}") from exc


def _open_image(source: Path, folder: Path):
    from PIL import Image, UnidentifiedImageError

    try:
        return Image.open(source)
    except UnidentifiedImageError:
        if source.suffix.lower() != ".avif":
            raise
        decoded = folder / "decoded.png"
        _ffmpeg("-i", source, "-frames:v", "1", decoded)
        return Image.open(decoded)


def _prepare_image(image, options: ImageOptions):
    from PIL import Image

    # Turn color-key and palette transparency into alpha before removing metadata.
    if image.mode != "RGBA" and image.has_transparency_data:
        image = image.convert("RGBA")

    high_depth = image.mode.startswith("I;16")
    bounds = (options.max_width or image.width, options.max_height or image.height)
    if image.width > bounds[0] or image.height > bounds[1]:
        if image.mode in {"1", "P"}:
            image = image.convert("L" if image.mode == "1" else "RGB")
        elif high_depth:
            # Pillow's integer reduction needs a mode wider than unsigned 16-bit.
            image = image.convert("I")
        image.thumbnail(bounds, resample=Image.Resampling.LANCZOS)

    if high_depth:
        if options.fmt in {"jpg", "webp"}:
            image = image.convert("I").point(lambda value: value / 257).convert("L")
        else:
            image = image.convert("I;16")
    if options.fmt == "jpg":
        if image.mode == "RGBA":
            background = Image.new("RGB", image.size, "white")
            background.paste(image, mask=image.getchannel("A"))
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")
    elif options.fmt in {"png", "avif"} and image.mode not in _PNG_MODES:
        image = image.convert("RGB")
    image.info.clear()
    return image


def _encode_image(image, target: Path, options: ImageOptions, exif) -> None:
    if options.fmt == "avif":
        staging_png = target.with_suffix(".png")
        image.save(staging_png, optimize=True)
        crf = round((100 - options.quality) * 63 / 99)
        metadata = ["-map_metadata", "-1"] if options.strip_exif else []
        _ffmpeg("-i", staging_png, "-frames:v", "1", "-c:v", "libaom-av1",
                "-still-picture", "1", "-crf", str(crf), *metadata, target)
        return

    settings = {"optimize": True} if options.fmt == "png" else {"quality": options.quality}
    if exif:
        settings["exif"] = exif
    image.save(target, **settings)


def _savings(before: int, after: int) -> dict:
    saved = before - after
    return dict(before_bytes=before, after_bytes=after, saved_bytes=saved,
                saved_pct=round(100 * saved / before, 2) if before else 0.0)


def process_image(src_path: str | Path, output_dir: str | Path, options: ImageOptions, *,
                  cancel_event: threading.Event | None = None) -> dict:
    """Convert a still image and raise CancelledError if cancelled before publication."""
    _check_cancelled(cancel_event)
    options.validate()
    from PIL import ImageOps

    source = Path(src_path).expanduser().resolve(strict=True)
    if not source.is_file() or source.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError(f"Unsupported image file: {source}")
    before = source.stat().st_size
    root = Path(output_dir).expanduser().resolve()
    target = (root / source.name).with_name(f"{source.stem}{options.suffix}.{options.fmt}")
    root.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(dir=root) as tmp:
        folder = Path(tmp)
        encoded = folder / f"encoded.{options.fmt}"
        with _open_image(source, folder) as original:
            image = ImageOps.exif_transpose(original)
            exif = None
            if not options.strip_exif and options.fmt != "avif":
                exif = original.getexif()
                if _ORIENTATION in exif:
                    exif[_ORIENTATION] = 1
                exif = exif.tobytes() if exif else None
        image = _prepare_image(image, options)
        with image:
            width, height = image.size
            _encode_image(image, encoded, options, exif)
        after = encoded.stat().st_size

        for candidate in _candidates(target):
            _check_cancelled(cancel_event)
            try:
                os.link(encoded, candidate)
            except FileExistsError:
                continue
            return dict(source=str(source), output=str(candidate), name=candidate.name,
                        format=options.fmt, width=width, height=height, **_savings(before, after))


def batch_process_images(paths: list[str | Path], output_dir: str | Path, options: ImageOptions, *,
                         emit=None, cancel_event: threading.Event | None = None,
                         max_workers: int | None = None) -> dict:
    """Report completed attempts through emit(done, total) and return results in input order."""
    options.validate()
    if max_workers is not None and (type(max_workers) is not int or max_workers < 0):
        raise ValueError("max_workers must be a non-negative integer.")
    event = cancel_event if cancel_event is not None else threading.Event()
    total = len(paths)
    root = Path(output_dir).expanduser().resolve()
    workers = min(total, max_workers or min(4, os.cpu_count() or 2))
    items = {}
    errors = {}
    done = 0

    if workers and not event.is_set():
        remaining = iter(enumerate(paths))
        pending = {}
        with ThreadPoolExecutor(max_workers=workers) as executor:
            def fill_workers():
                while len(pending) < workers and not event.is_set():
                    entry = next(remaining, None)
                    if entry is None:
                        break
                    index, path = entry
                    future = executor.submit(process_image, path, root, options, cancel_event=event)
                    pending[future] = index, path

            fill_workers()
            while pending:
                if event.is_set():
                    for future in tuple(pending):
                        if future.cancel():
                            del pending[future]
                completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in completed:
                    index, path = pending.pop(future)
                    try:
                        items[index] = future.result()
                    except CancelledError:
                        continue
                    except Exception as exc:
                        errors[index] = dict(source=str(path), error=str(exc))
                    done += 1
                    if emit is not None:
                        emit(done, total)
                fill_workers()

    ordered_items = [items[index] for index in sorted(items)]
    ordered_errors = [errors[index] for index in sorted(errors)]
    before = sum(item["before_bytes"] for item in ordered_items)
    after = sum(item["after_bytes"] for item in ordered_items)
    return dict(items=ordered_items, errors=ordered_errors, processed=len(ordered_items),
                total=total, cancelled=event.is_set(), output_dir=str(root), **_savings(before, after))
