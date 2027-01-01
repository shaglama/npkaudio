"""libsndfile, as a second opinion: reads and writes WAV and Ogg files."""

import ctypes
from ctypes import POINTER, Structure, byref, c_char_p, c_double, c_int, c_int64, c_void_p
from pathlib import Path
import tempfile

import suite            # says where numpy is
import numpy as np

lib = suite.library("libsndfile.so.1")
READ, WRITE = 0x10, 0x20
WAV, RF64, WAVEX, OGG, FLAC = 0x010000, 0x220000, 0x130000, 0x200000, 0x170000
KINDS = {"PcmU8": 5, "PcmS16": 2, "PcmS24": 3, "PcmS32": 4, "PcmF32": 6, "PcmF64": 7, "Adpcm": 0x12, "Opus": 0x64}


class Info(Structure):
    _fields_ = [("frames", c_int64), ("rate", c_int), ("channels", c_int), ("format", c_int), ("sections", c_int), ("seekable", c_int)]


lib.sf_open.restype = c_void_p
lib.sf_open.argtypes = [c_char_p, c_int, POINTER(Info)]
for name in "sf_readf_double", "sf_writef_double":
    getattr(lib, name).argtypes = [c_void_p, POINTER(c_double), c_int64]
    getattr(lib, name).restype = c_int64
lib.sf_command.argtypes = [c_void_p, c_int, c_void_p, c_int]
lib.sf_close.argtypes = [c_void_p]


def read(file: bytes, suffix: str = ".wav") -> tuple[np.ndarray, int]:
    """Samples (moments, channels) from -1 to 1, and the rate"""
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(file)
        f.flush()
        info = Info()
        h = lib.sf_open(f.name.encode(), READ, byref(info))
        assert h, "libsndfile can't open it"
        x = np.empty((info.frames, info.channels))
        assert lib.sf_readf_double(h, x.ctypes.data_as(POINTER(c_double)), info.frames) == info.frames
        lib.sf_close(h)
    return x, info.rate


def write(x: np.ndarray, rate: int, kind: str, container: int = WAV) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        info = Info(0, rate, x.shape[1], container | KINDS[kind], 0, 0)
        h = lib.sf_open(f.name.encode(), WRITE, byref(info))
        assert h, (kind, container)
        x = np.ascontiguousarray(x, float)
        assert lib.sf_writef_double(h, x.ctypes.data_as(POINTER(c_double)), len(x)) == len(x)
        lib.sf_close(h)
        return Path(f.name).read_bytes()
