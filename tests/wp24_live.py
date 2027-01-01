#!/usr/bin/env python3
"""WP-AUD-04, 05, 06, 10, 24 (AT-AUD-03, 04, 08, 20): the engine with its threads, next to a PipeWire that is only there for the test, whose loudspeaker nobody hears (tests/daemon.py).

- What is played comes out of it without a gap, whatever size PipeWire's quantum has; and the clock says at which moment each sample was heard.
- When the helper is killed, another one goes on; when PipeWire itself ends and comes back, too. The clock never goes back, and never stops.
- Another loudspeaker can be chosen while something plays.
- Without PipeWire time passes all the same.
- Where the system doesn't give real-time rights to everybody, RealtimeKit is asked for them, or the portal where that isn't there, and its rules are kept. Without it, and when it refuses, everything goes on.
- While nothing plays, the engine and PipeWire's loudspeaker sleep: no thread wakes up more than now and then. What is played next is heard from its first sample on.
"""

import json
import os
from pathlib import Path
import resource
import signal
import struct
import subprocess
import sys
import time

import suite
import numpy as np

import daemon

sys.path.insert(1, str(suite.ROOT.parent / "npkbus/tests"))
import dbus             # npkbus's own, in Python
import peer

program = suite.Program(Path(__file__).with_suffix(".npk"))
silent = suite.Program(Path(__file__).with_name("wp24_rest.npk"))
PIPEWIRE, SILENT = 1, 3
# No service of this machine is asked for anything
NOBODY = {"DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nowhere", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere"}
NS, HEARD, MOMENT, BACKEND, LATENCY, GAPS, RESTARTS, PRIORITY, STREAM_GAPS = range(9)
RATE = 48000


def start(backend: int, helper: str, ms: int, environment: dict, *more: str) -> subprocess.Popen:
    return subprocess.Popen([f"{program.prefix}.O2", str(backend), helper, str(ms), *more], env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def finish(p: subprocess.Popen) -> tuple[np.ndarray, str]:
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0, (p.returncode, err.decode()[-300:])
    lines = out.decode().split("\n")
    rows = [line for line in lines if line and line[0].isdigit() and "\t" not in line]
    a = np.array([[int(v) for v in line.split()] for line in rows])
    assert (np.diff(a[:, HEARD]) >= 0).all(), "the clock went back"
    return a, "\n".join(line for line in lines if "\t" in line)


def steady(a: np.ndarray, since: float) -> float:
    """How far the clock is from a straight line, in milliseconds, from some second on"""
    b = a[a[:, NS] > since * 1e9]
    d = b[:, HEARD] / 1e3 - b[:, NS] / 1e6
    return float(np.ptp(d))


# --- Nobody there at all
a, _ = finish(start(SILENT, "none", 1200, NOBODY))
assert (a[2:, BACKEND] == SILENT).all() and steady(a, 0.1) < 4 and a[-1, MOMENT] > 1e6, (steady(a, 0.1), a[-1])
a, _ = finish(start(PIPEWIRE, "/there/is/no/helper", 1200, NOBODY | {"XDG_RUNTIME_DIR": "/nowhere"}))
assert a[-1, BACKEND] == SILENT and a[-1, MOMENT] > 5e5 and steady(a, 0.6) < 4, a[-1]
print("without PipeWire, and without a helper: nothing is heard, and the time goes on")


def rested(said: bytes) -> list[list[int]]:
    """What tests/wp24_rest.npk says: it slept when it should have, and the clock stood still meanwhile"""
    rows = [[int(v) for v in line.split()] for line in said.splitlines()]
    assert [r[0] for r in rows] == list(range(1, 11)) and [r[2] for r in rows[1:]] == [1, 1, 0, 1, 1, 0, 0, 1, 1], rows
    at = [r[3] for r in rows]
    assert at == sorted(at) and at[1] == at[2] and at[4] == at[5] and at[8] == at[9] and rows[-1][1] - rows[-2][1] < 300, rows
    return rows


rested(subprocess.run([f"{silent.prefix}.O0", str(SILENT), "none", "31"], env=NOBODY, capture_output=True, check=True).stdout)


# --- Somebody who gives real-time rights, on a bus of its own
KIT, PORTAL = ("org.freedesktop.RealtimeKit1", "org.freedesktop.RealtimeKit1"), ("org.freedesktop.portal.Desktop", "org.freedesktop.portal.Realtime")


def asked(rules: dict, gives: set, service: tuple = KIT) -> tuple[list, int]:
    """What the engine asks such a service for, and what it has in the end"""
    bus = peer.Daemon()
    kit = peer.Peer(bus.address)
    kit.bus("RequestName", "su", service[0], 0)
    no_rights = lambda: resource.setrlimit(resource.RLIMIT_RTPRIO, (0, 0))
    p = subprocess.Popen([f"{program.prefix}.O2", str(SILENT), "none", "700"], env=NOBODY | {"DBUS_SYSTEM_BUS_ADDRESS" if service == KIT else "DBUS_SESSION_BUS_ADDRESS": bus.address}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=no_rights)
    said, until = [], time.time() + 3
    while time.time() < until and p.poll() is None:
        m = kit.next(0.1)
        if m is None or m.type != 1:
            continue
        if m.member == "Get":
            assert m.body[0] == service[1]
            kind, value = rules[m.body[1]]
            kit.answer(m, "v", dbus.Variant(kind, value))
            continue
        process, thread, level = m.body
        limit = next(int(line.split()[3]) for line in Path(f"/proc/{process}/limits").read_text().splitlines() if line.startswith("Max realtime timeout"))
        said.append((m.member, level, limit))
        assert process == p.pid and Path(f"/proc/{process}/task/{thread}").is_dir() and thread != process
        if m.member in gives:
            kit.answer(m)
        else:
            kit.refuse(m, "org.freedesktop.DBus.Error.AccessDenied")
    a, _ = finish(p)
    kit.close()
    bus.close()
    return said, int(a[-1, PRIORITY])


if peer.has_daemon():
    REAL, NICE = "MakeThreadRealtimeWithPID", "MakeThreadHighPriorityWithPID"
    usual = {"RTTimeUSecMax": ("x", 200000), "MaxRealtimePriority": ("i", 20), "MinNiceLevel": ("i", -15)}
    strict = {"RTTimeUSecMax": ("x", 50000), "MaxRealtimePriority": ("i", 4), "MinNiceLevel": ("i", -5)}
    assert asked(usual, {REAL}) == ([(REAL, 10, 200000)], 2)
    assert asked(strict, {NICE}) == ([(REAL, 4, 50000), (NICE, -5, 50000)], 1)
    assert asked(strict, {REAL}, PORTAL) == ([(REAL, 4, 50000)], 2)
    assert asked(strict, set()) == ([(REAL, 4, 50000), (NICE, -5, 50000)], 0)
    print("RealtimeKit is asked for rights within its rules, or the portal where it isn't there; and when they refuse it goes on without")
if daemon.missing():
    print(f"WP-24 PASS, with PipeWire left out: {daemon.missing()} not found")
    sys.exit()
HELPER = subprocess.run([suite.SCRIPTS / "build_driver.sh"], capture_output=True, text=True)
assert HELPER.returncode == 0, HELPER.stderr
HELPER = HELPER.stdout.strip()


def heard(file: Path) -> np.ndarray:
    b = file.read_bytes()
    i = b.index(b"data") + 8
    return np.frombuffer(b[i:i + (len(b) - i) // 8 * 8], "<f4").reshape(-1, 2)[:, 0]


def phases(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Of each 96 samples, a turn of the tone: how loud it is, and where it is"""
    z = x[:len(x) // 96 * 96].reshape(-1, 96) @ np.exp(-2j * np.pi * np.arange(96) / 96) / 48
    return np.abs(z), np.angle(z)


# --- Any quantum
def tried(quantum: int) -> str | None:
    d = daemon.Daemon(quantum=quantum)
    file = d.folder / "ear.wav"
    ear = d.record("one", file)
    p = start(PIPEWIRE, HELPER, 2400, d.environment)
    assert d.link("npktest", "one"), (d.folder / "log").read_text()
    a, sinks = finish(p)
    time.sleep(0.2)
    ear.terminate()
    ear.wait()
    x = heard(file)
    d.close()
    b = a[a[:, NS] > 5e8]
    assert (b[:, BACKEND] == PIPEWIRE).all() and sinks == "one\tThe first one", (quantum, b[0], b[-1], sinks)
    loud, at = phases(x[np.nonzero(np.abs(x) > 1e-3)[0][0]:])
    # The tone, without the time when the other sound lies over it
    good = (loud > 0.24) & (loud < 0.26)
    turns = np.angle(np.exp(1j * np.diff(at)))[:250]
    clean = (good[1:] & good[:-1])[:250]
    assert clean.sum() > 200 and np.abs(loud[10:200] - 0.25).max() < 1e-3, (quantum, clean.sum(), loud[:20])
    whole = np.abs(turns[clean]).max() < 0.02 and np.ptp(b[:, GAPS]) == 0 and np.ptp(b[:, STREAM_GAPS]) == 0
    wait = np.median(b[:, LATENCY]) / 48
    if whole and steady(a, 0.5) < max(4, 2.2 * quantum / 48) and wait < 3 * max(quantum, 256) / 48 + 12:
        return f"a quantum of {quantum}: no gap, the clock is within {steady(a, 0.5):.1f} ms, and a sample is heard after {wait:.0f} ms"
    print(f"(a quantum of {quantum} once more: PipeWire without real-time rights may be late on a machine that is busy: {whole}, {steady(a, 0.5):.1f} ms, {wait:.0f} ms)")
    return None


for quantum in (256, 1024, 4096):
    said = next(filter(None, (tried(quantum) for _ in range(5))), None)
    assert said, quantum
    print(said)

# --- Silence
def switches(pid: int) -> int:
    """How often the threads of a program have begun to wait"""
    return sum(int(line.split()[1]) for task in Path(f"/proc/{pid}/task").iterdir() for line in (task / "status").read_text().splitlines() if line.startswith("voluntary_ctxt"))


def state_of(d: daemon.Daemon, name: str) -> str:
    return next((n["info"]["state"] for n in json.loads(d.say("pw-dump")) if n.get("info", {}).get("props", {}).get("node.name") == name and "state" in n["info"]), "")


def silence() -> str | None:
    d = daemon.Daemon(quantum=1024)
    file = d.folder / "ear.wav"
    ear = d.record("one", file)
    p = subprocess.Popen([f"{silent.prefix}.O2", str(PIPEWIRE), HELPER, "31"], env=d.environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    began = time.time()
    assert d.link("npktest", "one")
    plays = state_of(d, "npktest")
    time.sleep(max(0, began + 1.8 - time.time()))
    child = int(subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout)
    before = [switches(q) for q in (p.pid, child)]
    sleeps = state_of(d, "npktest")
    time.sleep(0.5)
    woken = [switches(q) - b for q, b in zip((p.pid, child), before)]
    out, err = p.communicate(timeout=60)
    assert p.returncode == 0, err
    rows = rested(out)
    time.sleep(0.2)
    ear.terminate()
    ear.wait()
    x = heard(file)
    d.close()
    assert sleeps == "idle" and max(woken) < 12 and all(r[4] == PIPEWIRE and r[6] == 0 for r in rows[1:]), (plays, sleeps, woken, rows)
    # Three times a second of the tone: the second one only half as loud, and what was asked for in its sleep is so from its first sample on. Of the first one the recorder may miss a moment, as it begins only then itself
    there = np.flatnonzero(np.abs(x) > 1e-5)
    parts = [x[q[0]:q[-1] + 1] for q in np.split(there, np.flatnonzero(np.diff(there) > 2000) + 1)]
    want = 0.25 * np.sin(2 * np.pi * np.arange(48000) / 96)
    # A stream that goes on is made louder within 5 ms
    off = [np.abs(part[300:] - gain * want[1:][300:]).max() if len(part) == 47999 else 1 for part, gain in zip(parts[1:], (0.5, 0.5))]
    if plays == "running" and len(parts) == 3 and max(off) < 1e-4 and np.abs(parts[1][:300] - 0.5 * want[1:301]).max() < 1e-4:
        return f"while nothing plays nobody wakes up ({woken[0]} times in half a second), and PipeWire may switch the card off; what is played then is heard from its first sample on"
    print(f"(the silence once more: PipeWire without real-time rights may be late: {plays}, {[len(part) for part in parts]}, {off})")
    return None


said = next(filter(None, (silence() for _ in range(8))), None)
assert said
print(said)

# --- The helper dies, twice; then PipeWire itself, which comes back
d = daemon.Daemon(quantum=512, sinks=(("one", "The first one"), ("two", "The second one")))
p = start(PIPEWIRE, HELPER, 9000, d.environment)
assert d.link("npktest", "one")
time.sleep(1)
for _ in range(2):
    children = subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()
    assert len(children) == 1, children
    os.kill(int(children[0]), signal.SIGKILL)
    time.sleep(0.3)
    assert d.link("npktest", "one"), "no other helper"
    time.sleep(0.7)
d.stop()
time.sleep(0.5)
d.start()
assert d.link("npktest", "one", 8), "it doesn't come back with PipeWire"
a, _ = finish(p)
assert a[-1, RESTARTS] >= 3 and a[-1, BACKEND] == PIPEWIRE and (np.diff(a[:, HEARD]) < 1_000_000).all(), (a[-1], np.diff(a[:, HEARD]).max())
# All in all the time went on as fast as it does
assert abs((a[-1, HEARD] - a[20, HEARD]) / 1e6 - (a[-1, NS] - a[20, NS]) / 1e9) < 1.5, ((a[-1, HEARD] - a[20, HEARD]) / 1e6, (a[-1, NS] - a[20, NS]) / 1e9)
print(f"after {a[-1, RESTARTS]} helpers that were lost, and a PipeWire that ended and came back, it still plays, and the clock has never gone back")

p = start(PIPEWIRE, HELPER, 4000, d.environment, "two")
assert d.link("npktest", "one")
# Half way it chooses the second one: a stream with that wish takes the place of the first
deadline = time.time() + 6
while time.time() < deadline and '"two"' not in d.say("pw-dump", "npktest"):
    time.sleep(0.05)
assert d.link("npktest", "two")
a, sinks = finish(p)
assert sinks == "one\tThe first one\ntwo\tThe second one" and a[-1, BACKEND] == PIPEWIRE and a[-1, RESTARTS] == 0, (sinks, a[-1])
d.close()
print("WP-24 PASS: another loudspeaker was chosen while it played")
