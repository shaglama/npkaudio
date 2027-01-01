#!/usr/bin/env python3
"""WP-AUD-27, 30 (AT-AUD-22, 23): what sound costs, and the sounds that the library makes itself.

- The earcons are the same numbers on every machine: soft, without a click at either end, and high and low where they should be.
- Reading a file and mixing 64 voices take a small part of the time that they sound, and silence isn't slower than loud music: nothing here works with floating point, so nothing is denormal."""

import hashlib
from pathlib import Path
import random
import struct
import tempfile

import suite
import numpy as np

import signals
import sndfile

program = suite.Program(Path(__file__).with_suffix(".npk"))

# --- Earcons
data, sounds = program.both(), []
while data:
    (n,) = struct.unpack("<q", data[:8])
    sounds.append(np.frombuffer(data, "<i4", n, 8).reshape(-1, 2) / 2 ** 30)
    data = data[8 + 4 * n:]
names = suite.enum("Earcon", "engine/earcons.npk")
assert len(sounds) == len(names) == 7
for name, x in zip(names, sounds):
    assert np.array_equal(x[:, 0], x[:, 1]) and 0.05 < np.abs(x).max() < 0.5, name
    assert abs(x[0, 0]) < 1e-3 and np.abs(x[-20:]).max() < 1e-3 and 0.05 <= len(x) / 48000 <= 1, name
    assert np.abs(np.diff(x[:, 0])).max() < 0.1, f"{name} clicks"


def pitch(x: np.ndarray) -> float:
    part = np.abs(np.fft.rfft(x[:, 0] * np.hanning(len(x)), 1 << 17))
    return float(part.argmax() * 48000 / (1 << 17))


want = dict(Done=(659, 988), Failed=(392, 262), Warning=(523, 523), Message=(880, 1319), Chosen=(1760,), Toggled=(2093,), Error=(196,))
second = dict(Done=110, Failed=140, Warning=160, Message=60)
for name, x in zip(names, sounds):
    at = 48 * second.get(name, 0)
    heard = [pitch(x[:at] if at else x)] + ([pitch(x[at:at + 9600])] if at else [])
    assert all(min(abs(h - w), abs(h - want[name][0])) < 12 for h, w in zip(heard, want[name])), (name, heard)
sums = hashlib.sha256(b"".join((x * 2 ** 30).astype("<i4").tobytes() for x in sounds)).hexdigest()
print(f"seven earcons: {sums[:16]}")
assert sums.startswith("f3649a4f7802c84e"), sums

# --- What things take, in microseconds for a second of sound. The limits leave room for machines that are slow or busy
x = signals.sound(random.Random(5), 48000 * 20, 2)
quiet = x * 1e-6
took = {}
for name, kind, container, most in ("WAV", "PcmS16", sndfile.WAV, 10_000), ("FLAC", "PcmS24", sndfile.FLAC, 20_000), ("Opus", "Opus", sndfile.OGG, 60_000):
    still = f"{name}, nearly silent"
    with tempfile.NamedTemporaryFile() as file, tempfile.NamedTemporaryFile() as soft:
        for what, sound in (file, x), (soft, quiet):
            what.write(sndfile.write(sound, 48000, kind, container))
            what.flush()
        # The fastest of three, in turns. More of them where others keep the machine busy meanwhile
        for turn in range(12):
            for what, path in (name, file.name), (still, soft.name):
                for part, t in zip((what, "an empty mix", "64 voices"), map(int, program.run(path).split())):
                    took[part] = min(took.get(part, 1e9), t / 1000)
            if turn > 1 and took[name] < most and took[still] < 1.5 * took[name] + 500:
                break
    assert took[name] < most and took[still] < 1.5 * took[name] + 500, (name, took)
assert took["64 voices"] < 100_000 and took["an empty mix"] < 10_000, took
print("WP-27 PASS: a second of sound in stereo takes, in microseconds:", ", ".join(f"{name} {t:,.0f}" for name, t in took.items()))
