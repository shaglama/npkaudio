"""Writes Ogg files, with pages of any size."""

import random
import struct

TABLE = []
for i in range(256):
    v = i << 24
    for _ in range(8):
        v = (v << 1 ^ 0x04C11DB7) & 0xFFFFFFFF if v & 1 << 31 else v << 1
    TABLE.append(v)


def page(serial: int, number: int, granule: int, flags: int, sizes: list[int], body: bytes) -> bytes:
    head = struct.pack("<4sBBqIIIB", b"OggS", 0, flags, granule, serial, number, 0, len(sizes)) + bytes(sizes)
    v = 0
    for byte in head + body:
        v = (v << 8 & 0xFFFFFFFF) ^ TABLE[v >> 24 ^ byte]
    return head[:22] + struct.pack("<I", v) + head[26:] + body


def head(channels: int, delay: int = 312, gain: int = 0, family: int = 0, streams: int = 1, pairs: int = 0, mapping: bytes = b"") -> bytes:
    return struct.pack("<8sBBHIhB", b"OpusHead", 1, channels, delay, 44100, gain, family) + (bytes([streams, pairs]) + mapping if family else b"")


def tags(**comments: str) -> bytes:
    text = [f"{k}={v}".encode() for k, v in comments.items()]
    return b"OpusTags" + struct.pack("<I", 4) + b"test" + struct.pack("<I", len(text)) + b"".join(struct.pack("<I", len(t)) + t for t in text)


def pages(rng: random.Random, first: bytes, second: bytes, packets: list[tuple[bytes, int]], start: int = 0, short: int = 0, serial: int | None = None) -> list[bytes]:
    """Packets with how many samples each has. `start` is the number of the first sample, and the last `short` samples are cut off"""
    serial = rng.randrange(1 << 32) if serial is None else serial
    out = [page(serial, 0, 0, 2, [len(first)], first)]
    sizes = lambda p: [255] * (len(p) // 255) + [len(p) % 255]
    number, now = 1, start
    # The comments, over as many pages as they need
    left, body, flags = sizes(second), second, 0
    while left:
        part, left = left[:255], left[255:]
        n = sum(part)
        out.append(page(serial, number, 0 if not left else -1, flags, part, body[:n]))
        number, body, flags = number + 1, body[n:], 1
    most = rng.choice([1, 3, 20, 120, 255])         # segments of a page
    held, data, granule, flags = [], b"", -1, 0
    for k, (p, n) in enumerate(packets):
        begun = False
        for j, s in enumerate(sizes(p)):
            if len(held) >= most:
                out.append(page(serial, number, granule, flags, held, data))
                number, held, data, granule, flags = number + 1, [], b"", -1, int(begun)
            held.append(s)
            data += p[255 * j:255 * j + s]
            begun = True
        now += n
        granule = now
    out.append(page(serial, number, max(granule - short, 0), flags | 4, held, data))
    return out
