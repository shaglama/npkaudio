"""A PipeWire of its own, in a folder of its own, with a loudspeaker that nobody hears: no device of this machine and no session of its user is ever touched."""

import atexit
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

CONFIG = """
context.properties = { core.daemon = true core.name = pipewire-0 default.clock.rate = RATE default.clock.allowed-rates = [ RATE ] default.clock.quantum = QUANTUM default.clock.min-quantum = QUANTUM default.clock.max-quantum = QUANTUM support.dbus = false }
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert audio.adapt = audioconvert/libspa-audioconvert support.* = support/libspa-support }
context.modules = [
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-metadata }
    { name = libpipewire-module-spa-node-factory }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-access }
    { name = libpipewire-module-adapter }
    { name = libpipewire-module-link-factory }
]
stream.properties = { adapter.auto-port-config = { mode = dsp } }
context.objects = [
    { factory = metadata args = { metadata.name = default } }
    { factory = spa-node-factory args = { factory.name = support.node.driver node.name = Dummy-Driver node.group = pipewire.dummy priority.driver = 20000 } }
SINKS
]
"""
SINK = """    { factory = adapter args = { factory.name = support.null-audio-sink node.name = NAME node.description = "WORDS" media.class = Audio/Sink audio.position = [ FL FR ] adapter.auto-port-config = { mode = dsp monitor = true } } }
"""
CLIENT = """
context.properties = { support.dbus = false }
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert audio.adapt = audioconvert/libspa-audioconvert support.* = support/libspa-support }
context.modules = [
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-adapter }
    { name = libpipewire-module-metadata }
]
stream.properties = { adapter.auto-port-config = { mode = dsp } }
"""


def missing() -> str:
    """Which program isn't here, or nothing"""
    return ", ".join(name for name in ("pipewire", "pw-link", "pw-record") if not shutil.which(name))


class Daemon:
    def __init__(self, rate: int = 48000, quantum: int = 1024, sinks: tuple = (("one", "The first one"),)) -> None:
        # The path of a socket can't be long
        self.folder = Path(tempfile.mkdtemp(prefix="npkaudio-pw-", dir="/tmp"))
        atexit.register(self.close)
        sinks = "".join(SINK.replace("NAME", name).replace("WORDS", words) for name, words in sinks)
        for name, text in ("pipewire", CONFIG.replace("SINKS", sinks).replace("RATE", str(rate)).replace("QUANTUM", str(quantum))), ("client", CLIENT):
            (self.folder / f"{name}.conf").write_text(text)
        self.environment = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "XDG_RUNTIME_DIR": str(self.folder), "XDG_CONFIG_HOME": str(self.folder), "PIPEWIRE_CONFIG_DIR": str(self.folder), "LC_ALL": "C",
                            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere", "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nowhere"}
        self.log = open(self.folder / "log", "wb")
        self.process, self.others = None, []
        self.start()

    def start(self) -> None:
        self.process = subprocess.Popen(["pipewire", "-c", "pipewire.conf"], env=self.environment, stdout=self.log, stderr=self.log)
        for _ in range(100):
            if (self.folder / "pipewire-0").exists() and "playback_FL" in self.say("pw-link", "-i"):
                return
            time.sleep(0.05)
        raise AssertionError((self.folder / "log").read_text())

    def say(self, *command: str) -> str:
        return subprocess.run(command, env=self.environment, capture_output=True, text=True, timeout=20).stdout

    def link(self, source: str, sink: str, seconds: float = 5) -> bool:
        """Joins both channels of two nodes as soon as they are there; that is what a session manager would do"""
        until = time.time() + seconds
        while time.time() < until:
            out, into = self.say("pw-link", "-o"), self.say("pw-link", "-i")
            pairs = [(a, b) for side in ("FL", "FR") for a in re.findall(rf"^{re.escape(source)}:\S*_{side}$", out, re.M)[:1] for b in re.findall(rf"^{re.escape(sink)}:\S*_{side}$", into, re.M)[:1]]
            if len(pairs) == 2 and all(subprocess.run(["pw-link", a, b], env=self.environment, capture_output=True).returncode == 0 for a, b in pairs):
                return True
            time.sleep(0.02)
        return False

    def record(self, sink: str, file: Path) -> subprocess.Popen:
        p = subprocess.Popen(["pw-record", "-P", "{ node.name = ear node.autoconnect = false }", "--format", "f32", "--channels", "2", "--rate", "48000", file], env=self.environment, stdout=self.log, stderr=self.log)
        self.others.append(p)
        assert self.link(sink, "ear"), (self.say("pw-link", "-o"), self.say("pw-link", "-i"), (self.folder / "log").read_text()[-500:])
        return p

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(10)

    def close(self) -> None:
        for p in self.others:
            if p.poll() is None:
                p.terminate()
                p.wait(10)
        self.stop()
        shutil.rmtree(self.folder, ignore_errors=True)
