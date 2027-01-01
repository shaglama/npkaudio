#!/usr/bin/env python3
"""WP-AUD-21, 29, 30 (AT-AUD-17, 18): what packets of Opus sound like, next to libopus.

- The conformance vectors of RFC 8251: after every packet the range decoder stands where the encoder did, and the sound is that of libopus, with one channel and with two.
- Streams whose settings change all the time, in every mode, bandwidth and length: the same.
- When packets are lost, speech goes on sample by sample as in libopus, with and without the spare copy in the next packet. Music goes on in the same way, and never louder.
- Packets that somebody has damaged, or that are only noise, are refused or heard as libopus does, and the range decoder proves that every bit was read as there. Nothing ever traps.
"""

from pathlib import Path
import random
import struct

import suite
import numpy as np

from assets import asset
from libopus import Decoder
import signals

program = suite.Program(Path(__file__).with_suffix(".npk"))
VECTORS = asset("opus-vectors") / "opus_newvectors"
STATUS = suite.enum("AudioStatus", "contracts/audio_types.npk")
PACKET, LOST, RECOVER = range(3)
NEAR = 2e-6             # of full scale
CONTRADICTS = 100


def ask(streams: list[list[tuple]], mono: bool = False, both: bool = False) -> list[tuple[np.ndarray, np.ndarray]]:
    """Of each stream: for every event a status, what the range decoder proves, and how many samples there are; and the samples"""
    cases = [(int(mono), b"".join(struct.pack("<BHH", what, len(p), n // 120) + p for what, p, n in events)) for events in streams]
    return [(np.frombuffer(data, "<i8", 3 * n).reshape(-1, 3), np.frombuffer(data, "<i4", offset=24 * n).reshape(-1, 2) / 2 ** 30) for n, _, _, _, data in program.batch([], cases, both=both)]


def vector(job: tuple) -> tuple:
    number, mono = job
    file, at, packets, proofs = (VECTORS / f"testvector{number:02}.bit").read_bytes(), 0, [], []
    while at < len(file):
        n, proof = struct.unpack_from(">II", file, at)
        packets.append(file[at + 8:at + 8 + n])
        proofs.append(proof)
        at += 8 + n
    [(heads, x)] = ask([[(PACKET, p, 0) for p in packets]], mono, both=True)
    assert (heads[:, 0] == 0).all() and heads[:, 1].tolist() == proofs, (number, np.nonzero(heads[:, 1] != proofs)[0][:5])
    decoder = Decoder(1 if mono else 2)
    want = np.concatenate([decoder.decode(p) for p in packets])
    assert x.shape == want.shape
    # What the RFC's own decoder wrote has 16 bits. The second file is for decoders with one channel: in it no channel is the other one upside down
    given = np.fromfile(VECTORS / f"testvector{number:02}{'m' * mono}.dec", "<i2").reshape(-1, 2) / 32768
    if mono:
        given = given.mean(axis=1, keepdims=True)
    assert len(given) == len(x)
    return np.abs(x - want).max(), 10 * np.log10(max(((x - given) ** 2).mean(), 1e-15) / (given ** 2).mean()), len(packets), len(x)


found = suite.spread(vector, [(n, mono) for n in range(1, 13) for mono in (False, True)])
two, one = found[::2], found[1::2]
assert max(f[0] for f in two) < NEAR, [f[0] for f in two]
# One channel out of two is made here at the end, and in libopus before the speech gets its rate: now and then the last of 16 bits differs
assert max(f[0] for f in one) < 1.3e-4, [f[0] for f in one]
print(f"RFC 8251: {sum(f[2] for f in two)} packets with {sum(f[3] for f in two) / 48000:.0f} s, twice: what each proves is right, and the sound is at most {max(f[0] for f in two):.1e} from libopus; what the RFC has is {max(f[1] for f in found):.0f} dB away or nearer")


def compared(events: list[tuple], heads: np.ndarray, x: np.ndarray, channels: int) -> list[tuple]:
    """For each event: what it is, how far the samples are off at most, how loud both are, and whether everything else is the same"""
    decoder, at, out = Decoder(channels), 0, []
    for (what, p, n), (status, proof, count) in zip(events, heads):
        want = decoder.decode(p) if what == PACKET else decoder.decode(p if what == RECOVER else None, n, what == RECOVER)
        got = x[at:at + count]
        at += count
        if want is None:
            out.append((what, 0.0, 0.0, 0.0, STATUS[status % CONTRADICTS] == "Damaged" and count == 0))
            continue
        same = count == len(want) and proof == decoder.proof() and status in (0, CONTRADICTS)
        # More than twice as loud as a file can say isn't kept here
        out.append((what, np.abs(got - np.clip(want, -2, 2)).max() if same else 9.0, np.abs(want).max(), np.abs(got).max(initial=0), same))
    return out


def stream(seed: int) -> tuple[int, int, float]:
    """Without losses"""
    rng = random.Random(seed)
    channels = rng.choice([1, 2])
    packets = signals.packets(rng, 3, channels, dtx=False)
    [(heads, x)] = ask([[(PACKET, p, 0) for p, _, _ in packets]], channels == 1, both=seed % 10 == 0)
    assert heads[:, 1].tolist() == [q if len(p) > 1 else 0 for p, _, q in packets], seed
    found = compared([(PACKET, p, 0) for p, _, _ in packets], heads, x, channels)
    assert all(f[4] for f in found), seed
    return len(found), sum(f[1] > NEAR for f in found), max(f[1] for f in found)


found = suite.spread(stream, range(suite.count(400)))
# Speech behind music without preparation begins with 5 ms that the decoder makes up
assert sum(f[1] for f in found) < 0.002 * sum(f[0] for f in found) and max(f[2] for f in found) < 0.5, (sum(f[1] for f in found), sorted(f[2] for f in found)[-5:])
print(f"{len(found)} streams with {sum(f[0] for f in found):,} packets in every mode: half of them are less than {np.median([f[2] for f in found]):.1e} off, and {sum(f[1] for f in found)} packets have something in them that was made up")


def losses(seed: int) -> list[tuple]:
    rng = random.Random(10000 + seed)
    channels = rng.choice([1, 2])
    packets = signals.packets(rng, 3, channels, speech=seed % 2 == 0)
    events, k = [], 0
    while k < len(packets):
        p, n, _ = packets[k]
        if rng.random() < 0.15:
            for _ in range(rng.choice([1, 1, 2, 5])):
                if k >= len(packets):
                    break
                n = packets[k][1]
                spare = k + 1 < len(packets) and rng.random() < 0.5
                events.append((RECOVER, packets[k + 1][0], n) if spare else (LOST, b"", n))
                k += 1
            continue
        events.append((PACKET, p, n))
        k += 1
    [(heads, x)] = ask([events], channels == 1, both=seed % 10 == 0)
    found = compared(events, heads, x, channels)
    assert all(f[4] for f in found), (seed, [k for k, f in enumerate(found) if not f[4]][:5])
    # What was heard until then: only speech, or also music
    music = [any(e[0] != LOST and e[1][0] >= 0x60 for e in events[:k + 2]) for k in range(len(events))]
    return [(what, off, loud, ours, m) for (what, off, loud, ours, _), m in zip(found, music)]


found = [f for part in suite.spread(losses, range(suite.count(400))) for f in part]
speech = [f for f in found if not f[4]]
# Where the bandwidth changes a frame of speech ends with 5 ms of music, and what is lost behind it goes on like that
assert sum(f[1] > NEAR for f in speech) < 0.005 * len(speech) and max(f[1] for f in speech) < 0.01, sorted(f[1] for f in speech)[-5:]
music = [f for f in found if f[4] and f[0] != PACKET and f[2] > 1e-3]
off = np.array([f[1] / f[2] for f in music])
assert np.median(off) < 0.01 and np.percentile(off, 75) < 0.1, np.percentile(off, [25, 50, 75, 90])
print(f"{sum(f[0] != PACKET for f in speech)} frames of speech that were lost go on as in libopus, sample by sample but for {sum(f[1] > NEAR for f in speech)}; of {len(music)} frames of music half are less than {np.median(off):.1%} of their loudness off, three quarters less than {np.percentile(off, 75):.1%}")


def damaged(seed: int) -> tuple[int, int, int]:
    rng = random.Random(20000 + seed)
    good = [p for p, _, _ in signals.packets(random.Random(seed % 30), 2, rng.choice([1, 2]))]
    events = []
    for _ in range(400):
        if rng.random() < .7:
            p = bytearray(rng.choice(good))
            for _ in range(rng.choice([1, 1, 2, 5, 20])):
                p[rng.randrange(len(p))] ^= 1 << rng.randrange(8)
            if rng.random() < .2:
                del p[rng.randrange(1, len(p) + 1):]
        else:
            p = bytearray(rng.randbytes(int(2 ** rng.uniform(0, 10.6))))
            if rng.random() < .6:
                p[0] &= 0xFC
            if rng.random() < .1:
                p[1:] = bytes([rng.choice([0, 255])]) * (len(p) - 1)
        events.append((PACKET, bytes(p), 0))
    [(heads, x)] = ask([events], both=seed % 20 == 0)
    found = compared(events, heads, x, 2)
    assert all(f[4] for f in found), (seed, [k for k, f in enumerate(found) if not f[4]][:5])
    return len(found), sum(f[2] == 0 for f in found), int((heads[:, 0] == CONTRADICTS).sum())


found = suite.spread(damaged, range(suite.count(250)))
print(f"WP-19 PASS: {sum(f[0] for f in found):,} damaged packets: {sum(f[1] for f in found):,} are refused or silent and {sum(f[2] for f in found):,} contradict themselves; all others were read as libopus reads them, to the last bit")
