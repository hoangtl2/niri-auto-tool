import json
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from datetime import datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont

from core import screen_ocr
from core.config import AppConfig, OcrConfig, load_config, save_config
from core.screen_ocr import (
    CaptureCancelledError,
    OcrOptions,
    ScreenOcrWorker,
    capture_fullscreen,
    capture_screen_region,
    clean_ocr_text,
    list_ocr_languages,
    make_ocr_preview,
    preprocess_for_ocr,
    read_clipboard_image,
    run_ocr_image,
)
from ui.bridge import edit, form_state


class OcrConfigTests(unittest.TestCase):
    def test_legacy_and_current_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"chat": {"messages": ["Legacy"]}, "click": {"interval_ms": 150}}))
            cfg = load_config(path)
            self.assertEqual(cfg.ocr, OcrConfig())
            self.assertEqual(cfg.ocr.save_dir, str(Path.home() / "Pictures" / "NiriSnips"))
            cfg.ocr = OcrConfig(lang="eng+fra", psm=11, preprocess=False, join_lines=True,
                                auto_copy=False, save_snips=True, save_dir="~/Snips")
            save_config(cfg, path)
            loaded = load_config(path)
            self.assertEqual(loaded.ocr, cfg.ocr)
            self.assertEqual(loaded.chat.messages, ["Legacy"])
            self.assertEqual(loaded.click.interval_ms, 150)
            raw = json.loads(path.read_text())
            raw["ocr"].update(psm=5, save_snips="true", save_dir="", unknown=1)
            path.write_text(json.dumps(raw))
            loaded = load_config(path)
            self.assertEqual(loaded.ocr, OcrConfig(lang="eng+fra", preprocess=False,
                                                  join_lines=True, auto_copy=False))

    def test_bridge_edits_validate_and_publish(self):
        cfg = AppConfig()
        edit(cfg, "ocr", "lang", "eng")
        edit(cfg, "ocr", "psm", "7")
        edit(cfg, "ocr", "auto_copy", False)
        edit(cfg, "ocr", "save_dir", "~/Captures")
        self.assertEqual(form_state(cfg)["ocr"], vars(OcrConfig(lang="eng", psm=7, auto_copy=False,
                                                               save_dir="~/Captures")))
        self.assertEqual(cfg.lang, "vi")
        for key, value in (("lang", "eng+-bad"), ("psm", True), ("psm", 7.5), ("psm", 4),
                           ("preprocess", 0), ("save_dir", "\0"), ("bogus", True)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                edit(cfg, "ocr", key, value)
        self.assertEqual(cfg.ocr, OcrConfig(lang="eng", psm=7, auto_copy=False, save_dir="~/Captures"))


class ScreenOcrControllerTests(unittest.TestCase):
    def setUp(self):
        from ui import ocr

        self.native = ocr
        self.events = []
        self.window = Mock(cfg=AppConfig())
        self.window.tr.side_effect = lambda vi, en: en
        self.controller = ocr.ScreenOcrController(self.window)
        self.controller._checking_languages = True
        self.addCleanup(self.controller.cleanup)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.directory / "sample.png"
        self.destination = self.directory / "saved"
        Image.new("RGB", (32, 20), "white").save(self.source)
        self.window.cfg.ocr.save_dir = str(self.destination)
        self.capture = Mock(side_effect=self.capture_image)
        self.recognize = Mock(side_effect=self.recognize_image)
        for function in ("capture_screen_region", "capture_fullscreen", "read_clipboard_image"):
            self.enterContext(patch.object(screen_ocr, function, self.capture))
        self.enterContext(patch.object(screen_ocr, "run_ocr_image", self.recognize))
        self.enterContext(patch.object(ocr.GLib, "idle_add",
                                       side_effect=lambda *event: self.events.append(event)))

    def capture_image(self, target, **_hooks):
        shutil.copyfile(self.source, target)
        return target

    def recognize_image(self, source, options, **_hooks):
        return dict(source=str(source), width=32, height=20, text="Read this",
                    chars=9, words=2, lang=options.lang, psm=options.psm)

    def finish_job(self):
        self.controller.worker.thread.join(3)
        self.assertFalse(self.controller.worker.is_running)
        while self.events:
            callback, *args = self.events.pop(0)
            callback(*args)

    def action(self, action, **kwargs):
        self.controller.handle(dict(action=f"ocr_{action}", **kwargs))

    def test_captures_generate_previews_autocopy_and_save_without_clobbering(self):
        self.assertIsNone(self.controller._temp)
        self.window.cfg.ocr.save_snips = True
        clock = self.enterContext(patch.object(self.native, "datetime"))
        clock.now.return_value = datetime(2026, 12, 12, 12)
        for operation in ("snip", "fullscreen", "clipboard"):
            self.action(operation)
            self.assertTrue(self.controller.is_running)
            self.finish_job()
            self.assertFalse(self.controller.is_running)

        clipboard = self.window.get_clipboard.return_value
        self.assertEqual(clipboard.set.call_count, 3)
        clipboard.set.assert_called_with("Read this")
        self.assertEqual(self.capture.call_count, 3)
        self.assertEqual([row["capture"] for row in self.controller.history],
                         ["clipboard", "fullscreen", "snip"])
        copies = sorted(self.destination.iterdir())
        self.assertEqual({path.name for path in copies}, {
            "Snip-20261212-120000.png", "Snip-20261212-120000-1.png", "Snip-20261212-120000-2.png",
        })
        for path in copies:
            self.assertEqual(path.read_bytes(), self.source.read_bytes())
        for item in self.controller.history:
            self.assertTrue(item["preview"].startswith("niri-thumb://ocr/"))
            thumb = self.controller.resolve_thumb_path(f"{item['id']}.jpg")
            with Image.open(thumb) as preview:
                self.assertEqual(preview.format, "JPEG")

    def test_file_picker_and_reocr_use_current_options_without_saving(self):
        self.window.cfg.ocr.save_snips = True
        self.window.cfg.ocr.auto_copy = False
        with patch.object(self.native.Gtk, "FileDialog") as factory:
            dialog = factory.return_value
            self.action("pick_file")
            win, cancellable, callback, folder = dialog.open.call_args.args
        self.assertIs(win, self.window)
        self.assertIs(cancellable, self.controller._dialogs)
        dialog.open_finish.return_value.get_path.return_value = str(self.source)
        callback(dialog, None, folder)
        self.finish_job()
        self.assertEqual(self.controller.last_image_path, str(self.source))
        self.assertEqual(self.controller.current["lang"], "vie+eng")
        edit(self.window.cfg, "ocr", "lang", "eng")
        edit(self.window.cfg, "ocr", "psm", 7)
        self.action("reocr")
        self.finish_job()
        self.assertEqual(self.controller.current["lang"], "eng")
        self.assertEqual(self.controller.current["psm"], 7)
        self.assertEqual(self.recognize.call_args.args[0], str(self.source))
        self.assertFalse(self.destination.exists())
        self.window.get_clipboard.assert_not_called()

    def test_folder_picker_persists_local_folder(self):
        with patch.object(self.native.Gtk, "FileDialog") as factory, patch.object(self.native, "save_config") as save:
            self.action("pick_dir")
            dialog = factory.return_value
            _, _, callback, folder = dialog.select_folder.call_args.args
            dialog.select_folder_finish.return_value.get_path.return_value = str(self.directory)
            callback(dialog, None, folder)
            save.assert_called_once_with(self.window.cfg)
        self.assertEqual(self.window.cfg.ocr.save_dir, str(self.directory))

    def test_bridges_use_current_image_and_edited_or_original_text(self):
        self.action("send_to_drop", text=" ")
        self.window.emit.assert_called_with("ocr_notice", "ocrNothingToCopy")
        self.action("send_to_media")
        self.window.emit.assert_called_with("ocr_notice", "ocrNoImage")
        self.action("add_paths", paths=[None, "relative.png", str(self.source)])
        self.finish_job()
        self.action("copy", text="Edited")
        self.window.get_clipboard.return_value.set.assert_called_with("Edited")
        self.action("send_to_drop", text="Edited")
        self.window.drop.server.add_text.assert_called_once_with("Edited", sender="laptop")
        self.window.drop.push_state.assert_called_once_with(show=True)
        self.action("send_to_drop")
        self.window.drop.server.add_text.assert_called_with("Read this", sender="laptop")
        self.action("send_snip_to_drop")
        self.window.drop.share_dropped_paths.assert_called_once_with([str(self.source)])
        self.action("send_to_media")
        self.window.media.add_paths.assert_called_once_with([str(self.source)])
        self.window.emit.assert_called_with("ocr_show", "media")
        self.action("send_to_studio")
        self.window.studio.load.assert_called_once_with([str(self.source)])
        self.source.unlink()
        self.action("send_snip_to_drop")
        self.window.emit.assert_called_with("ocr_notice", "ocrNoImage")

    def test_history_caps_at_twenty_and_clear_preserves_active_result(self):
        for index in range(21):
            self.action("add_paths", paths=[str(self.source)])
            self.finish_job()
            if index == 0:
                first = f"{self.controller.current['id']}.jpg"
        self.assertEqual(len(self.controller.history), 20)
        self.assertIsNone(self.controller.resolve_thumb_path(first))
        selection = self.controller.history[-1]
        self.action("select_history", id=selection["id"])
        self.assertIs(self.controller.current, selection)
        self.assertEqual(self.controller.last_image_path, selection["image_path"])
        self.action("clear_history")
        self.assertEqual(self.controller.history, [])
        self.assertIs(self.controller.current, selection)
        self.assertEqual(len(list(Path(self.controller._temp.name).glob("*.jpg"))), 1)

    def test_history_cleanup_removes_only_unreferenced_temp_captures(self):
        def add_result(action, **kwargs):
            self.action(action, **kwargs)
            self.finish_job()
            entry = self.controller.current
            return Path(entry["image_path"]), self.controller.resolve_thumb_path(f"{entry['id']}.jpg")

        with patch.object(self.native, "HISTORY_LIMIT", 3):
            evicted, evicted_thumb = add_result("snip")
            self.action("send_snip_to_drop")
            shared = Path(self.window.drop.share_dropped_paths.call_args.args[0][0])
            _, external_thumb = add_result("add_paths", paths=[str(self.source)])
            kept, kept_thumb = add_result("fullscreen")
            _, reocr_thumb = add_result("reocr")
            self.assertFalse(evicted.exists())
            self.assertFalse(evicted_thumb.exists())
            self.assertEqual(shared.read_bytes(), self.source.read_bytes())
            cleared, cleared_thumb = add_result("clipboard")
            self.assertFalse(external_thumb.exists())
            self.assertTrue(self.source.is_file())

        selection = self.controller.history[-1]
        self.action("select_history", id=selection["id"])
        self.action("clear_history")
        self.assertTrue(kept.is_file())
        self.assertTrue(kept_thumb.is_file())
        for path in (cleared, cleared_thumb, reocr_thumb):
            with self.subTest(path=path):
                self.assertFalse(path.exists())

        image, latest_thumb = add_result("reocr")
        self.assertEqual(image, kept)
        self.assertTrue(kept.is_file())
        self.assertFalse(kept_thumb.exists())
        self.action("clear_history")
        add_result("add_paths", paths=[str(self.source)])
        self.assertFalse(kept.exists())
        self.assertFalse(latest_thumb.exists())
        self.assertTrue(self.source.is_file())

    def test_clearing_history_preserves_source_of_in_flight_reocr(self):
        self.action("add_paths", paths=[str(self.source)])
        self.finish_job()
        external_id = self.controller.current["id"]
        self.action("snip")
        self.finish_job()
        capture = Path(self.controller.last_image_path)

        self.action("reocr")
        self.action("select_history", id=external_id)
        self.action("clear_history")
        self.assertTrue(capture.is_file())
        self.finish_job()
        self.assertEqual(self.controller.last_image_path, str(capture))
        self.assertTrue(capture.is_file())

    def test_cancel_busy_job_and_cleanup_cancel_dialogs_and_delete_temp(self):
        def cancelled(source, options, cancel_event, **_hooks):
            if not cancel_event.wait(3):
                raise RuntimeError("Expected OCR cancellation")
            raise CancelledError()

        self.recognize.side_effect = cancelled
        self.action("snip")
        root = Path(self.controller._temp.name)
        self.action("clipboard")
        self.window.emit.assert_called_with("ocr_notice", "ocrBusy")
        self.action("cancel")
        self.assertEqual(self.controller.status, "ocrCancelling")
        self.finish_job()
        self.assertEqual(self.controller.status, "ocrCancelled")
        self.assertEqual(list(root.iterdir()), [])
        with patch.object(self.controller.worker, "cancel", wraps=self.controller.worker.cancel) as cancel:
            self.controller.cleanup()
            self.controller.cleanup()
            cancel.assert_called_once_with()
        self.assertTrue(self.controller._dialogs.is_cancelled())
        self.assertFalse(root.exists())
        self.assertTrue(self.source.exists())

    def test_window_ocr_thumbnail_rejects_traversal_and_symlinks(self):
        from ui.window import MainWindow

        self.action("add_paths", paths=[str(self.source)])
        self.finish_job()
        root = Path(self.controller._temp.name)
        uri = self.controller.current["preview"]
        name = uri.rsplit("/", 1)[1]
        self.window.ocr = self.controller
        (root / ("b" * 32 + ".jpg")).symlink_to(root / name)
        (root / "unrelated.txt").write_text("private")
        resolve = lambda value: MainWindow._resolve_thumb(self.window, value)
        self.assertEqual(resolve(uri), root / name)
        for bad in (f"../{name}", f"%2e%2e/{name}", f"/{name}", f"{name}/", name.upper(),
                    "b" * 32 + ".jpg", "c" * 32 + ".jpg", "unrelated.txt"):
            with self.subTest(bad=bad):
                self.assertIsNone(resolve("niri-thumb://ocr/" + bad))
        self.window.studio.resolve_thumb_path.assert_not_called()

    def test_idle_callbacks_return_false_and_cleanup_tolerates_temp_oserror(self):
        self.assertIs(self.controller.on_worker_event("stage", "Recognizing text…"), False)
        self.controller._temp = Mock(cleanup=Mock(side_effect=OSError("busy")))
        self.controller.cleanup()
        self.assertIsNone(self.controller._temp)
        self.assertIs(self.controller.on_worker_event("cancelled", None), False)


class OcrOptionsAndTextTests(unittest.TestCase):
    def test_valid_options(self):
        options = OcrOptions()
        self.assertEqual(vars(options), dict(lang="vie+eng", psm=3, preprocess=True, join_lines=False))
        options.validate()
        for psm in (3, 6, 7, 11):
            with self.subTest(psm=psm):
                OcrOptions(lang="ENG_2+vie+osd", psm=psm, preprocess=False, join_lines=True).validate()

    def test_invalid_options(self):
        invalid_values = {
            "lang": (None, "", " ", " eng", "eng\n", "eng++vie", "eng+", "+eng", "a/b", "é", "--eng"),
            "psm": (True, 3.0, "3", 0, 12, []),
            "preprocess": (0, None, "yes"),
            "join_lines": (1, None, "no"),
        }
        for field, values in invalid_values.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    OcrOptions(**{field: value}).validate()

    def test_clean_text_preserves_lines_by_default(self):
        text = "\r\n \t\r  First \t\r\n  second\r\n \r\r Third \r\n\t"
        self.assertEqual(clean_ocr_text(text), "  First\n  second\n\n\n Third")
        self.assertEqual(clean_ocr_text("\r\n \t\n\f"), "")

    def test_clean_text_unwraps_paragraphs(self):
        text = "\r\nFirst \t\r\n  second\r\n \r\rThird\r fourth \r\n"
        self.assertEqual(clean_ocr_text(text, join_lines=True), "First second\n\nThird fourth")
        self.assertEqual(clean_ocr_text("\r\n \t", join_lines=True), "")

    def test_language_list_uses_only_stdout_and_skips_special_models(self):
        result = subprocess.CompletedProcess(
            ["tesseract", "--list-langs"], 0,
            'List of available languages in "/path with spaces/" (4):\neng\nosd\nsnum\n vie \n',
            "diagnostic",
        )
        with patch.object(screen_ocr.subprocess, "run", return_value=result) as run:
            self.assertEqual(list_ocr_languages(), ["eng", "vie"])
        self.assertEqual(run.call_args.args[0], ["tesseract", "--list-langs"])
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertTrue(run.call_args.kwargs["check"])

    def test_language_fallback_on_failure_or_empty_list(self):
        for error in (FileNotFoundError(), subprocess.CalledProcessError(1, "tesseract"),
                      subprocess.TimeoutExpired("tesseract", 5)):
            with self.subTest(error=error), patch.object(screen_ocr.subprocess, "run", side_effect=error):
                self.assertEqual(list_ocr_languages(), ["eng"])
        for output in ("", "List of available languages (2):\nosd\nsnum\n"):
            with self.subTest(output=output), patch.object(
                screen_ocr.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output),
            ):
                self.assertEqual(list_ocr_languages(), ["eng"])


class ScreenOcrFileTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_language_cache_invalidates_on_model_install_and_retries_failure(self):
        cache = {}
        models = self.folder / "models"
        models.mkdir()
        result = Mock(stdout=f'List of available languages in "{models}" (1):\neng\n')
        with patch.object(screen_ocr.subprocess, "run", side_effect=[OSError(), result, result]) as run:
            self.assertEqual(list_ocr_languages(cache), ["eng"])
            self.assertFalse(cache)
            self.assertEqual(list_ocr_languages(cache), ["eng"])
            for _ in range(50):
                self.assertEqual(list_ocr_languages(cache), ["eng"])
            self.assertEqual(run.call_count, 2)
            (models / "vie.traineddata").touch()
            import os
            os.utime(models, (1, 1))
            result.stdout += "vie\n"
            self.assertEqual(list_ocr_languages(cache), ["eng", "vie"])
            self.assertEqual(run.call_count, 3)

    def test_preprocess_fills_transparency_with_white_and_upscales(self):
        rgba = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
        ImageDraw.Draw(rgba).rectangle((10, 5, 30, 15), fill=(40, 40, 40, 255))
        result = preprocess_for_ocr(rgba)
        self.assertEqual((result.mode, result.size), ("L", (80, 40)))
        self.assertEqual(result.getpixel((0, 0)), 255)
        self.assertEqual(result.getpixel((40, 20)), 0)
        self.assertEqual(rgba.getpixel((0, 0)), (0, 0, 0, 0))

        palette = Image.new("P", (20, 20), 0)
        palette.putpalette([0, 0, 0, 64, 64, 64])
        palette.info["transparency"] = 0
        ImageDraw.Draw(palette).rectangle((5, 5, 15, 15), fill=1)
        result = preprocess_for_ocr(palette)
        self.assertGreaterEqual(result.getpixel((0, 0)), 254)
        self.assertEqual(result.getpixel((20, 20)), 0)

    def test_preprocess_respects_exif_and_upscale_limits(self):
        rotated = Image.new("RGB", (20, 30), "white")
        rotated.getexif()[274] = 6
        self.assertEqual(preprocess_for_ocr(rotated).size, (60, 40))
        for size in ((900, 1000), (5000, 50), (3800, 850)):
            with self.subTest(size=size):
                original = Image.new("L", size, "white")
                self.assertEqual(preprocess_for_ocr(original).size, size)

    def test_preprocess_auto_inverts_dark_mode_screenshots(self):
        from contextlib import closing

        dark = Image.new("RGB", (60, 40), "#10141c")
        ImageDraw.Draw(dark).rectangle((20, 12, 40, 28), fill="#eef3f9")
        with closing(dark), closing(preprocess_for_ocr(dark)) as result:
            self.assertEqual((result.mode, result.size), ("L", (120, 80)))
            self.assertGreaterEqual(result.getpixel((2, 2)), 240)
            self.assertLessEqual(result.getpixel((60, 40)), 15)
            self.assertEqual(dark.getpixel((2, 2)), (16, 20, 28))

        uniform_dark = Image.new("RGB", (40, 20), "#141414")
        with closing(uniform_dark), closing(preprocess_for_ocr(uniform_dark)) as result:
            self.assertLessEqual(result.getpixel((2, 2)), 25)

        light = Image.new("RGB", (60, 40), "#f5f5f5")
        ImageDraw.Draw(light).rectangle((20, 12, 40, 28), fill="#151515")
        with closing(light), closing(preprocess_for_ocr(light)) as result:
            self.assertGreaterEqual(result.getpixel((2, 2)), 240)
            self.assertLessEqual(result.getpixel((60, 40)), 15)

    def test_flatten_on_white_closes_alpha_intermediate(self):
        from contextlib import closing

        closed_modes = []
        orig_close = Image.Image.close

        def spy_close(img):
            closed_modes.append(img.mode)
            return orig_close(img)

        rgba = Image.new("RGBA", (12, 12), (255, 0, 0, 128))
        with patch.object(Image.Image, "close", autospec=True, side_effect=spy_close):
            with closing(rgba), closing(screen_ocr._flatten_on_white(rgba)) as flat:
                self.assertEqual(flat.mode, "RGB")
        self.assertIn("L", closed_modes)

    def test_preview_is_a_white_backed_jpeg_thumbnail(self):
        source = self.folder / "source.png"
        target = self.folder / "previews" / "thumb.jpg"
        Image.new("RGBA", (800, 400), (0, 0, 0, 0)).save(source)
        self.assertEqual(make_ocr_preview(source, target, max_side=200), target)
        with Image.open(target) as thumbnail:
            self.assertEqual((thumbnail.format, thumbnail.size), ("JPEG", (200, 100)))
            self.assertEqual(thumbnail.getpixel((0, 0)), (255, 255, 255))

    def test_ocr_stages_png_cleans_output_and_removes_temp_file(self):
        source = self.folder / "source.BMP"
        Image.new("RGB", (48, 30), "white").save(source)
        process_paths = []

        def recognize(command, **kwargs):
            self.assertEqual(command[0], "tesseract")
            self.assertEqual(command[2:], ["stdout", "-l", "vie+eng", "--psm", "11"])
            staged = Path(command[1])
            process_paths.append(staged)
            with Image.open(staged) as image:
                self.assertEqual((image.format, image.size), ("PNG", (48, 30)))
            return subprocess.CompletedProcess(command, 0, "\n Một \r\nhai\n".encode(), b"")

        options = OcrOptions(psm=11, preprocess=False, join_lines=True)
        with patch.object(screen_ocr, "_run_command", side_effect=recognize):
            result = run_ocr_image(source, options)
        self.assertEqual(result, dict(text=" Một hai", chars=8, words=2, lang="vie+eng", psm=11,
                                      preprocess=False, join_lines=True, source=str(source), width=48, height=30))
        self.assertFalse(process_paths[0].parent.exists())

    def test_run_ocr_closes_staged_image_before_spawning_tesseract(self):
        source = self.folder / "staged.png"
        Image.new("RGBA", (60, 40), (255, 255, 255, 255)).save(source)
        closed_ids = set()
        orig_close = Image.Image.close
        prepared_ids = []
        real_preprocess = screen_ocr.preprocess_for_ocr

        def spy_close(img):
            closed_ids.add(id(img))
            return orig_close(img)

        def spy_preprocess(img):
            out = real_preprocess(img)
            prepared_ids.append(id(out))
            return out

        def verify_closed_on_tesseract(command, **_kwargs):
            self.assertEqual(len(prepared_ids), 1)
            self.assertIn(prepared_ids[0], closed_ids)
            return subprocess.CompletedProcess(command, 0, b"ok", b"")

        with (
            patch.object(Image.Image, "close", autospec=True, side_effect=spy_close),
            patch.object(screen_ocr, "preprocess_for_ocr", side_effect=spy_preprocess),
            patch.object(screen_ocr, "_run_command", side_effect=verify_closed_on_tesseract),
        ):
            result = run_ocr_image(source, OcrOptions(preprocess=True))
        self.assertEqual(result["text"], "ok")

    def test_ocr_rejects_invalid_inputs_before_launching_tesseract(self):
        source = self.folder / "invalid.txt"
        source.write_text("not an image")
        with patch.object(screen_ocr.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "language"):
                run_ocr_image(source, OcrOptions(lang=""))
            with self.assertRaisesRegex(ValueError, "Unsupported OCR image"):
                run_ocr_image(source, OcrOptions())
            with self.assertRaises(FileNotFoundError):
                run_ocr_image(self.folder / "missing.png", OcrOptions())
        launch.assert_not_called()

    @unittest.skipUnless(shutil.which("tesseract"), "Tesseract is required for this integration test")
    def test_real_tesseract_ocr(self):
        if "eng" not in list_ocr_languages():
            self.skipTest("The Tesseract English model is required")
        source = self.folder / "text.png"
        expected = "Niri Auto Tool OCR 123"
        image = Image.new("RGB", (800, 150), "white")
        ImageDraw.Draw(image).text((25, 35), expected, font=ImageFont.load_default(size=56), fill="black")
        image.save(source)

        tracked = []
        result = run_ocr_image(source, OcrOptions(lang="eng", psm=7), on_process=tracked.append)
        self.assertEqual(result["text"], expected)
        self.assertEqual((result["chars"], result["words"]), (len(expected), 5))
        self.assertEqual((result["width"], result["height"]), image.size)
        self.assertEqual(len(tracked), 2)
        self.assertEqual(tracked[0].returncode, 0)
        self.assertIsNone(tracked[1])


def finished_command(command, code=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess(command, code, stdout, stderr)


class WaylandCaptureTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.folder / "capture.png"

    def test_region_abort_or_empty_geometry_cancels_without_grim(self):
        for code, stdout in ((1, b"-7,8 88x99\n"), (0, b" \n")):
            with self.subTest(code=code), patch.object(
                screen_ocr, "_run_command", return_value=finished_command(["slurp"], code, stdout, b"escaped"),
            ) as run:
                with self.assertRaises(CaptureCancelledError):
                    capture_screen_region(self.target)
                self.assertEqual([call.args[0] for call in run.call_args_list], [["slurp"]])
        self.assertFalse(self.target.exists())

    def test_region_geometry_is_validated(self):
        for geometry in (b"1,2 0x10", b"1,2 10x-1", b"1,2 10x10\n3,4 5x6", b"anything"):
            with self.subTest(geometry=geometry), patch.object(
                screen_ocr, "_run_command", return_value=finished_command(["slurp"], stdout=geometry),
            ) as run:
                with self.assertRaisesRegex(RuntimeError, "invalid.*geometry"):
                    capture_screen_region(self.target)
                self.assertEqual(run.call_count, 1)

    def test_region_and_fullscreen_pass_the_right_grim_arguments(self):
        cancel_event = threading.Event()
        on_process = Mock()

        def capture(command, **kwargs):
            self.assertEqual(kwargs, dict(cancel_event=cancel_event, on_process=on_process))
            if command == ["slurp"]:
                return finished_command(command, stdout=b"-7,8 88x99\n")
            Image.new("RGB", (88, 99)).save(command[-1])
            return finished_command(command)

        with patch.object(screen_ocr, "_run_command", side_effect=capture) as run:
            self.assertEqual(capture_screen_region(self.target, cancel_event=cancel_event, on_process=on_process),
                             self.target)
            self.assertEqual(capture_fullscreen(self.target, cancel_event=cancel_event, on_process=on_process),
                             self.target)
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["slurp"], ["grim", "-g", "-7,8 88x99", str(self.target)], ["grim", str(self.target)],
        ])
        self.assertTrue(self.target.is_file())

    def test_missing_capture_tools_and_grim_failure(self):
        for binary, capture in (("slurp", capture_screen_region), ("grim", capture_fullscreen),
                                ("wl-paste", read_clipboard_image)):
            with self.subTest(binary=binary), patch.object(
                screen_ocr.subprocess, "Popen", side_effect=FileNotFoundError,
            ):
                with self.assertRaisesRegex(RuntimeError, rf"{binary} is required"):
                    capture(self.target)
        with patch.object(screen_ocr, "_run_command", return_value=finished_command([], 1, stderr=b"no output")):
            with self.assertRaisesRegex(RuntimeError, "grim.*no output"):
                capture_fullscreen(self.target)

    def test_pre_cancelled_capture_does_not_launch_process(self):
        cancel_event = threading.Event()
        cancel_event.set()
        with patch.object(screen_ocr.subprocess, "Popen") as launch:
            with self.assertRaises(CancelledError):
                capture_fullscreen(self.target, cancel_event=cancel_event)
        launch.assert_not_called()

    def test_clipboard_without_image(self):
        for code, offered in ((0, b"text/plain\n"), (1, b"")):
            with self.subTest(code=code), patch.object(
                screen_ocr, "_run_command", return_value=finished_command([], code, offered),
            ) as run:
                with self.assertRaisesRegex(ValueError, r"^Clipboard does not contain an image\.$"):
                    read_clipboard_image(self.target)
                self.assertEqual(run.call_args.args[0], ["wl-paste", "--list-types"])
                self.assertEqual(run.call_count, 1)
        self.assertFalse(self.target.exists())

    def paste_image(self, advertised, payload):
        def command(args, *, stdout=None, **kwargs):
            if args == ["wl-paste", "--list-types"]:
                return finished_command(args, stdout=advertised)
            stdout.write(payload)
            return finished_command(args)

        return patch.object(screen_ocr, "_run_command", side_effect=command)

    def test_clipboard_prefers_png_and_converts_jpeg_or_webp_fallbacks(self):
        for offered, mime, encoding, mode in (
            (b"image/jpeg\nimage/png\n", "image/png", "PNG", "RGBA"),
            (b"text/plain\nimage/jpeg\n", "image/jpeg", "JPEG", "CMYK"),
            (b"image/webp\n", "image/webp", "WEBP", "RGB"),
        ):
            with self.subTest(mime=mime):
                data = BytesIO()
                Image.new(mode, (32, 24)).save(data, format=encoding)
                with self.paste_image(offered, data.getvalue()) as run:
                    self.assertEqual(read_clipboard_image(self.target), self.target)
                self.assertEqual(run.call_args.args[0], ["wl-paste", "--no-newline", "--type", mime])
                with Image.open(self.target) as output:
                    self.assertEqual((output.format, output.size), ("PNG", (32, 24)))
                    self.assertEqual(output.mode, "RGBA" if encoding == "PNG" else "RGB")
                    output.load()

    def test_empty_or_corrupt_clipboard_does_not_publish_output(self):
        for payload in (b"", b"broken image"):
            with self.subTest(payload=payload), self.paste_image(b"image/png\n", payload):
                with self.assertRaisesRegex(ValueError, "Clipboard"):
                    read_clipboard_image(self.target)
                self.assertFalse(self.target.exists())
                self.target.write_bytes(b"existing file")
                try:
                    with self.assertRaises(ValueError):
                        read_clipboard_image(self.target)
                    self.assertEqual(self.target.read_bytes(), b"existing file")
                finally:
                    self.target.unlink()

    def test_clipboard_streams_binary_stdout_to_disk(self):
        source = self.folder / "original.png"
        Image.new("RGB", (60, 40), "red").save(source)
        real_popen = subprocess.Popen
        tracked = []

        def launch(args, **kwargs):
            if args == ["wl-paste", "--list-types"]:
                script = "print('image/png')"
            else:
                script = "import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read())"
            return real_popen([sys.executable, "-c", script, str(source)], **kwargs)

        with patch.object(screen_ocr.subprocess, "Popen", side_effect=launch):
            read_clipboard_image(self.target, on_process=tracked.append)
        self.assertEqual([process.returncode if process else None for process in tracked], [0, None, 0, None])
        with Image.open(self.target) as output:
            self.assertEqual(output.getpixel((0, 0)), (255, 0, 0))


class ScreenOcrWorkerTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.folder / "capture.png"
        self.events = []
        self.worker = ScreenOcrWorker(lambda event, value: self.events.append((event, value)))

    def join_worker(self):
        self.worker.thread.join(timeout=5)
        self.assertFalse(self.worker.is_running)

    def test_snip_escape_emits_cancelled(self):
        with patch.object(screen_ocr, "_run_command", return_value=finished_command(["slurp"], 1)) as run:
            self.worker.start("snip", capture_dst=self.target)
            self.join_worker()
        self.assertEqual([event for event, _ in self.events], ["stage", "cancelled"])
        self.assertEqual(self.events[-1], ("cancelled", None))
        self.assertEqual(run.call_count, 1)

    def test_clipboard_error_is_reported(self):
        with patch.object(screen_ocr, "_run_command", return_value=finished_command([], stdout=b"text/plain\n")):
            self.worker.start("clipboard", capture_dst=self.target)
            self.join_worker()
        self.assertEqual([event for event, _ in self.events], ["stage", "error"])
        self.assertEqual(self.events[-1], ("error", "Clipboard does not contain an image."))

    def test_file_and_fullscreen_completion_return_image_path(self):
        options = OcrOptions(lang="eng")

        def command(args, **kwargs):
            if args[0] == "grim":
                Image.new("RGB", (40, 20), "white").save(args[-1])
                return finished_command(args)
            self.assertEqual(args[0], "tesseract")
            return finished_command(args, stdout=b"one two\n")

        with patch.object(screen_ocr, "_run_command", side_effect=command):
            self.worker.start("fullscreen", options, capture_dst=self.target)
            self.join_worker()
            self.assertEqual([event for event, _ in self.events], ["stage", "stage", "complete"])
            self.assertEqual(self.events[-1][1]["image_path"], str(self.target))

            self.events.clear()
            self.worker.start("file", options=options, src_path=self.target)
            self.join_worker()
            self.assertEqual([event for event, _ in self.events], ["stage", "complete"])
            self.assertEqual(self.events[-1][1]["image_path"], str(self.target))
            self.assertEqual(self.events[-1][1]["text"], "one two")

    def test_busy_rejection_and_cancel_kills_unresponsive_process(self):
        real_popen = subprocess.Popen
        ready = threading.Event()
        processes = []
        track_process = self.worker._track_process

        def launch(command, **kwargs):
            self.assertEqual(command, ["slurp"])
            script = ("import signal, time\n"
                      "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                      "print('ready', flush=True)\n"
                      "time.sleep(15)\n")
            process = real_popen([sys.executable, "-c", script], **kwargs)
            processes.append(process)
            self.assertEqual(process.stdout.readline(), b"ready\n")
            return process

        def track(process):
            track_process(process)
            if process is not None:
                ready.set()

        with (patch.object(screen_ocr.subprocess, "Popen", side_effect=launch),
              patch.object(self.worker, "_track_process", side_effect=track)):
            self.worker.start("snip", capture_dst=self.target)
            try:
                self.assertTrue(ready.wait(timeout=5))
                self.assertTrue(self.worker.is_running)
                with self.assertRaisesRegex(ValueError, "already processing"):
                    self.worker.start("file", src_path=self.target)
            finally:
                self.worker.cancel()
                self.join_worker()
        self.assertEqual(processes[0].returncode, -signal.SIGKILL)
        self.assertEqual(self.events[-1], ("cancelled", None))

    def test_run_command_calls_on_process_none_when_pipe_close_raises(self):
        proc = Mock()
        proc.communicate.return_value = (b"ok", b"")
        proc.returncode = 0
        proc.poll.return_value = 0
        proc.stdout.close.side_effect = OSError("bad stdout")
        proc.stderr.close.side_effect = OSError("bad stderr")
        tracked = []
        with patch.object(screen_ocr.subprocess, "Popen", return_value=proc):
            res = screen_ocr._run_command(["tesseract", "--version"], cancel_event=None, on_process=tracked.append)
        self.assertEqual(res.stdout, b"ok")
        self.assertEqual(tracked, [proc, None])
        proc.stdout.close.assert_called_once()
        proc.stderr.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
