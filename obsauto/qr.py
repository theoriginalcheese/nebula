"""A small QR code writer: text in, rows of booleans out.

Byte mode, error correction level M, versions 1 to 10 (213 bytes). Here so
pairing the phone does not need another package on the PC.
"""

# version: (error correction bytes per block, [(blocks, data bytes each), ...])
_BLOCKS = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]),
    4: (18, [(2, 32)]), 5: (24, [(2, 43)]), 6: (16, [(4, 27)]),
    7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]), 10: (26, [(4, 43), (1, 44)]),
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
          7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
_MASKS = [
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]

_EXP, _LOG = [0] * 512, [0] * 256
_value = 1
for _i in range(255):
    _EXP[_i], _LOG[_value] = _value, _i
    _value <<= 1
    if _value & 0x100:
        _value ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a, b):
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _correction(data, count):
    poly = [1]
    for i in range(count):
        grown = poly + [0]
        for j, coefficient in enumerate(poly):
            grown[j + 1] ^= _mul(coefficient, _EXP[i])
        poly = grown
    rest = list(data) + [0] * count
    for i in range(len(data)):
        lead = rest[i]
        if lead:
            for j, coefficient in enumerate(poly):
                rest[i + j] ^= _mul(coefficient, lead)
    return rest[-count:]


def _capacity(version):
    return sum(n * size for n, size in _BLOCKS[version][1])


def _codewords(payload):
    for version in _BLOCKS:
        length_bits = 8 if version < 10 else 16
        if 4 + length_bits + 8 * len(payload) <= 8 * _capacity(version):
            break
    else:
        raise ValueError("too long for a QR code")
    bits = "0100" + format(len(payload), "0%db" % length_bits)
    bits += "".join(format(byte, "08b") for byte in payload)
    room = 8 * _capacity(version)
    bits += "0" * min(4, room - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pads = [0xEC, 0x11]
    while len(data) < _capacity(version):
        data.append(pads[0])
        pads.reverse()
    ec_size, groups = _BLOCKS[version]
    blocks, at = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(data[at:at + size])
            at += size
    ec = [_correction(block, ec_size) for block in blocks]
    out = [block[i] for i in range(max(map(len, blocks))) for block in blocks if i < len(block)]
    out += [block[i] for i in range(ec_size) for block in ec]
    return version, out


def _bch(value, bits, poly):
    rest = value << bits
    while rest.bit_length() > bits:
        rest ^= poly << (rest.bit_length() - poly.bit_length())
    return value << bits | rest


def _penalty(grid):
    size, score = len(grid), 0
    finder = [True, False, True, True, True, False, True]
    for lines in (grid, [list(col) for col in zip(*grid)]):
        for line in lines:
            run = 1
            for i in range(1, size + 1):
                if i < size and line[i] == line[i - 1]:
                    run += 1
                else:
                    score += run - 2 if run >= 5 else 0
                    run = 1
            for i in range(size - 6):
                if line[i:i + 7] == finder:
                    before, after = line[max(0, i - 4):i], line[i + 7:i + 11]
                    if not any(before) or not any(after):
                        score += 40
    for r in range(size - 1):
        for c in range(size - 1):
            if grid[r][c] == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3
    dark = sum(map(sum, grid)) * 100 / size ** 2
    return score + 10 * int(abs(dark - 50) / 5)


def matrix(text):
    """The code as rows of booleans, True for a dark square, no quiet zone."""
    version, words = _codewords(text.encode("utf-8"))
    size = 17 + 4 * version
    grid = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(r, c, dark):
        if 0 <= r < size and 0 <= c < size:
            grid[r][c], fixed[r][c] = bool(dark), True

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for r in range(-1, 8):
            for c in range(-1, 8):
                ring = max(abs(r - 3), abs(c - 3))
                put(top + r, left + c, ring in (0, 1, 3))
    places = _ALIGN[version]
    for r in places:
        for c in places:
            if (r, c) in ((6, 6), (6, places[-1]), (places[-1], 6)):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    put(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)
    if version >= 7:
        info = _bch(version, 12, 0x1F25)
        for i in range(18):
            bit = info >> i & 1
            put(i // 3, size - 11 + i % 3, bit)
            put(size - 11 + i % 3, i // 3, bit)

    def write_format(target, mask):
        info = _bch(mask, 10, 0x537) ^ 0x5412      # level M is 00
        first = [(8, c) for c in (0, 1, 2, 3, 4, 5, 7, 8)] + [(r, 8) for r in (7, 5, 4, 3, 2, 1, 0)]
        second = [(size - 1 - i, 8) for i in range(7)] + [(8, size - 8 + i) for i in range(8)]
        for spots in (first, second):
            for i, (r, c) in enumerate(spots):
                target[r][c] = bool(info >> (14 - i) & 1)
                fixed[r][c] = True
        target[size - 8][8] = fixed[size - 8][8] = True

    write_format(grid, 0)
    bits = [word >> (7 - i) & 1 for word in words for i in range(8)]
    at, upward = 0, True
    data_at = []
    for right in [c for c in range(size - 1, 6, -2)] + [5, 3, 1]:
        for r in (range(size - 1, -1, -1) if upward else range(size)):
            for c in (right, right - 1):
                if not fixed[r][c]:
                    grid[r][c] = bool(bits[at]) if at < len(bits) else False
                    data_at.append((r, c))
                    at += 1
        upward = not upward

    best = None
    for number, rule in enumerate(_MASKS):
        tried = [row[:] for row in grid]
        for r, c in data_at:
            tried[r][c] ^= rule(r, c)
        write_format(tried, number)
        score = _penalty(tried)
        if best is None or score < best[0]:
            best = (score, tried)
    return best[1]


def terminal(rows, quiet=3):
    """Two squares per character, light on dark so it scans on any theme."""
    width = len(rows) + 2 * quiet
    blank = [False] * width
    full = [blank] * quiet + [[False] * quiet + row + [False] * quiet for row in rows] + [blank] * quiet
    if len(full) % 2:
        full.append(blank)
    marks = {(False, False): "\u2588", (False, True): "\u2580", (True, False): "\u2584", (True, True): " "}
    return "\n".join("\x1b[97;40m" + "".join(marks[pair] for pair in zip(full[i], full[i + 1])) + "\x1b[0m"
                     for i in range(0, len(full), 2))
