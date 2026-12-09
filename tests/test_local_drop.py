"""Tests for pure-Python ISO QR encoding and Local Drop HTTP/WebKit server."""

from __future__ import annotations

import base64
import http.cookiejar
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from core import local_drop as drop
from core import qr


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
        for route in ("/", "/api/state", "/api/download/abc"):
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

    def test_sanitize_filename_edge_cases(self):
        self.assertEqual(drop.sanitize_drop_filename("..\\..\\evil:name?.jpg"), "evil_name_.jpg")
        self.assertEqual(drop.sanitize_drop_filename("..."), "file.bin")
        self.assertEqual(drop.sanitize_drop_filename(""), "file.bin")
