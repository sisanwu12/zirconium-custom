#!/usr/bin/env python3
"""Export one offscreen frame using the bundled 0.2.10 renderer's C ABI.

Run in a separate, time-limited process with the AppImage's library paths.
ABI: renderer cc8b2c74db77e45598b15408def2d7ee149cdc4b,
include/wallpaper/abi/WeRenderer.h. No Wayland surface or desktop capture.
"""
import ctypes as C
import json
import os
from pathlib import Path
import sys
import time

U = C.c_uint32
P = C.c_void_p


class Plane(C.Structure):
    _fields_ = [("fd", C.c_int32), ("offset", U), ("stride", U)]


class Frame(C.Structure):
    _fields_ = [("size", U), ("version", U), ("kind", U), ("width", U), ("height", U),
                ("drm_fourcc", U), ("drm_modifier", C.c_uint64), ("n_planes", U),
                ("flags", U), ("serial", C.c_uint64), ("pts_ns", C.c_uint64),
                ("shm_stride", U), ("shm_size", U), ("planes", Plane * 4),
                ("buffer_id", U), ("reusable_buffer_mask", U)]


class Source(C.Structure):
    _fields_ = [("size", U), ("version", U), ("uri", C.c_char_p),
                ("assets_uri", C.c_char_p), ("fps", C.c_int32), ("speed", C.c_float),
                ("volume", C.c_float), ("muted", C.c_bool), ("options_json", C.c_char_p)]


class Config(C.Structure):
    _fields_ = [("size", U), ("version", U), ("width", U), ("height", U),
                ("enable_valid_layer", C.c_bool), ("prefer_dmabuf", C.c_bool),
                ("allow_shm_fallback", C.c_bool), ("msaa_samples", U),
                ("fill_mode", U), ("rotation_degrees", U)]


def packed_bgra(frame):
    """Copy the frame before release, removing any row padding."""
    row = frame.width * 4
    stride = frame.shm_stride
    required = stride * (frame.height - 1) + row
    if (frame.kind != 2 or frame.n_planes != 1 or frame.planes[0].fd < 0
            or not 0 < frame.width <= 16384 or not 0 < frame.height <= 16384
            or stride < row or required > frame.shm_size or required > 512 * 1024**2):
        raise ValueError("Invalid renderer SHM frame")
    data = os.pread(frame.planes[0].fd, required, frame.planes[0].offset)
    if len(data) != required:
        raise ValueError("Incomplete renderer SHM frame")
    return b"".join(data[y * stride:y * stride + row] for y in range(frame.height))


def capture(request, raw_path, metadata_path):
    library = C.CDLL(request["library"])
    functions = {
        "we_session_create_with_cache_path": ([C.c_char_p], P),
        "we_session_set_source": ([P, C.POINTER(Source)], C.c_int32),
        "we_session_set_render_config": ([P, C.POINTER(Config)], C.c_int32),
        "we_session_play": ([P], C.c_int32), "we_session_tick": ([P], C.c_int32),
        "we_session_acquire_frame": ([P, C.POINTER(Frame)], C.c_int32),
        "we_frame_release": ([C.POINTER(Frame)], None),
        "we_session_destroy": ([P], None),
    }
    for name, (args, result) in functions.items():
        function = getattr(library, name)
        function.argtypes, function.restype = args, result
    session = library.we_session_create_with_cache_path(request["cache"].encode())
    if not session:
        raise RuntimeError("Could not create offscreen renderer")

    def checked(code):
        if code != 0:
            raise RuntimeError(f"Renderer ABI call failed: {code}")

    source = Source(C.sizeof(Source), 1, request["source"].encode(),
                    request["assets"].encode(), request["fps"], request["speed"],
                    0.0, True, json.dumps(request["options"]).encode())
    config = Config(C.sizeof(Config), 1, request["width"], request["height"],
                    False, False, True, request["msaa"], request["fill"], request["rotation"])
    try:
        checked(library.we_session_set_source(session, C.byref(source)))
        checked(library.we_session_set_render_config(session, C.byref(config)))
        checked(library.we_session_play(session))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            checked(library.we_session_tick(session))
            frame = Frame()
            frame.size, frame.version, frame.buffer_id = C.sizeof(Frame), 1, 2**32 - 1
            code = library.we_session_acquire_frame(session, C.byref(frame))
            if code == 0:
                try:
                    if (frame.width, frame.height) != (request["width"], request["height"]):
                        raise ValueError("Renderer returned unexpected dimensions")
                    Path(raw_path).write_bytes(packed_bgra(frame))
                    Path(metadata_path).write_text(json.dumps({
                        "width": frame.width, "height": frame.height,
                        "serial": frame.serial, "pts_ns": frame.pts_ns,
                        "flags": frame.flags, "format": "BGRA",
                    }))
                    return
                finally:
                    library.we_frame_release(C.byref(frame))
            if code != 1:
                checked(code)
            time.sleep(0.01)
        raise TimeoutError("No offscreen frame within 20 seconds")
    finally:
        library.we_session_destroy(session)


if __name__ == "__main__":
    capture(json.loads(Path(sys.argv[1]).read_text()), sys.argv[2], sys.argv[3])
