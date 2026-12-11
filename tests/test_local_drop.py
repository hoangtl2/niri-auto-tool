"""Tests for pure-Python ISO QR encoding and Local Drop HTTP/WebKit server."""

from __future__ import annotations

import base64
import http.cookiejar
import io
import json
import tempfile
import threading
import unittest
import zipfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from core import local_drop as drop
from core import qr
from core.config import AppConfig, DropConfig, load_config, save_config


def _decode_and_verify_qr(matrix: list[list[bool]]) -> str:
    size = len(matrix)
    version = (size - 17) // 4
    assert size == 17 + 4 * version

    # Read and verify format strip 1 (row 8 cols 0..5,7,8 + col 8 rows 7,5..0)
    raw_fmt = 0
    for c in (0, 1, 2, 3, 4, 5, 7, 8):
        raw_fmt = (raw_fmt << 1) | int(matrix[8][c])
    for r in (7, 5, 4, 3, 2, 1, 0):
        raw_fmt = (raw_fmt << 1) | int(matrix[r][8])
    unmasked_fmt = raw_fmt ^ 0x5412
    rem = unmasked_fmt
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= 0x537 << shift
    assert rem == 0, f"Invalid QR BCH format checksum: {unmasked_fmt:#x}"
    ec_level = (unmasked_fmt >> 13) & 0b11
    mask = (unmasked_fmt >> 10) & 0b111
    assert ec_level == 0, f"Expected EC Level M (0), got {ec_level}"

    _, function = qr._build_template(version)
    pred = qr._MASKS[mask]
    bits: list[int] = []
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not function[r][c]:
                    val = matrix[r][c]
                    if pred(r, c):
                        val = not val
                    bits.append(int(val))
        upward = not upward
        col -= 2

    groups = qr._VERSIONS_M[version]
    total_cw = sum(n * (d + e) for n, d, e in groups)
    codewords = [sum(bits[i * 8 + b] << (7 - b) for b in range(8)) for i in range(total_cw)]

    # De-interleave data and ECC codewords per ISO block geometry
    data_blocks = [[] for n, _, _ in groups for _ in range(n)]
    data_caps = [d for n, d, _ in groups for _ in range(n)]
    ecc_blocks = [[] for n, _, _ in groups for _ in range(n)]
    ecc_caps = [e for n, _, e in groups for _ in range(n)]

    idx = 0
    for i in range(max(data_caps)):
        for b_idx, cap in enumerate(data_caps):
            if i < cap:
                data_blocks[b_idx].append(codewords[idx])
                idx += 1
    for i in range(max(ecc_caps)):
        for b_idx, cap in enumerate(ecc_caps):
            if i < cap:
                ecc_blocks[b_idx].append(codewords[idx])
                idx += 1

    # Verify GF(256) Reed-Solomon syndromes are identically zero for all blocks
    for data_blk, ecc_blk in zip(data_blocks, ecc_blocks):
        combined = data_blk + ecc_blk
        for root_pow in range(len(ecc_blk)):
            acc = 0
            root = qr._GF_EXP[root_pow]
            for byte in combined:
                acc = qr._gf_mul(acc, root) ^ byte
            assert acc == 0, f"RS syndrome non-zero at power {root_pow}"

    stream_bytes = bytes(b for blk in data_blocks for b in blk)
    bit_stream = [((byte >> (7 - i)) & 1) for byte in stream_bytes for i in range(8)]
    mode = sum(bit_stream[i] << (3 - i) for i in range(4))
    assert mode == 0b0100, f"Expected Byte mode, got {mode:#x}"
    count_bits = 8 if version <= 9 else 16
    length = sum(bit_stream[4 + i] << (count_bits - 1 - i) for i in range(count_bits))
    start = 4 + count_bits
    payload = bytes(
        sum(bit_stream[start + k * 8 + b] << (7 - b) for b in range(8))
        for k in range(length)
    )
    return payload.decode("utf-8")


class QrCodeTests(unittest.TestCase):
    def test_encode_roundtrip_and_ecc_across_versions(self):
        samples = [
            "http://10.0.0.2:9000",  # V2
            "http://192.168.0.129:48123/?t=AbCdEfGhIjKlMnOp",  # V3/V4
            "http://192.168.100.250:55555/?t=" + "x" * 70,  # V6
            "http://192.168.1.50:41234/?t=" + "z" * 110,  # V7 (with version info)
            "Xin chào Samsung S24 FE · " + "a" * 160,  # V10 (16-bit byte length)
        ]
        for text in samples:
            matrix = qr.encode_qr_matrix(text)
            self.assertEqual(_decode_and_verify_qr(matrix), text)
            svg_url = qr.qr_svg_data_url(text)
            self.assertTrue(svg_url.startswith("data:image/svg+xml;base64,"))
            svg = base64.b64decode(svg_url.split(",", 1)[1]).decode("ascii")
            self.assertIn('shape-rendering="crispEdges"', svg)
            self.assertIn("<path ", svg)


class LocalDropServerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.recv_dir = self.root / "received"
        self.events = []
        self.server = drop.LocalDropServer(
            save_dir=self.recv_dir,
            on_event=lambda e, p: self.events.append((e, p)),
            lang="vi",
        )
        self.snap = self.server.start(bind_host="127.0.0.1", port=0)
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _opener(self):
        jar = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def test_auth_cookie_upload_download_and_notes(self):
        # Unauthenticated requests must fail with 403
        for route in ("/", "/api/state", "/api/download/abc", "/api/events", "/api/download-all.zip"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(self.base + route, timeout=2)
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

        for route in ("/api/upload", "/api/text"):
            req = urllib.request.Request(self.base + route, data=b"{}", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=2)
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

        # Authenticate via ?t=<token> and reuse HttpOnly cookie
        opener = self._opener()
        with opener.open(self.snap["url"], timeout=2) as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode("utf-8")
            self.assertIn("Local Drop", body)

        # Upload same file twice + path traversal attempt
        data1 = b"\x89PNG\r\n\x1a\nhello-image-1"
        data2 = b"\x89PNG\r\n\x1a\nhello-image-2"
        for idx, payload in enumerate((data1, data2)):
            req = urllib.request.Request(
                self.base + "/api/upload",
                data=payload,
                method="POST",
                headers={
                    "X-File-Name": urllib.parse.quote("Ảnh chụp.png"),
                    "Content-Length": str(len(payload)),
                },
            )
            with opener.open(req, timeout=2) as resp:
                entry = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(entry["is_studio_compatible"])
            self.assertEqual(entry["name"], "Ảnh chụp.png" if idx == 0 else "Ảnh chụp (1).png")

        self.assertEqual((self.recv_dir / "Ảnh chụp.png").read_bytes(), data1)
        self.assertEqual((self.recv_dir / "Ảnh chụp (1).png").read_bytes(), data2)

        bad_req = urllib.request.Request(
            self.base + "/api/upload",
            data=b"ok",
            method="POST",
            headers={"X-File-Name": urllib.parse.quote("../../etc/.secret.txt"), "Content-Length": "2"},
        )
        with opener.open(bad_req, timeout=2) as resp:
            sanitized = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(sanitized["name"], "secret.txt")
        self.assertTrue((self.recv_dir / "secret.txt").is_file())

        # Laptop -> phone share & download integrity
        src = self.root / "Tài liệu gửi đi.pdf"
        raw_pdf = b"%PDF-1.4\n" + (b"x" * 200000)
        src.write_bytes(raw_pdf)
        shared = self.server.share_files([str(src)])
        fid = shared[0]["id"]

        with opener.open(self.base + f"/api/download/{fid}", timeout=2) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("filename*=UTF-8''", resp.headers.get("Content-Disposition", ""))
            self.assertEqual(resp.read(), raw_pdf)

        self.server.unshare_file(fid)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(self.base + f"/api/download/{fid}", timeout=2)
        self.assertEqual(ctx.exception.code, 404)
        ctx.exception.close()

        # 2-way text notes
        self.server.add_text("https://example.com/laptop", sender="laptop")
        note_req = urllib.request.Request(
            self.base + "/api/text",
            data=json.dumps({"text": "Ghi chú từ S24 FE"}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with opener.open(note_req, timeout=2) as resp:
            self.assertEqual(resp.status, 200)

        with opener.open(self.base + "/api/state", timeout=2) as resp:
            pub = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(len(pub["notes"]), 2)
        self.assertEqual(pub["notes"][0]["sender"], "phone")
        self.assertEqual(pub["notes"][1]["sender"], "laptop")
        self.assertTrue(all("path" not in item for item in pub["received"]))

        self.server.stop()
        self.assertFalse(self.server.is_running)

    def _authenticated(self):
        opener = self._opener()
        opener.open(self.snap["url"], timeout=2).close()
        return opener

    def test_clipboard_http(self):
        url = self.base + "/api/clipboard"
        text = "  Đồng bộ 📋\nsecond line\n"
        request = urllib.request.Request(url, data=json.dumps({"text": text}).encode("utf-8"),
                                         headers={"Content-Type": "application/json"})
        for call in (url, request):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(call, timeout=2)
            with ctx.exception as response:
                self.assertEqual(response.code, 403)

        opener = self._authenticated()
        empty = {"text": "", "sender": "", "updated_at": ""}
        with opener.open(url, timeout=2) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.load(response), empty)

        laptop = self.server.set_clipboard("x" * (drop._MAX_TEXT_CHARS + 1), sender="other")
        self.assertEqual(len(laptop["text"]), drop._MAX_TEXT_CHARS)
        self.assertEqual(laptop["sender"], "laptop")
        with opener.open(url, timeout=2) as response:
            self.assertEqual(json.load(response), laptop)

        with opener.open(request, timeout=2) as response:
            self.assertEqual(response.status, 200)
            payload = json.load(response)
        self.assertEqual(payload, {"text": text, "sender": "phone", "updated_at": payload["updated_at"]})
        self.assertRegex(payload["updated_at"], r"^\d{2}:\d{2}:\d{2}$")
        self.assertIn(("clipboard_sync", payload), self.events)
        self.assertEqual(self.server.snapshot()["clipboard"], payload)
        with opener.open(url, timeout=2) as response:
            self.assertEqual(json.load(response), payload)

        for body in (b"", b"{}", b'{"text":""}', b'{"text":"  "}', b"[]", b"x" * 131073):
            with self.subTest(body=body[:30]):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(url, data=body, timeout=2)
                with ctx.exception as response:
                    self.assertEqual(response.code, 400)
        self.assertEqual(self.server.snapshot()["clipboard"], payload)

        self.server.clear_history()
        with opener.open(url, timeout=2) as response:
            self.assertEqual(json.load(response), empty)
        self.server.set_clipboard("Cleared on stop")
        self.server.stop()
        self.assertEqual(self.server.snapshot()["clipboard"], empty)

    def _upload(self, opener, name, body):
        request = urllib.request.Request(self.base + "/api/upload", data=body,
                                         headers={"X-File-Name": name})
        with opener.open(request, timeout=2) as response:
            return json.load(response)

    def test_thumbnail_http_auth_and_responses(self):
        opener = self._authenticated()
        path = self.root / "preview.png"
        Image.new("RGB", (48, 32), "green").save(path)
        notes = self.root / "notes.txt"
        notes.write_text("text")
        shared = self.server.share_files([str(path), str(notes)])
        received = [self._upload(opener, p.name, p.read_bytes()) for p in (path, notes)]
        with opener.open(self.base + "/api/state", timeout=2) as response:
            state = json.load(response)

        for kind, (image, text) in [("shared", shared), ("received", received)]:
            with self.subTest(kind=kind):
                self.assertEqual({item["id"]: item["has_preview"] for item in state[kind]},
                                 {image["id"]: True, text["id"]: False})
                prefix = self.base + f"/api/thumb/{kind}/"
                url = prefix + image["id"]
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(url, timeout=2)
                with ctx.exception as response:
                    self.assertEqual(response.code, 403)
                with opener.open(url, timeout=2) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get_content_type(), "image/jpeg")
                    self.assertEqual(response.headers["Cache-Control"], "private, max-age=60")
                    self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                    body = response.read()
                    self.assertEqual(len(body), int(response.headers["Content-Length"]))
                with Image.open(io.BytesIO(body)) as thumbnail:
                    self.assertEqual(thumbnail.format, "JPEG")
                for file_id in (text["id"], "000000000000"):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        opener.open(prefix + file_id, timeout=2)
                    with ctx.exception as response:
                        self.assertEqual(response.code, 404)
                        self.assertEqual(json.load(response), {"error": "Not found"})

    def test_interface_choices(self):
        output = """1: tailscale0 inet 100.64.0.1/32 scope global
2: eth0 inet 10.0.0.2/24 scope global
3: wlan0 inet 10.0.0.2/24 scope global
4: usb0 inet 192.168.1.1/24 scope global
5: misc0 inet 10.2.3.4/24 scope global
6: bad inet malformed scope global"""
        with patch.object(drop.subprocess, "check_output", return_value=output):
            self.assertEqual([item["iface"] for item in drop.list_lan_ips()],
                             ["wlan0", "usb0", "misc0", "tailscale0"])
        with patch.object(drop.subprocess, "check_output", side_effect=FileNotFoundError), patch.object(
            drop, "detect_lan_ip", return_value="10.0.0.9"
        ):
            self.assertEqual(drop.list_lan_ips(), [{"ip": "10.0.0.9", "iface": ""}])

    def test_set_lan_ip(self):
        snap = self.server.set_lan_ip("192.168.1.42")
        self.assertEqual(snap["url"], self.snap["url"].replace("127.0.0.1", "192.168.1.42"))
        self.assertNotEqual(snap["qr_data_url"], self.snap["qr_data_url"])
        self.assertTrue(self.server.is_running)
        for invalid in ["::1", "not-an-ip", "999.0.0.1"]:
            with self.assertRaises(ValueError):
                self.server.set_lan_ip(invalid)
        self.assertEqual(self.server.url, snap["url"])

    def test_event_stream(self):
        opener = self._authenticated()
        with opener.open(self.base + "/api/events", timeout=2) as stream:
            self.assertEqual(stream.headers.get_content_type(), "text/event-stream")

            def state():
                self.assertEqual(stream.readline(), b"event: state\n")
                line = stream.readline()
                self.assertTrue(line.startswith(b"data: "))
                self.assertEqual(stream.readline(), b"\n")
                return json.loads(line[6:])

            initial = state()
            self.assertEqual(initial["notes"], [])
            self.assertEqual(initial["clipboard"], {"text": "", "sender": "", "updated_at": ""})
            clipboard = self.server.set_clipboard("Live clipboard")
            self.assertEqual(state()["clipboard"], clipboard)
            self.server.clear_history()
            self.assertEqual(state()["clipboard"], initial["clipboard"])
            note = self.server.add_text("Read https://example.com/a.")
            self.assertEqual(state()["notes"][0]["url"], "https://example.com/a")
            file = self.root / "shared.txt"
            file.write_text("hello")
            self.server.share_files([str(file)])
            self.assertEqual(state()["shared"][0]["name"], file.name)
            self.assertTrue(self.server.remove_note(note["id"]))
            self.assertEqual(state()["notes"], [])
            self.server.clear_shared()
            self.assertEqual(state()["shared"], [])
            self.server.stop()
            self.assertEqual(stream.read(), b"")

    def test_transfer_progress_and_received_dismissal(self):
        opener = self._authenticated()
        source = self.root / "transfer.bin"
        body = bytes(range(256)) * 1024
        source.write_bytes(body)
        shared, = self.server.share_files([str(source)])
        idle = threading.Event()
        events = []

        def capture(event, payload):
            if event == "transfer_progress":
                events.append(payload)
                if not payload["active"]:
                    idle.set()

        self.server._emit = capture
        upload = urllib.request.Request(self.base + "/api/upload", data=body,
                                        headers={"X-File-Name": source.name})
        for request, direction in [(upload, "upload"),
                                   (self.base + "/api/download/" + shared["id"], "download"),
                                   (self.base + "/api/download-all.zip", "download")]:
            events.clear()
            idle.clear()
            with opener.open(request, timeout=2) as response:
                response.read()
            self.assertTrue(idle.wait(2))
            self.assertEqual(events[0]["direction"], direction)
            self.assertEqual(events[0]["transferred"], 0)
            self.assertEqual(events[-2]["transferred"], events[-2]["total"])
            self.assertGreater(events[-2]["speed_bps"], 0)
            self.assertEqual(events[-1], {"active": False})
            self.assertIsNone(self.server.snapshot()["transfer"])
        item, = self.server.received_files
        self.assertTrue(self.server.remove_received(item.id))
        self.assertFalse(self.server.remove_received(item.id))
        self.assertEqual(self.server.snapshot()["received"], [])
        self.assertEqual(Path(item.path).read_bytes(), body)

    def test_download_all(self):
        opener = self._authenticated()
        url = self.base + "/api/download-all.zip"
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            opener.open(url, timeout=2)
        with ctx.exception as response:
            self.assertEqual(response.code, 404)
            self.assertEqual(json.load(response), {"error": "No shared files"})
        paths = []
        for i in range(2):
            folder = self.root / str(i)
            folder.mkdir()
            source = folder / "report.pdf"
            source.write_bytes(bytes([i]) * 70000)
            paths.append(str(source))
        self.server.share_files(paths)
        with opener.open(url, timeout=2) as response:
            self.assertEqual(response.headers.get_content_type(), "application/zip")
            body = response.read()
            self.assertEqual(len(body), int(response.headers["Content-Length"]))
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            self.assertEqual(archive.namelist(), ["report.pdf", "report (1).pdf"])
            self.assertTrue(all(entry.compress_type == zipfile.ZIP_STORED for entry in archive.infolist()))
            self.assertEqual([archive.read(name) for name in archive.namelist()],
                             [bytes([1]) * 70000, bytes([0]) * 70000])

    def test_sanitize_filename_edge_cases(self):
        self.assertEqual(drop.sanitize_drop_filename("..\\..\\evil:name?.jpg"), "evil_name_.jpg")
        self.assertEqual(drop.sanitize_drop_filename("..."), "file.bin")
        self.assertEqual(drop.sanitize_drop_filename(""), "file.bin")


class ThumbnailTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.server = drop.LocalDropServer(self.root)
        self.addCleanup(self.server.stop)

    def test_thumbnail_formats(self):
        png = self.root / "transparent.PNG"
        Image.new("RGBA", (320, 160), (255, 0, 0, 0)).save(png)
        jpg = self.root / "portrait.jpg"
        exif = Image.Exif()
        exif[274] = 6
        Image.new("RGB", (80, 320), "blue").save(jpg, exif=exif)
        gif = self.root / "picture.gif"
        Image.new("RGB", (60, 40), "green").save(gif)
        pdf = self.root / "document.pdf"
        page = Image.new("RGB", (320, 160), "red")
        page.save(pdf, save_all=True, append_images=[Image.new("RGB", (160, 320), "blue")])

        for path, size in [(png, (160, 80)), (jpg, (160, 40)), (gif, (60, 40)), (pdf, (160, 80))]:
            with self.subTest(path=path.name):
                item, = self.server.share_files([str(path)])
                self.assertTrue(item["has_preview"])
                result = self.server.get_thumbnail("shared", item["id"])
                self.assertIsInstance(result, bytes)
                with Image.open(io.BytesIO(result)) as thumbnail:
                    self.assertEqual(thumbnail.format, "JPEG")
                    self.assertEqual(thumbnail.mode, "RGB")
                    self.assertEqual(thumbnail.size, size)
                    if path == png:
                        self.assertEqual(thumbnail.getpixel((0, 0)), (255, 255, 255))

        for name, has_preview in [("corrupt.png", True), ("notes.txt", False)]:
            with self.subTest(name=name):
                path = self.root / name
                path.write_text("text")
                item, = self.server.share_files([str(path)])
                self.assertEqual(item["has_preview"], has_preview)
                self.assertIsNone(self.server.get_thumbnail("shared", item["id"]))

        with patch.object(drop.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(drop._render_thumbnail(pdf))

    def test_thumbnail_cache_eviction(self):
        path = self.root / "cache.png"
        Image.new("RGB", (32, 32), "blue").save(path)
        received = drop.ReceivedFile("012345abcdef", path.name, str(path), path.stat().st_size,
                                     "12:00:00", is_studio_compatible=True, has_preview=True)

        def share():
            item, = self.server.share_files([str(path)])
            key = ("shared", item["id"])
            self.assertIsNotNone(self.server.get_thumbnail(*key))
            return key

        def receive():
            self.server.received_files.append(received)
            key = ("received", received.id)
            self.assertIsNotNone(self.server.get_thumbnail(*key))
            return key

        shared_key, received_key = share(), receive()
        self.assertEqual(list(self.server._thumb_cache), [shared_key, received_key])

        self.server.unshare_file(shared_key[1])
        self.assertNotIn(shared_key, self.server._thumb_cache)
        self.assertIsNone(self.server.get_thumbnail(*shared_key))
        self.assertTrue(self.server.remove_received(received.id))
        self.assertNotIn(received_key, self.server._thumb_cache)
        self.assertIsNone(self.server.get_thumbnail(*received_key))

        share()
        received_key = receive()
        self.server.clear_shared()
        self.assertEqual(list(self.server._thumb_cache), [received_key])
        shared_key = share()
        self.server.clear_history()
        self.assertEqual(list(self.server._thumb_cache), [shared_key])
        self.server.stop()
        self.assertFalse(self.server._thumb_cache)

    def test_thumbnail_render_in_progress_does_not_repopulate_cache(self):
        path = self.root / "cache.png"
        path.touch()
        for remove in (self.server.unshare_file, lambda _: self.server.stop()):
            item, = self.server.share_files([str(path)])

            def render(_):
                remove(item["id"])
                return b"jpeg"

            with patch.object(drop, "_render_thumbnail", side_effect=render):
                self.assertIsNone(self.server.get_thumbnail("shared", item["id"]))
            self.assertFalse(self.server._thumb_cache)

    def test_thumbnail_cache_is_bounded_and_refreshes_on_hit(self):
        paths = [self.root / f"{i}.jpg" for i in range(49)]
        for path in paths:
            path.touch()
        keys = [("shared", item["id"]) for item in self.server.share_files([str(p) for p in paths])]
        with patch.object(drop, "_render_thumbnail", return_value=b"jpeg") as render:
            for key in keys[:48]:
                self.assertEqual(self.server.get_thumbnail(*key), b"jpeg")
            self.assertEqual(self.server.get_thumbnail(*keys[0]), b"jpeg")
            self.assertEqual(self.server.get_thumbnail(*keys[-1]), b"jpeg")
        self.assertEqual(render.call_count, 49)
        self.assertEqual(len(self.server._thumb_cache), 48)
        self.assertIn(keys[0], self.server._thumb_cache)
        self.assertNotIn(keys[1], self.server._thumb_cache)

        paths[0].unlink()
        self.assertIsNone(self.server.get_thumbnail(*keys[0]))
        self.assertNotIn(keys[0], self.server._thumb_cache)
        self.assertIsNone(self.server.get_thumbnail("other", keys[-1][1]))

class NoteActionsTests(unittest.TestCase):
    def test_resolve_thumb_bytes_accepts_only_drop_thumbnail_names(self):
        from ui.drop import LocalDropController

        controller = LocalDropController(Mock())
        file_id = "012345abcdef"
        controller.server.get_thumbnail = Mock(return_value=b"jpeg")
        for kind in ("shared", "received"):
            self.assertEqual(controller.resolve_thumb_bytes(f"drop/{kind}/{file_id}.jpg"), b"jpeg")
            controller.server.get_thumbnail.assert_called_with(kind, file_id)
        controller.server.get_thumbnail.reset_mock()

        for name in (
            f"../drop/shared/{file_id}.jpg", f"drop/shared/../{file_id}.jpg",
            f"drop/shared/%2e%2e/{file_id}.jpg", f"drop/other/{file_id}.jpg",
            f"drop/shared/{file_id.upper()}.jpg", f"drop/shared/{file_id[:-1]}.jpg",
            f"drop/received/{file_id}.png", f"drop/shared/{file_id}.jpg\n",
            f"drop/shared/{file_id}.jpg/extra", f"{file_id}.jpg",
        ):
            with self.subTest(name=name):
                self.assertIsNone(controller.resolve_thumb_bytes(name))
        controller.server.get_thumbnail.assert_not_called()

    def test_drop_routing_and_directory_contents(self):
        from ui.drop import LocalDropController
        from ui.studio import Studio

        win = Mock(web=None, active_view="drop")
        ctrl = win.drop = LocalDropController(win)
        ctrl.share_paths = Mock()
        studio = Studio(win)
        studio.load = Mock()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / "folder"
        folder.mkdir()
        for name in ["z", "a", ".hidden"]:
            (folder / name).touch()
        (folder / "nested").mkdir()
        (folder / "nested/file").touch()
        direct = root / "file"
        direct.touch()
        paths = [str(direct), str(folder)]
        files = Mock()
        files.get_files.return_value = [Mock(get_path=Mock(return_value=p)) for p in paths]
        self.assertTrue(studio.drop(None, files, 0, 0))
        ctrl.share_paths.assert_called_once_with([str(direct), str(folder / "a"), str(folder / "z")], switch_tab=False)
        studio.load.assert_not_called()
        win.active_view = "studio"
        studio.drop(None, files, 0, 0)
        studio.load.assert_called_once_with(paths)
        ctrl.share_dropped_paths([None, "", "relative", str(root / "missing")])
        win.emit.assert_called_with("drop_notice", "dropNoShareableFiles")
        ctrl.share_paths.assert_called_once()

    def test_save_directory_restored_and_persisted_on_pick(self):
        from ui.drop import LocalDropController

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        initial = root / "previous downloads"
        cfg = AppConfig(drop=DropConfig(str(initial)))
        controller = LocalDropController(Mock(cfg=cfg))
        self.assertEqual(controller.server.save_dir, initial)

        directory = root / "new downloads"
        dialog = Mock()
        dialog.select_folder_finish.return_value.get_path.return_value = str(directory)
        config_path = root / "config.json"
        with patch("ui.drop.save_config", side_effect=lambda cfg: save_config(cfg, config_path)) as persist:
            controller._picked(dialog, None, folder=True)
        persist.assert_called_once_with(cfg)
        self.assertEqual(controller.server.save_dir, directory)
        self.assertEqual(load_config(config_path).drop.save_dir, str(directory))

    def test_open_save_directory(self):
        from ui.drop import LocalDropController
        ctrl = LocalDropController(Mock())
        ctrl.server.save_dir = Path(self.enterContext(tempfile.TemporaryDirectory())) / "received"
        with patch("ui.drop.open_saved") as opened:
            ctrl.handle({"action": "drop_open_save_dir"})
        opened.assert_called_once_with(ctrl.server.save_dir)
        self.assertTrue(ctrl.server.save_dir.is_dir())

    def test_open_url(self):
        from ui.drop import LocalDropController
        controller = LocalDropController(Mock())
        with patch("ui.drop.subprocess.Popen") as spawn:
            for url in ["javascript:alert(1)", "file:///etc/passwd", "-flag", "https:///a",
                        "https://host:bad/a", "https://a/b\nc", "https://a/b c"]:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    controller.handle({"action": "drop_open_url", "url": url})
            spawn.assert_not_called()
            controller.handle({"action": "drop_open_url", "url": "https://example.com/a"})
            self.assertEqual(spawn.call_args.args[0], ["xdg-open", "https://example.com/a"])

    def test_paste_send(self):
        from ui.drop import LocalDropController
        win = Mock(closing=False)
        controller = LocalDropController(win)
        clipboard = win.get_clipboard.return_value
        controller.handle({"action": "drop_paste_send"})
        callback = clipboard.read_text_async.call_args.args[1]
        clipboard.read_text_finish.return_value = " "
        callback(clipboard, None)
        win.emit.assert_called_with("drop_notice", "dropClipboardEmpty")
        clipboard.read_text_finish.return_value = "Visit (https://example.com/a)."
        callback(clipboard, None)
        note, = controller.server.notes
        self.assertEqual((note.sender, note.url), ("laptop", "https://example.com/a"))


class ClipboardActionsTests(unittest.TestCase):
    def setUp(self):
        from ui.drop import LocalDropController

        self.win = Mock(closing=False, tr=lambda vi, en: en)
        self.controller = LocalDropController(self.win)
        self.clipboard = self.win.get_clipboard.return_value

    def test_push_and_copy(self):
        self.controller.handle({"action": "drop_clip_copy"})
        self.win.emit.assert_called_with("drop_notice", "dropClipboardEmpty")
        self.clipboard.set.assert_not_called()

        self.controller.handle({"action": "drop_clip_push"})
        self.clipboard.read_text_async.assert_called_once_with(None, self.controller._clip_pushed)
        callback = self.clipboard.read_text_async.call_args.args[1]
        result = object()
        for text in (None, " "):
            self.clipboard.read_text_finish.return_value = text
            callback(self.clipboard, result)
            self.win.emit.assert_called_with("drop_notice", "dropClipboardEmpty")
        text = "  Laptop text\n"
        self.clipboard.read_text_finish.return_value = text
        callback(self.clipboard, result)
        self.clipboard.read_text_finish.assert_called_with(result)
        self.win.emit.assert_called_with("drop_notice", "dropClipPushed")
        event, snapshot = self.win.emit.call_args_list[-2].args
        self.assertEqual(event, "drop")
        self.assertEqual(snapshot["clipboard"]["text"], text)
        self.assertEqual(snapshot["clipboard"]["sender"], "laptop")

        self.controller.handle({"action": "drop_clip_copy"})
        self.clipboard.set.assert_called_once_with(text)
        self.win.emit.assert_called_with("drop_notice", "dropClipCopied")

    def test_phone_event_respects_auto_copy_switch(self):
        def set_auto(enabled):
            self.controller.handle({"action": "drop_clip_auto", "enabled": enabled})
            event, snapshot = self.win.emit.call_args.args
            self.assertEqual(event, "drop")
            self.assertIs(snapshot["auto_copy_clipboard"], enabled)

        self.assertFalse(self.controller.auto_copy_clipboard)
        phone = self.controller.server.set_clipboard("Phone text", sender="phone")
        with patch("ui.drop.send_desktop_notification") as notify:
            self.controller._on_server_event("clipboard_sync", phone)
            self.clipboard.set.assert_not_called()
            self.win.log.assert_called_once_with("[Local Drop] Clipboard · Phone text")
            notify.assert_called_once_with("Local Drop · Clipboard Synced", "Phone text",
                                           app=self.win.get_application(), notification_id="drop")
            set_auto(True)
            self.controller._on_server_event("clipboard_sync", {"text": "Laptop text", "sender": "laptop"})
            self.controller._on_server_event("clipboard_sync", {"text": "", "sender": "phone"})
            self.clipboard.set.assert_not_called()
            self.controller._on_server_event("clipboard_sync", phone)
            self.clipboard.set.assert_called_once_with("Phone text")
            set_auto(False)
            self.controller._on_server_event("clipboard_sync", phone)
            self.clipboard.set.assert_called_once()
