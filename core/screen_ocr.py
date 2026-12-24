"""Capture Wayland images and recognize text with Tesseract."""

import os
import re
import shutil
import subprocess
import threading
from concurrent.futures import CancelledError
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from .resources import budget, decoded_mib

OCR_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
OCR_PSM_CHOICES = {3, 6, 7, 11}
_LANGUAGE = re.compile(r"[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*")
_GEOMETRY = re.compile(r"-?[0-9]+,-?[0-9]+ [1-9][0-9]*x[1-9][0-9]*")
_CLIPBOARD_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp")
_UPSCALE_MAX_SIDE = 8192
_UPSCALE_MAX_PIXELS = 12_000_000


class CaptureCancelledError(CancelledError):
    pass


@dataclass
class OcrOptions:
    lang: str = "vie+eng"
    psm: int = 3
    preprocess: bool = True
    join_lines: bool = False

    def validate(self) -> None:
        if not isinstance(self.lang, str) or not _LANGUAGE.fullmatch(self.lang):
            raise ValueError("OCR language must be one or more language codes separated by '+'.")
        if type(self.psm) is not int or self.psm not in OCR_PSM_CHOICES:
            raise ValueError("OCR page segmentation mode must be 3, 6, 7, or 11.")
        if not isinstance(self.preprocess, bool) or not isinstance(self.join_lines, bool):
            raise ValueError("OCR preprocess and join_lines must be boolean flags.")


def _language_key(directory):
    def stamp(path):
        if path:
            try:
                stat = Path(path).stat()
                return str(path), stat.st_ino, stat.st_mtime_ns
            except OSError:
                return str(path)
        return None

    return (stamp(shutil.which("tesseract")), stamp(os.getenv("TESSDATA_PREFIX")), stamp(directory))


def list_ocr_languages(cache=None) -> list[str]:
    """An optional controller-owned cache is only accessed on its discovery worker."""
    if cache and cache["key"] == _language_key(cache["directory"]):
        return list(cache["languages"])
    try:
        result = subprocess.run(
            ["tesseract", "--list-langs"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ["eng"]

    languages = []
    for line in result.stdout.splitlines():
        language = line.strip()
        if language and language not in {"osd", "snum"} and not language.startswith("List of "):
            languages.append(language)
    if languages and cache is not None:
        match = re.search(r'List of available languages in "([^"]+)"', result.stdout)
        directory = match[1] if match else None
        cache.update(key=_language_key(directory), directory=directory, languages=tuple(languages))
    return languages or ["eng"]


def _flatten_on_white(image):
    from PIL import Image

    if image.has_transparency_data:
        rgba = image if image.mode == "RGBA" else image.convert("RGBA")
        try:
            background = Image.new("RGB", rgba.size, "white")
            with closing(rgba.getchannel("A")) as alpha:
                background.paste(rgba, mask=alpha)
            return background
        finally:
            if rgba is not image:
                rgba.close()
    return image


def _oriented(image):
    from PIL import ImageOps

    image.load()
    return ImageOps.exif_transpose(image) if image.getexif().get(274, 1) in range(2, 9) else image


def preprocess_for_ocr(image):
    from PIL import Image, ImageOps, ImageStat

    with ExitStack() as stages:
        transposed = _oriented(image)
        if transposed is not image:
            stages.enter_context(closing(transposed))
        flattened = _flatten_on_white(transposed)
        if flattened is not transposed:
            stages.enter_context(closing(flattened))
        gray = flattened.convert("L")
    with closing(gray):
        mean = ImageStat.Stat(gray).mean[0]
        lo, hi = gray.getextrema()
        if mean < 110 and (hi - lo) >= 30:
            with closing(ImageOps.invert(gray)) as inverted:
                result = ImageOps.autocontrast(inverted, cutoff=1)
        else:
            result = ImageOps.autocontrast(gray, cutoff=1)
    width, height = result.size
    if (min(width, height) < 900 and max(width, height) * 2 <= _UPSCALE_MAX_SIDE
            and width * height * 4 <= _UPSCALE_MAX_PIXELS):
        with closing(result):
            return result.resize((width * 2, height * 2), Image.Resampling.LANCZOS)
    return result


def clean_ocr_text(text: str, *, join_lines: bool = False) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip("\n")
    if join_lines:
        paragraphs = re.split(r"\n{2,}", text)
        text = "\n\n".join(re.sub(r"\n[^\S\n]*", " ", paragraph) for paragraph in paragraphs)
    return text


def _check_cancelled(cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledError


def _terminate_process(process):
    try:
        process.terminate()
    except ProcessLookupError:
        pass


def _run_command(command, *, cancel_event, on_process, stdout=subprocess.PIPE):
    _check_cancelled(cancel_event)
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=subprocess.PIPE)
    except FileNotFoundError as exc:
        raise RuntimeError(f"{command[0]} is required for Screen OCR. Install {command[0]} and try again.") from exc

    try:
        if on_process is not None:
            on_process(process)
        while True:
            _check_cancelled(cancel_event)
            try:
                output, stderr = process.communicate(timeout=0.1 if cancel_event is not None else None)
            except subprocess.TimeoutExpired:
                continue
            _check_cancelled(cancel_event)
            return subprocess.CompletedProcess(command, process.returncode, output, stderr)
    finally:
        if process.poll() is None:
            _terminate_process(process)
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    process.wait(timeout=1)
                except (OSError, subprocess.SubprocessError):
                    pass
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        if on_process is not None:
            on_process(None)


def _command_output(result, error_message):
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{error_message} {detail}" if detail else error_message)
    return result.stdout


def _destination(dst_path):
    target = Path(dst_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _capture_with_grim(dst_path, *args, cancel_event, on_process):
    _check_cancelled(cancel_event)
    target = _destination(dst_path)
    result = _run_command(["grim", *args, str(target.absolute())],
                          cancel_event=cancel_event, on_process=on_process)
    _command_output(result, "Could not capture the screen with grim.")
    return target


def capture_screen_region(dst_path: str | Path, *, cancel_event=None, on_process=None) -> Path:
    result = _run_command(["slurp"], cancel_event=cancel_event, on_process=on_process)
    if result.returncode or not result.stdout.strip():
        raise CaptureCancelledError
    geometry = result.stdout.decode("ascii", errors="replace").strip()
    if not _GEOMETRY.fullmatch(geometry):
        raise RuntimeError("slurp returned invalid screen region geometry.")
    return _capture_with_grim(dst_path, "-g", geometry, cancel_event=cancel_event, on_process=on_process)


def capture_fullscreen(dst_path: str | Path, *, cancel_event=None, on_process=None) -> Path:
    return _capture_with_grim(dst_path, cancel_event=cancel_event, on_process=on_process)


def read_clipboard_image(dst_path: str | Path, *, cancel_event=None, on_process=None) -> Path:
    from PIL import Image, ImageOps

    types = _run_command(["wl-paste", "--list-types"], cancel_event=cancel_event, on_process=on_process)
    offered = types.stdout.decode("utf-8", errors="replace").split() if types.returncode == 0 else []
    mime_type = next((mime for mime in _CLIPBOARD_IMAGE_TYPES if mime in offered), None)
    if mime_type is None:
        raise ValueError("Clipboard does not contain an image.")

    with TemporaryFile() as data:
        pasted = _run_command(["wl-paste", "--no-newline", "--type", mime_type],
                              cancel_event=cancel_event, on_process=on_process, stdout=data)
        if pasted.returncode or data.tell() == 0:
            raise ValueError("Clipboard does not contain an image.")
        data.seek(0)
        try:
            with closing(Image.open(data)) as image:
                png = ImageOps.exif_transpose(image)
                if png is image:
                    png = image.copy()
                if png.mode == "CMYK":
                    rgb = png.convert("RGB")
                    png.close()
                    png = rgb
        except (OSError, SyntaxError) as exc:
            raise ValueError("Clipboard image could not be decoded.") from exc

    try:
        _check_cancelled(cancel_event)
        target = _destination(dst_path)
        with TemporaryDirectory(dir=target.parent) as folder:
            staged = Path(folder) / "clipboard.png"
            png.save(staged, format="PNG")
            _check_cancelled(cancel_event)
            staged.replace(target)
        return target
    finally:
        png.close()


def run_ocr_image(src_path: str | Path, options: OcrOptions, *, cancel_event=None, on_process=None) -> dict:
    from PIL import Image

    _check_cancelled(cancel_event)
    options.validate()
    source = Path(src_path).expanduser().resolve(strict=True)
    if not source.is_file() or source.suffix.lower() not in OCR_IMAGE_EXTENSIONS:
        raise ValueError(f"Unsupported OCR image file: {source}")

    with TemporaryDirectory() as folder, ExitStack() as resources:
        staged = Path(folder) / "image.png"
        with closing(Image.open(source)) as image:
            width, height = image.size
            resources.enter_context(budget.reserve(decoded_mib(image.size, 16), cancel_event))
            if options.preprocess:
                prepared = preprocess_for_ocr(image)
            else:
                transposed = _oriented(image)
                flattened = _flatten_on_white(transposed)
                try:
                    prepared = flattened.convert("RGB")
                finally:
                    if flattened is not transposed and flattened is not image:
                        flattened.close()
                    if transposed is not image:
                        transposed.close()
        with closing(prepared):
            _check_cancelled(cancel_event)
            prepared.save(staged, format="PNG")
        result = _run_command(
            ["tesseract", str(staged), "stdout", "-l", options.lang, "--psm", str(options.psm)],
            cancel_event=cancel_event, on_process=on_process,
        )
        output = _command_output(result, "Tesseract could not recognize text in the image.")

    text = clean_ocr_text(output.decode("utf-8", errors="replace"), join_lines=options.join_lines)
    return dict(text=text, chars=len(text), words=len(text.split()), lang=options.lang,
                psm=options.psm, preprocess=options.preprocess, join_lines=options.join_lines,
                source=str(source), width=width, height=height)


def make_ocr_preview(src_path: str | Path, dst_path: str | Path, *, max_side: int = 640) -> Path:
    from PIL import Image

    if type(max_side) is not int or max_side < 1:
        raise ValueError("Preview max_side must be a positive integer.")
    preview = Image.open(Path(src_path).expanduser())
    try:
        if preview.format == "JPEG":
            preview.draft("RGB", (max_side * 2, max_side * 2))
        if preview.mode in ("1", "I", "I;16", "I;16B", "I;16L", "F"):
            converted = preview.convert("RGB")
            preview.close()
            preview = converted
        preview.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        oriented = _oriented(preview)
        if oriented is not preview:
            preview.close()
            preview = oriented
        flattened = _flatten_on_white(preview)
        if flattened is not preview:
            preview.close()
            preview = flattened
        if preview.mode != "RGB":
            rgb = preview.convert("RGB")
            preview.close()
            preview = rgb
        target = _destination(dst_path)
        preview.save(target, format="JPEG", quality=82)
        return target
    finally:
        preview.close()


class ScreenOcrWorker:
    """Run one OCR job at a time and call on_event(event, value) from its thread."""

    def __init__(self, on_event):
        self.emit = on_event
        self.thread = None
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._process = None

    @property
    def is_running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, operation, options: OcrOptions | None = None, *,
              capture_dst=None, src_path=None, preview_path=None):
        captures = {
            "snip": (capture_screen_region, "Select a screen region…"),
            "fullscreen": (capture_fullscreen, "Capturing the screen…"),
            "clipboard": (read_clipboard_image, "Reading the clipboard…"),
        }
        if operation != "file" and operation not in captures:
            raise ValueError(f"Unsupported Screen OCR operation: {operation}")
        if operation == "file" and src_path is None:
            raise ValueError("File OCR requires a source image path.")
        if operation in captures and capture_dst is None:
            raise ValueError("Screen OCR capture requires a destination image path.")
        if options is None:
            options = OcrOptions()

        def run():
            process_hooks = dict(cancel_event=self._cancel_event, on_process=self._track_process)
            try:
                _check_cancelled(self._cancel_event)
                options.validate()
                image_path = src_path
                if operation in captures:
                    capture, stage = captures[operation]
                    self.emit("stage", stage)
                    image_path = capture(capture_dst, **process_hooks)
                self.emit("stage", "Recognizing text…")
                result = run_ocr_image(image_path, options, **process_hooks)
                _check_cancelled(self._cancel_event)
                result["image_path"] = str(Path(image_path).expanduser().resolve())
                if preview_path is not None:
                    result["preview_path"] = preview_path
                    try:
                        with budget.reserve(decoded_mib((result["width"], result["height"])), self._cancel_event):
                            make_ocr_preview(image_path, preview_path)
                    except (OSError, ValueError) as exc:
                        preview_path.unlink(missing_ok=True)
                        result["preview_error"] = str(exc)
                    _check_cancelled(self._cancel_event)
            except CancelledError:
                if preview_path is not None:
                    preview_path.unlink(missing_ok=True)
                self.emit("cancelled", None)
            except Exception as exc:
                if self._cancel_event.is_set():
                    self.emit("cancelled", None)
                else:
                    self.emit("error", str(exc))
            else:
                self.emit("complete", result)

        with self._lock:
            if self.is_running:
                raise ValueError("Screen OCR is already processing a job.")
            self._cancel_event.clear()
            self.thread = threading.Thread(target=run, name="screen-ocr", daemon=False)
            self.thread.start()

    def _track_process(self, process):
        with self._lock:
            self._process = process

    def cancel(self):
        with self._lock:
            self._cancel_event.set()
            if self._process is not None:
                _terminate_process(self._process)
