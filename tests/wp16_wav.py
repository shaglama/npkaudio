#!/usr/bin/env python3
"""WP-AUD-16 (AT-AUD-12): WAV files.

- What libsndfile writes, whole numbers of 8 to 32 bits, floating point, IMA ADPCM, plain, extended and RF64, is read as libsndfile reads it, to the last of our 31 bits.
- What is written here libsndfile reads as it was. Files of more than 4 GiB have the right numbers.
- Floating point that is no number is silence; what is too large is as loud as can be. Files that contradict themselves, that end too early or that want too much are what they are, and nothing traps.
"""

from pathlib import Path
import random
import struct

import suite
import numpy as np

import sndfile

program = suite.Program(Path(__file__).with_suffix(".npk"))
STATUS = suite.enum("AudioStatus", "contracts/audio_types.npk")
CODECS = suite.enum("AudioCodec", "contracts/audio_types.npk")
READ, WRITE = 0, 1
NAMES = "codec", "rate", "channels", "block", "block_frames", "frames", "data_from", "data_bytes", "mask"


def read(files: list[bytes], both: bool = True) -> list[tuple]:
    out = []
    for status, n, _, _, data in program.batch([], [(READ, f) for f in files], both=both):
        said = dict(zip(NAMES, struct.unpack_from("<9q", data)))
        out.append((STATUS[status], n, said, np.frombuffer(data, "<i4", offset=72).reshape(-1, max(1, min(said["channels"], 8))) if STATUS[status] == "Ok" else None))
    return out


rng = np.random.default_rng(1)
files, wants = [], []
for kind in (k for k in sndfile.KINDS if k != "Opus"):
    for container in sndfile.WAV, sndfile.WAVEX, sndfile.RF64:
        for channels in 1, 2, 5, 8:
            if kind == "Adpcm" and (container != sndfile.WAV or channels > 2):
                continue
            n = int(rng.choice([1, 2, 505, 1000, 4097]))
            x = np.clip(np.cumsum(rng.normal(0, 0.03, (n, channels)), 0) + rng.normal(0, 0.02, (n, channels)), -1, 0.99999)
            files.append(sndfile.write(x, int(rng.choice([8000, 44100, 48000, 192000])), kind, container))
            wants.append(kind)
for kind, file, (status, n, said, got) in zip(wants, files, read(files)):
    theirs, rate = sndfile.read(file)
    assert status == "Ok" and CODECS[said["codec"]] == kind and (said["rate"], said["channels"]) == (rate, theirs.shape[1]) and n == said["frames"] == len(theirs), (kind, status, n, said, theirs.shape)
    assert np.abs(got - np.clip(np.rint(theirs * 2**30), -2**31, 2**31 - 1)).max() <= 1, (kind, np.abs(got - theirs * 2**30).max())

# --- Writing
x = np.clip(rng.normal(0, 0.4, (3000, 2)), -2, 1.99) * 2**30
for channels in 1, 2, 3, 6:
    q = np.rint(np.resize(x, (999, channels))).astype("<i4")
    cases = [(WRITE, k, 44100, channels, len(q), q.tobytes()) for k in range(5)]
    for k, (good, *_, file) in enumerate(program.batch([], cases, both=True)):
        file += b"\0" * (len(file) & 1)
        theirs, rate = sndfile.read(file)
        bits = (8, 16, 24, 32, 24)[k]
        want = np.clip(np.floor(q / 2.0**30 * 2 ** (bits - 1) + 0.5), -2 ** (bits - 1), 2 ** (bits - 1) - 1) / 2 ** (bits - 1) if k < 4 else np.float32(q / 2.0**30)
        assert good and rate == 44100 and theirs.shape == q.shape and np.abs(theirs - want).max() < 2**-31, (channels, k)
        [(status, n, said, back)] = read([file])
        assert status == "Ok" and np.abs(back / 2.0**30 - want).max() < 2**-29
[(good, *_, head)] = program.batch([], [(WRITE, 3, 96000, 8, 10**9, b"")])
assert good and head[:4] == b"RF64" and struct.unpack_from("<QQQ", head, 20) == (len(head) - 8 + 32 * 10**9, 32 * 10**9, 10**9)
[(status, _, said, _)] = read([head])
assert status == "Ok" and said["frames"] == 10**9 and said["data_bytes"] == 32 * 10**9
assert [a[0] for a in program.batch([], [(WRITE, *w, b"") for w in ((5, 8000, 1, 1), (1, 0, 1, 1), (1, 8000, 9, 1), (1, 8000, 1, -1), (1, 8000, 1, 1 << 62))])] == [0] * 5

# --- Every kind of number
special = [0, 0x80000000, 1, 0x007FFFFF, 0x7F800000, 0xFF800000, 0x7FC00000, 0xFFFFFFFF, 0x3F800000, 0xBF800000, 0x3F7FFFFF, 0x40000000, 0xC0000000, 0x3FFFFFFF, 0x7F7FFFFF, 0xFF7FFFFF, 0x30000000, 0x2FFFFFFF, *map(int, rng.integers(0, 2**32, 20000))]
with np.errstate(all="ignore"):
    for kind, w in ("PcmF32", np.array(special, np.uint32)), ("PcmF64", np.concatenate([rng.integers(0, 2**64, 20000, np.uint64), np.array(special, np.uint32).view(np.float32).astype(np.float64).view(np.uint64)])):
        file = sndfile.write(np.zeros((len(w), 1)), 8000, kind)
        file = file[:len(file) - w.nbytes] + w.tobytes() if file.endswith(bytes(w.nbytes)) else file.replace(bytes(w.nbytes), w.tobytes())
        [(status, n, _, got)] = read([file])
        v = w.view(np.float32 if kind == "PcmF32" else np.float64).astype(np.float64)
        v = np.where(np.isfinite(v), v, 0)
        assert n == len(w) and np.abs(got[:, 0] - np.clip(v * 2**30, -2**31, 2**31 - 1)).max() <= 0.5000001

# --- Files that mean harm
def chunk(name: bytes, body: bytes, size: int | None = None) -> bytes:
    return name + struct.pack("<I", len(body) if size is None else size) + body


def riff(*chunks: bytes, name: bytes = b"RIFF") -> bytes:
    body = b"WAVE" + b"".join(chunks)
    return name + struct.pack("<I", len(body)) + body


form = lambda tag=1, channels=2, rate=8000, block=4, bits=16, more=b"": chunk(b"fmt ", struct.pack("<HHIIHH", tag, channels, rate, rate * block, block, bits) + more)
data = chunk(b"data", bytes(range(40)))
odd = {
    b"": "MoreBytes", b"RIFF": "MoreBytes", b"OggS" + bytes(40): "NotThis", riff(form(), data): "Ok", riff(form()): "MoreBytes", riff(data, form()): "Damaged", riff(form(channels=0), data): "Damaged", riff(form(rate=0), data): "Damaged",
    riff(form(channels=9, block=18), data): "Unsupported", riff(form(block=0), data): "Damaged", riff(form(block=5), data): "Damaged", riff(form(bits=0), data): "Unsupported", riff(form(bits=40, block=10), data): "Unsupported",
    riff(form(tag=2), data): "Unsupported", riff(form(tag=0xFFFE), data): "Damaged", riff(form(tag=17, bits=4, block=65535, channels=1), data): "Damaged", riff(form(tag=17, bits=4, block=8, channels=2, more=struct.pack("<HH", 2, 65535)), data): "Damaged",
    riff(form(tag=17, bits=4, block=65532, channels=1, more=struct.pack("<HH", 2, 65521 + 2)), data): "Ok", riff(chunk(b"LIST", b"x" * 7), b"\0", form(), data): "Ok", riff(form(), chunk(b"data", bytes(10), 0xFFFFFFFF)): "Ok",
    riff(form(), chunk(b"data", bytes(10), 0xFFFFFFF0)): "Ok", riff(chunk(b"junk", b"", 0xFFFFFFFF)): "MoreBytes", riff(chunk(b"fmt ", b"\1\0")): "Damaged",
}
for (file, want), (status, n, said, _) in zip(odd.items(), read(list(odd))):
    assert status == want, (file[:60], status, want, said)
assert read([riff(form(), chunk(b"data", bytes(10), 0xFFFFFFFF))])[0][2]["frames"] == -1


def spoil(seed: int) -> int:
    r = random.Random(seed)
    cases = []
    for _ in range(400):
        f = bytearray(r.choice(files)[:3000])
        for _ in range(r.choice((1, 2, 8))):
            f[r.randrange(min(len(f), r.choice((60, 60, len(f)))))] = r.choice((0, 255, 127, 128, r.randrange(256)))
        cases.append(bytes(f[:r.randrange(len(f))] if r.random() < 0.2 else f))
    return sum(a[0] == "Ok" for a in read(cases, both=False))


good = sum(suite.spread(spoil, list(range(50))))
program.run()
program.no_floats()
print(f"WP-16 PASS: {len(files)} files of libsndfile are read as it reads them, 20 come back from it as they were written, {2 * len(special) + 20000:,} numbers in floating point are the nearest there are, and of 20,000 spoiled files {good:,} are still files")
