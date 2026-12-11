import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont

from core import screen_ocr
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


if __name__ == "__main__":
    unittest.main()
