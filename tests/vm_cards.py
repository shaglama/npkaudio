#!/usr/bin/env python3
"""WP-AUD-07 to 10 on a real kernel (AT-AUD-05, 08): a virtual machine whose only program is tests/vm_cards.npk plays on ALSA's cards without hardware. What one end of the loop plays, the other one hears sample by sample; the
other card says how long it takes, and what happens when it runs dry. No sound device of this machine is used.

    NPKAUDIO_KERNEL=vmlinuz python3 tests/vm_cards.py

The kernel has to be the one that runs here, whose modules are in /lib/modules. Distributions let only root read it in /boot; `apt-get download linux-image-$(uname -r)` and `dpkg-deb -x` into ~/.cache/npkaudio/kernel/root give a
copy, which is found there. Without a kernel, QEMU or cpio there is nothing to run, and it says so."""

import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

import suite

KEPT = suite.CACHE / f"kernel/root/boot/vmlinuz-{platform.release()}"
KERNEL = Path(os.environ.get("NPKAUDIO_KERNEL", KEPT if KEPT.is_file() else f"/boot/vmlinuz-{platform.release()}"))
SOUND = Path("/lib/modules", platform.release(), "kernel/sound")
NAMES = "soundcore", "core/snd", "core/snd-timer", "core/snd-pcm", "drivers/snd-aloop", "drivers/snd-dummy"
drivers = [next(SOUND.glob(f"{name}.ko*"), None) for name in NAMES]
missing = [name for name in ("qemu-system-x86_64", "cpio") if not shutil.which(name)] + ["a kernel that can be read"] * (not os.access(KERNEL, os.R_OK)) + ["ALSA's modules"] * (None in drivers)
if missing:
    print(f"VM skipped: {', '.join(missing)} not found")
    sys.exit()

program = suite.Program(Path(__file__).with_suffix(".npk"))


def machine(level: str) -> str | None:
    """Everything once; None when the processors were so busy that the virtual machine itself stood still for a moment"""
    with tempfile.TemporaryDirectory(prefix="npkvm-") as folder:
        root = Path(folder, "root")
        root.mkdir()
        shutil.copy(f"{program.prefix}.{level}", root / "init")
        for i, module in enumerate(drivers):
            shutil.copy(module, root / f"driver{i}")
        with open(f"{folder}/initrd", "wb") as out:
            subprocess.run(["cpio", "-o", "-H", "newc", "--quiet"], cwd=root, input="\n".join(["init", *(f"driver{i}" for i in range(len(drivers)))]).encode(), stdout=out, check=True)
        fast = ["-enable-kvm", "-cpu", "host"] if os.access("/dev/kvm", os.R_OK | os.W_OK) else []
        said = subprocess.run(["qemu-system-x86_64", *fast, "-m", "512", "-smp", "2", "-kernel", KERNEL.resolve(), "-initrd", "initrd", "-append", "console=ttyS1 quiet panic=1", "-display", "none", "-no-reboot", "-net", "none",
                               "-serial", "file:line", "-serial", "file:log", "-audiodev", "none,id=nothing"], cwd=folder, capture_output=True, text=True, timeout=240)
        lines = Path(folder, "line").read_text(errors="replace").replace("\r", "").split("\n")
        log = Path(folder, "log").read_text(errors="replace")[-1500:]
    assert "END" in lines, (said.stderr[-500:], lines[-12:], log)
    assert [line for line in lines if line.startswith("driver")] == ["driver 0"] * len(drivers), lines
    found = {line.split()[0]: [int(v) for v in line.split()[1:]] for line in lines if line.split()[:1] and line.split()[0] in ("loop", "heard", "engine", "rest")}
    devices = [(line, lines[i + 1]) for i, line in enumerate(lines) if line.startswith("device ")]
    assert ("device 0 0", "Loopback, Loopback PCM") in devices and ("device 1 0", "Dummy, Dummy PCM") in devices, devices
    assert found["loop"] == [1, 1, 2, 48000, 256, 1024, 4], found
    count, first, same, gaps, waiting = found["heard"]
    if gaps or found["engine"][3] > 2:
        return None
    assert count >= 96000 and same == count - first and 0 < waiting <= 1024 + 256, found
    for line, rate in zip([line for line in lines if line.startswith("dummy")], (48000, 44100), strict=True):
        good, got, channels, size, gaps, ms, waiting = map(int, line.split()[1:])
        if gaps > 1:
            return None
        # A second, and the 200 ms in which it ran dry but for the 16 that it had
        assert good and got == rate and channels == 2 and gaps == 1 and 1120 < ms < 1300 and 0 < waiting <= 1024, line
    backend, priority, latency, gaps, rate, voice, voices, heard, ms = found["engine"]
    assert backend == 2 and priority == 2 and latency < 1100 and gaps <= 2 and rate == 48000 and voice == 1 and voices == 0 and abs(heard - ms) < 12000, found
    assert found["rest"] == [1, 1, 0, 0, 2], found
    return f"-{level}: {len(devices)} devices; {same} samples came through the loop as they were; a card that ran dry went on; the engine was heard {latency / 48:.0f} ms after it mixed, and gave the card back while it had nothing to play"


for level in "O2", "O0":
    said = next(filter(None, (machine(level) for _ in range(5))), None)
    assert said, "a gap each time"
    print(said)
print("VM PASS")
