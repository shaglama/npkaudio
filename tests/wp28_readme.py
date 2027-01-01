#!/usr/bin/env python3
"""WP-AUD-28: the example of the README compiles and plays what it says, and every function that it names is in the file that others import."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import suite
import numpy as np

import sndfile
from suite import ROOT, SCRIPTS

TEXT = (ROOT / "README.md").read_text()
FAILSAFE = (ROOT / "tests/wp24_live.npk").read_text()
FAILSAFE = FAILSAFE[FAILSAFE.index("func:failsafe"):]
[example] = re.findall(r"```nitpick\n(.*?)```", TEXT, re.S)
with tempfile.TemporaryDirectory(prefix="npkaudio-readme-") as folder:
    here = os.path.relpath(ROOT.parent, folder)
    # To nobody, for this machine may have loudspeakers; the rest is as it stands there
    quiet = example.replace("    AudioEngine:e =", "    c.backend = AudioBackend.Silent;\n    AudioEngine:e =")
    assert quiet != example
    (Path(folder) / "example.npk").write_text(f"""mod:example;
{quiet.replace('"../../', f'"{here}/')}
use "{here}/npkaudio/tools/files.npk".{{FileBytes, load_file}};
async func:main = int32(cstring[]:argv) {{
    if (argv.len < 2i64) {{ exit 2i32; }}
    FileBytes:file = raw load_file(string_from_bytes(argv[1i64].ptr, argv[1i64].len));
    Result<bool>:r = await listen(file.bytes[0i64...file.bytes.len], "");
    if (r.is_error) {{ exit 1i32; }}
    exit (is (r.value) : 0i32 : 4i32);
}};
{FAILSAFE}""")
    subprocess.run([SCRIPTS / "build.sh", "-o", folder, f"{folder}/example.npk"], check=True, stdout=subprocess.DEVNULL)
    x = np.sin(np.arange(48000) / 20)[:, None] * 0.2
    # No service of this machine is asked for anything
    nobody = {"DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nowhere", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere"}
    for level in "O0", "O2":
        for kind, container in ("PcmS16", sndfile.WAV), ("PcmS24", sndfile.FLAC), ("Opus", sndfile.OGG):
            (Path(folder) / "sound").write_bytes(sndfile.write(x, 48000, kind, container))
            began = time.time()
            subprocess.run([f"{folder}/example.{level}", f"{folder}/sound"], env=nobody, check=True)
            # A second of the file, and 0.7 of the other sound
            assert 1.65 < time.time() - began < 4, (kind, time.time() - began)
        (Path(folder) / "sound").write_bytes(b"no sound at all")
        assert subprocess.run([f"{folder}/example.{level}", f"{folder}/sound"], env=nobody).returncode == 4

api = (ROOT / "src/api/npkaudio_api.npk").read_text()
start = TEXT.index("| The engine |")
named = set(re.findall(r"`([a-z]\w+)`", TEXT[start:TEXT.index("\n\n", start)]))
assert len(named) > 50, len(named)
for name in named:
    modules = [q for q in (ROOT / "src").rglob("*.npk") if re.search(rf"^pub (?:thread )?(?:async )?(?:func|struct|fixed \w+):{name}\b", q.read_text(), re.M)]
    assert any(re.search(rf'{q.stem}\.npk"\.(\*|{{[^}}]*\b{name}\b)', api) for q in modules), f"{name} is not in the API"
print(f"WP-28 PASS: the example of the README plays files of three kinds, and the {len(named)} names of its tables are there")
