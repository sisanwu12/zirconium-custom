#!/usr/bin/python3
"""Advertise satellite's existing compositing support to legacy X11 clients.

Older xwayland-satellite does not own _NET_WM_CM_S0, so Fcitx chooses an
opaque visual. Newer satellite already owns it; never replace that owner.
"""

import argparse
import ctypes as C
import os
import signal
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if "niri" not in os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":"):
        parser.error("This compatibility helper is only for niri with xwayland-satellite")

    x = C.CDLL("libX11.so.6")
    pointer, window = C.c_void_p, C.c_ulong
    functions = {
        "XOpenDisplay": ([C.c_char_p], pointer),
        "XDefaultRootWindow": ([pointer], window),
        "XDefaultScreen": ([pointer], C.c_int),
        "XInternAtom": ([pointer, C.c_char_p, C.c_int], window),
        "XGetSelectionOwner": ([pointer, window], window),
        "XCreateSimpleWindow": ([pointer, window, C.c_int, C.c_int, C.c_uint,
                                 C.c_uint, C.c_uint, window, window], window),
        "XSetSelectionOwner": ([pointer, window, window, window], C.c_int),
        "XStoreName": ([pointer, window, C.c_char_p], C.c_int),
        "XGrabServer": ([pointer], C.c_int),
        "XUngrabServer": ([pointer], C.c_int),
        "XSync": ([pointer, C.c_int], C.c_int),
        "XPending": ([pointer], C.c_int),
        "XNextEvent": ([pointer, pointer], C.c_int),
        "XCloseDisplay": ([pointer], C.c_int),
    }
    for name, (arguments, result) in functions.items():
        function = getattr(x, name)
        function.argtypes, function.restype = arguments, result

    display = x.XOpenDisplay(None)
    if not display:
        raise RuntimeError("Cannot connect to XWayland")
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        atom = x.XInternAtom(display, f"_NET_WM_CM_S{x.XDefaultScreen(display)}".encode(), 0)
        if args.check:
            owner = x.XGetSelectionOwner(display, atom)
            print(f"Compositor selection owner: {owner:#x}" if owner else
                  "Compositor selection is missing; legacy clients cannot detect transparency")
            return

        # Check and claim atomically. Never steal a selection from a compositor.
        x.XGrabServer(display)
        try:
            owner = x.XGetSelectionOwner(display, atom)
            if owner:
                print(f"Compositor already advertised by {owner:#x}; no workaround needed", flush=True)
                return
            root = x.XDefaultRootWindow(display)
            owner = x.XCreateSimpleWindow(display, root, -1, -1, 1, 1, 0, 0, 0)
            x.XStoreName(display, owner, b"xwayland-satellite compositing compatibility")
            x.XSetSelectionOwner(display, atom, owner, 0)
        finally:
            x.XUngrabServer(display)
            x.XSync(display, 0)
        if x.XGetSelectionOwner(display, atom) != owner:
            raise RuntimeError("Could not advertise compositing support")
        print(f"Advertising satellite compositing support via {owner:#x}", flush=True)

        # Fcitx monitors the selection with XFixes and recreates its ARGB window.
        # Keep the unmapped owner window alive; exit if another owner takes over.
        import select
        x.XConnectionNumber.argtypes, x.XConnectionNumber.restype = [pointer], C.c_int
        event = (C.c_long * 24)()
        while not stopped:
            if x.XPending(display):
                x.XNextEvent(display, C.byref(event))
                if C.cast(C.byref(event), C.POINTER(C.c_int))[0] == 29:  # SelectionClear
                    print("Compositor selection taken over; compatibility helper exiting", flush=True)
                    break
            else:
                select.select([x.XConnectionNumber(display)], [], [], 1)
    finally:
        x.XCloseDisplay(display)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
