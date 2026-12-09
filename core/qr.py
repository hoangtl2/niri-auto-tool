"""Pure-Python ISO/IEC 18004 Byte-mode QR Code encoder (Error Correction Level M, Versions 1-10)."""

from __future__ import annotations

import base64

# Galois Field GF(256) with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]

# Version -> list of (num_blocks, data_codewords_per_block, ecc_codewords_per_block) for EC Level M
_VERSIONS_M: dict[int, list[tuple[int, int, int]]] = {
    1: [(1, 16, 10)],
    2: [(1, 28, 16)],
    3: [(1, 44, 26)],
    4: [(2, 32, 18)],
    5: [(2, 43, 24)],
    6: [(4, 27, 16)],
    7: [(4, 31, 18)],
    8: [(2, 38, 22), (2, 39, 22)],
    9: [(3, 36, 22), (2, 37, 22)],
    10: [(4, 43, 26), (1, 44, 26)],
}

_ALIGNMENT_POSITIONS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

_MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: ((r // 2) + (c // 3)) % 2 == 0,
    lambda r, c: ((r * c) % 2) + ((r * c) % 3) == 0,
    lambda r, c: (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
    lambda r, c: (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
)


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def _rs_remainder(data: list[int], ecc_len: int) -> list[int]:
    gen = _rs_generator(ecc_len)
    buf = list(data) + [0] * ecc_len
    for i in range(len(data)):
        factor = buf[i]
        if factor:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], factor)
    return buf[len(data):]


def _pick_version(byte_len: int) -> int:
    for version, groups in _VERSIONS_M.items():
        total_cw = sum(n * d for n, d, _ in groups)
        header_bits = 4 + (8 if version <= 9 else 16)
        max_bytes = (total_cw * 8 - header_bits) // 8
        if byte_len <= max_bytes:
            return version
    raise ValueError("Nội dung QR vượt quá giới hạn phiên bản 10 (213 bytes).")


def _encode_codewords(payload: bytes, version: int) -> list[int]:
    groups = _VERSIONS_M[version]
    total_data_cw = sum(n * d for n, d, _ in groups)
    capacity_bits = total_data_cw * 8

    bits: list[int] = []

    def push_bits(val: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(0b0100, 4)
    push_bits(len(payload), 8 if version <= 9 else 16)
    for byte in payload:
        push_bits(byte, 8)

    terminator = min(4, capacity_bits - len(bits))
    bits.extend([0] * terminator)
    while len(bits) % 8:
        bits.append(0)

    data_cw = [
        sum(bits[i + b] << (7 - b) for b in range(8))
        for i in range(0, len(bits), 8)
    ]
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx & 1])
        pad_idx += 1

    data_blocks: list[list[int]] = []
    ecc_blocks: list[list[int]] = []
    offset = 0
    for count, data_len, ecc_len in groups:
        for _ in range(count):
            block = data_cw[offset : offset + data_len]
            offset += data_len
            data_blocks.append(block)
            ecc_blocks.append(_rs_remainder(block, ecc_len))

    result: list[int] = []
    max_data = max(len(b) for b in data_blocks)
    for i in range(max_data):
        for block in data_blocks:
            if i < len(block):
                result.append(block[i])
    max_ecc = max(len(b) for b in ecc_blocks)
    for i in range(max_ecc):
        for block in ecc_blocks:
            if i < len(block):
                result.append(block[i])
    return result


def _format_bits(mask: int) -> int:
    # Level M = 00
    data = mask & 0b111
    val = data << 10
    for shift in range(4, -1, -1):
        if val & (1 << (shift + 10)):
            val ^= 0x537 << shift
    return ((data << 10) | val) ^ 0x5412


def _version_bits(version: int) -> int:
    val = version << 12
    for shift in range(5, -1, -1):
        if val & (1 << (shift + 12)):
            val ^= 0x1F25 << shift
    return (version << 12) | val


def _build_template(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    function = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, val: bool) -> None:
        modules[r][c] = val
        function[r][c] = True

    def place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    dark = (
                        0 <= dr <= 6
                        and 0 <= dc <= 6
                        and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                    )
                    set_fn(r, c, dark)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    centers = _ALIGNMENT_POSITIONS[version]
    for r0 in centers:
        for c0 in centers:
            if (r0 < 9 and c0 < 9) or (r0 < 9 and c0 >= size - 8) or (r0 >= size - 8 and c0 < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    set_fn(r0 + dr, c0 + dc, max(abs(dr), abs(dc)) != 1)

    for i in range(8, size - 8):
        bit = (i % 2) == 0
        if not function[6][i]:
            set_fn(6, i, bit)
        if not function[i][6]:
            set_fn(i, 6, bit)

    # Dark module + reserved format info strips
    set_fn(size - 8, 8, True)
    for i in range(9):
        if not function[8][i]:
            set_fn(8, i, False)
        if not function[i][8]:
            set_fn(i, 8, False)
    for i in range(size - 8, size):
        set_fn(8, i, False)
    for i in range(size - 7, size):
        set_fn(i, 8, False)

    if version >= 7:
        vbits = _version_bits(version)
        for k in range(18):
            bit = bool((vbits >> k) & 1)
            set_fn(k // 3, size - 11 + (k % 3), bit)
            set_fn(size - 11 + (k % 3), k // 3, bit)

    return modules, function


def _apply_format(modules: list[list[bool]], mask: int) -> None:
    size = len(modules)
    fmt = _format_bits(mask)
    for i in range(6):
        bit = bool((fmt >> (14 - i)) & 1)
        modules[8][i] = bit
        modules[size - 1 - i][8] = bit
    modules[8][7] = bool((fmt >> 8) & 1)
    modules[size - 7][8] = bool((fmt >> 8) & 1)
    modules[8][8] = bool((fmt >> 7) & 1)
    modules[7][8] = bool((fmt >> 6) & 1)
    for i in range(6):
        modules[5 - i][8] = bool((fmt >> (5 - i)) & 1)
    for i in range(8):
        modules[8][size - 8 + i] = bool((fmt >> (7 - i)) & 1)


def _penalty(modules: list[list[bool]]) -> int:
    size = len(modules)
    score = 0

    for line in range(size):
        run_r = run_c = 1
        for k in range(1, size):
            if modules[line][k] == modules[line][k - 1]:
                run_r += 1
            else:
                if run_r >= 5:
                    score += 3 + (run_r - 5)
                run_r = 1
            if modules[k][line] == modules[k - 1][line]:
                run_c += 1
            else:
                if run_c >= 5:
                    score += 3 + (run_c - 5)
                run_c = 1
        if run_r >= 5:
            score += 3 + (run_r - 5)
        if run_c >= 5:
            score += 3 + (run_c - 5)

    for r in range(size - 1):
        row0, row1 = modules[r], modules[r + 1]
        for c in range(size - 1):
            if row0[c] == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3

    dark_total = sum(1 for row in modules for cell in row if cell)
    percent = (dark_total * 100) // (size * size)
    score += min(abs(percent - (percent % 5) - 50) // 5, abs(percent - (percent % 5) + 5 - 50) // 5) * 10
    return score


def _place_data(modules: list[list[bool]], function: list[list[bool]], codewords: list[int]) -> None:
    size = len(modules)
    total_bits = len(codewords) * 8
    bit_idx = 0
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
                    if bit_idx < total_bits:
                        cw = codewords[bit_idx >> 3]
                        modules[r][c] = bool((cw >> (7 - (bit_idx & 7))) & 1)
                    else:
                        modules[r][c] = False
                    bit_idx += 1
        upward = not upward
        col -= 2


def encode_qr_matrix(text: str) -> list[list[bool]]:
    """Encode a UTF-8 string into an ISO/IEC 18004 Level M boolean QR matrix."""
    payload = text.encode("utf-8")
    version = _pick_version(len(payload))
    codewords = _encode_codewords(payload, version)
    base, function = _build_template(version)
    _place_data(base, function, codewords)

    size = len(base)
    best_matrix: list[list[bool]] | None = None
    best_score = 10**9
    for mask, pred in enumerate(_MASKS):
        cand = [
            [
                (not base[r][c]) if (not function[r][c] and pred(r, c)) else base[r][c]
                for c in range(size)
            ]
            for r in range(size)
        ]
        _apply_format(cand, mask)
        score = _penalty(cand)
        if score < best_score:
            best_score = score
            best_matrix = cand
    assert best_matrix is not None
    return best_matrix


def qr_svg_data_url(
    text: str,
    *,
    quiet: int = 4,
    dark: str = "#0b1118",
    light: str = "#ffffff",
) -> str:
    """Render a UTF-8 string as a crisp data:image/svg+xml;base64 QR code URL."""
    matrix = encode_qr_matrix(text)
    size = len(matrix)
    full = size + quiet * 2
    parts = [f"M{c + quiet},{r + quiet}h1v1h-1z" for r, row in enumerate(matrix) for c, val in enumerate(row) if val]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {full} {full}" '
        f'shape-rendering="crispEdges">'
        f'<rect width="{full}" height="{full}" fill="{light}"/>'
        f'<path d="{"".join(parts)}" fill="{dark}"/>'
        f"</svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("ascii")).decode("ascii")
