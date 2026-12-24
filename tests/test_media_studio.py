"""Image and media conversion, metadata, progress, and cancellation tests."""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call, patch

from PIL import Image, PngImagePlugin, UnidentifiedImageError

from core import media_studio
from core.config import AppConfig, MediaConfig, load_config, save_config
from core.media_studio import (
    ImageOptions,
    MediaStudioWorker,
    MediaTranscodeOptions,
    batch_process_images,
    parse_timecode,
    probe_media_info,
    process_image,
    transcode_media,
)
from ui.bridge import edit, form_state


class MediaConfigTests(unittest.TestCase):
    def test_round_trip_and_legacy_fallback(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.json"
        path.write_text(json.dumps({"click": {"interval_ms": 200}}))
        cfg = load_config(path)
        self.assertEqual(cfg.media, MediaConfig())
        self.assertEqual(cfg.media.output_dir, str(Path.home() / "Downloads/MediaStudio"))
        self.assertEqual(cfg.click.interval_ms, 200)
        values = dict(output_dir="~/Media", image_format="jpg", image_quality=92, max_width=1280,
                      max_height=720, strip_exif=False, media_preset="opus", media_crf=0,
                      media_max_height=1080, audio_bitrate="96K")
        for key, value in values.items():
            edit(cfg, "media", key, value)
        save_config(cfg, path)
        loaded = load_config(path)
        self.assertEqual(form_state(loaded)["media"], values)
        self.assertEqual(loaded.click.interval_ms, 200)

        raw = json.loads(path.read_text())
        raw["media"].update(image_quality=101, media_preset=[], extra="ignored")
        path.write_text(json.dumps(raw))
        loaded = load_config(path)
        self.assertEqual(loaded.media.image_quality, 85)
        self.assertEqual(loaded.media.media_preset, "mp4")
        self.assertEqual(loaded.media.output_dir, "~/Media")
        self.assertEqual(loaded.click.interval_ms, 200)

    def test_bridge_validates_all_media_settings(self):
        cfg = AppConfig()
        for key, value in (
            ("output_dir", " "), ("output_dir", "bad\0path"), ("image_format", "gif"),
            ("image_quality", 0), ("image_quality", 101), ("image_quality", 85.5),
            ("max_width", -1), ("max_height", 16385), ("strip_exif", "false"),
            ("media_preset", "avi"), ("media_crf", True), ("media_crf", 52),
            ("media_crf", float("nan")), ("media_max_height", 360),
            ("audio_bitrate", "0k"), ("audio_bitrate", "128 kbps"), ("theme", 1),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                edit(cfg, "media", key, value)
        self.assertEqual(cfg.media, MediaConfig())
        edit(cfg, "media", "image_quality", "100")
        edit(cfg, "media", "media_max_height", "720")
        self.assertEqual((cfg.media.image_quality, cfg.media.media_max_height), (100, 720))


class MediaControllerTests(unittest.TestCase):
    def setUp(self):
        from ui.media import MediaStudioController

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.window = Mock(cfg=AppConfig(media=MediaConfig(output_dir=str(self.root / "out"))))
        self.window.tr.side_effect = lambda vi, en: en
        worker_class = self.enterContext(patch("ui.media.MediaStudioWorker"))
        self.ctrl = MediaStudioController(self.window)
        self.worker = worker_class.return_value
        self.worker.is_running = False
        self.addCleanup(self.ctrl.cleanup)
        self.probe_next = self.enterContext(patch.object(self.ctrl, "_probe_next"))

    def file(self, name):
        path = self.root / name
        path.touch()
        return str(path)

    def test_queue_and_worker_actions(self):
        image, clip, ignored = (self.file(name) for name in ("one.PNG", "clip.mp4", "ignored.txt"))
        self.ctrl.add_paths([image, clip, ignored, image, None])
        image_id, clip_id = self.ctrl.queue
        self.assertEqual([item["path"] for item in self.ctrl.queue.values()], [image, clip])
        self.probe_next.assert_called_once()
        self.ctrl.handle({"action": "media_run", "mode": "images"})
        self.worker.start.assert_called_once_with("images", [image], self.root / "out", ImageOptions())
        self.ctrl.on_worker_event("progress", (1, 2))
        self.assertEqual(self.window.emit.call_args.args[1]["progress"], (1, 2))
        self.ctrl.handle({"action": "media_cancel"})
        self.worker.cancel.assert_called_once()
        self.ctrl.on_worker_event("cancelled", None)

        self.ctrl.handle({"action": "media_run", "mode": "media", "id": clip_id, "start": "3", "end": "1"})
        self.assertEqual(self.worker.start.call_count, 1)
        self.assertEqual(self.ctrl.status, "mediaFailed")
        self.ctrl.handle({"action": "media_run", "mode": "media", "id": clip_id, "start": "1", "end": "3",
                          "mute": True})
        self.worker.start.assert_called_with("media", clip, self.root / "out",
                                             MediaTranscodeOptions(start_time="1", end_time="3", mute=True))
        result = {"output": clip, "saved_pct": 15}
        self.ctrl.on_worker_event("complete", result)
        snap = self.window.emit.call_args.args[1]
        self.assertEqual(snap["result"]["items"], [result])
        self.assertIsNone(snap["operation"])
        self.ctrl.handle({"action": "media_remove", "id": image_id})
        self.assertEqual(list(self.ctrl.queue), [clip_id])
        self.ctrl.handle({"action": "media_clear"})
        self.assertFalse(self.ctrl.queue)

    def test_probe_runs_off_main_thread_and_ignores_removed_item(self):
        clip = self.file("clip.mp4")
        self.ctrl.add_paths([clip])
        caller = threading.current_thread()
        info = {"duration_s": 7}
        threads = []
        thread_class = threading.Thread

        def thread(*args, **kwargs):
            result = thread_class(*args, **kwargs)
            threads.append(result)
            return result

        def probe(path, *, cancel_event):
            self.assertFalse(cancel_event.is_set())
            self.assertNotEqual(threading.current_thread(), caller)
            return info

        with (
            patch("ui.media.probe_media_info", side_effect=probe) as ffprobe,
            patch("ui.media.GLib.idle_add") as idle,
            patch("ui.media.threading.Thread", side_effect=thread),
        ):
            type(self.ctrl)._probe_next(self.ctrl)
            self.assertFalse(threads[0].daemon)
            threads[0].join(timeout=3)
            self.assertFalse(threads[0].is_alive())
            ffprobe.assert_called_once_with(clip, cancel_event=self.ctrl._probe_stop)
            deliver, item_id, value = idle.call_args.args
            self.ctrl.handle({"action": "media_remove", "id": item_id})
            deliver(item_id, value)
            self.assertEqual(value, info)
            self.assertFalse(self.ctrl.queue)

    def test_output_bridges_prefer_existing_compatible_outputs(self):
        clip, photo = self.file("clip.mp4"), self.file("photo.PNG")
        output, image = self.file("converted.opus"), self.file("converted.webp")
        to_drop = {"action": "media_send_to_drop"}
        to_studio = {"action": "media_send_to_studio"}
        self.ctrl.handle(to_drop)
        self.ctrl.handle(to_studio)
        self.assertEqual(self.window.emit.call_args_list, [
            call("media_notice", "mediaNothingToShare"), call("media_notice", "mediaNoStudioImages"),
        ])
        self.ctrl.add_paths([clip, photo])
        self.ctrl.on_worker_event("complete", {"items": [{"output": p} for p in (output, image)], "errors": []})
        self.ctrl.handle(to_drop)
        self.window.drop.share_dropped_paths.assert_called_once_with([output, image])
        self.ctrl.handle(to_studio)
        self.window.studio.load.assert_called_once_with([image])
        Path(image).unlink()
        self.ctrl.handle(to_studio)
        self.window.studio.load.assert_called_with([photo])
        Path(output).unlink()
        self.ctrl.handle(to_drop)
        self.window.drop.share_dropped_paths.assert_called_with([clip, photo])

    def test_picker_and_open_directory(self):
        with patch("ui.media.Gtk.FileDialog") as dialog, patch("ui.media.save_config") as save, patch(
            "ui.media.open_saved"
        ) as opendir:
            self.ctrl.handle({"action": "media_pick_files"})
            dialog.return_value.set_filters.assert_called_once()
            args = dialog.return_value.open_multiple.call_args.args
            self.assertEqual(args, (self.window, self.ctrl._dialogs, self.ctrl.picked, False))
            clip = self.file("clip.wav")
            dialog.return_value.open_multiple_finish.return_value = [Mock(get_path=Mock(return_value=clip))]
            self.ctrl.picked(dialog.return_value, None, False)
            self.assertEqual(next(iter(self.ctrl.queue.values()))["path"], clip)

            target = self.root / "custom"
            self.ctrl.handle({"action": "media_pick_dir"})
            dialog.return_value.select_folder.assert_called_once_with(
                self.window, self.ctrl._dialogs, self.ctrl.picked, True
            )
            dialog.return_value.select_folder_finish.return_value.get_path.return_value = str(target)
            self.ctrl.picked(dialog.return_value, None, True)
            save.assert_called_once_with(self.window.cfg)
            self.ctrl.handle({"action": "media_open_dir"})
            opendir.assert_called_once_with(target)
            self.assertTrue(target.is_dir())

    def test_idle_callbacks_return_false_and_respect_cleanup(self):
        clip = self.file("clip.mp4")
        self.ctrl.add_paths([clip])
        item_id = next(iter(self.ctrl.queue))
        self.window.emit.reset_mock()
        self.assertIs(self.ctrl._probed(item_id, {"duration_s": 5.0}), False)
        self.assertIs(self.ctrl.on_worker_event("progress", (1, 2)), False)
        self.assertEqual(self.window.emit.call_count, 2)

        self.window.emit.reset_mock()
        self.ctrl.cleanup()
        self.ctrl.push_state()
        self.assertIs(self.ctrl._probed(item_id, {"duration_s": 9.0}), False)
        self.assertIs(self.ctrl.on_worker_event("complete", {"items": [], "errors": []}), False)
        self.window.emit.assert_not_called()


class MediaStudioTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.root / "output"
        self.png = self.root / "sample.png"
        with Image.new("RGBA", (120, 60), (0, 0, 0, 0)) as image:
            image.paste((0, 0, 0, 255), (60, 0, 120, 60))
            image.save(self.png)

    def test_validates_options(self):
        defaults = ImageOptions()
        defaults.validate()
        for changes in ({"fmt": "gif"}, {"quality": 0}, {"quality": 101}, {"quality": 85.5},
                        {"max_width": -1}, {"max_height": -1}, {"max_height": 1.5}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(defaults, **changes).validate()

    def test_pillow_conversions(self):
        for fmt, pil_format in (("png", "PNG"), ("jpg", "JPEG"), ("webp", "WEBP")):
            with self.subTest(fmt=fmt):
                result = process_image(str(self.png), self.output, ImageOptions(fmt=fmt))
                self.assertEqual(result["name"], f"sample.{fmt}")
                self.assertEqual(result["format"], fmt)
                self.assertEqual(result["source"], str(self.png))
                self.assertEqual((result["width"], result["height"]), (120, 60))
                with Image.open(result["output"]) as converted:
                    self.assertEqual(converted.format, pil_format)
                    self.assertEqual(converted.size, (120, 60))
                    if fmt == "jpg":
                        self.assertEqual(converted.mode, "RGB")
                        self.assertEqual(converted.getpixel((10, 10)), (255, 255, 255))
                        self.assertEqual(converted.getpixel((100, 10)), (0, 0, 0))
                    else:
                        self.assertEqual(converted.getpixel((10, 10))[3], 0)

    def test_avif_conversion_and_decode_fallback(self):
        result = process_image(self.png, self.output, ImageOptions(fmt="avif"))
        avif = Path(result["output"])
        self.assertEqual(result["name"], "sample.avif")
        self.assertIn(b"avif", avif.read_bytes()[:32])
        probe = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height", "-of", "json", avif,
        ], text=True)
        self.assertEqual(json.loads(probe)["streams"], [
            {"codec_name": "av1", "width": 120, "height": 60},
        ])

        pil_open = Image.open

        def open_without_avif(path, *args, **kwargs):
            if Path(path).suffix.lower() == ".avif":
                raise UnidentifiedImageError("AVIF decoder unavailable")
            return pil_open(path, *args, **kwargs)

        with patch.object(Image, "open", side_effect=open_without_avif):
            decoded = process_image(avif, self.output, ImageOptions(fmt="png", suffix="-decoded"))
        with Image.open(decoded["output"]) as image:
            image.load()
            self.assertEqual(image.size, (120, 60))

    def test_resize_preserves_aspect_ratio_and_does_not_upscale(self):
        for width, height, expected in ((40, 40, (40, 20)), (0, 25, (50, 25)),
                                        (50, 0, (50, 25)), (500, 400, (120, 60))):
            with self.subTest(width=width, height=height):
                result = process_image(self.png, self.output, ImageOptions(
                    fmt="png", max_width=width, max_height=height,
                ))
                self.assertEqual((result["width"], result["height"]), expected)
                with Image.open(result["output"]) as image:
                    self.assertEqual(image.size, expected)

    def test_resize_16_bit_tiff(self):
        source = self.root / "depth.tiff"
        with Image.new("I;16", (256, 64), 32768) as image:
            image.save(source)
        for fmt in ("png", "jpg"):
            with self.subTest(fmt=fmt):
                result = process_image(source, self.output, ImageOptions(fmt=fmt, max_width=16))
                with Image.open(result["output"]) as image:
                    self.assertEqual(image.size, (16, 4))
                    expected = 32768 if fmt == "png" else (127, 127, 127)
                    self.assertEqual(image.getpixel((0, 0)), expected)

    def test_jpeg_draft_uses_stored_axes_before_orientation(self):
        from PIL.JpegImagePlugin import JpegImageFile

        source = self.root / "rotated.jpg"
        exif = Image.Exif()
        exif[0x0112] = 6
        with Image.new("RGB", (2400, 1600)) as image:
            image.save(source, exif=exif)

        with patch.object(JpegImageFile, "draft", autospec=True,
                          side_effect=JpegImageFile.draft) as draft:
            result = process_image(source, self.output, ImageOptions(
                fmt="jpg", max_width=200, max_height=320, strip_exif=False,
            ))
        self.assertEqual(draft.call_args_list[0].args[1:], (None, (600, 400)))
        with Image.open(result["output"]) as image:
            self.assertEqual(image.size, (200, 300))
            self.assertEqual(image.getexif()[0x0112], 1)

        with patch.object(JpegImageFile, "draft", autospec=True,
                          side_effect=JpegImageFile.draft) as draft:
            width_only = process_image(source, self.output, ImageOptions(
                fmt="jpg", max_width=200, max_height=0, strip_exif=True,
            ))
        self.assertEqual(draft.call_args_list[0].args[1:], (None, (600, 400)))
        with Image.open(width_only["output"]) as image:
            self.assertEqual(image.size, (200, 300))

    def test_exif_retention_and_removal_normalize_orientation_before_resize(self):
        orientation, description = 0x0112, 0x010E
        exif = Image.Exif()
        exif[orientation] = 6
        exif[description] = "Studio fixture"
        portrait = self.root / "portrait.jpg"
        with Image.new("RGB", (40, 100), "black") as image:
            image.paste("white", (0, 0, 40, 40))
            image.save(portrait, exif=exif)

        for fmt in ("jpg", "webp", "png"):
            for strip in (False, True):
                with self.subTest(fmt=fmt, strip=strip):
                    result = process_image(portrait, self.output, ImageOptions(
                        fmt=fmt, max_width=50, strip_exif=strip,
                    ))
                    with Image.open(result["output"]) as image:
                        self.assertEqual(image.size, (50, 20))
                        self.assertLess(image.getpixel((5, 10))[0], 30)
                        self.assertGreater(image.getpixel((45, 10))[0], 225)
                        tags = image.getexif()
                        if strip:
                            self.assertFalse(tags)
                            self.assertNotIn("exif", image.info)
                        else:
                            self.assertEqual(tags[orientation], 1)
                            self.assertEqual(tags[description], "Studio fixture")

    def test_strip_png_metadata_keeps_color_key_transparency(self):
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("Comment", "Metadata to remove")
        source = self.root / "keyed.png"
        with Image.new("RGB", (20, 10), "red") as image:
            image.save(source, transparency=(255, 0, 0), pnginfo=metadata, dpi=(300, 300))
        result = process_image(source, self.output, ImageOptions(fmt="png"))
        with Image.open(result["output"]) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 0, 0, 0))
            self.assertEqual(image.info, {})

    def test_process_image_closes_intermediate_pil_images(self):
        from PIL import ImageOps

        closed = []
        orig_close = Image.Image.close

        def spy_close(img):
            closed.append(id(img))
            return orig_close(img)

        with patch.object(Image.Image, "close", autospec=True, side_effect=spy_close):
            with patch.object(ImageOps, "exif_transpose", side_effect=lambda im: im):
                result = process_image(self.png, self.output, ImageOptions(fmt="jpg"))
        self.assertEqual((result["width"], result["height"]), (120, 60))
        self.assertGreaterEqual(len(set(closed)), 3)

    def test_batch_keeps_existing_files_and_reports_results(self):
        self.output.mkdir()
        existing = self.output / "sample-small.png"
        existing.write_bytes(b"existing file")
        missing = self.root / "missing.png"
        corrupt = self.root / "corrupt.png"
        corrupt.write_bytes(b"invalid image")
        progress = []
        result = batch_process_images(
            [self.png, missing, str(self.png), corrupt], self.output,
            ImageOptions(fmt="png", suffix="-small", max_width=30),
            emit=lambda done, total: progress.append((done, total)), max_workers=4,
        )
        self.assertEqual(existing.read_bytes(), b"existing file")
        self.assertEqual({item["name"] for item in result["items"]},
                         {"sample-small (1).png", "sample-small (2).png"})
        self.assertEqual([error["source"] for error in result["errors"]], [str(missing), str(corrupt)])
        self.assertTrue(all(error["error"] for error in result["errors"]))
        self.assertEqual(progress, [(1, 4), (2, 4), (3, 4), (4, 4)])
        self.assertEqual(result["processed"], 2)
        self.assertEqual(result["total"], 4)
        self.assertFalse(result["cancelled"])
        self.assertEqual(result["output_dir"], str(self.output))

        before = 2 * self.png.stat().st_size
        after = sum(Path(item["output"]).stat().st_size for item in result["items"])
        saved = before - after
        self.assertEqual(result["before_bytes"], before)
        self.assertEqual(result["after_bytes"], after)
        self.assertEqual(result["saved_bytes"], saved)
        self.assertEqual(result["saved_pct"], round(100 * saved / before, 2))
        for item in result["items"]:
            self.assertEqual(item["saved_bytes"], item["before_bytes"] - item["after_bytes"])
        self.assertEqual(len(list(self.output.iterdir())), 3)

    def test_empty_and_pre_cancelled_batches(self):
        event = threading.Event()
        for paths in ([], [self.png]):
            with self.subTest(paths=paths):
                if paths:
                    event.set()
                result = batch_process_images(paths, self.output, ImageOptions(), cancel_event=event)
                self.assertEqual(result["cancelled"], event.is_set())
                self.assertEqual(result["total"], len(paths))
                self.assertEqual(result["processed"], 0)
                self.assertEqual(result["items"], [])
                self.assertEqual(result["errors"], [])
                self.assertEqual(result["saved_pct"], 0.0)
        self.assertFalse(self.output.exists())

    def test_batch_cancellation_stops_remaining_work(self):
        event = threading.Event()
        progress = []

        def emit(done, total):
            progress.append((done, total))
            event.set()

        with patch.object(media_studio, "process_image", wraps=process_image) as process:
            result = batch_process_images([self.png] * 5, self.output, ImageOptions(),
                                          cancel_event=event, emit=emit, max_workers=1)
        self.assertEqual(process.call_count, 1)
        self.assertEqual(progress, [(1, 5)])
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["total"], 5)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(list(self.output.iterdir())), 1)

    def test_process_cancellation_before_start_and_before_publish(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(CancelledError):
            process_image(self.root / "missing.png", self.output, ImageOptions(), cancel_event=event)
        self.assertFalse(self.output.exists())

        event.clear()
        encode = media_studio._encode_image

        def encode_and_cancel(*args):
            encode(*args)
            event.set()

        with patch.object(media_studio, "_encode_image", side_effect=encode_and_cancel):
            with self.assertRaises(CancelledError):
                process_image(self.png, self.output, ImageOptions(), cancel_event=event)
        self.assertEqual(list(self.output.iterdir()), [])


class TimecodeTests(unittest.TestCase):
    def test_valid_timecodes(self):
        cases = (
            (None, None), ("", None), ("  ", None), (0, 0.0), (12, 12.0),
            (12.5, 12.5), (" 12.5 ", 12.5), (".5", 0.5), ("2:03.25", 123.25),
            ("01:02:03.125", 3723.125), ("25:59:59.5", 93599.5),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                actual = parse_timecode(raw)
                self.assertEqual(actual, expected)
                if actual is not None:
                    self.assertIsInstance(actual, float)

    def test_invalid_timecodes(self):
        for raw in (True, False, -1, -0.5, "-0.5", float("nan"), float("inf"),
                    float("-inf"), "NaN", "inf", "1:60", "60:00", "0:60:00",
                    "0:00:60", "1.5:30", "1:2:3:4", "1::2", ":30", "1: 02", [], "x"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_timecode(raw)

    def test_options_validation(self):
        options = MediaTranscodeOptions()
        for changes in ({}, {"crf": 0}, {"crf": 51}, {"audio_bitrate": "192K"},
                        {"audio_bitrate": "1m"}, {"start_time": "0:01", "end_time": "0:02"}):
            with self.subTest(changes=changes):
                replace(options, **changes).validate()
        for changes in ({"preset": "avi"}, {"preset": []}, {"crf": True}, {"crf": -1},
                        {"crf": 52}, {"crf": 26.0}, {"max_height": -1}, {"max_height": 10.5},
                        {"max_height": True}, {"audio_bitrate": "128"}, {"audio_bitrate": "1.5M"},
                        {"audio_bitrate": "128 kbps"}, {"start_time": "-1"}, {"end_time": "0"},
                        {"start_time": "1.5", "end_time": "1.5"},
                        {"start_time": "2", "end_time": "1"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(options, **changes).validate()


class MediaTranscodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.video = fixtures / "sample.mp4"
        cls.silent = fixtures / "silent.mp4"
        cls.audio = fixtures / "sample.wav"
        cls.image = fixtures / "sample.PNG"
        cls.ffmpeg("-f", "lavfi", "-i", "color=c=red:s=320x240:r=24:d=2",
                   "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                   "-c:v", "libx264", "-c:a", "aac", "-shortest", cls.video)
        cls.ffmpeg("-i", cls.video, "-map", "0:v:0", "-c:v", "copy", cls.silent)
        cls.ffmpeg("-i", cls.video, "-map", "0:a:0", cls.audio)
        with Image.new("RGB", (40, 20), "blue") as image:
            image.save(cls.image)

    @staticmethod
    def ffmpeg(*args):
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args],
                       capture_output=True, check=True, timeout=15)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.root / "output"

    def test_probe_video_audio_and_image(self):
        video = probe_media_info(self.video)
        self.assertEqual(video, dict(
            path=str(self.video), name=self.video.name, kind="video", duration_s=2.0,
            size_bytes=self.video.stat().st_size, width=320, height=240, video_codec="h264",
            audio_codec="aac", has_video=True, has_audio=True,
        ))
        audio = probe_media_info(str(self.audio))
        self.assertEqual(audio["kind"], "audio")
        self.assertTrue(audio["has_audio"])
        self.assertFalse(audio["has_video"])
        self.assertEqual(audio["audio_codec"], "pcm_s16le")
        self.assertIsNone(audio["width"])
        self.assertAlmostEqual(audio["duration_s"], 2.0, delta=0.05)
        image = probe_media_info(self.image)
        self.assertEqual(image["kind"], "image")
        self.assertIsNone(image["duration_s"])
        self.assertFalse(image["has_audio"])
        self.assertEqual((image["width"], image["height"]), (40, 20))
        self.assertEqual(image["video_codec"], "png")

    def test_probe_corrupt_missing_or_unavailable(self):
        corrupt = self.root / "corrupt.mp4"
        corrupt.write_bytes(b"invalid video")
        for source in (corrupt, self.root / "missing.mp4"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                probe_media_info(source)
        with patch.dict("os.environ", {"PATH": str(self.root)}):
            with self.assertRaisesRegex(RuntimeError, "ffprobe"):
                probe_media_info(self.video)

    def test_mp4_trim_and_progress(self):
        progress = []
        result = transcode_media(
            self.video, self.output, MediaTranscodeOptions(start_time="0.5", end_time="1.5"),
            emit=lambda done, total: progress.append((done, total)),
        )
        self.assertEqual(result["name"], "sample.mp4")
        self.assertEqual(result["preset"], "mp4")
        self.assertEqual(result["source"], str(self.video))
        self.assertTrue(result["has_audio"])
        self.assertAlmostEqual(result["duration_s"], 1.0, delta=0.05)
        self.assertEqual((result["width"], result["height"]), (320, 240))
        self.assertEqual(result["before_bytes"], self.video.stat().st_size)
        self.assertEqual(result["after_bytes"], Path(result["output"]).stat().st_size)
        self.assertEqual(result["saved_bytes"], result["before_bytes"] - result["after_bytes"])
        self.assertEqual(result["saved_pct"], round(100 * result["saved_bytes"] / result["before_bytes"], 2))
        self.assertEqual(progress[0], (0, 1000))
        self.assertEqual(progress[-1], (1000, 1000))
        self.assertTrue(any(0 < done < 1000 for done, _ in progress))
        self.assertEqual(progress, sorted(set(progress)))
        self.assertTrue(all(total == 1000 for _, total in progress))

    def test_start_only_and_end_only_trims(self):
        for options in (MediaTranscodeOptions(start_time="1.25"), MediaTranscodeOptions(end_time="0:00.75")):
            with self.subTest(options=options):
                result = transcode_media(self.video, self.output, options)
                self.assertAlmostEqual(result["duration_s"], 0.75, delta=0.05)

    def test_scaling_mute_and_video_without_audio(self):
        for source, options, dimensions in (
            (self.video, MediaTranscodeOptions(max_height=120, mute=True), (160, 120)),
            (self.silent, MediaTranscodeOptions(max_height=720), (320, 240)),
        ):
            with self.subTest(options=options):
                result = transcode_media(source, self.output, options)
                self.assertEqual((result["width"], result["height"]), dimensions)
                self.assertFalse(result["has_audio"])
                self.assertFalse(probe_media_info(result["output"])["has_audio"])

    def test_webm_transcode(self):
        result = transcode_media(self.video, self.output,
                                 MediaTranscodeOptions(preset="webm", max_height=120))
        self.assertEqual(result["name"], "sample.webm")
        self.assertEqual((result["width"], result["height"]), (160, 120))
        info = probe_media_info(result["output"])
        self.assertEqual((info["video_codec"], info["audio_codec"]), ("vp9", "opus"))

    def test_audio_extraction(self):
        for preset, codec in (("mp3", "mp3"), ("m4a", "aac"), ("opus", "opus")):
            with self.subTest(preset=preset):
                result = transcode_media(self.video, self.output,
                                         MediaTranscodeOptions(preset=preset, audio_bitrate="96K"))
                self.assertEqual(result["name"], f"sample.{preset}")
                self.assertTrue(result["has_audio"])
                self.assertIsNone(result["width"])
                self.assertIsNone(result["height"])
                self.assertAlmostEqual(result["duration_s"], 2.0, delta=0.1)
                info = probe_media_info(result["output"])
                self.assertFalse(info["has_video"])
                self.assertEqual(info["audio_codec"], codec)

    def test_rejects_missing_streams_and_out_of_range_start(self):
        for source, options, message in (
            (self.silent, MediaTranscodeOptions(preset="mp3"), "audio stream"),
            (self.audio, MediaTranscodeOptions(preset="webm"), "video stream"),
            (self.video, MediaTranscodeOptions(start_time="2", end_time="3"), "Start time"),
            (self.video, MediaTranscodeOptions(max_height=1), "two pixels"),
        ):
            with self.subTest(source=source, options=options), self.assertRaisesRegex(ValueError, message):
                transcode_media(source, self.output, options)
        self.assertFalse(self.output.exists())

    def test_preserves_existing_filenames(self):
        self.output.mkdir()
        existing = self.output / "sample-small.mp4"
        existing.write_bytes(b"existing file")
        options = MediaTranscodeOptions(suffix="-small")
        first = transcode_media(self.video, self.output, options)
        second = transcode_media(self.video, self.output, options)
        self.assertEqual(first["name"], "sample-small (1).mp4")
        self.assertEqual(second["name"], "sample-small (2).mp4")
        self.assertEqual(existing.read_bytes(), b"existing file")
        self.assertEqual(len(list(self.output.iterdir())), 3)

    def run_ffmpeg_in_real_time(self):
        popen = subprocess.Popen
        processes = []

        def launch(command, *args, **kwargs):
            if command[0] != "ffmpeg":
                return popen(command, *args, **kwargs)
            input_index = command.index("-i")
            command = [*command[:input_index], "-re", *command[input_index:]]
            process = popen(command, *args, **kwargs)
            processes.append(process)
            return process

        self.enterContext(patch.object(media_studio.subprocess, "Popen", side_effect=launch))
        return processes

    def test_cancel_event_stops_live_ffmpeg_and_cleans_up(self):
        processes = self.run_ffmpeg_in_real_time()
        event = threading.Event()
        tracked = []

        def progress(done, total):
            if 0 < done < total:
                self.assertIsNone(processes[0].poll())
                event.set()

        with self.assertRaises(CancelledError):
            transcode_media(self.video, self.output, MediaTranscodeOptions(),
                            emit=progress, cancel_event=event, on_process=tracked.append)
        self.assertEqual(tracked, [processes[0], None])
        self.assertIsNotNone(processes[0].poll())
        self.assertEqual(list(self.output.iterdir()), [])

    def test_worker_cancels_running_ffmpeg_and_accepts_next_job(self):
        processes = self.run_ffmpeg_in_real_time()
        encoding = threading.Event()
        events = []

        def handle_event(event, value):
            events.append((event, value))
            if event == "progress" and 0 < value[0] < value[1]:
                encoding.set()

        worker = MediaStudioWorker(handle_event)
        worker.start("media", self.video, self.output, MediaTranscodeOptions())
        try:
            self.assertTrue(encoding.wait(timeout=5))
            self.assertTrue(worker.is_running)
            self.assertIsNone(processes[0].poll())
            with self.assertRaises(ValueError):
                worker.start("images", [self.image], self.output, ImageOptions())
        finally:
            worker.cancel()
            worker.thread.join(timeout=5)
        self.assertFalse(worker.is_running)
        self.assertIsNotNone(processes[0].poll())
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(events[0][0], "stage")
        self.assertEqual(events[-1], ("cancelled", None))
        self.assertNotIn("complete", [event for event, _ in events])

        worker.start("images", [self.image], self.output, ImageOptions(fmt="png"))
        worker.thread.join(timeout=5)
        self.assertFalse(worker.is_running)
        self.assertEqual(events[-2], ("progress", (1, 1)))
        self.assertEqual(events[-1][0], "complete")
        self.assertEqual(events[-1][1]["processed"], 1)

    def test_worker_cancels_before_launch_and_reports_errors(self):
        events = []

        def handle_event(event, value):
            events.append((event, value))
            if event == "stage":
                worker.cancel()

        worker = MediaStudioWorker(handle_event)
        worker.start("media", self.video, self.output, MediaTranscodeOptions())
        worker.thread.join(timeout=5)
        self.assertFalse(worker.is_running)
        self.assertEqual(events[-1], ("cancelled", None))
        self.assertFalse(self.output.exists())

        worker = MediaStudioWorker(lambda event, value: events.append((event, value)))
        worker.start("media", self.audio, self.output, MediaTranscodeOptions())
        worker.thread.join(timeout=5)
        self.assertFalse(worker.is_running)
        self.assertEqual(events[-1][0], "error")
        self.assertIn("video stream", events[-1][1])

    def test_auxiliary_limits_output_and_reaps_on_cancel(self):
        import sys
        with self.assertRaisesRegex(ValueError, "1 MiB"):
            media_studio._run_auxiliary([sys.executable, "-c", "print('z'*1100000)"], 5)
        cancel = threading.Event()
        launched = []
        popen = subprocess.Popen

        def start(*args, **kwargs):
            launched.append(popen(*args, **kwargs))
            cancel.set()
            return launched[-1]

        with patch.object(subprocess, "Popen", side_effect=start), self.assertRaises(CancelledError):
            media_studio._run_auxiliary([sys.executable, "-c", "import time; time.sleep(10)"], 5, cancel)
        self.assertIsNotNone(launched[0].poll())

    def test_probe_rejects_malformed_json_structures(self):
        for payload in ("[]", "null"):
            with self.subTest(payload=payload), patch.object(
                media_studio, "_run_auxiliary", return_value=payload,
            ), self.assertRaises(ValueError):
                probe_media_info(self.video)

        malformed = json.dumps({
            "streams": [
                None,
                {"codec_type": "video", "disposition": None, "width": 640, "height": 360, "codec_name": "h264"},
            ],
            "format": None,
        })
        with patch.object(media_studio, "_run_auxiliary", return_value=malformed):
            info = probe_media_info(self.video)
        self.assertEqual(info["kind"], "video")
        self.assertEqual((info["width"], info["height"]), (640, 360))
        self.assertIsNone(info["duration_s"])

    def test_progress_reader_bounds_long_lines_and_keeps_tail(self):
        r_fd, w_fd = os.pipe()
        progress = []

        def writer():
            with os.fdopen(w_fd, "wb") as stream:
                stream.write(b"x" * 20480 + b"\nout_time_us=5000000\n")

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            with os.fdopen(r_fd, "rb") as stdout:
                process = Mock(stdout=stdout)
                media_studio._read_transcode_progress(process, 10.0, lambda d, t: progress.append((d, t)), None)
        finally:
            thread.join(1.0)
        self.assertEqual(progress, [(0, 1000), (500, 1000)])

    def test_run_transcode_cleans_up_when_stdout_close_raises(self):
        proc = Mock()
        proc.poll.return_value = 0
        proc.returncode = 0
        proc.stdout.close.side_effect = OSError("bad fd")
        tracked = []
        with (
            patch.object(media_studio.subprocess, "Popen", return_value=proc),
            patch.object(media_studio, "_read_transcode_progress"),
        ):
            media_studio._run_transcode(["ffmpeg", "-i", "in.mp4", "out.mp4"], None, None, None, tracked.append)
        self.assertEqual(tracked, [proc, None])
        proc.stdout.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
