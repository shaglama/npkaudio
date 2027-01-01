"""libopus 1.5.2, as a second opinion: what it makes of packets, and packets that it writes. It is built here from its source in C, so that it does the same on every machine."""

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import POINTER, byref, c_char_p, c_float, c_int, c_int32, c_ubyte, c_uint32, c_void_p

import fcntl
import os
from pathlib import Path
import re
import subprocess
import tempfile

import suite            # says where numpy is
import numpy as np

from assets import asset

FLAGS = "-O2 -w -fPIC -fwrapv -fvisibility=default -DOPUS_BUILD -DVAR_ARRAYS -DHAVE_LRINTF -DHAVE_LRINT -DPACKAGE_VERSION=\"1.5.2\"".split()


def built() -> Path:
    top = asset("libopus")
    [top] = [p for p in top.iterdir() if p.is_dir()]
    made = suite.CACHE / "libopus-1.5.2.so"
    made.parent.mkdir(parents=True, exist_ok=True)
    with open(made.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not made.is_file():
            lists = {name: re.findall(r"[\w/]+\.c", re.search(rf"^{name} *= *((?:.*\\\n)*.*)", "\n".join((top / f"{part}_sources.mk").read_text() for part in ("celt", "silk", "opus")), re.M)[1])
                     for name in ("CELT_SOURCES", "SILK_SOURCES", "SILK_SOURCES_FLOAT", "OPUS_SOURCES", "OPUS_SOURCES_FLOAT")}
            include = [f"-I{top / folder}" for folder in ("include", "celt", "silk", "silk/float", ".")]
            with tempfile.TemporaryDirectory(dir=suite.CACHE) as folder, ThreadPoolExecutor(min(8, os.cpu_count() or 2)) as pool:
                def compiled(name: str) -> str:
                    out = f"{folder}/{name.replace('/', '-')}.o"
                    subprocess.run(["gcc", *FLAGS, *include, "-c", top / name, "-o", out], check=True)
                    return out
                objects = list(pool.map(compiled, sorted({name for names in lists.values() for name in names})))
                subprocess.run(["gcc", "-shared", *objects, "-lm", "-o", f"{folder}/made.so"], check=True)
                os.replace(f"{folder}/made.so", made)
    return made


lib = ctypes.CDLL(str(built()))
for name in "opus_decoder_create", "opus_encoder_create", "opus_multistream_decoder_create", "opus_multistream_surround_encoder_create":
    getattr(lib, name).restype = c_void_p
lib.opus_strerror.restype = c_char_p
FLOATS = POINTER(c_float)
RANGE, RESET = 4031, 4028
LONGEST = 5760
AUDIO, VOIP, LOW_DELAY = 2049, 2048, 2051
SPEECH, BOTH, MUSIC = 1000, 1001, 1002          # OPUS_SET_FORCE_MODE, which its own tests use


def good(code: int) -> int:
    assert code >= 0, lib.opus_strerror(code).decode()
    return code


class Decoder:
    def __init__(self, channels: int = 2) -> None:
        code = c_int()
        self.channels, self.it = channels, c_void_p(lib.opus_decoder_create(48000, channels, byref(code)))
        good(code.value)
        self.out = np.zeros((LONGEST, channels), np.float32)

    def __del__(self) -> None:
        lib.opus_decoder_destroy(self.it)

    def proof(self) -> int:
        v = c_uint32()
        good(lib.opus_decoder_ctl(self.it, RANGE, byref(v)))
        return v.value

    def decode(self, packet: bytes | None, n: int = LONGEST, spare: bool = False) -> np.ndarray | None:
        """Samples with two channels, 1.0 for full scale; or None when it is refused. Without a packet, n samples of something that was lost; with `spare`, what the packet knows of the one before it"""
        got = lib.opus_decode_float(self.it, packet, len(packet or b""), self.out.ctypes.data_as(FLOATS), n, int(spare))
        return None if got < 0 else self.out[:got].astype(np.float64) @ (np.eye(2) if self.channels == 2 else np.ones((1, 2)))


class Encoder:
    SETTINGS = dict(bitrate=4002, bandwidth=4008, vbr=4006, complexity=4010, fec=4012, loss=4014, dtx=4016, constrained=4020, force_channels=4022, signal=4024, mode=11002, lsb_depth=4036, duration=4040, no_phase_inversion=4046)

    def __init__(self, channels: int, use: int = AUDIO) -> None:
        code = c_int()
        self.channels, self.it = channels, c_void_p(lib.opus_encoder_create(48000, channels, use, byref(code)))
        good(code.value)

    def __del__(self) -> None:
        lib.opus_encoder_destroy(self.it)

    def set(self, **settings: int) -> None:
        for name, value in settings.items():
            good(lib.opus_encoder_ctl(self.it, self.SETTINGS[name], c_int32(value)))

    def proof(self) -> int:
        v = c_uint32()
        good(lib.opus_encoder_ctl(self.it, RANGE, byref(v)))
        return v.value

    def encode(self, samples: np.ndarray, most: int = 1500) -> bytes:
        samples = np.ascontiguousarray(samples, np.float32)
        assert samples.shape[1] == self.channels
        out = (c_ubyte * most)()
        return bytes(out[:good(lib.opus_encode_float(self.it, samples.ctypes.data_as(FLOATS), len(samples), out, most))])


class Surround:
    """Several streams in one packet, for 1 to 8 channels in the order of Vorbis"""

    def __init__(self, channels: int, family: int = 1) -> None:
        code, streams, pairs, mapping = c_int(), c_int(), c_int(), (c_ubyte * 255)()
        self.channels = channels
        self.encoder = c_void_p(lib.opus_multistream_surround_encoder_create(48000, channels, family, byref(streams), byref(pairs), mapping, AUDIO, byref(code)))
        good(code.value)
        self.streams, self.pairs, self.mapping = streams.value, pairs.value, bytes(mapping[:channels])
        self.decoder = c_void_p(lib.opus_multistream_decoder_create(48000, channels, self.streams, self.pairs, mapping, byref(code)))
        good(code.value)

    def __del__(self) -> None:
        lib.opus_multistream_encoder_destroy(self.encoder)
        lib.opus_multistream_decoder_destroy(self.decoder)

    def set(self, **settings: int) -> None:
        for name, value in settings.items():
            good(lib.opus_multistream_encoder_ctl(self.encoder, Encoder.SETTINGS[name], c_int32(value)))

    def encode(self, samples: np.ndarray, most: int = 12000) -> bytes:
        samples = np.ascontiguousarray(samples, np.float32)
        out = (c_ubyte * most)()
        return bytes(out[:good(lib.opus_multistream_encode_float(self.encoder, samples.ctypes.data_as(FLOATS), len(samples), out, most))])

    def decode(self, packet: bytes) -> np.ndarray:
        out = np.zeros((LONGEST, self.channels), np.float32)
        return out[:good(lib.opus_multistream_decode_float(self.decoder, packet, len(packet), out.ctypes.data_as(FLOATS), LONGEST, 0))].astype(np.float64)
