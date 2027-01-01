#!/usr/bin/env python3
"""WP-AUD-03, 23, 25 (AT-AUD-19): what the engine mixes, without threads, next to a model in numpy.

- Sounds that begin, stop, get louder, move between the loudspeakers, go faster and come again, all at once and at any sample: to the last bit what the model says.
- However loud everything is together, nothing is above the ceiling.
- Streams of PCM, FLAC and Opus at any rate, one behind the other without a gap: each sample is heard when its time has come, and the clock says so. After a jump nothing of before is heard.
- Nothing is lost when a ring is full, and every voice and every sound is given back.
"""

from pathlib import Path
import random
import struct

import suite
import numpy as np

from libopus import Decoder, Encoder
import oggwriter
import sndfile

program = suite.Program(Path(__file__).with_suffix(".npk"))
LOAD, PLAY, STOP, GAIN, PLACE, MASTER, MUTE, STOP_ALL, RENDER, UNLOAD, VOICES, FILE = range(12)
OPEN, PUSH, END, FLUSH, PAUSE, STREAM_GAIN, CLOSE, STATE = range(20, 28)
ONE, LATE, SOFT = 1 << 30, 68, 240
S16, F32, FLAC, OPUS, AAC = 1, 4, 7, 8, 9
NO_TIME = -(1 << 62)


def ask(jobs: list[tuple], both: bool = True) -> list[tuple]:
    """Of each (rate, quantum, things): a number for each of these, or more for STATE, and the samples"""
    cases = []
    for rate, quantum, things in jobs:
        out = b""
        for what, *numbers in things:
            data = numbers.pop() if numbers and isinstance(numbers[-1], bytes) else b""
            out += struct.pack("<8q", what, *numbers, *[0] * (6 - len(numbers)), len(data)) + data + bytes(-len(data) % 8)
        cases.append((rate, quantum, out))
    answers = []
    for (_, _, things), (count, size, _, _, data) in zip(jobs, program.batch([], cases, both=both)):
        numbers, at = iter(struct.unpack_from(f"<{size // 8}q", data)), []
        for what, *_ in things:
            at.append(tuple(next(numbers) for _ in range(5)) if what == STATE else next(numbers))
        answers.append((at, np.frombuffer(data, "<i4", offset=size).reshape(-1, 2).astype(np.int64)))
    return answers


def q30(x: np.ndarray) -> np.ndarray:
    return np.rint(np.asarray(x) * ONE).astype(np.int64)


def times(x: np.ndarray, g: np.ndarray) -> np.ndarray:
    return (x * g + (1 << 29)) >> 30


def quotient(a: int, b: int) -> int:
    return abs(a) // b * (1 if a >= 0 else -1)


class Ramp:
    def __init__(self, gain: int) -> None:
        self.now, self.step, self.aim, self.left = gain << 16, 0, gain, 0

    def to(self, gain: int, n: int) -> None:
        self.aim, self.step, self.left = gain, quotient((gain << 16) - self.now, n), n

    def take(self, n: int) -> np.ndarray:
        k = np.arange(1, n + 1)
        out = np.where(k < self.left, self.now + self.step * k, self.aim << 16) if self.left else np.full(n, self.now)
        self.now, self.left = int(out[-1]) if n else self.now, max(0, self.left - n)
        return out >> 16


class Model:
    """The same engine, sample by sample"""

    def __init__(self, quantum: int) -> None:
        self.quantum, self.sounds, self.voices, self.master, self.gain, self.muted, self.number = quantum, [], {}, Ramp(ONE), ONE, False, 0
        self.orders, self.out = [], [np.zeros((LATE, 2), np.int64)]

    def aim(self, v: dict, n: int) -> None:
        turn = ((v["place"] + ONE) >> 1) / 2 ** 32 * 2 * np.pi
        sides = [ONE, ONE] if v["place"] == 0 else [min(ONE, max(0, (int(np.floor(f(turn) * ONE)) * 1518500250 + (1 << 29)) >> 30)) for f in (np.cos, np.sin)]
        for ramp, side in zip(v["ramps"], sides):
            ramp.to(0 if v["ending"] else int(times(side, v["gain"])), n)

    def render(self, n: int) -> None:
        while n > 0:
            some = min(n, self.quantum)
            for order in self.orders:
                order()
            self.orders.clear()
            x = np.zeros((some, 2), np.int64)
            for number, v in list(self.voices.items()):
                s, size = v["sound"], len(v["sound"])
                at = v["at"] + v["step"] * np.arange(some + 1)
                last = size << 32 if v["times"] == 0 else (v["times"] + 1) * (size << 32) if v["times"] > 0 else 1 << 62
                m = int((at[:some] < last).sum())
                k, t = (at[:m] >> 32) % size, (at[:m] & 0xFFFFFFFF) >> 12
                part = s[k]
                if t.any():
                    def near(d: int) -> np.ndarray:
                        # Before the first and behind the last there is nothing, or the other end when it comes again
                        q = (at[:m] >> 32) % size + d
                        again = (v["times"] < 0) | (at[:m] < last - (size << 32))
                        return np.where(((q >= 0) & (q < size))[:, None], s[q % size], np.where(again[:, None], s[q % size], 0))
                    a, b, c, d, u = near(-1), part, near(1), near(2), t[:, None]
                    c1, c2, c3 = (c - a) >> 1, a - ((5 * b) >> 1) + 2 * c - (d >> 1), ((d - a) >> 1) + ((3 * (b - c)) >> 1)
                    part = np.where(u == 0, b, b + ((((((c3 * u) >> 20) + c2) * u >> 20) + c1) * u >> 20))
                for side in range(2):
                    x[:m, side] += times(part[:, side], v["ramps"][side].take(some)[:m])
                v["at"] = int(at[some])
                if m < some or v["ending"] and not v["ramps"][0].left:
                    del self.voices[number]
            self.out.append(times(x, self.master.take(some)[:, None]))
            n -= some

    def do(self, what: int, *a) -> None:
        def order() -> None:
            hit = [v for k, v in self.voices.items() if a and k == a[0]]
            if what == PLAY:
                number, sound, gain, place, speed, again = a
                v = dict(sound=self.sounds[sound], at=0, step=4 * speed, times=again, gain=gain, place=place, ending=False, ramps=[Ramp(0), Ramp(0)])
                self.aim(v, 1)
                self.voices[number] = v
            elif what == MASTER:
                self.gain = a[0]
                self.master.to(0 if self.muted else self.gain, SOFT)
            elif what == MUTE:
                self.muted = bool(a[0])
                self.master.to(0 if self.muted else self.gain, SOFT)
            for v in hit if what in (STOP, GAIN, PLACE) else self.voices.values() if what == STOP_ALL else ():
                v |= {STOP: {"ending": True}, STOP_ALL: {"ending": True}, GAIN: {"gain": a[1] if len(a) > 1 else 0}, PLACE: {"place": a[1] if len(a) > 1 else 0}}[what]
                self.aim(v, SOFT)
        self.orders.append(order)


def play(seed: int) -> int:
    rng = random.Random(seed)
    r = np.random.default_rng(seed)
    quantum = rng.choice([32, 100, 256, 1024])
    model, things, voices, loaded = Model(quantum), [], [], []
    for _ in range(rng.randrange(1, 6)):
        n = rng.choice([1, 7, 300, 5000])
        x = q30(r.uniform(-1, 1, (n, 2)) * rng.choice([0.001, 0.05, 0.1]))
        model.sounds.append(x)
        loaded.append(len(things))
        things.append((LOAD, 0, x.astype("<i4").tobytes()))
    total = 0
    for _ in range(rng.randrange(20, 80)):
        what = rng.choice([PLAY, PLAY, PLAY, RENDER, RENDER, STOP, GAIN, PLACE, MASTER, MUTE, STOP_ALL])
        if what == PLAY and len(voices) < 60:
            k = rng.randrange(len(loaded))
            gain, place = rng.choice([ONE, 0, rng.randrange(ONE)]), rng.choice([0, 0, -ONE, ONE, rng.randrange(-ONE, ONE)])
            speed, again = rng.choice([ONE, ONE, ONE, ONE * 2, ONE // 2, rng.randrange(ONE // 16, 4 * ONE)]), rng.choice([0, 0, 1, 5, -1])
            voices.append((len(things), len(voices) + 1))
            things.append((PLAY, loaded[k], gain, place, speed, again))
            model.do(PLAY, len(voices), k, gain, place, speed, again)
        elif what in (STOP, GAIN, PLACE) and voices:
            at, number = rng.choice(voices)
            value = rng.randrange(ONE) if what == GAIN else rng.randrange(-ONE, ONE) if what == PLACE else 0
            things.append((what, at, value))
            model.do(what, number, value)
        elif what in (MASTER, MUTE):
            value = rng.randrange(ONE) if what == MASTER else rng.randrange(2)
            things.append((what, 0, value))
            model.do(what, value)
        elif what == STOP_ALL and rng.random() < .3:
            things.append((what,))
            model.do(what)
        else:
            n = rng.choice([1, 31, 500, 3000])
            things.append((RENDER, 0, n))
            model.render(n)
            total += n
    things += [(STOP_ALL,), (RENDER, 0, 2048), (VOICES,)]
    model.do(STOP_ALL)
    model.render(2048)
    [(answers, got)] = ask([(48000, quantum, things)], both=seed % 8 == 0)
    want = np.concatenate(model.out)[:len(got)]
    assert answers[-1] == 0 and [answers[k] for k, _ in voices] == [n for _, n in voices], (seed, answers[-1])
    assert np.abs(want).max() < 0.89 * ONE, seed
    assert (got == want).all(), (seed, np.argwhere(got != want)[:3], got[got != want][:3], want[got != want][:3])
    return total


found = suite.spread(play, range(suite.count(300)))
print(f"{len(found)} engines with {sum(found) / 48000:.0f} s of sound: what every voice adds is right to the last bit")


def loud(seed: int) -> float:
    rng, r = random.Random(seed), np.random.default_rng(seed)
    n = 24000
    t = np.arange(n) / 48000
    x = [q30(np.clip(np.stack([np.sin(2 * np.pi * rng.uniform(40, 15000) * t + rng.uniform(0, 6))] * 2, -1) if rng.random() < .7 else r.normal(size=(n, 2)) * 0.4, -1, 1) * 0.99) for _ in range(6)]
    things = [(LOAD, 0, a.astype("<i4").tobytes()) for a in x]
    things += [thing for k in range(6) for thing in ((PLAY, k, rng.randrange(ONE, 4 * ONE), 0, ONE, 0), (RENDER, 0, rng.randrange(1, 4000)))] + [(RENDER, 0, n)]
    [(_, got)] = ask([(48000, 256, things)], both=seed % 8 == 0)
    return np.abs(got).max() / ONE


found = suite.spread(loud, range(suite.count(40)))
assert max(found) <= 10 ** (-1 / 20) + 1e-8 and min(found) > 0.8, (min(found), max(found))
print(f"{len(found)} times six sounds that are far too loud together: none is above {20 * np.log10(max(found)):.2f} dB")


def stream(seed: int) -> tuple[str, float]:
    """A stream of some kind: what is heard, and when the clock says that it is"""
    rng, r = random.Random(seed), np.random.default_rng(seed)
    mix, kind = rng.choice([48000, 48000, 44100, 96000]), rng.choice(["PCM", "FLAC", "Opus"])
    rate = 48000 if kind == "Opus" else rng.choice([8000, 44100, 48000, 96000])
    channels = rng.choice([1, 2]) if kind == "Opus" else rng.choice([1, 2, 2, 6])
    n = int(rate * 1.5)
    t = np.arange(n) / rate
    tones = [(rng.uniform(100, 3000), rng.uniform(0, 6)) for _ in range(channels)]
    x = np.stack([0.3 * np.sin(2 * np.pi * f * t + p) for f, p in tones], -1)
    first = rng.choice([0, 1_000_000, -500_000, 3_600_000_000])
    packets, private, delay, codec = [], b"", 0, {"PCM": rng.choice([S16, F32]), "FLAC": FLAC, "Opus": OPUS}[kind]
    if kind == "PCM":
        raw = (np.rint(x * 32767).astype("<i2") if codec == S16 else x.astype("<f4")).tobytes()
        frame, at = len(raw) // n, 0
        x = np.rint(x * 32767) / 32768 if codec == S16 else x.astype("<f4").astype(float)
        while at < len(raw):
            m = frame * rng.randrange(1, 5000)
            packets.append(raw[at:at + m])
            at += m
        counts = [len(p) // frame for p in packets]
    elif kind == "FLAC":
        file = sndfile.write(x, rate, "PcmS16", sndfile.FLAC)
        x, _ = sndfile.read(file, ".flac")
        import libflac
        private, packets = libflac.packets(file)
        counts = [4096] * len(packets)
    else:
        encoder = Encoder(channels)
        encoder.set(bitrate=128000)
        decoder = Decoder(channels)
        size = rng.choice([480, 960, 2880])
        packets = [encoder.encode(x[i:i + size]) for i in range(0, n - size + 1, size)]
        x = np.concatenate([decoder.decode(p) for p in packets])[312:, :channels]
        private, delay, counts = oggwriter.head(channels), -1, [size] * len(packets)
    things = [(OPEN, 0, codec, rate, channels, delay, first, private)]
    now = first - (312 * 1_000_000 // 48000 if kind == "Opus" else 0)
    done = 0
    for k, (p, c) in enumerate(zip(packets, counts)):
        # Sometimes the packet says its time, rounded as files have it; often it only follows
        things.append((PUSH, 0, (first + done * 1_000_000 // rate) // 1000 * 1000 if rng.random() < .5 and kind != "Opus" else NO_TIME, 0, p))
        done += c
        if rng.random() < .3 and k > 2:
            things.append((RENDER, 0, rng.randrange(1, mix // 50)))
    things += [(END, 0), (RENDER, 0, mix // 2), (STATE, 0), (RENDER, 0, 2 * mix), (STATE, 0)]
    [(answers, got)] = ask([(mix, 256, things)], both=seed % 8 == 0)
    assert answers[0] > 0 and all(a == 1 for a, (what, *_) in zip(answers, things) if what == PUSH), (seed, kind)
    # Six channels become two
    w = {1: np.ones((1, 2)), 2: np.eye(2), 6: np.array([[1, 0], [0, 1], [.5 ** .5] * 2, [.5 ** .5] * 2, [.75 ** .5, .5], [.5, .75 ** .5]])}[channels]
    x = x @ (w / (w.sum(axis=0) / 2 if channels == 6 else 1))
    # The stream's first sample is heard as soon as enough of it is there
    begin = np.nonzero(np.abs(got).max(axis=1))[0][0]
    (flags, broken, gaps, audible, time), (end, *_) = answers[-3], answers[-1]
    assert flags & 1 and end & 2 and broken == 0, (seed, kind, flags, end, broken)
    length = len(x) / rate
    heard = (time - first) / 1e6
    if gaps == 0:
        where = np.arange(len(got) - begin) / mix
        got = got[begin:] / ONE
        if kind != "Opus":
            steady = (where > 0.05) & (where < length - 0.05)
            shift = np.arange(-2, 3) / mix
            ideal = lambda d: np.stack([0.3 * np.sin(2 * np.pi * f * (where + d) + p) for f, p in tones], -1) @ (w / (w.sum(axis=0) / 2 if channels == 6 else 1))
            off = min(np.abs((got - ideal(d))[steady]).max() for d in shift)
            assert off < 2e-3, (seed, kind, rate, mix, channels, off)
        elif mix == 48000:
            off = np.abs(got[300:len(x) - 10] - x[300:len(x) - 10]).max()
            off = min(np.abs(got[300 + d:len(x) - 10 + d] - x[300:len(x) - 10]).max() for d in range(-2, 3))
            assert off < 1e-5, (seed, off)
        # What the clock says is what stands at the place that is heard now
        rendered = sum(a[2] for a in things[:-2] if a[0] == RENDER)
        place = (rendered - LATE - begin + (LATE if False else 0)) / mix
        assert abs(heard - place) < 0.0016 and abs(audible - 1e6 * (rendered - LATE) / mix) < 2, (seed, kind, heard, place, audible)
    return kind, gaps


found = suite.spread(stream, range(suite.count(160)))
assert sum(g == 0 for _, g in found) > len(found) / 2
print(f"{len(found)} streams ({', '.join(f'{sum(k == n for k, _ in found)} {n}' for n in ('PCM', 'FLAC', 'Opus'))}): each sample comes when its time has come, and the clock is right within 1.6 ms")

# --- Jumps, pauses, and what there is no room for
RATE = 48000


def tone(hz: float, n: int, at: int = 0) -> bytes:
    return np.repeat(0.25 * np.sin(2 * np.pi * hz * (np.arange(n) + at) / RATE), 2).astype("<f4").tobytes()


def like(x: np.ndarray, hz: float, at: float) -> float:
    """How far samples are from a tone that is at sample `at` at first"""
    return np.abs(x[:, 0] / ONE - 0.25 * np.sin(2 * np.pi * hz * (np.arange(len(x)) + at) / RATE)).max()


pushes = lambda hz, first_us, count, at=0: [(PUSH, 0, first_us + k * 10000, 0, tone(hz, 480, at + 480 * k)) for k in range(count)]
things = [(OPEN, 0, F32, RATE, 2, 0, 0), *pushes(500, 0, 80), (RENDER, 0, 4800), (STATE, 0), (FLUSH, 0, 10_000_000), (STATE, 0), *pushes(700, 9_900_000, 100), (RENDER, 0, 9600), (STATE, 0), (PAUSE, 0, 1), (RENDER, 0, 9600), (STATE, 0), (PAUSE, 0, 0),
          (RENDER, 0, 9600), (STATE, 0)]
[(answers, x)] = ask([(RATE, 256, things)])
states = [a for a, (what, *_) in zip(answers, things) if what == STATE]
assert like(x[400:4800 + LATE - 300], 500, 400 - LATE) < 1e-6
at = 4800 + LATE
# The packets that come before the place that was asked for are decoded and not heard: the first sample is the one of 10 s, which was 4,800 samples behind the first packet
assert like(x[at + 300:at + 9000], 700, 4800 + 300) < 1e-6
paused = x[at + 9600 + 300:at + 19200 - 300]
assert (paused == 0).all()
# What was under way when it was paused is heard, and it goes on behind that
begin = at + 19200
k = next(k for k in range(9400, 10200) if like(x[begin + 300:begin + 1300], 700, 4800 + k + 300) < 1e-6)
assert 9600 <= k <= 9600 + 256, k
assert states[1][4] == -1 and states[1][0] & 1 and [s[4] for s in states[2:]] == sorted(s[4] for s in states[2:]) and states[2][4] == 10_000_000 + (9600 - LATE) * 1_000_000 // RATE, states
assert abs(states[3][4] - 10_000_000 - k * 1_000_000 / RATE) < 30, (states[3], k)

# More than there is room for: a packet that wasn't taken is taken later, and nothing is missing
parts = [tone(300, 4800, 4800 * k) for k in range(60)]
things, k = [(OPEN, 0, F32, RATE, 2, 0, 0)], 0
while k < len(parts):
    [(answers, _)] = ask([(RATE, 256, things + [(PUSH, 0, NO_TIME, 0, parts[k])])], both=False)
    if answers[-1] == 1:
        things.append((PUSH, 0, NO_TIME, 0, parts[k]))
        k += 1
    else:
        assert answers[-1] == 0
        things.append((RENDER, 0, 9600))
things += [(END, 0), (RENDER, 0, 48000 * 7), (STATE, 0)]
[(answers, x)] = ask([(RATE, 256, things)])
assert sum(t[0] == RENDER for t in things) > 5 and answers[-1][0] & 2 and answers[-1][2] == 0 and like(x[400:60 * 4800], 300, 400 - LATE) < 1e-6 and (x[60 * 4800 + 400:] == 0).all()

# A gap: silence, without a click, and then it goes on
things = [(OPEN, 0, F32, RATE, 2, 0, 0), *pushes(300, 0, 10), (RENDER, 0, 9600), *pushes(300, 100_000, 30, 4800), (RENDER, 0, 9600), (STATE, 0)]
[(answers, x)] = ask([(RATE, 256, things)])
assert answers[-1][2] == 1 and np.abs(np.diff(x[:, 0] / ONE)).max() < 0.25 * 2 * np.pi * 300 / RATE + 0.25 / 150 and like(x[9600 + 400:9600 + 9000], 300, 4800 + 400 - LATE) < 1e-6, (answers[-1], np.abs(np.diff(x[:, 0] / ONE)).max())

# Times that packets say: a sound that begins later than its film is silent until then, one that pauses too, and after a jump the first packet may begin anywhere near the place
for begins, mix in (0, RATE), (13_000, RATE), (250_000, RATE), (2_000_000, 44100), (-13_000, RATE), (-130_000, RATE):
    things = [(OPEN, 0, F32, RATE, 2, 0, 0), *pushes(500, 0, 30), (RENDER, 0, 4800), (FLUSH, 0, 10_000_000), *pushes(700, 10_000_000 + begins, 30), *pushes(700, 10_700_000 + begins, 30, 480 * 70), (RENDER, 0, 4 * mix), (STATE, 0)]
    [(answers, x)] = ask([(mix, 256, things)])
    x = x[4800 + LATE:]                                     # from 10 s on
    off = max(begins, 0) * mix // 1_000_000                 # the first sample that is heard, and which one of the tone that is
    near = lambda a, b: np.abs(x[a:b, 0] / ONE - 0.25 * np.sin(2 * np.pi * 700 * (np.arange(a, b) / mix - begins / 1e6))).max()
    size, skip = int(0.3 * mix), 300
    until = off + size + min(begins, 0) * mix // 1_000_000
    assert (x[:max(off - 200, 0)] == 0).all() and near(off + skip, until - skip) < (1e-6 if mix == RATE else 2e-3), (begins, near(off + skip, until - skip))
    again = int((0.7 + begins / 1e6) * mix)
    assert (x[until + skip:again - skip] == 0).all() and near(again + skip, again + size - skip) < (1e-6 if mix == RATE else 2e-3), (begins, near(again + skip, again + size - skip))
# What would be silent for more than a minute goes on at once, and the clock says so
things = [(OPEN, 0, F32, RATE, 2, 0, 0), *pushes(500, 0, 10), *pushes(700, 100_000_000, 30), (RENDER, 0, 9600), (STATE, 0)]
[(answers, x)] = ask([(RATE, 256, things)])
assert like(x[4800 + 300:9600], 700, 300 - LATE) < 1e-6 and answers[-1][4] == 100_000_000 + (9600 - 4800 - LATE) * 1_000_000 // RATE, answers[-1]

# Places: four streams; one that is closed gives its own to another, of which nothing of the old one is heard
things = [(OPEN, 0, F32, RATE, 2, 0, 0)] * 5 + [(PUSH, 1, NO_TIME, 0, tone(400, 9600)), (RENDER, 0, 1000), (CLOSE, 1), (PUSH, 1, NO_TIME, 0, tone(400, 480)), (OPEN, 0, F32, RATE, 2, 0, 0), (PUSH, 9, NO_TIME, 0, tone(900, 9600)), (RENDER, 0, 9000), (STATE, 1), (STATE, 9)]
[(answers, x)] = ask([(RATE, 256, things)])
assert answers[4] == 0 and len(set(answers[:4])) == 4 and answers[8] == -1 and answers[9] > 0 and answers[12][0] & 255 == 2 and answers[13][0] & 1, answers
assert like(x[1000 + LATE + 300:9000], 900, 300) < 1e-6
[(answers, _)] = ask([(RATE, 256, [(OPEN, 0, AAC, RATE, 2, 0, 0, b"\x11\x90"), (OPEN, 0, OPUS, RATE, 2, 0, 0, b"OpusHead\x7f" + bytes(20)), (OPEN, 0, FLAC, RATE, 2, 0, 0, b"what?"), (RENDER, 0, 256), (STATE, 0), (STATE, 1), (STATE, 2)])])
STATUS = suite.enum("AudioStatus", "contracts/audio_types.npk")
assert [STATUS[a[0] >> 8] for a in answers[-3:]] == ["Unsupported", "Unsupported", "NotThis"] and all(a[0] & 1 == 0 for a in answers[-3:]), answers

# 64 voices, and no more; a sound that is unloaded while it plays is heard to its end
sound = q30(np.full((1000, 2), 0.01)).astype("<i4").tobytes()
things = [(LOAD, 0, sound)] + [(PLAY, 0, ONE, 0, ONE, 0)] * 65 + [(UNLOAD, 0), (PLAY, 0, ONE, 0, ONE, 0), (RENDER, 0, 500), (VOICES,), (RENDER, 0, 600), (VOICES,), (LOAD, 0, sound), (PLAY, 72, ONE, 0, ONE, 0), (RENDER, 0, 200)]
[(answers, x)] = ask([(RATE, 100, things)])
assert all(answers[1:65]) and answers[65] == 0 and answers[67] == 0 and answers[69] == 64 and answers[71] == 0 and answers[72] == 0 and answers[73] > 64, answers[60:]
assert np.abs(x[300:1000, 0] / ONE - 0.64).max() < 1e-6

# Files of every kind, as whole sounds
t = np.arange(44100) / 44100
x = np.stack([0.3 * np.sin(2 * np.pi * 440 * t), 0.2 * np.sin(2 * np.pi * 660 * t)], -1)
for kind, container, rate in ("PcmS24", sndfile.WAV, 44100), ("PcmF32", sndfile.RF64, 44100), ("PcmS16", sndfile.FLAC, 44100), ("Opus", sndfile.OGG, 48000):
    y = x if rate == 44100 else np.stack([0.3 * np.sin(2 * np.pi * 440 * np.arange(48000) / rate), 0.2 * np.sin(2 * np.pi * 660 * np.arange(48000) / rate)], -1)
    [(answers, got)] = ask([(48000, 256, [(FILE, 0, sndfile.write(y, rate, kind, container)), (PLAY, 0, ONE, 0, ONE, 0), (RENDER, 0, 49000)])])
    s = (np.arange(3000, 45000) - LATE) / 48000
    want = np.stack([0.3 * np.sin(2 * np.pi * 440 * s), 0.2 * np.sin(2 * np.pi * 660 * s)], -1)
    assert answers[0] == 0 and np.abs(got[3000:45000] / ONE - want).max() < (2e-2 if kind == "Opus" else 1e-4), (kind, answers, np.abs(got[3000:45000] / ONE - want).max())
assert ask([(48000, 256, [(FILE, 0, b"nothing that one knows"), (FILE, 0, b"RIFF")])])[0][0] == [-1, -1]
print("WP-23 PASS: jumps, pauses, gaps, places that are taken and given back, 64 voices, and files of every kind")
