#!/usr/bin/env python3
"""WP-AUD-20, 30 (AT-AUD-16, AT-AUD-17 c): Opus in Ogg files, and with up to eight channels.

- Pages of any size, packets that go over several of them, a beginning that isn't 0 and an end that is cut: every sample is where libopus and libsndfile have it. Files of libsndfile, too.
- Going anywhere gives the sample that was asked for, and sounds like the whole from there on.
- Three to eight channels are what libopus makes of them, and become two with the weights of RFC 7845.
- Files behind each other, and streams beside each other; comments; the gain of the head.
- What is missing in the middle takes as long as it would have taken, and what follows is right again. Files that somebody has damaged end.
"""

from pathlib import Path
import random
import struct

import suite
import numpy as np

from libopus import Decoder, Surround
import oggwriter
import signals
import sndfile

program = suite.Program(Path(__file__).with_suffix(".npk"))
STATUS = suite.enum("AudioStatus", "contracts/audio_types.npk")
ALL, GO, TWO, COMMENT = range(4)
NEAR = 2e-6             # of full scale


def ask(cases: list[tuple], both: bool = False) -> list[tuple]:
    """Of each: status, channels, how many samples the file has, where it is, and samples (moments, channels)"""
    return [(STATUS[s], channels, frames, tell, np.frombuffer(data, "<i4").reshape(-1, 2 if case[0] == TWO else max(channels, 1)) / 2 ** 30)
            for case, (s, channels, frames, tell, data) in zip(cases, program.batch([], cases, both=both))]


def made(seed: int, seconds: float = 3, steady: bool = False, cropped: bool = True) -> tuple[bytes, np.ndarray, list[bytes], int]:
    """A file, the samples that it has, its pages, and how many samples were before the first one"""
    rng = random.Random(seed)
    channels = rng.choice([1, 2])
    parts = signals.packets(rng, seconds, channels, steady, dtx=False)
    decoder = Decoder(channels)
    x = np.concatenate([decoder.decode(p) for p, _, _ in parts])[:, :channels]
    delay, start, short = rng.choice([0, 312, 3840]), rng.choice([0, 0, rng.randrange(1, 1 << 40)]) if cropped else 0, rng.choice([0, 0, rng.randrange(parts[-1][1])])
    pages = oggwriter.pages(rng, oggwriter.head(channels, delay), oggwriter.tags(title="x" * rng.choice([1, 300, 70000])), [p[:2] for p in parts], start, short)
    # On one page it can't be known whether it begins later or ends earlier
    if sum(struct.unpack_from("<q", p, 6)[0] > 0 for p in pages) < 2:
        return made(seed + 5000, seconds, steady, cropped)
    return b"".join(pages), x[delay:len(x) - short], pages, delay


def whole(seed: int) -> tuple[int, float]:
    file, want, pages, _ = made(seed)
    [(status, channels, frames, tell, got)] = ask([(ALL, file)], both=seed % 8 == 0)
    assert (status, channels, frames, tell, len(got)) == ("Ok", want.shape[1], len(want), len(want), len(want)), (seed, status, channels, frames, tell, got.shape, want.shape)
    off = np.abs(got - want).max(initial=0)
    return len(want), off


found = suite.spread(whole, range(suite.count(300)))
# Where speech follows music and nothing prepared it, every decoder makes up 5 ms of it
guessed = [o for _, o in found if o > NEAR]
assert len(guessed) <= max(2, len(found) * 0.04) and max(guessed, default=0) < 0.5, guessed
print(f"{len(found)} files, {sum(n for n, _ in found) / 48000:.0f} s of sound: every sample is where it belongs, {np.median([o for _, o in found]):.1e} off; {len(guessed)} have something in them that was made up")


def other(seed: int) -> float:
    """libsndfile reads the file of this writer, and this library what libsndfile writes"""
    # In a file that is a part of a longer one it doesn't skip the beginning, as RFC 7845 says and libopusfile does
    file, want, pages, _ = made(1000 + seed, cropped=False)
    theirs, rate = sndfile.read(file, ".opus")
    assert rate == 48000 and len(theirs) == len(want) and (np.abs(theirs - want).max(axis=1) > 1e-4).mean() < 0.01, (seed, len(theirs), len(want))
    rng = random.Random(seed)
    channels = rng.choice([1, 2, 3, 4, 5, 6, 8])
    x = signals.sound(rng, 48000 * 2 + rng.randrange(1000), channels)
    file = sndfile.write(x, 48000, "Opus", sndfile.OGG)
    [(status, n, frames, _, got)] = ask([(ALL, file)])
    theirs, _ = sndfile.read(file, ".opus")
    # It puts the channels into the order of WAV files
    order = {3: [0, 2, 1], 5: [0, 2, 1, 3, 4], 6: [0, 2, 1, 4, 5, 3], 8: [0, 2, 1, 6, 7, 4, 5, 3]}.get(channels, list(range(channels)))
    assert (status, n, frames) == ("Ok", channels, len(x)) and theirs.shape == got.shape, (seed, status, n, frames, got.shape, theirs.shape, x.shape)
    return min(np.abs(got - theirs[:, k]).max() for k in (order, list(range(channels))))


found = suite.spread(other, range(suite.count(60)))
assert max(found) < 1e-3, sorted(found)[-5:]
print(f"{len(found)} files of libsndfile, with 1 to 8 channels: {np.median(found):.1e} off")


def going(seed: int) -> tuple[int, float, float]:
    """How far the first 10 ms are from the whole file's, next to how loud it is there: in the middle, and at most"""
    file, want, _, _ = made(2000 + seed, 4, steady=True)
    rng = random.Random(seed)
    n = len(want)
    places = [0, 1, n - 1, n, n + 1000, *(rng.randrange(n) for _ in range(12))]
    off = []
    for a, b, (_, _, _, tell, got) in zip(places, places[::-1], ask([(GO, a, 480, b, file) for a, b in zip(places, places[::-1])])):
        for place in a, b:
            part, got = got[:480 if place <= n - 480 else max(n - place, 0)], got[480 if place <= n - 480 else max(n - place, 0):]
            assert len(part) == max(0, min(480, n - place)), (seed, place, len(part))
            if len(part):
                off.append(np.abs(part - want[place:place + 480]).max() / (np.abs(want[max(0, place - 4800):place + 480]).max() + 1e-4))
        assert tell == min(a, n) and len(got) == 0, (seed, a, tell, len(got))
    return len(places), float(np.median(off)), float(max(off))


found = suite.spread(going, range(suite.count(60)))
off = sorted(f[2] for f in found)
assert np.median([f[1] for f in found]) < 1e-5 and off[int(len(off) * 0.8)] < 0.2 and off[-1] < 0.5, off[-8:]
print(f"{2 * sum(f[0] for f in found)} times somewhere else: the sample that was asked for, and half of the time the sound is {np.median([f[1] for f in found]):.0e} from the whole file's, at most {off[-1]:.0%} of its loudness")

# RFC 7845, section 5.1.1.5: how much of each channel the left one of two gets
WEIGHTS = {3: [0.585786, 0.414214, 0], 4: [0.422650, 0, 0.366025, 0.211325], 5: [0.650802, 0.460186, 0, 0.563611, 0.325401], 6: [0.529067, 0.374107, 0, 0.458186, 0.264534, 0.374107],
           7: [0.455310, 0.321953, 0, 0.394310, 0.227655, 0.278819, 0.321953], 8: [0.388631, 0.274804, 0, 0.336565, 0.194316, 0.336565, 0.194316, 0.274804]}
MIRROR = {3: [2, 1, 0], 4: [1, 0, 3, 2], 5: [2, 1, 0, 4, 3], 6: [2, 1, 0, 4, 3, 5], 7: [2, 1, 0, 4, 3, 5, 6], 8: [2, 1, 0, 4, 3, 6, 5, 7]}


def surround(seed: int) -> float:
    rng = random.Random(seed)
    channels = seed % 8 + 1
    it = Surround(channels, rng.choice([1, 1, 255]) if channels > 2 else 1)
    it.set(bitrate=rng.choice([64000, 128000, 256000, 510000]), complexity=rng.randrange(11))
    n, gain = rng.choice([480, 960, 960, 1920]), rng.choice([0, 0, -1536, 700])
    x = signals.sound(rng, n * 50, channels) * 0.5
    parts = [it.encode(x[i:i + n]) for i in range(0, len(x), n)]
    want = np.concatenate([it.decode(p) for p in parts])[312:] * 10 ** (gain / 256 / 20)
    family = 255 if it.streams == channels and channels > 2 else 1
    file = b"".join(oggwriter.pages(rng, oggwriter.head(channels, 312, gain, family, it.streams, it.pairs, it.mapping), oggwriter.tags(), [(p, n) for p in parts]))
    [(status, count, _, _, got), (*_, two)] = ask([(ALL, file), (TWO, file)], both=seed % 6 == 0)
    assert (status, count, got.shape) == ("Ok", channels, want.shape) and len(two) == len(got), (seed, status, count, got.shape, want.shape)
    off = np.abs(got - want).max()
    if family == 1 and channels > 2:
        w = np.array(WEIGHTS[channels])
        assert np.abs(two - np.stack([got @ w, got @ w[MIRROR[channels]]], -1)).max() < 4e-6 * channels, (seed, channels)
    elif channels < 3:
        assert (two == got).all() if channels == 2 else (two[:, 0] == got[:, 0]).all() and (two[:, 1] == got[:, 0]).all()
    return off


found = suite.spread(surround, range(suite.count(64)))
assert np.median(found) < NEAR and max(found) < 1e-4, sorted(found)[-8:]
print(f"{len(found)} files with 1 to 8 channels are {np.median(found):.1e} from libopus, and become two with the weights of RFC 7845")

# One behind the other, and beside a stream of something else; comments; what isn't one
rng = random.Random(8)
parts = [made(seed, steady=True) for seed in (3001, 3002, 3003, 3004, 3005, 3006)]
mono = [p for p in parts if p[1].shape[1] == 1][:2]
mono = (mono * 2)[:2]
[(status, channels, frames, _, got)] = ask([(ALL, mono[0][0] + mono[1][0])], both=True)
want = np.concatenate([mono[0][1], mono[1][1]])
assert (status, channels, frames, got.shape) == ("Ok", 1, len(want), want.shape) and np.median(np.abs(got - want)) < NEAR and np.abs(got - want).max() < 0.1
place = len(mono[0][1]) + 5000
[(*_, tell, got)] = ask([(GO, place, 4800, 100, mono[0][0] + mono[1][0])])
assert tell == place and np.abs(got[:4800] - want[place:place + 4800]).max() < 0.05 and np.abs(got[4800:] - want[100:4900]).max() < 0.05
file, want, pages, _ = parts[0]
strange = [oggwriter.page(77, 0, 0, 2, [30], b"\x01vorbis" + bytes(23))] + [oggwriter.page(77, k, 1000 * k, 0, [200], bytes(200)) for k in range(1, 30)]
mixed = [strange[0], pages[0], *(p for k in range(max(len(pages), 30) - 1) for p in (strange[1 + k:2 + k] + pages[1 + k:2 + k]))]
[(status, _, frames, _, got), (alone, *_)] = ask([(ALL, b"".join(mixed)), (ALL, b"".join(strange))], both=True)
assert status == "Ok" and frames == len(want) and (got == ask([(ALL, file)])[0][4]).all() and alone == "NotThis"
comments = {"TITLE": "Ein Lied", "Artist": "jemand", "R128_TRACK_GAIN": "-573", "EMPTY": ""}
file = b"".join(oggwriter.pages(rng, oggwriter.head(1), oggwriter.tags(**comments), [(b"\xf8\xff\xfe", 960)] * 3))
for name, value in {"title": "Ein Lied", "ARTIST": "jemand", "r128_track_gain": "-573", "Empty": "", "TIT": None, "Album": None}.items():
    [(status, at, _, _, data)] = program.batch([], [(COMMENT, len(name), name.encode() + file)])
    assert STATUS[status] == "Ok" and (data.decode() == value if value is not None else at == -1), (name, at, data)
heads = {"Unsupported": [oggwriter.head(2)[:8] + b"\x10" + oggwriter.head(2)[9:], oggwriter.head(4, family=2, streams=4, mapping=bytes(range(4))), oggwriter.head(9, family=255, streams=9, mapping=bytes(range(9)))],
         "Damaged": [oggwriter.head(0), oggwriter.head(3), oggwriter.head(2, family=1, streams=0, mapping=b"\0\0"), oggwriter.head(2, family=1, streams=1, pairs=2, mapping=b"\0\1"), oggwriter.head(2, family=1, streams=1, pairs=1, mapping=b"\0\2"), oggwriter.head(6, family=1, streams=4, pairs=2)]}
for status, them in heads.items():
    for h in them:
        [(got, *_)] = ask([(ALL, b"".join(oggwriter.pages(rng, h, oggwriter.tags(), [(b"\xf8\xff\xfe", 960)] * 3)))])
        assert got == status, (h, got, status)
print("files behind each other, streams beside each other, comments and bad heads are as they should be")


def holes(seed: int) -> int:
    """Without some of its pages a file is as long as before, and right again a moment later"""
    rng = random.Random(seed)
    file, want, pages, _ = made(4000 + seed, 4, steady=True)
    first = next(k for k, p in enumerate(pages) if struct.unpack_from("<q", p, 6)[0] > 0)
    if len(pages) - first < 6:
        return 0
    gone = sorted(rng.sample(range(first + 1, len(pages) - 1), min(rng.choice([1, 1, 2, 3]), (len(pages) - first) // 3)))
    times = [struct.unpack_from("<q", p, 6)[0] for p in pages]
    start = times[-1] - len(want)
    kept = list(pages)
    for k in gone:
        kept[k] = b"" if rng.random() < .5 else kept[k][:40] + bytes([kept[k][40] ^ 1]) + kept[k][41:] if len(kept[k]) > 41 else b""
    [(status, _, n, _, got)] = ask([(ALL, b"".join(kept))], both=seed % 8 == 0)
    assert status == "Ok" and n == len(want) and got.shape == want.shape, (seed, status, n, got.shape, want.shape)
    off = np.abs(got - want).max(axis=1)
    bad = np.zeros(len(want), bool)
    for k in gone:
        # until the next page that says what time it is, and half a second
        before = max([t for t in times[:k] if t >= 0], default=0) - start
        after = next(t for t in times[k + 1:] if t >= 0) - start
        bad[max(0, before - 6000):after + 24000] = True
    loud = np.abs(want).max() + 1e-4
    assert (off[~bad] < 0.1 * loud + 1e-5).all(), (seed, gone, off[~bad].max(), loud)
    return len(gone)


found = suite.spread(holes, range(suite.count(80)))
print(f"{sum(found)} pages missing or damaged in {sum(f > 0 for f in found)} files: as long as before, and right again afterwards")


def spoiled(seed: int) -> int:
    rng = random.Random(seed)
    cases = []
    for k in range(40):
        file = bytearray(made(rng.randrange(6000, 6040), 0.5)[0])
        how = rng.randrange(4)
        for _ in range(rng.choice([1, 2, 10, 100])):
            at = rng.randrange(len(file))
            if how == 0:
                file[at] ^= 1 << rng.randrange(8)
            elif how == 1:
                file[at:at + 1] = bytes(rng.randrange(20))
            elif how == 2:
                del file[at:at + rng.randrange(1, 200)]
            else:
                file[at:at + 8] = rng.randbytes(8)
            if len(file) < 40:
                break
        if rng.random() < .5:
            # with checksums that are right, so that what is in the pages gets to the decoder
            at = 0
            while (at := bytes(file).find(b"OggS", at)) >= 0 and at + 27 < len(file):
                n = file[at + 26]
                size = 27 + n + sum(file[at + 27:at + 27 + n])
                if at + size <= len(file):
                    file[at + 22:at + 26] = bytes(4)
                    v = 0
                    for byte in file[at:at + size]:
                        v = (v << 8 & 0xFFFFFFFF) ^ oggwriter.TABLE[v >> 24 ^ byte]
                    file[at + 22:at + 26] = struct.pack("<I", v)
                at += 4
        if rng.random() < .2:
            file = file[:rng.randrange(len(file) + 1)]
        cases.append((ALL, bytes(file)) if rng.random() < .7 else (GO, rng.randrange(-5, 60000), 2000, rng.randrange(30000), bytes(file)))
    answers = ask(cases, both=seed % 10 == 0)
    return sum(status == "Ok" and len(x) > 0 for status, *_, x in answers)


found = suite.spread(spoiled, range(suite.count(100)))
print(f"WP-20 PASS: {40 * len(found)} damaged files end, {sum(found)} of them with some sound")
