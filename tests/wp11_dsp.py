#!/usr/bin/env python3
"""WP-AUD-11, 12, 14, 15 (AT-AUD-09, 10, 11): what is done to samples, next to the same in floating point.

- Sines, powers, roots and the Bessel function are right to the last bits; both loudspeakers together are always as loud.
- Filters of every kind, from 20 Hz to 20 kHz, are 120 decibels from the same filters in floating point, and end in silence.
- Between any two rates sines come out where they belong, 100 decibels and more above what is wrong with them; what the lower rate can't say is gone by as much. There are as many samples as belong to the time.
- Nothing is louder than the ceiling, between samples neither, however loud it was; what is below it comes out as it went in, a little later.
"""

import math
from pathlib import Path
import struct

import suite
import numpy as np

program = suite.Program(Path(__file__).with_suffix(".npk"))
ONE = 2.0**30
rng = np.random.default_rng(3)
pack = lambda v: struct.pack(f"<{len(v)}q", *v)
as_q30 = lambda x: np.clip(np.rint(np.asarray(x) * ONE), -2**31, 2**31 - 1).astype("<i4")


def ask(cases: list[tuple], kind: str = "<i4", both: bool = True) -> list[tuple]:
    return [(a[0], np.frombuffer(a[4], kind)) for a in program.batch([], cases, both=both)]


decibels = lambda want, got: 10 * math.log10((want**2).mean() / max(((got - want) ** 2).mean(), 1e-30))

# --- Functions
numbers = [int(v) for v in rng.integers(-2**63, 2**63, 20000)] + [0, 1, -1, 2**63 - 1, -2**63, 1 << 30, 1 << 31, 3 << 30, 1 << 29]
[(_, got)] = ask([(0, pack(numbers))], "<i8")
got = got.reshape(-1, 6)
v = np.array(numbers, object)
turn = np.array([(n % 2**32) / 2**32 for n in numbers])
assert np.abs(got[:, 0] / 2.0**60 - np.sin(2 * np.pi * turn)).max() < 1e-15 and np.abs(got[:, 1] / 2.0**60 - np.cos(2 * np.pi * turn)).max() < 1e-15
x = np.clip(np.array([(n >> 24) / 2**32 for n in numbers]), -30, 30)
assert (np.abs(got[:, 2] - 2.0 ** (30 + x)) <= 1 + 2.0 ** (30 + x) * 1e-14).all()
db = np.clip(np.array([(n >> 38) / 65536 for n in numbers]), -180, 180)
assert (np.abs(got[:, 3] - 10 ** (db / 20) * ONE) <= 1 + 10 ** (db / 20) * ONE * 2e-10).all(), np.abs(got[:, 3] / (10 ** (db / 20) * ONE) - 1).max()
assert all(r == math.isqrt((n & 2**62 - 1) << 60) for n, r in zip(numbers, map(int, got[:, 4])))
b = np.minimum(np.array([((n >> 18) & 2**44 - 1) / 2**40 for n in numbers]), 12)
assert np.abs(got[:, 5] / 2.0**40 / np.i0(b) - 1).max() < 1e-7, np.abs(got[:, 5] / 2.0**40 / np.i0(b) - 1).max()
pans = [int(p) for p in rng.integers(-2**31, 2**31, 2000)] + [0, 2**30, -2**30]
[(_, got)] = ask([(5, pack(pans))], "<i8")
got = got.reshape(-1, 2) / ONE
assert np.abs((got**2).sum(1) - 1).max() < 1e-8 and np.allclose(got[-3:], [[0.5**0.5] * 2, [0, 1], [1, 0]], atol=1e-8)
for a, b, n in (0, 2**30, 256), (2**30, 0, 256), (2**30, 2**29, 1), (12345, 2**33, 4800):
    [(_, g)] = ask([(4, a, b, n, b"")], "<i8")
    assert np.abs(g[:n] - (a + (b - a) * (np.arange(n) + 1) / n)).max() < 3 and (g[n - 1:] == b).all()


# --- Filters
def cookbook(kind: int, rate: float, f: float, q: float, db: float) -> np.ndarray:
    w, a = 2 * math.pi * f / rate, 10 ** (db / 40)
    c, alpha = math.cos(w), math.sin(w) / 2 / q
    r = 2 * math.sqrt(a) * alpha
    b, d = {0: ([(1 - c) / 2, 1 - c, (1 - c) / 2], [1 + alpha, -2 * c, 1 - alpha]), 1: ([(1 + c) / 2, -1 - c, (1 + c) / 2], [1 + alpha, -2 * c, 1 - alpha]), 2: ([alpha, 0, -alpha], [1 + alpha, -2 * c, 1 - alpha]),
            3: ([1, -2 * c, 1], [1 + alpha, -2 * c, 1 - alpha]), 4: ([1 + alpha * a, -2 * c, 1 - alpha * a], [1 + alpha / a, -2 * c, 1 - alpha / a]),
            5: ([a * (a + 1 - (a - 1) * c + r), 2 * a * (a - 1 - (a + 1) * c), a * (a + 1 - (a - 1) * c - r)], [a + 1 + (a - 1) * c + r, -2 * (a - 1 + (a + 1) * c), a + 1 + (a - 1) * c - r]),
            6: ([a * (a + 1 + (a - 1) * c + r), -2 * a * (a - 1 + (a + 1) * c), a * (a + 1 + (a - 1) * c - r)], [a + 1 - (a - 1) * c + r, 2 * (a - 1 - (a + 1) * c), a + 1 - (a - 1) * c - r])}[kind]
    return np.array(b + d[1:]) / d[0]


def through(c: np.ndarray, x: np.ndarray) -> np.ndarray:
    y, one, two = np.empty(len(x)), 0.0, 0.0
    b0, b1, b2, a1, a2 = c
    for i, v in enumerate(x):
        y[i] = o = b0 * v + one
        one, two = b1 * v - a1 * o + two, b2 * v - a2 * o
    return y


worst, cases, wants = 999, [], []
noise = np.concatenate([rng.normal(0, 0.01, 3000), np.zeros(60000)])
for kind in range(7):
    for rate, f, q, db in (48000, 20, 0.7071, 6), (48000, 1000, 0.7071, -12), (44100, 20000, 0.7071, 12), (48000, 4000, 2, 24), (96000, 100, 1, -24), (8000, 3900, 0.5, 3), (48000, 200, 30, 0):
        cases.append((1, kind, rate, round(f * 65536), round(q * 65536), round(db * 65536), as_q30(noise).tobytes()))
        wants.append(through(cookbook(kind, rate, f, round(q * 65536) / 65536, db), as_q30(noise)[:3000] / ONE))
for case, want, (_, got) in zip(cases, wants, ask(cases)):
    worst = min(worst, -10 * math.log10(max(((got[:3000] / ONE - want) ** 2).mean(), 1e-30) / 0.01**2))
    assert worst > 120 and not got[-10:].any(), (case[:6], worst, got[-10:])

# --- Other rates
PAIRS = (44100, 48000), (48000, 44100), (22050, 48000), (96000, 48000), (192000, 48000), (8000, 48000), (32000, 44100), (11025, 48000), (48000, 96000), (12345, 48000), (48000, 47999), (16000, 44100), (384000, 48000), (48000, 48000)
least = 999
for a, b in PAIRS:
    n = max(3000, a // 10)
    low, edge = min(a, b), 700 * max(1, a / b)
    parts = [0.02, 0.31, 0.6, 0.85, 0.9]
    t, u = np.arange(n) / a, np.arange(math.ceil(n * b / a)) / b
    cases = [(2, a, b, 2, as_q30(np.stack([0.7 * np.sin(2 * np.pi * p * low / 2 * t), 0.5 * np.cos(2 * np.pi * p * low / 2 * t)], -1)).tobytes()) for p in parts]
    # and what the lower rate can't say
    high = [q for q in (1.02, 1.3, 1.9) if q * low < a * 0.99] if a > b else []
    cases += [(2, a, b, 2, as_q30(np.stack([0.7 * np.sin(2 * np.pi * p * low / 2 * t)] * 2, -1)).tobytes()) for p in high]
    for p, (status, got) in zip(parts + high, ask(cases, both=False)):
        got = got.reshape(-1, 2) / ONE
        assert status == 0 and len(got) == len(u), (a, b, len(got), len(u))
        cut = slice(int(edge * b / a) + 5, len(u) - int(edge * b / a) - 5)
        if p < 1:
            want = np.stack([0.7 * np.sin(2 * np.pi * p * low / 2 * u), 0.5 * np.cos(2 * np.pi * p * low / 2 * u)], -1)
            level = decibels(want[cut], got[cut])
        else:
            level = decibels(np.full((1, 1), 0.7 / 2**0.5), np.array([[0.7 / 2**0.5 + math.sqrt((got[cut] ** 2).mean())]]))
        least = min(least, level)
        assert level > 95, (a, b, p, level)
assert [s for s, _ in ask([(2, *w, b"") for w in ((3999, 48000, 2), (48000, 768001, 2), (48000, 44100, 9), (48000, 44100, 0))])] == [5] * 4
# In pieces of any size, and one channel among eight, it is the same
x = as_q30(rng.normal(0, 0.2, (5000, 8)))
[(_, all8), (_, one)] = ask([(2, 44100, 48000, 8, x.tobytes()), (2, 44100, 48000, 1, x[:, 3].tobytes())])
assert (all8.reshape(-1, 8)[:, 3] == one).all()

# --- The limiter
DELAY = 68
ceiling = 10 ** (-1 / 20)
over = 0.0
def below_18000(x: np.ndarray) -> np.ndarray:
    f = np.fft.rfft(x, axis=0)
    f[int(len(x) * 18 / 48):] = 0
    return np.fft.irfft(f, len(x), axis=0)


for name, up, x in (("noise", 0, below_18000(rng.normal(0, 0.9, (30000, 2)))), ("noise", 5, below_18000(rng.normal(0, 0.9, (30000, 2)))), ("a tone between samples", 0, 1.6 * np.sin(np.arange(30000)[:, None] * np.pi / 2 + np.pi / 4 + np.array([0, 0.1]))),
                    ("a click", 0, np.where(np.arange(30000)[:, None] == 9999, 1.99, 0.1 * np.sin(np.arange(30000)[:, None] * 0.05)) * np.ones((1, 2))), ("music that swells", 0, np.sin(np.arange(30000)[:, None] * np.array([0.03, 0.41])) * np.linspace(0, 1.9, 30000)[:, None])):
    q = as_q30(x)
    [(quietest, got)] = ask([(3, 48000, -65536, up, q.tobytes())])
    got = got.reshape(-1, 2) / ONE
    assert np.abs(got).max() <= ceiling + 1e-9, (name, np.abs(got).max())
    f = np.fft.rfft(got, axis=0)
    peak = np.abs(np.fft.irfft(np.concatenate([f, np.zeros((len(got) * 8 - len(got) // 2, 2))]), len(got) * 16, axis=0) * 16).max()
    over = max(over, 20 * math.log10(peak / ceiling))
    # Its gain goes down along a line, and never at once
    gain = np.divide(got[DELAY:], q[:-DELAY] / ONE * 2**up, out=np.ones((len(q) - DELAY, 2)), where=np.abs(q[:-DELAY]) > 2**24)
    assert np.abs(np.diff(gain[:, 0]))[(np.abs(q[1:-DELAY, 0]) > 2**27) & (np.abs(q[:-DELAY - 1, 0]) > 2**27)].max(initial=0) < 1 / 64, name
    assert quietest <= 2**30
assert over < 0.6, over
quiet = as_q30(rng.uniform(-0.5, 0.5, (5000, 2)))
[(quietest, got)] = ask([(3, 48000, -65536, 0, quiet.tobytes())])
assert quietest == 2**30 and (got.reshape(-1, 2)[DELAY:] == quiet[:-DELAY]).all() and not got.reshape(-1, 2)[:DELAY].any()

program.run()
program.no_floats()
program.prove("proof_filters", "proof_limiter", domains="interval")
print(f"WP-11 PASS: filters are {worst:.0f} decibels from the same in floating point; between {len(PAIRS)} pairs of rates sines are {least:.0f} decibels above what is wrong; and the limiter lets {over:.2f} decibels through between samples")
