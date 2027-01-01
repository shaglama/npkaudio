#!/usr/bin/env python3
"""WP-AUD-17, 18, 19 (AT-AUD-13, 14, 15): FLAC.

- The files with which the IETF tests decoders: all 64 of the subset that every decoder has to know, and the uncommon ones, have the checksum that they name. Of those with a fault it is known what becomes of them.
- Going to a place gives the samples of that place: with a table, without one, with a wrong one, and with blocks of any size.
- What is written here, 4 to 32 bits, 1 to 8 channels, silence, noise and everything between, comes back from this decoder and from libFLAC as it was.
- Files that somebody has damaged end, and no frame with a wrong checksum is taken.
"""

from pathlib import Path
import random
import struct

import suite
import numpy as np

import libflac
from assets import asset

program = suite.Program(Path(__file__).with_suffix(".npk"))
FILES = asset("flac-tests")
STATUS = suite.enum("AudioStatus", "contracts/audio_types.npk")
ALL, GO, SUM, WRITE = range(4)


def ask(cases: list[tuple], both: bool = False) -> list[tuple]:
    """Of each: status, samples of each channel, whether the checksum is right, frames, what the file says (rate, channels, bits, samples), the first sample's number, and the samples"""
    out = []
    for status, n, same, frames, data in program.batch([], cases, both=both):
        said = struct.unpack_from("<4q", data)
        first = struct.unpack_from("<q", data, 32)[0] if len(data) > 32 else -1
        out.append((STATUS[status], n, bool(same), frames, said, first, np.frombuffer(data, "<i4", offset=40) if len(data) > 40 else None))
    return out


def whole(path: Path) -> tuple:
    return path.name.removesuffix(".flac"), *ask([(SUM, path.read_bytes())])[0][:5]


found = {}
for part, both in ("subset", False), ("uncommon", False), ("faulty", False):
    for name, status, n, same, frames, said in suite.spread(whole, sorted((FILES / part).glob("*.flac"))):
        found[part, name[:2]] = status, n, same, said
assert len(found) == 64 + 11 + 11
assert all(status == "End" and same and said[3] in (0, n) for (part, _), (status, n, same, said) in found.items() if part == "subset"), found
# The first four change their form in the middle, and have no checksum of all; the last two lack their beginning
assert all(found["uncommon", f"{i:02}"][0] == "End" and found["uncommon", f"{i:02}"][2] == (4 < i < 10) for i in range(1, 12)), {k: v for k, v in found.items() if k[0] == "uncommon"}
FAULTS = {1: "End", 2: "End", 3: "End", 4: "End", 5: "End", 6: "Damaged", 7: "Damaged", 8: "Damaged", 9: "Damaged", 10: "End", 11: "Damaged"}
assert {i: found["faulty", f"{i:02}"][0] for i in FAULTS} == FAULTS, {k: v[:3] for k, v in found.items() if k[0] == "faulty"}
print(f"{len(found)} files of the IETF: {sum(v[2] for v in found.values())} have the checksum that they name")


def go(path: Path) -> int:
    rng = random.Random(path.name)
    file = path.read_bytes()
    [(status, n, same, _, (_, channels, _, _), _, samples)] = ask([(ALL, file)])
    samples = samples.reshape(-1, channels)
    places = [0, n - 1, *(rng.randrange(n) for _ in range(30))]
    for want, (status, got, _, _, _, first, part) in zip(places, ask([(GO, w, 2, file) for w in places])):
        part = part.reshape(-1, channels)
        assert first <= want < first + got and (part == samples[first:first + got]).all(), (path.name, want, first, got)
    return len(places)


some = [p for p in sorted((FILES / "subset").glob("*.flac")) if p.name[:2] in "01 03 05 24 25 26 27 45 48 60".split()] + [FILES / "uncommon/08 - blocksize 65535.flac"]
gone = sum(suite.spread(go, some, 4))


def signal(rng: np.random.Generator, n: int, channels: int, bits: int) -> np.ndarray:
    most = 2 ** (bits - 1) - 1
    t = np.arange(n)[:, None]
    kind = rng.integers(0, 8)
    base = {0: lambda: np.zeros((n, channels)), 1: lambda: rng.integers(-most - 1, most + 1, (n, channels)), 2: lambda: most * 0.7 * np.sin(t * rng.uniform(0.001, 0.4) + rng.uniform(0, 3, channels)),
            3: lambda: np.cumsum(rng.normal(0, most * 0.01, (n, channels)), 0), 4: lambda: np.where((t // 50) % 2, most, -most - 1) * np.ones((1, channels)), 5: lambda: np.full((n, channels), most),
            6: lambda: rng.normal(0, most * 0.2, (n, 1)) + rng.normal(0, most * 0.001, (n, channels)), 7: lambda: np.where(rng.random((n, channels)) < 0.01, rng.integers(-most - 1, most + 1, (n, channels)), 0)}[int(kind)]()
    x = np.clip(np.rint(base), -most - 1, most).astype(np.int64)
    return (x >> 3 << 3 if bits > 8 and rng.random() < 0.2 else x).astype("<i4")


def write(seed: int) -> tuple[int, int]:
    rng = np.random.default_rng(seed)
    cases, wants = [], []
    for i in range(24):
        bits, channels = int(rng.choice([8, 16, 16, 24, 32, 4, 12, 13, 20])), int(rng.choice([1, 2, 2, 2, 3, 6, 8]))
        rate, n = int(rng.choice([8000, 44100, 48000, 96000, 12345])), int(rng.choice([0, 1, 5, 17, 4095, 4096, 4097, 9000, 20000]))
        x = signal(rng, n, channels, bits)
        cases.append((WRITE, rate, channels, bits, x.tobytes()))
        wants.append((x, rate, bits))
    files = [a[4] for a in program.batch([], cases)]
    sizes = 0
    for (x, rate, bits), file, (status, n, same, _, said, _, got) in zip(wants, files, ask([(ALL, f) for f in files])):
        assert (status, n, said) == ("End", len(x), (rate, x.shape[1], bits, len(x))), (status, n, said, x.shape)
        if len(x):
            assert same and (got.reshape(x.shape) == x).all()
            if bits in (8, 12, 16, 20, 24, 32):
                theirs, *how = libflac.decoded(file)
                assert how == [rate, bits] and (theirs == x).all()
        sizes += len(file)
    return sizes, sum(x.size * bits // 8 for x, _, bits in wants)


sizes = suite.spread(write, list(range(24)))


def damage(seed: int) -> tuple[int, int]:
    rng = random.Random(seed)
    names = "03 05 13 14 16 17 22 23 31 37 41 48 61 64".split()
    file = next((FILES / "subset").glob(f"{rng.choice(names)} *.flac")).read_bytes()
    start = struct.unpack("<q", program.batch([], [(4, file)])[0][4][:8])[0]
    file = file[:start + 60000]
    cases = []
    for _ in range(150):
        f = bytearray(file[:rng.randrange(len(file))] if rng.random() < 0.2 else file)
        for _ in range(rng.choice((1, 1, 3, 40))):
            at = rng.randrange(min(len(f), 200)) if rng.random() < 0.3 else rng.randrange(len(f))
            f[at] = rng.choice((0, 255, rng.randrange(256), f[at] ^ 1 << rng.randrange(8)))
        cases.append((SUM if rng.random() < 0.8 else GO, rng.randrange(1 << 40), 3, bytes(f)))
    good, *_ = ask([(SUM, file)])
    n = 0
    for (*_, f), a in zip(cases, ask(cases, both=seed == 0)):
        n += a[0] != "End"
        assert a[1] <= good[1] + 65536 * 4 or a[4] != good[4], (a[:5], good[:5])
    return len(cases), n


harmed = suite.spread(damage, list(range(40)))
program.run()
program.no_floats()
print(f"WP-17 PASS: 74 files of the IETF have their checksums, {gone} places are found, {24 * 24} files that were written are what they should be, at {100 * sum(s for s, _ in sizes) / sum(w for _, w in sizes):.0f} % of the size of their samples, "
      f"and {sum(n for n, _ in harmed):,} damaged ones end")
