#!/usr/bin/env python3
"""WP-AUD-07, 08, 09 (AT-AUD-05, 07): the hardware without alsa-lib, on a sound card that exists only in the test and answers as the kernel does.

- Whatever formats, channels, rates and sizes a card has, one is found that it takes, the best of them.
- What it gets are the mixer's samples: to the last bit with 24 and 32 bits, with dither of two half steps in 16, next to silence in channels above two, and at another rate without anything that wasn't there.
- After an underrun and after a suspend it goes on, also when only some of the samples are taken; and when the card is pulled out, that is said.
"""

from pathlib import Path
import random
import struct

import suite
import numpy as np

program = suite.Program(Path(__file__).with_suffix(".npk"))
S32, S24, S24_3, S16, F32, U8 = 10, 6, 32, 2, 14, 1
SIZES = {S32: 4, S24: 4, S24_3: 3, S16: 2, F32: 4}
UNDERRUN, SUSPENDED, SUSPENDED_BADLY, UNPLUGGED = 1, 2, 3, 4


def card(formats=(S32, S16), channels=(2, 2), rates=(44100, 48000, 96000, 192000), period=(32, 4096, 1), most=16384, trouble=0, what=0) -> bytes:
    rates = (*rates, 0, 0, 0, 0)[:4]
    return struct.pack("<16q", sum(1 << f for f in formats), *channels, *rates, *period, most, trouble, what, 0, 0, 0)


def words(x: np.ndarray) -> bytes:
    return np.rint(x * 2 ** 30).clip(-2 ** 31, 2 ** 31 - 1).astype("<i4").tobytes()


def ask(cases: list[tuple], both: bool = False) -> list[tuple]:
    out = []
    for good, gaps, gone, late, data in program.batch([], cases, both=both):
        kind, channels, rate, period, size, starts, sample, filled = struct.unpack_from("<8q", data)
        body = data[64:]
        x = None
        if good and channels:
            if kind == F32:
                x = np.frombuffer(body, "<f4").astype(float)
            elif kind == S24_3:
                b = np.frombuffer(body, np.uint8).reshape(-1, 3).astype(np.int64)
                x = b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16
                x = (x - ((x >> 23) << 24)) / 2 ** 23
            else:
                x = np.frombuffer(body, "<i2" if kind == S16 else "<i4") / 2 ** {S16: 15, S24: 23, S32: 31}[kind]
            x = x.reshape(-1, channels)
        out.append((bool(good), gaps, bool(gone), late, (kind, channels, rate, period, size, starts, filled), x))
    return out


rng = random.Random(7)
t = np.arange(48000) / 48000
tone = np.stack([0.5 * np.sin(2 * np.pi * 1000 * t), 0.4 * np.sin(2 * np.pi * 440 * t)], -1)[:256 * 60]
exact = np.rint(tone * 2 ** 30) / 2 ** 30
checked = 0
for formats, best in {(S32, S24, S16): S32, (S24, S16): S24, (S24_3, S16, U8): S24_3, (S16, U8): S16, (F32, U8): F32}.items():
    for channels in (2, 2), (1, 1), (6, 8), (1, 8), (4, 4):
        [(good, gaps, gone, late, (kind, n, rate, period, size, starts, filled), x)] = ask([(48000, 256, 3, card(formats, channels) + words(tone))], both=True)
        assert good and not gaps and not gone and kind == best and n == min(max(2, channels[0]), channels[1]) and rate == 48000 and period == 256 and size == 768 and starts == 1, (formats, channels, kind, n, rate, period, size, starts)
        want = exact if n > 1 else exact.mean(axis=1, keepdims=True)
        step = {S32: 2 ** -31, S24: 2 ** -23, S24_3: 2 ** -23, S16: 2 ** -15, F32: 2 ** -23}[best]
        off = x[:, :2] - want
        assert len(x) == len(tone) and np.abs(off).max() <= (1.51 if best == S16 else 0.51 if n > 1 else 1.01) * step and (x[:, 2:] == 0).all(), (formats, channels, np.abs(off).max() / step)
        if best == S16:
            # the error is noise: it has the strength that it should, and nothing of the tone in it
            assert abs(off.std() / step - 0.5) < 0.02 and abs(np.corrcoef(off[:, 0], want[:, 0])[0, 1]) < 0.03
        assert late == filled
        checked += 1
# Other rates, and sizes that the card doesn't like
for rates, want in (((44100, 0), 44100), ((96000, 192000), 96000), ((32000, 44100), 44100), ((48000,), 48000), ((8000, 16000), 16000), ((192000,), 192000)):
    for period in (32, 4096, 1), (128, 128, 1), (441, 882, 1), (64, 4096, 48), (1024, 2048, 32):
        [(good, gaps, gone, late, (kind, n, rate, period_, size, starts, filled), x)] = ask([(48000, 256, 3, card(rates=rates, period=period) + words(tone))], both=True)
        assert good and not gone and rate == want and period[0] <= period_ <= period[1] and period_ % period[2] == 0 and size >= 2 * period_, (rates, period, rate, period_, size)
        assert abs(len(x) - len(tone) * rate / 48000) <= 71 * max(1, rate / 48000) + 1, (len(x), rate)
        m = len(x) - 200
        s = np.arange(m) / rate
        ideal = np.stack([0.5 * np.sin(2 * np.pi * 1000 * s), 0.4 * np.sin(2 * np.pi * 440 * s)], -1)
        assert np.abs(x[300:m] - ideal[300:]).max() < (1e-4 if rate != 48000 else 1e-8), (rates, np.abs(x[300:m] - ideal[300:]).max())
        checked += 1
print(f"{checked} cards: each gets its best format, and the samples that belong there")

assert all(not r[0] for r in ask([(48000, 256, 3, card((U8,)) + words(tone)), (48000, 256, 3, card(rates=(0,)) + words(tone)), (48000, 256, 3, card(channels=(3, 2)) + words(tone))], both=True))
for what, name in (UNDERRUN, "an underrun"), (SUSPENDED, "a suspend"), (SUSPENDED_BADLY, "a suspend that needs a new beginning"), (UNPLUGGED, "the card was pulled out"):
    for _ in range(20):
        when = rng.randrange(1, 100)
        [(good, gaps, gone, _, (*_, starts, _), x)] = ask([(48000, 256, 3, card(trouble=when, what=what) + words(tone))], both=True)
        assert good and gone == (what == UNPLUGGED) and gaps == (what == UNDERRUN), (name, when, good, gaps, gone)
        # Nothing is said twice, and nothing is left out
        assert np.abs(x - exact[:len(x)]).max() < 1e-9 and (len(x) == len(tone)) == (not gone), (name, when, len(x))
print("WP-08 PASS: a card that isn't one is refused; after an underrun and after a suspend it goes on with the next sample, and a card that is gone is missed")
