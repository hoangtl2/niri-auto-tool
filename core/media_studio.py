"""Image conversion and media transcoding with atomic, non-clobbering output."""

import json
import math
import os
import re
import selectors
import subprocess
import threading
import time
from concurrent.futures import FIRST_COMPLETED, CancelledError, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from .pdf_studio import _candidates
from .resources import budget, decoded_mib

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts", ".flv"}
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus", ".aac"}
MEDIA_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS
MEDIA_PRESETS = {"mp4", "webm", "mp3", "m4a", "opus"}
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
        raise CancelledError("Media Studio job cancelled.")


def _run_auxiliary(command, timeout, cancel_event=None):
    """Bound diagnostic and metadata reads, and always reap codec helpers."""
    _check_cancelled(cancel_event)
    with TemporaryFile() as output, TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=errors)
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                _check_cancelled(cancel_event)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    process.wait(timeout=min(.15, remaining) if cancel_event is not None else remaining)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        _check_cancelled(cancel_event)
        if process.returncode:
            errors.seek(0)
            detail = errors.read(8192).decode(errors="replace")
            raise subprocess.CalledProcessError(process.returncode, command, stderr=detail)
        output.seek(0)
        data = output.read(1048577)
        if len(data) > 1048576:
            raise ValueError("Media metadata exceeds 1 MiB.")
        return data.decode(errors="replace")


def _ffmpeg(*args, cancel_event=None) -> None:
    try:
        _run_auxiliary(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], 300, cancel_event)
    except FileNotFoundError as exc:
        raise RuntimeError("ffmpeg is required for AVIF processing.") from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip()
        raise ValueError(f"ffmpeg: {detail or 'Could not process AVIF image.'}") from exc


def _open_image(source: Path, folder: Path, cancel_event=None):
    from PIL import Image, UnidentifiedImageError

    try:
        return Image.open(source)
    except UnidentifiedImageError:
        if source.suffix.lower() != ".avif":
            raise
        decoded = folder / "decoded.png"
        # The fallback has no Pillow header dimensions until conversion.
        with budget.reserve(256, cancel_event):
            _ffmpeg("-i", source, "-frames:v", "1", decoded, cancel_event=cancel_event)
        return Image.open(decoded)


def _prepare_image(image, options: ImageOptions):
    from PIL import Image

    caller = image

    def swap(nxt):
        nonlocal image
        if nxt is not image and image is not caller:
            image.close()
        image = nxt

    try:
        # Turn color-key and palette transparency into alpha before removing metadata.
        if image.mode != "RGBA" and image.has_transparency_data:
            swap(image.convert("RGBA"))

        high_depth = image.mode.startswith("I;16")
        bounds = (options.max_width or image.width, options.max_height or image.height)
        if image.width > bounds[0] or image.height > bounds[1]:
            if image.mode in {"1", "P"}:
                swap(image.convert("L" if image.mode == "1" else "RGB"))
            elif high_depth:
                # Pillow's integer reduction needs a mode wider than unsigned 16-bit.
                swap(image.convert("I"))
            image.thumbnail(bounds, resample=Image.Resampling.LANCZOS)

        if high_depth:
            if options.fmt in {"jpg", "webp"}:
                swap(image.convert("I"))
                swap(image.point(lambda value: value / 257))
                swap(image.convert("L"))
            else:
                swap(image.convert("I;16"))
        if options.fmt == "jpg":
            if image.mode == "RGBA":
                background = Image.new("RGB", image.size, "white")
                with closing(image.getchannel("A")) as alpha:
                    try:
                        background.paste(image, mask=alpha)
                    except BaseException:
                        background.close()
                        raise
                swap(background)
            elif image.mode != "RGB":
                swap(image.convert("RGB"))
        elif options.fmt in {"png", "avif"} and image.mode not in _PNG_MODES:
            swap(image.convert("RGB"))
    except Exception:
        if image is not caller:
            image.close()
        raise
    image.info.clear()
    return image


def _encode_image(image, target: Path, options: ImageOptions, exif, cancel_event=None) -> None:
    if options.fmt == "avif":
        staging_png = target.with_suffix(".png")
        image.save(staging_png, optimize=True)
        crf = round((100 - options.quality) * 63 / 99)
        metadata = ["-map_metadata", "-1"] if options.strip_exif else []
        _ffmpeg("-i", staging_png, "-frames:v", "1", "-c:v", "libaom-av1",
                "-still-picture", "1", "-crf", str(crf), *metadata, target, cancel_event=cancel_event)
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
                  cancel_event: threading.Event | None = None, worker_limit=None) -> dict:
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

    with TemporaryDirectory(dir=root) as tmp, ExitStack() as resources:
        folder = Path(tmp)
        encoded = folder / f"encoded.{options.fmt}"
        original = resources.enter_context(closing(_open_image(source, folder, cancel_event)))
        resources.enter_context(budget.reserve(decoded_mib(original.size), cancel_event, requested=worker_limit))
        if original.format == "JPEG" and (options.max_width or options.max_height):
            exif = original.getexif()
            # Resize bounds use display axes, while draft uses stored JPEG axes.
            bw, bh = options.max_width, options.max_height
            if exif.get(_ORIENTATION) in {5, 6, 7, 8}:
                bw, bh = bh, bw
            scale = min(
                bw / original.width if bw else 1.0,
                bh / original.height if bh else 1.0,
            )
            if scale < 0.5:
                draft_w = max(1, math.ceil(original.width * scale * 2))
                draft_h = max(1, math.ceil(original.height * scale * 2))
                original.draft(None, (draft_w, draft_h))
        original.load()  # PNG orientation metadata may appear only after decoding.
        exif = original.getexif()
        image = original
        if exif.get(_ORIENTATION, 1) in range(2, 9):
            image = ImageOps.exif_transpose(original)
            if image is not original:
                resources.enter_context(closing(image))
        if not options.strip_exif and options.fmt != "avif" and exif:
            if _ORIENTATION in exif:
                exif[_ORIENTATION] = 1
            exif = exif.tobytes()
        else:
            exif = None
        if image is not original:
            original.close()
        _check_cancelled(cancel_event)
        prepared = _prepare_image(image, options)
        if prepared is not image:
            resources.enter_context(closing(prepared))
            image.close()
        width, height = prepared.size
        _check_cancelled(cancel_event)
        _encode_image(prepared, encoded, options, exif, cancel_event)
        prepared.close()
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
    workers = budget.workers(total, max_workers)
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
                    future = executor.submit(process_image, path, root, options, cancel_event=event,
                                             worker_limit=max_workers)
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


def parse_timecode(raw: str | int | float | None) -> float | None:
    """Parse seconds, minutes and seconds, or hours, minutes and seconds."""
    if raw is None:
        return None
    try:
        if isinstance(raw, str):
            value = raw.strip()
            if not value:
                return None
            if re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", value):
                seconds = float(value)
            else:
                match = re.fullmatch(r"(?:([0-9]+):)?([0-9]{1,2}):([0-9]{1,2}(?:\.[0-9]+)?)", value)
                if not match:
                    raise ValueError
                hours, minutes, seconds = match.groups()
                minutes, seconds = int(minutes), float(seconds)
                if minutes >= 60 or seconds >= 60:
                    raise ValueError
                seconds += 60 * minutes + 3600 * float(hours or 0)
        elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
            seconds = float(raw)
        else:
            raise ValueError
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError(f"Invalid timecode: {raw!r}") from None
    return seconds


def _probe_duration(value) -> float | None:
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    return duration if math.isfinite(duration) and duration > 0 else None


def probe_media_info(src_path: str | Path, *, cancel_event=None) -> dict:
    """Identify the first playable video and audio streams in a local file."""
    source = Path(src_path).expanduser().resolve()
    if not source.is_file():
        raise ValueError(f"Not a readable media file: {source}")
    try:
        result = _run_auxiliary(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,codec_name,width,height,duration,nb_frames:"
             "stream_disposition=attached_pic", "-of", "json", source], 30, cancel_event,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("ffprobe is required for media processing.") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Could not probe {source}: {exc.stderr.strip()}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"Could not probe media file: {source}") from exc
    try:
        metadata = json.loads(result)
        size = source.stat().st_size
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not probe media file: {source}") from exc
    if not isinstance(metadata, dict):
        raise ValueError(f"Could not probe media file: {source}")

    raw_streams = metadata.get("streams", [])
    streams = [s for s in raw_streams if isinstance(s, dict)] if isinstance(raw_streams, list) else []
    video = next(
        (
            stream for stream in streams
            if stream.get("codec_type") == "video"
            and not (isinstance(stream.get("disposition"), dict)
                     and stream["disposition"].get("attached_pic"))
        ),
        {},
    )
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
    if not (video or audio):
        raise ValueError(f"No video or audio stream in {source}")
    kind = "video" if video else "audio"
    fmt = metadata.get("format")
    duration = _probe_duration(fmt.get("duration") if isinstance(fmt, dict) else None)
    if duration is None:
        duration = max(filter(None, (_probe_duration(s.get("duration")) for s in (video, audio))),
                       default=None)
    if (video and not audio and source.suffix.lower() in IMAGE_EXTENSIONS
            and video.get("nb_frames", "N/A") in ("N/A", "1", 1)):
        kind, duration = "image", None
    return dict(path=str(source), name=source.name, kind=kind, duration_s=duration,
                size_bytes=size, width=video.get("width"), height=video.get("height"),
                video_codec=video.get("codec_name"), audio_codec=audio.get("codec_name"),
                has_video=bool(video), has_audio=bool(audio))


@dataclass
class MediaTranscodeOptions:
    preset: str = "mp4"
    crf: int = 26
    max_height: int = 0
    audio_bitrate: str = "128k"
    start_time: str = ""
    end_time: str = ""
    mute: bool = False
    suffix: str = ""

    encoder: str = "cpu"
    target_mib: int = 0
    strip_metadata: bool = False

    def validate(self) -> None:
        if not isinstance(self.preset, str) or self.preset not in MEDIA_PRESETS:
            raise ValueError(f"Unsupported media preset: {self.preset}")
        if type(self.crf) is not int or not 0 <= self.crf <= 51:
            raise ValueError("CRF must be an integer from 0 to 51.")
        if type(self.max_height) is not int or self.max_height < 0:
            raise ValueError("Maximum height must be a non-negative integer.")
        if (not isinstance(self.audio_bitrate, str)
                or not re.fullmatch(r"[0-9]+[kKmM]", self.audio_bitrate)):
            raise ValueError("Audio bitrate must be a number followed by k or M.")
        if not isinstance(self.mute, bool) or not isinstance(self.suffix, str):
            raise ValueError("Mute must be a boolean and suffix must be a string.")
        if self.encoder not in ("cpu", "auto", "nvenc", "qsv", "vaapi"):
            raise ValueError("Invalid H.264 encoder")
        if type(self.target_mib) is not int or not 0 <= self.target_mib <= 100000:
            raise ValueError("Invalid target size")
        if self.preset != "mp4" and (self.target_mib or self.encoder != "cpu"):
            raise ValueError("Hardware encoding and target size require MP4")
        start, end = parse_timecode(self.start_time), parse_timecode(self.end_time)
        if end is not None and end <= (start if start is not None else 0):
            raise ValueError("End time must be after the start time.")


def _vaapi_device():
    return str(next(iter(sorted(Path("/dev/dri").glob("renderD*"))), "/dev/dri/renderD128"))


def choose_encoder(request, cancel_event=None):
    if request == "cpu":
        return request
    for name in (("nvenc", "qsv", "vaapi") if request == "auto" else (request,)):
        command = ["ffmpeg", "-v", "error", "-nostdin"]
        if name == "vaapi":
            command += ["-vaapi_device", _vaapi_device()]
        command += ["-f", "lavfi", "-i", "color=size=320x240:rate=1", "-frames:v", "1"]
        if name == "vaapi":
            command += ["-vf", "format=nv12,hwupload"]
        try:
            _run_auxiliary(command + ["-c:v", "h264_" + name, "-f", "null", "-"], 5, cancel_event)
        except (OSError, subprocess.SubprocessError):
            continue
        return name
    if request != "auto":
        raise ValueError(f"{request.upper()} unavailable. Try CPU or Auto.")
    return "cpu"


def _video_rate(options, info, duration):
    if not duration or duration <= 0:
        raise ValueError("Unknown duration")
    audio = 0
    if info["has_audio"] and not options.mute:
        audio = int(options.audio_bitrate[:-1]) * (1000 if options.audio_bitrate[-1].lower() == "m" else 1)
    rate = int(options.target_mib * 8388.608 * .96 / duration) - audio
    if rate < 64:
        raise ValueError("Target size too small")
    return f"{min(rate, 100000)}k"


def _transcode_command(source, target, options, info, start, end):
    command = ["ffmpeg", "-progress", "pipe:1", "-nostats", "-hide_banner",
               "-loglevel", "error", "-nostdin"]
    if options.encoder == "vaapi":
        command += ["-vaapi_device", _vaapi_device()]
    if start is not None:
        # Input seeking decodes and discards the frames before the requested time.
        command += ["-ss", f"{start:.6f}"]
    command += ["-i", source]
    if end is not None:
        command += ["-t", f"{end - (start or 0):.6f}"]

    preset = options.preset
    if preset in {"mp4", "webm"}:
        command += ["-map", "0:V:0"]
        if options.target_mib:
            duration = info["duration_s"]
            last = min(end, duration) if end and duration else end or duration
            command += ["-b:v", _video_rate(options, info, last - (start or 0) if last else None)]
        else:
            flag = {"nvenc": "-cq", "qsv": "-global_quality", "vaapi": "-qp"}.get(options.encoder, "-crf")
            command += [flag, str(options.crf)]
        if preset == "mp4":
            codec = "libx264" if options.encoder == "cpu" else "h264_" + options.encoder
            command += ["-c:v", codec]
            if options.encoder != "vaapi":
                command += ["-pix_fmt", "nv12" if options.encoder == "qsv" else "yuv420p"]
        else:
            command += ["-c:v", "libvpx-vp9", "-b:v", "0", "-row-mt", "1"]
        if options.max_height or preset == "mp4":
            height = f"min(ih,{options.max_height})" if options.max_height else "ih"
            if preset == "mp4":
                width = "max(2,trunc(iw*oh/ih/2)*2)"
                height = f"trunc({height}/2)*2"
            else:
                width = "max(1,trunc(iw*oh/ih))"
            upload = ",format=nv12,hwupload" if options.encoder == "vaapi" else ""
            command += ["-vf", f"scale=w='{width}':h='{height}'{upload}"]
    else:
        command += ["-vn"]

    if preset in {"mp4", "webm"} and (options.mute or not info["has_audio"]):
        command += ["-an"]
    else:
        codec = {"mp4": "aac", "webm": "libopus", "mp3": "libmp3lame",
                 "m4a": "aac", "opus": "libopus"}[preset]
        bitrate = options.audio_bitrate
        bitrate = bitrate[:-1] + ("k" if bitrate[-1].lower() == "k" else "M")
        command += ["-map", "0:a:0", "-c:a", codec, "-b:a", bitrate]
    if options.strip_metadata:
        command += ["-map_metadata", "-1", "-map_chapters", "-1"]
    if preset in {"mp4", "m4a"}:
        command += ["-movflags", "+faststart"]
    return [*command, target]


def _terminate_process(process):
    try:
        process.terminate()
    except ProcessLookupError:
        pass


def _read_transcode_progress(process, duration, emit, cancel_event):
    pending = b""
    done = 0
    if emit is not None:
        emit(0, 1000)
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            _check_cancelled(cancel_event)
            if not selector.select(timeout=0.1):
                continue
            chunk = os.read(process.stdout.fileno(), 8192)
            if not chunk:
                break
            *lines, pending = (pending + chunk).split(b"\n")
            if len(pending) > 8192:
                pending = pending[-4096:]
            if emit is None or duration is None:
                continue
            for line in lines:
                key, _, value = line.partition(b"=")
                if key in (b"out_time_us", b"out_time_ms") and value.strip().isdigit():
                    # Older FFmpeg names this field out_time_ms but still reports microseconds.
                    seconds = int(value) / 1_000_000
                    permille = min(999, int(min(seconds, duration) / duration * 1000))
                    if permille > done:
                        done = permille
                        emit(done, 1000)
                        _check_cancelled(cancel_event)


def _run_transcode(command, duration, emit, cancel_event, on_process):
    with TemporaryFile() as stderr:
        _check_cancelled(cancel_event)
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=stderr)
        except FileNotFoundError as exc:
            raise RuntimeError("ffmpeg is required for media processing.") from exc

        try:
            if on_process is not None:
                on_process(process)
            _check_cancelled(cancel_event)
            _read_transcode_progress(process, duration, emit, cancel_event)
            while process.poll() is None:
                _check_cancelled(cancel_event)
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
            _check_cancelled(cancel_event)
            if process.returncode:
                stderr.seek(0)
                detail = stderr.read(8192).decode(errors="replace").strip()
                raise ValueError(f"ffmpeg: {detail or 'Could not transcode media.'}")
        finally:
            if process.poll() is None:
                _terminate_process(process)
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
            if on_process is not None:
                on_process(None)


def transcode_media(src_path: str | Path, output_dir: str | Path, options: MediaTranscodeOptions, *,
                    emit=None, cancel_event: threading.Event | None = None, on_process=None) -> dict:
    """Transcode media, reporting permille progress and the active process (or None)."""
    _check_cancelled(cancel_event)
    options.validate()
    info = probe_media_info(src_path, cancel_event=cancel_event)
    _check_cancelled(cancel_event)
    video_preset = options.preset in {"mp4", "webm"}
    if video_preset:
        if not info["has_video"]:
            raise ValueError("The video preset requires a video stream.")
    elif not info["has_audio"]:
        raise ValueError("The audio preset requires an audio stream.")

    start, end = parse_timecode(options.start_time), parse_timecode(options.end_time)
    duration = info["duration_s"]
    if duration is not None and start is not None and start >= duration:
        raise ValueError("Start time must be before the end of the source media.")
    if options.preset == "mp4" and (options.max_height == 1
                                    or 1 in (info["width"], info["height"])):
        raise ValueError("MP4 needs source and target dimensions of at least two pixels.")
    expected_end = end
    if duration is not None:
        expected_end = duration if end is None else min(duration, end)
    expected_duration = expected_end - (start or 0) if expected_end is not None else None

    source = Path(info["path"])
    root = Path(output_dir).expanduser().resolve()
    target = (root / source.name).with_name(f"{source.stem}{options.suffix}.{options.preset}")
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as tmp:
        encoded = Path(tmp) / f"encoded.{options.preset}"
        encoder = choose_encoder(options.encoder, cancel_event)
        while True:
            chosen = replace(options, encoder=encoder)
            command = _transcode_command(source, encoded, chosen, info, start, end)
            try:
                _run_transcode(command, expected_duration, emit, cancel_event, on_process)
                break
            except ValueError:
                if options.encoder != "auto" or encoder == "cpu":
                    raise
                encoded.unlink(missing_ok=True)
                encoder = "cpu"
        _check_cancelled(cancel_event)
        output_info = probe_media_info(encoded, cancel_event=cancel_event)
        if video_preset and not output_info["has_video"]:
            raise ValueError("The selected range produced no video frames.")

        for candidate in _candidates(target):
            _check_cancelled(cancel_event)
            try:
                os.link(encoded, candidate)
            except FileExistsError:
                continue
            break

    if emit is not None:
        emit(1000, 1000)
    return dict(source=str(source), output=str(candidate), name=candidate.name,
                preset=options.preset, encoder=encoder, duration_s=output_info["duration_s"],
                width=output_info["width"], height=output_info["height"],
                has_audio=output_info["has_audio"],
                **_savings(info["size_bytes"], output_info["size_bytes"]))


class MediaStudioWorker:
    """Run one job at a time and send (event, value) callbacks from its thread."""

    def __init__(self, on_event):
        self.emit = on_event
        self.thread = None
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._process = None

    @property
    def is_running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, operation, *args, **kwargs):
        if operation not in ("images", "media"):
            raise ValueError(f"Unsupported Media Studio operation: {operation}")

        def progress(done, total):
            self.emit("progress", (done, total))

        def run():
            try:
                _check_cancelled(self._cancel_event)
                stage = "Processing images…" if operation == "images" else "Transcoding media…"
                self.emit("stage", stage)
                if operation == "images":
                    result = batch_process_images(*args, emit=progress, cancel_event=self._cancel_event,
                                                  **kwargs)
                    if result["cancelled"]:
                        raise CancelledError
                else:
                    result = transcode_media(*args, emit=progress, cancel_event=self._cancel_event,
                                             on_process=self._track_process, **kwargs)
            except CancelledError:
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
                raise ValueError("Media Studio is already processing a job.")
            self._cancel_event.clear()
            self.thread = threading.Thread(target=run, name="media-studio", daemon=False)
            self.thread.start()

    def _track_process(self, process):
        with self._lock:
            self._process = process
            if process is not None and self._cancel_event.is_set():
                _terminate_process(process)

    def cancel(self):
        with self._lock:
            self._cancel_event.set()
            if self._process is not None:
                _terminate_process(self._process)
