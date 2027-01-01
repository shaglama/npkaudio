"""libFLAC, as a second opinion: decodes a file into its samples."""

import ctypes
from ctypes import POINTER, c_char_p, c_int, c_int32, c_size_t, c_ubyte, c_uint32, c_void_p
from pathlib import Path
import tempfile

import suite            # says where numpy is
import numpy as np

lib = next(lib for name in ("libFLAC.so.14", "libFLAC.so.12", "libFLAC.so.8") for lib in [suite.library(name)] if lib)
lib.FLAC__stream_decoder_new.restype = c_void_p
WRITE = ctypes.CFUNCTYPE(c_int, c_void_p, POINTER(c_uint32), POINTER(POINTER(c_int32)), c_void_p)
SKIP = ctypes.CFUNCTYPE(None, c_void_p, c_void_p, c_void_p)
ERROR = ctypes.CFUNCTYPE(None, c_void_p, c_int, c_void_p)


def decoded(file: bytes) -> tuple[np.ndarray, int, int]:
    """Samples (moments, channels), the rate and how many bits they have"""
    parts, errors, said = [], [], []

    def write(_, frame, buffer, __) -> int:
        block, rate, channels, _, bits = frame[:5]          # the beginning of FLAC__FrameHeader
        parts.append(np.stack([np.ctypeslib.as_array(buffer[c], (block,)).copy() for c in range(channels)], -1))
        said[:] = [rate, bits]
        return 0

    d = c_void_p(lib.FLAC__stream_decoder_new())
    callbacks = WRITE(write), SKIP(lambda *_: None), ERROR(lambda _, status, __: errors.append(status))
    with tempfile.NamedTemporaryFile(suffix=".flac") as f:
        f.write(file)
        f.flush()
        lib.FLAC__stream_decoder_set_md5_checking(d, 1)
        assert lib.FLAC__stream_decoder_init_file(d, c_char_p(f.name.encode()), *callbacks, None) == 0
        assert lib.FLAC__stream_decoder_process_until_end_of_stream(d) and not errors, errors
        assert lib.FLAC__stream_decoder_finish(d), "libFLAC finds another checksum"
    lib.FLAC__stream_decoder_delete(d)
    return np.concatenate(parts), *said


def packets(file: bytes) -> tuple[bytes, list[bytes]]:
    """The metadata of a file, as other containers keep it, and its frames"""
    at = 4
    while True:
        last, n = file[at] >> 7, int.from_bytes(file[at + 1:at + 4])
        at += 4 + n
        if last:
            break
    places = []
    k = at
    while (k := file.find(b"\xff\xf8", k)) >= 0:
        head = file[k:k + 16]
        size = 4 + (1 if head[4] < 0x80 else 2 if head[4] < 0xE0 else 3 if head[4] < 0xF0 else 4) + {6: 1, 7: 2}.get(head[2] >> 4, 0) + {12: 1, 13: 2, 14: 2}.get(head[2] & 15, 0)
        v = 0
        for b in head[:size]:
            v ^= b
            for _ in range(8):
                v = (v << 1 ^ 7) & 255 if v & 128 else v << 1
        if v == file[k + size]:
            places.append(k)
        k += 2
    return file[:at], [file[a:b] for a, b in zip(places, [*places[1:], len(file)])]
