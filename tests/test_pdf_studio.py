"""Round trips through the system Poppler, Pillow and Ghostscript binaries."""

import base64
import io
import queue
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageChops, UnidentifiedImageError

from core import pdf_studio
from core.config import AppConfig, StudioConfig, load_config, save_config
from core.pdf_studio import (
    PageItem, PdfStudioWorker, export_pages_to_images, export_pages_to_pdf, inspect_and_load_files,
    render_page_preview, unlock_pdf,
)
from ui.bridge import studio_pages
from ui.studio import Studio


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pdf = self.root / "Báo cáo.pdf"
        self.png = self.root / "sample.png"
        self.jpg = self.root / "portrait.jpg"
        Image.new("RGBA", (160, 80), (255, 0, 0, 128)).save(self.png)
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (40, 100), "blue").save(self.jpg, exif=exif)
        subprocess.run([
            "gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
            "-sOutputFile=source.pdf", "-c", "<< /PageSize [216 360] >> setpagedevice",
            "/Helvetica findfont 20 scalefont setfont",
            "1 0 0 setrgbcolor 30 280 moveto (First) show showpage",
            "0 0 1 setrgbcolor 30 280 moveto (Second) show showpage",
        ], check=True, cwd=self.root)
        (self.root / "source.pdf").rename(self.pdf)
        self.pages = inspect_and_load_files([str(self.pdf), str(self.png), str(self.jpg)])

    def info(self, path, *args):
        return subprocess.check_output(["pdfinfo", *args, path], text=True)

    def scan_page(self):
        path = self.root / "scan.png"
        with Image.new("RGB", (160, 80), (240, 230, 220)) as image:
            image.paste("black", (0, 0, 20, 80))
            image.paste("white", (140, 0, 160, 80))
            image.save(path)
        return replace(self.pages[2], source_path=str(path))

    def assert_grayscale(self, image):
        with image.convert("RGB") as rgb:
            red, green, blue = rgb.split()
            self.assertIsNone(ImageChops.difference(red, green).getbbox())
            self.assertIsNone(ImageChops.difference(red, blue).getbbox())

    def test_directory_restored_and_persisted_on_export(self):
        initial = self.root / "previous exports"
        cfg = AppConfig(studio=StudioConfig(str(initial)))
        studio = Studio(Mock(web=None, cfg=cfg))
        self.addCleanup(studio.cleanup)
        self.assertEqual(studio.directory, initial)
        page = self.pages[0]
        studio.sources[page.id] = page
        config_path = self.root / "config.json"
        with patch.object(studio, "start") as start, patch(
            "ui.studio.save_config", side_effect=lambda cfg: save_config(cfg, config_path)
        ) as persist:
            for action, options in (
                ("pdf_export_pdf", dict(filename="export.pdf", fit="original", compress="none",
                                        password="secret123")),
                ("pdf_export_images", dict(format="png", dpi=150, scan_filter="clean_scan")),
            ):
                with self.subTest(action=action):
                    directory = self.root / action
                    studio.handle(dict(action=action, directory=str(directory),
                                       order=[dict(id=page.id, rotation=0)], **options))
                    self.assertEqual(studio.directory, directory)
                    self.assertEqual(cfg.studio.output_dir, str(directory))
                    self.assertEqual(load_config(config_path).studio.output_dir, str(directory))
                    persist.assert_called_once_with(cfg)
                    start.assert_called_once()
                    self.assertEqual(start.call_args.kwargs["scan_filter"], options.get("scan_filter", "none"))
                    if action == "pdf_export_pdf":
                        self.assertEqual(start.call_args.kwargs["user_password"], "secret123")
                    persist.reset_mock()
                    start.reset_mock()

    def test_studio_unlock_request(self):
        studio = Studio(Mock(web=None, closing=False))
        self.assertIsNone(studio._unlock_source)
        directory = self.root / "unlocked"
        request = dict(action="pdf_unlock", directory=str(directory), password="secret123")
        with patch.object(studio, "start") as start, patch.object(studio, "_persist_directory") as persist:
            dialog = Mock()
            dialog.open_finish.return_value.get_path.return_value = str(self.pdf)
            studio.picked_unlock(dialog, None)
            studio.window.emit.assert_called_once_with(
                "studio", ["unlock_source", dict(path=str(self.pdf), name=self.pdf.name)]
            )
            self.assertEqual(studio._unlock_source, self.pdf)
            studio.handle(request)
            start.assert_called_once_with("unlock", str(self.pdf), str(directory), "secret123")
            persist.assert_called_once_with()
            self.assertEqual(studio.directory, directory)

            start.reset_mock()
            persist.reset_mock()
            studio.handle(dict(request, path=str(self.pdf)))
            start.assert_called_once_with("unlock", str(self.pdf), str(directory), "secret123")
            start.reset_mock()
            persist.reset_mock()
            for invalid in (dict(password=""), dict(path=str(self.png)), dict(directory="relative")):
                with self.subTest(invalid=invalid):
                    studio.handle({**request, **invalid})
                    self.assertEqual(studio.window.emit.call_args.args[1][0], "error")
            start.assert_not_called()
            persist.assert_not_called()

    def test_import(self):
        self.assertEqual([p.kind for p in self.pages], ["pdf", "pdf", "image", "image"])
        self.assertEqual([p.source_page for p in self.pages], [1, 2, 1, 1])
        self.assertEqual(len({p.id for p in self.pages}), 4)
        for p in self.pages:
            with Image.open(io.BytesIO(base64.b64decode(p.thumb_data_url.split(",")[1]))) as thumb:
                self.assertLessEqual(max(thumb.size), 200)
                if p.source_path == str(self.jpg):
                    self.assertEqual(thumb.size, (100, 40))

    def test_disk_thumbnails_and_studio_lifecycle(self):
        win = Mock(web=None, closing=False)
        studio = Studio(win)
        self.addCleanup(studio.cleanup)
        studio.load([str(self.pdf), str(self.png)])
        studio.worker.thread.join(10)
        # Completion is normally delivered on the GTK thread.
        from gi.repository import GLib
        while studio.operation and GLib.MainContext.default().iteration(False):
            pass
        self.assertEqual(len(studio.sources), 3)
        for page in studio.sources.values():
            name = f"{page.id}.jpg"
            path = studio.resolve_thumb_path(name)
            self.assertEqual(path, Path(page.thumb_path))
            self.assertEqual(page.thumb_data_url, f"niri-thumb://{name}")
            with Image.open(path) as img:
                self.assertEqual(img.format, "JPEG")
            self.assertIsNone(studio.resolve_thumb_path("../" + name))
        self.assertIsNone(studio.resolve_thumb_path("0" * 32 + ".jpg"))
        for entry in studio.restore_payload():
            self.assertNotIn("thumb_path", entry)
            self.assertNotIn("source_path", entry)
        studio.handle({"action": "pdf_sync", "pages": []})
        self.assertEqual(studio.restore_payload(), [])
        self.assertEqual(studio.resolve_thumb_path(name), path)
        studio.handle({"action": "pdf_release", "ids": [page.id]})
        self.assertNotIn(page.id, studio.sources)
        self.assertFalse(path.exists())
        self.assertIsNone(studio.resolve_thumb_path(name))
        studio.cleanup()
        self.assertFalse(path.parent.exists())

    def test_pdf_release_prunes_orphaned_thumbnails_and_preview(self):
        studio = Studio(Mock(web=None, closing=False))
        self.addCleanup(studio.cleanup)
        studio.add_blank()
        studio.add_blank()
        first, last = studio.sources.values()
        thumb_dir = Path(studio._thumbs.name)
        preview = thumb_dir / "preview.jpg"
        orphan = thumb_dir / "orphan.jpg"
        preview.touch()
        orphan.touch()

        studio.handle({"action": "pdf_release", "ids": [first.id]})
        self.assertFalse(Path(first.thumb_path).exists())
        self.assertFalse(orphan.exists())
        self.assertEqual(studio.resolve_thumb_path("preview.jpg"), preview)
        self.assertTrue(Path(last.thumb_path).is_file())

        orphan.touch()
        with patch.object(studio, "close_preview", wraps=studio.close_preview) as close:
            studio.handle({"action": "pdf_release", "ids": [last.id]})
            close.assert_called_once_with()
        self.assertFalse(orphan.exists())
        self.assertIsNone(studio.resolve_thumb_path("preview.jpg"))
        self.assertFalse(thumb_dir.exists())
        self.assertIsNone(studio._thumbs)

    def test_preview_render_overwrites_without_rotation(self):
        path = self.root / "preview.jpg"
        for page in [self.pages[0], self.pages[2]]:
            pdf_studio.render_page_preview(replace(page, rotation=90), path, max_dim=100)
            with Image.open(path) as jpeg:
                self.assertEqual(jpeg.format, "JPEG")
                self.assertLessEqual(max(jpeg.size), 100)
                self.assertEqual(jpeg.width > jpeg.height, page.kind == "image")
                jpeg.load()

    def test_blank_page_exports_and_preview(self):
        blank = PageItem("blank", "blank", "", 1, 0, "Blank page")
        rotated = replace(blank, rotation=90)
        pdf = export_pages_to_pdf([blank, rotated], str(self.root / "blanks.pdf"))
        self.assertEqual(pdf["pages"], 2)
        info = self.info(pdf["path"], "-f", "1", "-l", "2")
        self.assertRegex(info, r"Page\s+1 size:\s+595\.2 x 841\.92 pts")
        self.assertRegex(info, r"Page\s+2 size:\s+841\.92 x 595\.2 pts")

        only = export_pages_to_images([blank, rotated], str(self.root))
        mixed = export_pages_to_images([rotated, self.pages[2]], str(self.root), "jpg", 300)
        preview = render_page_preview(blank, self.root / "preview.jpg", max_dim=100)
        self.assertEqual(Path(only["dir"]).name, "blank-pages")
        self.assertEqual(Path(mixed["dir"]).name, "sample")
        self.assertEqual((only["count"], mixed["count"]), (2, 2))
        with Image.open(Path(mixed["dir"]) / "page-002.jpg") as image:
            self.assertEqual(image.size, (160, 80))
        for path, size, fmt in (
            (Path(only["dir"]) / "page-001.png", (1240, 1754), "PNG"),
            (Path(only["dir"]) / "page-002.png", (1754, 1240), "PNG"),
            (Path(mixed["dir"]) / "page-001.jpg", (3508, 2480), "JPEG"),
            (preview, (71, 100), "JPEG"),
        ):
            with self.subTest(path=path), Image.open(path) as image:
                self.assertEqual((image.size, image.format, image.mode), (size, fmt, "RGB"))
                self.assertEqual(image.getextrema(), ((255, 255),) * 3)

        for fields in (dict(source_path=str(self.pdf)), dict(source_page=True),
                       dict(source_page=2), dict(rotation=45)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                export_pages_to_images([replace(blank, **fields)], str(self.root))

    def test_studio_add_blank(self):
        for native_label, expected_label in [(Mock(), "Trang trắng"), ("Blank page", "Blank page")]:
            with self.subTest(label=expected_label):
                window = Mock(web=None)
                window.tr.return_value = native_label
                studio = Studio(window)
                self.addCleanup(studio.cleanup)
                studio.handle({"action": "pdf_add_blank"})
                item, = studio.sources.values()
                self.assertEqual((item.kind, item.source_path, item.source_page, item.rotation, item.label),
                                 ("blank", "", 1, 0, expected_label))
                self.assertEqual(studio.layout, [dict(id=item.id, rotation=0, selected=False)])
                window.emit.assert_called_once_with("studio", ["append", [studio.page_payload(item)]])
                name = f"{item.id}.jpg"
                thumb = studio.resolve_thumb_path(name)
                self.assertEqual(thumb, Path(item.thumb_path))
                self.assertEqual(item.thumb_data_url, f"niri-thumb://{name}")
                with Image.open(thumb) as image:
                    self.assertEqual((image.size, image.format), ((128, 180), "JPEG"))
                    self.assertEqual(image.getextrema(), ((255, 255),) * 3)
                studio.handle({"action": "pdf_release", "ids": [item.id]})
                self.assertFalse(thumb.exists())

    def test_studio_export_nup(self):
        studio = Studio(Mock(web=None))
        page = self.pages[0]
        studio.sources[page.id] = page
        request = dict(action="pdf_export_pdf", directory=str(self.root), filename="export.pdf",
                       order=[dict(id=page.id, rotation=0)], fit="original", compress="none")
        with patch.object(studio, "start") as start, patch.object(studio, "send") as send:
            for options, expected in [({}, 1), ({"nup": 2}, 2), ({"nup": "4"}, 4)]:
                studio.handle(dict(request, **options))
                self.assertEqual(start.call_args.kwargs["nup"], expected)
            self.assertEqual(start.call_count, 3)
            send.assert_not_called()
            start.reset_mock()
            for invalid in (True, 0, 3, 2.5, "abc", None):
                with self.subTest(invalid=invalid):
                    studio.handle(dict(request, nup=invalid))
                    self.assertEqual(send.call_args.args[0], "error")
            start.assert_not_called()

    def test_preview_lifecycle(self):
        win = Mock(web=None, closing=False)
        studio = Studio(win)
        self.addCleanup(studio.cleanup)
        page = self.pages[0]
        studio.sources[page.id] = page
        queued = queue.Queue()
        with patch("ui.studio.GLib.idle_add", side_effect=lambda *args: queued.put(args)):
            def request(token):
                studio.handle(dict(action="pdf_preview", id=page.id, token=token))
                callback, *args = queued.get(timeout=5)
                return lambda: callback(*args)

            stale = request(10)
            studio.handle({"action": "pdf_preview_close"})
            stale()
            win.emit.assert_not_called()
            request(11)()
            path = studio.resolve_thumb_path("preview.jpg")
            self.assertTrue(path.is_file())
            self.assertIsNone(studio.resolve_thumb_path("../preview.jpg"))
            event, payload = win.emit.call_args.args[1]
            self.assertEqual(event, "preview")
            self.assertEqual((payload["id"], payload["token"]), (page.id, 11))
            self.assertRegex(payload["url"], r"^niri-thumb://preview\.jpg\?v=\d+$")
            studio.handle({"action": "pdf_preview_close"})
            self.assertFalse(path.exists())
            self.assertIsNone(studio.resolve_thumb_path("preview.jpg"))

    def test_preview_burst_retains_only_the_latest_waiter(self):
        studio = Studio(Mock(web=None, closing=False))
        self.addCleanup(studio.cleanup)
        page = self.pages[0]
        studio.sources[page.id] = page
        started, release = threading.Event(), threading.Event()
        queued = queue.Queue()

        def render(page, target):
            started.set()
            if not release.wait(3):
                raise TimeoutError("test preview blocked")
            target.write_bytes(b"preview")
            return target

        with (patch("ui.studio.GLib.idle_add", side_effect=lambda *args: queued.put(args)),
              patch("ui.studio.render_page_preview", side_effect=render) as render_page):
            studio.preview(page.id, 0)
            try:
                self.assertTrue(started.wait(2))
                thread = studio._preview_thread
                for token in range(1, 501):
                    studio.preview(page.id, token)
                    self.assertIs(studio._preview_thread, thread)
            finally:
                release.set()
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(render_page.call_count, 2)
            callback, *args = queued.get(timeout=1)
            callback(*args)
            self.assertEqual(studio.window.emit.call_args.args[1][1]["token"], 500)
            self.assertTrue(queued.empty())

    def test_order_duplicates_and_text(self):
        first, second, image, _ = self.pages
        order = [dict(id=p.id, rotation=r) for p, r in
                 [(second, 90), (image, 270), (first, 0), (second, 180)]]
        pages = studio_pages({p.id: p for p in self.pages}, order)
        self.assertEqual(len({p.id for p in pages}), 4)
        summary = export_pages_to_pdf(pages, str(self.root / "mixed.pdf"))
        path = summary["path"]
        self.assertRegex(self.info(path), r"Pages:\s+4\b")
        self.assertRegex(self.info(path, "-f", "1", "-l", "4"), r"Page\s+1 rot:\s+90\b")
        text = subprocess.check_output(["pdftotext", path, "-"], text=True)
        self.assertEqual(text.split(), ["Second", "First", "Second"])
        self.assertEqual(second.rotation, 0)

    def test_batch_extraction_and_independent_rotations(self):
        first, second = self.pages[:2]
        order = [replace(first, rotation=90), second, replace(first, rotation=180), first]
        with patch.object(pdf_studio, "_run", wraps=pdf_studio._run) as run:
            result = export_pages_to_pdf(order, str(self.root / "batch.pdf"))
        calls = [c.args for c in run.call_args_list if c.args[0] == "pdfseparate"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1:5], ("-f", "1", "-l", "2"))
        path = result["path"]
        for i, angle in enumerate((90, 0, 180, 0), 1):
            self.assertRegex(self.info(path, "-f", str(i), "-l", str(i)), rf"rot:\s+{angle}\b")
        text = subprocess.check_output(["pdftotext", path, "-"], text=True)
        self.assertEqual(text.split(), ["First", "Second", "First", "First"])

    def test_a4_compression_and_collision(self):
        result = export_pages_to_pdf(self.pages[2:], str(self.pdf), "a4", "ebook")
        self.assertEqual(result["name"], "Báo cáo (1).pdf")
        self.assertRegex(self.info(result["path"]), r"Pages:\s+2\b")
        self.assertRegex(self.info(result["path"]), r"Page size:\s+595[.\d]* x 841[.\d]*")
        self.assertIn("First", subprocess.check_output(["pdftotext", self.pdf, "-"], text=True))

    def test_password_protection_and_unlock_round_trip(self):
        events = []

        def emit(event, value):
            events.append((event, value))

        password = "secret123"
        protected = export_pages_to_pdf(self.pages[:2], str(self.root / "protected.pdf"),
                                        user_password=password, emit=emit)
        self.assertRegex(self.info(protected["path"], "-upw", password), r"Encrypted:\s+yes\b")
        self.assertEqual(events[-1], ("progress", dict(current=4, total=4)))

        events.clear()
        unlocked = unlock_pdf(protected["path"], str(self.root), password, emit=emit)
        self.assertTrue(unlocked["unlocked"])
        self.assertEqual(unlocked["name"], "protected-unlocked.pdf")
        self.assertEqual(unlocked["pages"], 2)
        self.assertRegex(self.info(unlocked["path"]), r"Encrypted:\s+no\b")
        text = subprocess.check_output(["pdftotext", unlocked["path"], "-"], text=True)
        self.assertEqual(text.split(), ["First", "Second"])
        self.assertEqual([event for event, _ in events], ["stage", "progress", "progress"])
        self.assertEqual(events[-1], ("progress", dict(current=1, total=1)))

        before = set(self.root.iterdir())
        with self.assertRaises(ValueError) as caught:
            unlock_pdf(protected["path"], str(self.root), "wrong-password")
        self.assertEqual(str(caught.exception), "Mật khẩu PDF không đúng hoặc không thể mở khóa tệp.")
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertRegex(self.info(protected["path"], "-upw", password), r"Encrypted:\s+yes\b")

        with patch.object(pdf_studio.shutil, "which", return_value=None):
            second = unlock_pdf(protected["path"], str(self.root), password)
        self.assertEqual(second["name"], "protected-unlocked (1).pdf")
        self.assertEqual(second["pages"], 0)

    def test_invalid_pdf_passwords(self):
        directory = self.root / "uncreated"
        for password in ("x" * 65, "mật khẩu", "line\nbreak", "\0", 123, None):
            with self.subTest(password=password):
                for key in ("user_password", "owner_password"):
                    with self.assertRaises(ValueError):
                        export_pages_to_pdf(self.pages[:2], str(directory / "invalid.pdf"), **{key: password})
                with self.assertRaises(ValueError):
                    unlock_pdf(str(self.pdf), str(directory), password)
        with self.assertRaises(ValueError):
            unlock_pdf(str(self.pdf), str(directory), "")
        self.assertFalse(directory.exists())

    def test_protected_export_errors_hide_passwords(self):
        target = self.root / "failed.pdf"
        before = set(self.root.iterdir())
        real_run = pdf_studio._run

        def run(*args, **kwargs):
            if args[0] == "gs":
                raise ValueError("secret-user secret-owner")
            return real_run(*args, **kwargs)

        with patch.object(pdf_studio, "_run", side_effect=run):
            with self.assertRaises(ValueError) as caught:
                export_pages_to_pdf(self.pages[:2], str(target), user_password="secret-user",
                                    owner_password="secret-owner")
        self.assertNotIn("secret", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_apply_scan_filter(self):
        with Image.new("RGB", (2, 2), "red") as image:
            self.assertIs(pdf_studio._apply_scan_filter(image, "none"), image)
            with pdf_studio._apply_scan_filter(image, "grayscale") as grayscale:
                self.assertEqual(grayscale.mode, "RGB")
                self.assertEqual(grayscale.getpixel((0, 0)), (76, 76, 76))
        with Image.new("L", (20, 10), 232) as gray:
            gray.paste(0, (0, 0, 3, 10))
            gray.paste(255, (17, 0, 20, 10))
            with pdf_studio._apply_scan_filter(gray, "none") as unfiltered:
                self.assertEqual(unfiltered.mode, "RGB")
                self.assertEqual(unfiltered.getpixel((10, 5)), (232, 232, 232))
            with pdf_studio._apply_scan_filter(gray, "clean_scan") as clean:
                self.assertEqual(clean.mode, "RGB")
                self.assertEqual(clean.getpixel((10, 5)), (255, 255, 255))
                self.assertEqual(clean.getpixel((0, 5)), (0, 0, 0))

    def test_grayscale_pdf_keeps_selectable_text(self):
        events = []
        target = self.root / "grayscale.pdf"
        result = export_pages_to_pdf(self.pages[:3], str(target), scan_filter="grayscale",
                                     emit=lambda event, value: events.append((event, value)))
        text = subprocess.check_output(["pdftotext", result["path"], "-"], text=True)
        self.assertEqual(text.split(), ["First", "Second"])
        self.assertEqual(events[-1], ("progress", dict(current=5, total=5)))
        rendered = self.root / "grayscale"
        subprocess.run(["pdftoppm", "-r", "72", "-png", result["path"], rendered], check=True)
        for index in (1, 2, 3):
            with Image.open(self.root / f"grayscale-{index}.png") as image:
                self.assert_grayscale(image)
                self.assertLess(image.getextrema()[0][0], 200)

    def test_clean_scan_pdf_from_image_and_pdf_pages(self):
        pages = [replace(self.scan_page(), rotation=270), replace(self.pages[1], rotation=90)]
        target = self.root / "clean.pdf"
        with patch.object(pdf_studio, "_extract_pages", wraps=pdf_studio._extract_pages) as extract:
            result = export_pages_to_pdf(pages, str(target), scan_filter="clean_scan")
        extract.assert_not_called()
        text = subprocess.check_output(["pdftotext", result["path"], "-"], text=True)
        self.assertFalse(text.strip())
        rendered = self.root / "clean"
        subprocess.run(["pdftoppm", "-r", "200", "-png", result["path"], rendered], check=True)
        with Image.open(self.root / "clean-1.png") as image:
            self.assertEqual(image.getpixel((image.width // 2, image.height // 2)), (255, 255, 255))
            self.assertLess(image.getextrema()[0][0], 20)
        with Image.open(self.root / "clean-2.png") as image:
            self.assertEqual(image.size, (1000, 600))
            self.assert_grayscale(image)
            self.assertLess(image.getextrema()[0][0], 100)

    def test_scan_filter_image_exports(self):
        pages = [self.pages[0], self.scan_page()]
        for scan_filter, background in (("grayscale", 232), ("clean_scan", 255)):
            with self.subTest(scan_filter=scan_filter):
                result = export_pages_to_images(pages, str(self.root), scan_filter=scan_filter)
                folder = Path(result["dir"])
                with Image.open(folder / "page-001.png") as page:
                    self.assert_grayscale(page)
                    self.assertLess(page.getextrema()[0][0], 100)
                with Image.open(folder / "page-002.png") as page:
                    self.assert_grayscale(page)
                    self.assertEqual(page.getpixel((80, 40)), (background,) * 3)

    def test_invalid_scan_filter(self):
        with Image.new("RGB", (1, 1)) as image, self.assertRaises(ValueError):
            pdf_studio._apply_scan_filter(image, "sepia")
        with self.assertRaises(ValueError):
            export_pages_to_pdf(self.pages, str(self.root / "invalid.pdf"), scan_filter="sepia")
        with self.assertRaises(ValueError):
            export_pages_to_images(self.pages, str(self.root), scan_filter="sepia")

    def test_split_and_image_exports(self):
        pages = [replace(self.pages[1], rotation=90), replace(self.pages[2], rotation=270)]
        result = export_pages_to_pdf(pages[:1], str(self.root / "split.pdf"))
        self.assertRegex(self.info(result["path"]), r"Pages:\s+1\b")
        for fmt in ("png", "jpg"):
            result = export_pages_to_images(pages, str(self.root), fmt, 150)
            self.assertEqual(result["count"], 2)
            folder = Path(result["dir"])
            with Image.open(folder / f"page-001.{fmt}") as page:
                self.assertEqual(page.size, (750, 450))
            with Image.open(folder / f"page-002.{fmt}") as page:
                self.assertEqual(page.size, (80, 160))
                self.assertGreater(page.getpixel((0, 0))[1], 110)
        self.assertEqual(folder.name, "Báo cáo (1)")

    def test_parallel_image_export_progress_and_cleanup(self):
        pages = [replace(page, rotation=rotation)
                 for page, rotation in zip(self.pages, (90, 0, 270, 90))]
        caller = threading.get_ident()
        events = []

        def emit(event, value):
            self.assertEqual(threading.get_ident(), caller)
            events.append((event, value))

        result = export_pages_to_images(pages, str(self.root), max_workers=3, emit=emit)
        folder = Path(result["dir"])
        self.assertEqual(result["count"], 4)
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         ["page-001.png", "page-002.png", "page-003.png", "page-004.png"])
        for index, size in enumerate(((750, 450), (450, 750), (80, 160), (40, 100)), 1):
            with Image.open(folder / f"page-{index:03}.png") as image:
                self.assertEqual(image.size, size)
        self.assertEqual(events, [("progress", dict(current=i, total=4)) for i in range(1, 5)])

        broken = self.root / "broken.png"
        broken.write_bytes(b"invalid image")
        pages[2] = replace(pages[2], source_path=str(broken))
        before = set(self.root.iterdir())
        with self.assertRaises(UnidentifiedImageError):
            export_pages_to_images(pages, str(self.root), max_workers=3, emit=emit)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_cancel_vector_split_does_not_publish_partial_results(self):
        cancel = threading.Event()
        before = set(self.root.iterdir())

        def stop(event, value):
            if event == "progress" and value["current"] == 3:
                cancel.set()

        with self.assertRaises(CancelledError):
            export_pages_to_pdf(self.pages[:2], self.root / "split.pdf", split_every=1,
                                emit=stop, cancel_event=cancel)
        self.assertTrue(cancel.is_set())
        self.assertEqual(set(self.root.iterdir()), before)

    def test_cancel_large_image_export_only_submits_a_bounded_window(self):
        cancel = threading.Event()
        output = self.root / "cancel"
        submitted = []
        submit = pdf_studio.ThreadPoolExecutor.submit

        def count(executor, fn, *args):
            submitted.append(args[0])
            return submit(executor, fn, *args)

        def progress(event, value):
            if event == "progress":
                cancel.set()

        with (patch.object(pdf_studio.ThreadPoolExecutor, "submit", count),
              self.assertRaises(CancelledError)):
            export_pages_to_images([self.pages[2]] * 500, output, emit=progress,
                                   cancel_event=cancel, max_workers=2)
        self.assertLessEqual(len(submitted), 2)
        self.assertTrue(submitted)
        self.assertEqual(list(output.iterdir()), [])

    def test_selectable_stamps_and_compression(self):
        mark = r"Bản nháp (test)\1"
        self.assertEqual(pdf_studio._sanitize_stamp_text(mark), r"Ban nhap (test)\1")
        self.assertEqual(pdf_studio._ps_escape(r"(test)\1"), r"\(test\)\\1")
        with patch.object(pdf_studio, "_run", wraps=pdf_studio._run) as run:
            result = export_pages_to_pdf(self.pages[:2], str(self.root / "stamp.pdf"),
                                         compress="ebook", page_numbers=True, watermark=mark)
        self.assertEqual(sum(c.args[0] == "gs" for c in run.call_args_list), 1)
        text = subprocess.check_output(["pdftotext", result["path"], "-"], text=True)
        for i, word in enumerate(("First", "Second"), 1):
            page = text.split("\f")[i - 1]
            self.assertIn(word, page)
            self.assertIn(f"{i} / 2", page)

    def test_split_pdf_publishing_and_sharing(self):
        (self.root / "book").mkdir()
        result = export_pages_to_pdf(self.pages[:3], str(self.root / "book.pdf"),
                                     split_every=2, page_numbers=True)
        self.assertEqual(Path(result["dir"]).name, "book (1)")
        self.assertEqual((result["files"], result["pages"]), (2, 3))
        first, second = map(Path, result["paths"])
        self.assertEqual([first.name, second.name], ["book-part-01.pdf", "book-part-02.pdf"])
        for path, count in [(first, 2), (second, 1)]:
            self.assertRegex(self.info(path), rf"Pages:\s+{count}\b")
        self.assertIn("3 / 3", subprocess.check_output(["pdftotext", second, "-"], text=True))
        studio = Studio(Mock(web=None))
        studio.result = result
        studio.handle({"action": "pdf_send_to_drop"})
        studio.window.drop.share_paths.assert_called_once_with(result["paths"], switch_tab=True)
        before = set(self.root.iterdir())
        with patch.object(pdf_studio, "_finalize_pdf", side_effect=[first, RuntimeError("failed")]):
            with self.assertRaises(RuntimeError):
                export_pages_to_pdf(self.pages[:3], str(self.root / "book.pdf"), split_every=2)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_nup_sheet_count_and_orientation(self):
        blank = PageItem("blank", "blank", "", 1, 90, "Blank page")
        for nup, pages, size in (
            (2, self.pages, r"841\.92 x 595\.2"),
            (4, self.pages + [blank], r"595\.2 x 841\.92"),
        ):
            with self.subTest(nup=nup):
                result = export_pages_to_pdf(pages, str(self.root / f"{nup}-up.pdf"), nup=nup)
                self.assertEqual(result["pages"], 2)
                info = self.info(result["path"], "-f", "1", "-l", "2")
                self.assertRegex(info, r"Pages:\s+2\b")
                for sheet in (1, 2):
                    self.assertRegex(info, rf"Page\s+{sheet} size:\s+{size} pts")

    def test_nup_splits_and_finalizes_composed_sheets(self):
        result = export_pages_to_pdf(self.pages, str(self.root / "handout.pdf"), nup=2,
                                     split_every=1, compress="ebook", scan_filter="grayscale",
                                     page_numbers=True, watermark="Draft", user_password="secret123")
        self.assertEqual((result["files"], result["pages"]), (2, 2))
        for number, path in enumerate(result["paths"], 1):
            self.assertRegex(self.info(path, "-upw", "secret123"), r"Pages:\s+1\b")
            content = subprocess.check_output(["pdftotext", "-raw", "-upw", "secret123", path, "-"], text=True)
            self.assertIn(f"{number} / 2", content)
            self.assertIn("Draft", "".join(content.split()))

    def test_invalid_nup(self):
        for nup in (0, 3, True, "2"):
            with self.subTest(nup=nup), self.assertRaises(ValueError):
                export_pages_to_pdf(self.pages, str(self.root / "invalid.pdf"), nup=nup)

    def test_invalid_split(self):
        for split in [-1, "2", True, 10001]:
            with self.subTest(split=split), self.assertRaises(ValueError):
                export_pages_to_pdf(self.pages, str(self.pdf), split_every=split)

    def test_invalid_sources_and_options(self):
        bad = self.root / "bad.txt"
        bad.write_text("unsupported")
        with self.assertRaises(ValueError):
            inspect_and_load_files([str(bad)])
        with self.assertRaises(OSError):
            inspect_and_load_files([str(self.root / "absent.png")])
        with self.assertRaises(ValueError):
            export_pages_to_pdf([], str(self.pdf))
        with self.assertRaises(ValueError):
            export_pages_to_pdf(self.pages, str(self.pdf), compress="invalid")
        with self.assertRaises(ValueError):
            export_pages_to_images(self.pages, str(self.root), "gif")
        for workers in (0, -1, True, 1.5, "3"):
            with self.subTest(workers=workers), self.assertRaises(ValueError):
                export_pages_to_images(self.pages, str(self.root), max_workers=workers)
        with self.assertRaises(ValueError):
            studio_pages({}, [{"id": "unknown", "rotation": 0}])

    def test_failed_export_cleans_staging(self):
        before = set(self.root.iterdir())
        with patch("core.pdf_studio._run", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                export_pages_to_pdf(self.pages[2:], str(self.root / "failed.pdf"))
        self.assertEqual(set(self.root.iterdir()), before)

    def test_worker_events(self):
        events = []
        worker = PdfStudioWorker(lambda event, value: events.append(event))
        worker.start("load", [str(self.png)])
        worker.thread.join(5)
        self.assertEqual(events, ["stage", "progress", "complete"])
        worker.start("load", [])
        worker.thread.join(5)
        self.assertEqual(events[-1], "error")

    def test_studio_sync_release_and_restore(self):
        win = Mock()
        win.web = None
        win.closing = False
        studio = Studio(win)
        studio.operation = "load"
        studio.event("complete", self.pages[:2])
        self.assertEqual(len(studio.sources), 2)
        self.assertEqual(len(studio.layout), 2)

        p1, p2 = self.pages[0], self.pages[1]
        studio.handle({
            "action": "pdf_sync",
            "pages": [
                {"id": p2.id, "rotation": 90, "selected": True},
                {"id": p1.id, "rotation": 180, "selected": False},
                {"id": p2.id, "rotation": 270, "selected": False},
                {"id": "unknown", "rotation": 0, "selected": True},
                {"id": p1.id, "rotation": 45, "selected": False},
            ],
        })
        restored = studio.restore_payload()
        self.assertEqual(
            [(item["id"], item["rotation"], item["selected"]) for item in restored],
            [(p2.id, 90, True), (p1.id, 180, False), (p2.id, 270, False)],
        )
        self.assertEqual(restored[0]["thumb_data_url"], p2.thumb_data_url)

        studio.handle({"action": "pdf_release", "ids": [p1.id]})
        self.assertNotIn(p1.id, studio.sources)
        self.assertEqual([item["id"] for item in studio.restore_payload()], [p2.id, p2.id])

        studio.handle({"action": "pdf_release", "ids": [p2.id]})
        self.assertEqual(studio.sources, {})
        self.assertEqual(studio.layout, [])

    def test_intermediate_images_closed_when_opening_and_filtering(self):
        from contextlib import closing
        from PIL import ImageOps

        closed = []
        orig_close = Image.Image.close

        def spy_close(img):
            closed.append(img.mode)
            return orig_close(img)

        with patch.object(Image.Image, "close", autospec=True, side_effect=spy_close):
            with patch.object(ImageOps, "exif_transpose", side_effect=lambda im: im):
                with closing(pdf_studio._image(self.png, rotation=90)) as rotated:
                    self.assertEqual((rotated.mode, rotated.size), ("RGB", (80, 160)))
                    with closing(pdf_studio._apply_scan_filter(rotated, "clean_scan")) as filtered:
                        self.assertEqual((filtered.mode, filtered.size), ("RGB", (80, 160)))
        # Expect intermediate source, RGBA, RGB, copy/rotation, gray, autocontrast, enhanced, sharpened, point, plus final images closed
        self.assertGreaterEqual(len(closed), 8)

    def test_export_pages_to_images_closes_pil_buffers(self):
        closed = []
        orig_close = Image.Image.close

        def spy_close(img):
            closed.append(id(img))
            return orig_close(img)

        out = self.root / "img_export"
        with patch.object(Image.Image, "close", autospec=True, side_effect=spy_close):
            res = export_pages_to_images(
                self.pages, str(out), fmt="png", dpi=150, scan_filter="clean_scan", max_workers=2,
            )
        self.assertEqual(res["count"], len(self.pages))
        self.assertEqual(len(list(Path(res["dir"]).glob("*.png"))), len(self.pages))
        self.assertGreaterEqual(len(set(closed)), len(self.pages) * 2)

    def test_studio_preview_skips_when_closing(self):
        win = Mock(web=None, closing=True)
        studio = Studio(win)
        page = self.pages[0]
        studio.sources[page.id] = page
        studio.preview(page.id, 1)
        self.assertIsNone(studio._thumbs)
        self.assertEqual(studio._preview_seq, 0)

    def test_studio_cleanup_waits_for_render_lock_and_handles_oserror(self):
        win = Mock(web=None, closing=False)
        studio = Studio(win)
        released = threading.Event()
        entered_lock = threading.Event()
        events = []

        def hold_lock():
            with studio._render_lock:
                entered_lock.set()
                threading.Event().wait(0.04)
                released.set()

        fake_thumbs = Mock(name="thumbs")
        fake_thumbs.name = str(self.root)

        def cleanup_thumbs():
            events.append(released.is_set())
            raise OSError("busy")

        fake_thumbs.cleanup.side_effect = cleanup_thumbs
        studio._thumbs = fake_thumbs

        holder = threading.Thread(target=hold_lock)
        holder.start()
        self.assertTrue(entered_lock.wait(1.0))
        studio.cleanup()
        holder.join(1.0)

        self.assertEqual(events, [True])
        self.assertIsNone(studio._thumbs)

        # Even if acquire(timeout=...) returns False, cleanup must not release unowned lock.
        fallback_thumbs = Mock(name="fallback_thumbs")
        fallback_thumbs.name = str(self.root)
        studio._thumbs = fallback_thumbs
        with patch.object(studio, "_render_lock") as lock_mock:
            lock_mock.acquire.return_value = False
            studio.cleanup()
        fallback_thumbs.cleanup.assert_called_once()
        lock_mock.release.assert_not_called()
        self.assertIsNone(studio._thumbs)

    def test_studio_lifecycle_guards_and_blank_close(self):
        win = Mock(web=None, closing=False)
        studio = Studio(win)
        self.addCleanup(studio.cleanup)

        class _FakeBlankImage:
            def __init__(self):
                self.closed = False

            def save(self, path, fmt):
                Path(path).write_bytes(f"stub:{fmt}".encode())

            def close(self):
                self.closed = True

        fake_image = _FakeBlankImage()
        with patch("ui.studio._blank_image", return_value=fake_image):
            studio.add_blank()
        self.assertTrue(fake_image.closed)

        self.assertIs(studio.event("error", "boom"), False)
        studio.operation = "load"
        self.assertIs(studio.event("complete", []), False)
        win.closing = True
        self.assertIs(studio.event("error", "ignored"), False)

        dialog = Mock()
        studio.picked(dialog, Mock(), False)
        studio.picked_unlock(dialog, Mock())
        dialog.open_multiple_finish.assert_not_called()
        dialog.open_finish.assert_not_called()

        self.assertFalse(studio._dialogs.is_cancelled())
        studio.cleanup()
        self.assertTrue(studio._dialogs.is_cancelled())
