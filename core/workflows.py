"""Small typed pipelines using existing workers. Only local, explicit inputs."""
from concurrent.futures import CancelledError
from pathlib import Path
from tempfile import TemporaryDirectory

from .media_studio import (ImageOptions, MediaTranscodeOptions, VIDEO_EXTENSIONS,
                           batch_process_images, transcode_media)
from .pdf_studio import inspect_and_load_files, export_pages_to_pdf
from .screen_ocr import capture_screen_region, OcrOptions, run_ocr_image

# (accepted input types, output type). A terminal result cannot feed another step.
STEPS = {
    "snip": ({"empty"}, "images"),
    "resize": ({"images"}, "images"),
    "strip": ({"images"}, "images"),
    "pdf": ({"images", "documents"}, "file"),
    "searchable": ({"images", "documents"}, "file"),
    "ocr": ({"images"}, "text"),
    "compact": ({"text"}, "text"),
    "vault": ({"text"}, "saved"),
    "video": ({"video"}, "file"),
}


def validate(paths, steps):
    if not isinstance(steps, list) or not 1 <= len(steps) <= len(STEPS):
        raise ValueError("flowInvalid")
    kinds = {"video" if p.suffix.lower() in VIDEO_EXTENSIONS else
             "documents" if p.suffix.lower() == ".pdf" else "images" for p in paths}
    if "video" in kinds and len(paths) != 1:
        raise ValueError("flowOneVideo")
    kind = ("empty" if not paths else "documents" if "documents" in kinds else next(iter(kinds)))
    seen = set()
    for step in steps:
        if not isinstance(step, str) or step not in STEPS or step in seen or kind not in STEPS[step][0]:
            raise ValueError("flowInvalid")
        seen.add(step)
        kind = STEPS[step][1]
    if kind not in ("saved", "file"):
        raise ValueError("flowInvalid")


def run(paths, steps, directory, lang, cancel, progress):
    paths = [Path(p) for p in paths]
    validate(paths, steps)
    if not directory.is_absolute() or any(not p.is_absolute() or not p.is_file() for p in paths):
        raise ValueError("flowMissing")
    with TemporaryDirectory(prefix="niri-flow-") as tmp:
        folder = Path(tmp)
        for index, step in enumerate(steps, 1):
            if cancel.is_set():
                raise CancelledError
            progress(index, step)
            if step == "snip":
                paths = [capture_screen_region(folder / "region.png", cancel_event=cancel)]
            elif step in ("strip", "resize"):
                opts = ImageOptions(fmt="png", strip_exif=True,
                                    max_width=1920 if step == "resize" else 0)
                result = batch_process_images(paths, folder / step, opts, cancel_event=cancel)
                if result["cancelled"]:
                    raise CancelledError
                if result["errors"] or len(result["items"]) != len(paths):
                    raise ValueError("flowMissing")
                paths = [Path(item["output"]) for item in result["items"]]
            elif step in ("pdf", "searchable"):
                pages = inspect_and_load_files([str(p) for p in paths], thumb_dir=folder, cancel_event=cancel)
                result = export_pages_to_pdf(pages, str(directory / "workflow.pdf"), compress="ebook",
                                             scan_filter="clean_scan", cancel_event=cancel,
                                             ocr_lang=lang if step == "searchable" else "")
                return {"path": result["path"]}
            elif step == "ocr":
                text = "\n".join(run_ocr_image(p, OcrOptions(lang=lang), cancel_event=cancel)["text"]
                                 for p in paths)
            elif step == "compact":
                text = " ".join(text.split())
            elif step == "vault":
                if not text.strip() or len(text) > 32768:
                    raise ValueError("flowText")
                return {"text": text}
            elif step == "video":
                opts = MediaTranscodeOptions(max_height=1080, strip_metadata=True, encoder="auto", suffix="-1080p")
                return {"path": transcode_media(paths[0], directory, opts, cancel_event=cancel)["output"]}
