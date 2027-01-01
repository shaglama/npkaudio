"""Sounds to encode, and streams of packets with settings that change all the time."""

import random

import suite            # says where numpy is
import numpy as np

from libopus import AUDIO, LOW_DELAY, VOIP, Encoder

AUTO = -1000


def sound(rng: random.Random, n: int, channels: int) -> np.ndarray:
    """Something like a voice, music, noise, clicks or nearly nothing"""
    t, x = np.arange(n) / 48000, np.zeros((n, channels))
    r = np.random.default_rng(rng.randrange(1 << 30))
    what = rng.choice(["voice", "music", "noise", "clicks", "both", "quiet"])
    if what in ("voice", "both"):
        pitch = np.clip(100 + 4 * np.cumsum(r.normal(size=n // 480 + 2)).repeat(480)[:n], 60, 400)
        turn = np.cumsum(2 * np.pi * pitch / 48000)
        x += (sum(np.sin(k * turn) / k for k in range(1, 30)) * np.clip(np.sin(6 * np.pi * t), 0, 1) * 0.2)[:, None] * r.uniform(.3, 1, channels)
    if what in ("music", "both"):
        for _ in range(8):
            f = 440 * 2 ** (r.integers(-24, 40) / 12)
            x += (np.sin(2 * np.pi * f * t + r.uniform(0, 6)) * np.exp(-3 * ((2 * t) % 1)))[:, None] * r.uniform(-.2, .2, channels)
    if what == "noise":
        x += 0.2 * r.normal(size=(n, channels))
    if what == "clicks":
        x[r.integers(0, n, n // 5000 + 1)] = 0.9
    if what == "quiet":
        x += 1e-4 * r.normal(size=(n, channels))
    return np.clip(x, -1, 1).astype(np.float32)


def packets(rng: random.Random, seconds: float, channels: int, steady: bool = False, dtx: bool = True, speech: bool = False) -> list[tuple[bytes, int, int]]:
    """Each packet, how many samples it has, and what the range coder proves. With `steady` the settings stay as they are; with `dtx` silence has nearly no bytes, and is made up by the decoder; `speech` is only that"""
    encoder = Encoder(channels, rng.choice([AUDIO, VOIP, LOW_DELAY]))
    encoder.set(complexity=rng.choice([0, 3, 5, 8, 10]))
    x, at, n, out = sound(rng, int(48000 * seconds), channels), 0, 960, []
    while True:
        if at == 0 or not steady and rng.random() < 0.12:
            encoder.set(bitrate=int(10 ** rng.uniform(3.8 if dtx else 4.4, 5.5)), bandwidth=rng.choice([1101, 1102, 1103] if speech else [AUTO, AUTO, 1101, 1102, 1103, 1104, 1105]), vbr=rng.randrange(2), fec=rng.randrange(2), loss=rng.choice([0, 10, 30]),
                        dtx=int(dtx and rng.random() < 0.5), force_channels=rng.choice([AUTO, *range(1, channels + 1)]), mode=1000 if speech else rng.choice([AUTO, AUTO, 1000, 1001, 1002]), no_phase_inversion=rng.randrange(2))
            n = rng.choice([480, 960, 960, 1920, 2880, 5760] if speech else [120, 240, 480, 960, 960, 1920, 2880, 5760])
        if at + n > len(x):
            return out
        out.append((encoder.encode(x[at:at + n]), n, encoder.proof()))
        at += n
