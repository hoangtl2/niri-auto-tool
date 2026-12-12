"""Fixture creation runs in the observer. Only the measured process imports the app."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace


def fixtures(home, job, env):
    if job == "pdf":
        subprocess.run(["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
                        "-sPAPERSIZE=a4", "-sOutputFile=pages.pdf", "-c",
                        "/Helvetica findfont 28 scalefont setfont 1 1 8 {72 540 moveto "
                        "(Niri Auto Tool ) show 8 string cvs show showpage} for"],
                       cwd=home, env=env, check=True)
    if job in ("media", "ocr"):
        from PIL import Image, ImageDraw
        size = (4000, 3000) if job == "media" else (3840, 2160)
        with Image.new("RGB", size, "white") as img:
            ImageDraw.Draw(img).text((220, 200), "Niri Auto Tool 2026", fill="black", font_size=100)
            img.save(home / "0.png")
        if job == "media":
            for i in range(1, 8):
                shutil.copyfile(home / "0.png", home / f"{i}.png")


def vault(mode):
    from core.config import AppConfig
    from core.clipboard_vault import ClipboardVault, VaultItem
    from ui.bridge import script
    from ui.vault import ClipboardVaultController
    from benchmark import stats
    metrics = {}
    for count, size in [(80, 250), (80, 4096), (500, 4096), (500, 32760)]:
        cfg = AppConfig()
        cfg.vault.max_items = count
        payloads = []

        def emit(key, value):
            payloads.append(len(script(key, value).encode()))

        win = SimpleNamespace(cfg=cfg, active_view="vault", ready=True, hibernated=False, emit=emit)
        path = Path(f"vault-{size}-{count}.json")
        controller = ClipboardVaultController(win, path)
        store = controller.vault
        store.history = [VaultItem(str(i), str(i).ljust(size, "a"), chars=size) for i in range(count)]
        controller.push_state()
        prefix = f"v{count}_{size}_"
        metrics[prefix + "initial_bytes"] = sum(payloads)
        times = []
        payloads.clear()
        for i in range(3 if mode == "smoke" else 100):
            text = f"synthetic-{i // 2}".ljust(size, "a")
            start = time.monotonic()
            if not controller.add_text(text, source="clipboard"):
                raise RuntimeError("fixture rejected")
            times.append(1000 * (time.monotonic() - start))
        controller.cleanup()
        loaded = ClipboardVault(path, max_items=count)
        if [i.text for i in loaded.history] != [i.text for i in store.history]:
            raise RuntimeError("history mismatch")
        metrics.update({prefix + k + "_ms": v for k, v in stats(times).items()})
        metrics[prefix + "bytes_per_update"] = sum(payloads) / len(times)
        metrics[prefix + "file_bytes"] = path.stat().st_size
    return metrics


def run(job, mode, workers):
    from core import media_studio, pdf_studio, screen_ocr
    from tempfile import TemporaryDirectory
    print("ready", flush=True)
    if input() != "go":
        raise RuntimeError("observer disconnected")
    if job == "vault":
        start = time.monotonic()
        return dict(**vault(mode), seconds=time.monotonic() - start)
    digest = hashlib.sha256()
    elapsed = 0
    loops = 10 if mode == "stress" else 1
    for _ in range(loops):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            if job == "pdf":
                pages = pdf_studio.inspect_and_load_files(["pages.pdf"], thumb_dir=folder)
                if mode == "stress":
                    pdf_studio.render_page_preview(pages[0], folder / "preview.jpg")
                start = time.monotonic()
                result = pdf_studio.export_pages_to_images(pages, tmp, "jpg", 300,
                                                           scan_filter="clean_scan", max_workers=workers)
                files = sorted(Path(result["dir"]).glob("*.jpg"))
            elif job == "media":
                paths = [f"{i}.png" for i in range(8)]
                start = time.monotonic()
                result = media_studio.batch_process_images(
                    paths, tmp, media_studio.ImageOptions(max_width=1920), max_workers=workers)
                files = [Path(item["output"]) for item in result["items"]]
            else:
                start = time.monotonic()
                result = screen_ocr.run_ocr_image("0.png", screen_ocr.OcrOptions(lang="eng", psm=6))
                if "2026" not in result["text"]:
                    raise RuntimeError("OCR reference text missing")
                digest.update(result["text"].encode())
            elapsed += time.monotonic() - start
            if job != "ocr":
                if len(files) != 8:
                    raise RuntimeError("incomplete batch")
                for file in files:
                    with file.open("rb") as stream:
                        digest.update(hashlib.file_digest(stream, "sha256").digest())
    return dict(seconds=elapsed, loops=loops, sha256=digest.hexdigest())


if __name__ == "__main__":
    root, job, mode, workers = sys.argv[1:]
    sys.path.insert(0, root)
    Path("result.json").write_text(json.dumps(run(job, mode, int(workers) or None)))
