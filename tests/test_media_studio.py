"""Image Studio conversion, metadata, and batch processing tests."""

import json
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PIL import Image, PngImagePlugin, UnidentifiedImageError

from core import media_studio
from core.media_studio import ImageOptions, batch_process_images, process_image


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


if __name__ == "__main__":
    unittest.main()
