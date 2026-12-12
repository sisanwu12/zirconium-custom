#!/usr/bin/env python3
"""Synchronize an actual rendered first frame to DMS's backgrounds and palette."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import tomllib

HOME = Path.home()
STATE = HOME / ".local/state/we-layerd-desktop"
SNAPSHOT = STATE / "active-static-settings.json"
SETTINGS = HOME / ".config/dms/settings.json"
SESSION = HOME / ".local/state/dms/session.json"
THEME_KEYS = ("currentThemeName", "currentThemeCategory", "matugenSeedColor")
STATIC_SESSION_KEYS = ("wallpaperPath", "wallpaperPathLight", "wallpaperPathDark",
                       "monitorWallpapers", "monitorWallpapersLight", "monitorWallpapersDark")
# The hook inherits AppImage library paths. Host tools must use host libraries.
ENV = {k: v for k, v in os.environ.items()
       if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD") and not k.startswith("GST_")}


def run(*args):
    return subprocess.run([str(a) for a in args], check=True, capture_output=True,
                          text=True, timeout=15, env=ENV).stdout.strip()


def write(path, value):
    tmp = path.with_name(path.name + ".theme-sync-tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.chmod(0o600)
    tmp.replace(path)


def capture_request(source):
    if not SNAPSHOT.exists():
        return None, ""
    status = run(HOME / ".local/bin/we-layerd", "ctl", "status")
    config = tomllib.loads(status.split("\n[orchestrator]", 1)[0])
    # Each output has its own runtime/presentation tables. The source in the
    # global renderer table can be an old fallback, unrelated to the output.
    for block in re.split(r"(?m)^\[runtime\]\n", status)[1:]:
        output = tomllib.loads("[runtime]\n" + block)
        runtime = output["runtime"]
        value = runtime.get("source", "")
        if value and Path(value).expanduser().resolve() == source:
            request = build_request(source, config, output["presentation"])
            return request, runtime["output_name"]
    return None, ""


def build_request(source, config, presentation):
    app = (HOME / ".local/opt/we-layerd/current").resolve()
    install = json.loads((app / "install.json").read_text())
    if install["version"] != "0.2.10":
        raise ValueError("First-frame ABI adapter requires we-layerd 0.2.10; update adapter first")
    project = json.loads((source / "project.json").read_text())
    if project.get("type", "").lower() not in ("scene", "video"):
        raise ValueError("First-frame export currently supports scene/video projects")
    renderer = config["renderer"]
    profile = config.get("wallpapers", {}).get(source.name, {})
    options = json.loads(renderer.get("options_json") or "{}")
    options.setdefault("version", 1)
    scene = options.setdefault("scene", {})
    scene["userProperties"] = profile.get("user_properties", {})
    scene.setdefault("audio", {})["forceLoop"] = config.get("general", {}).get("force_scene_audio_loop", False)
    # Include content metadata and all rendering properties in the PNG cache key.
    # No preview is read; a tiny/missing workshop preview has no effect.
    files = [(str(p.relative_to(source)), p.stat().st_size, p.stat().st_mtime_ns)
             for p in sorted(source.iterdir()) if p.is_file()]
    return {
        "adapter": 1, "renderer_sha256": install["sha256"],
        "library": str(app / "AppDir/usr/lib/libwallpaper-engine-renderer.so"),
        "cache": str(HOME / ".cache/we-layerd/first-frame-renderer"),
        "source": str(source), "assets": renderer["assets_path"], "files": files,
        "width": presentation.get("last_frame_width") or presentation["render_width"],
        "height": presentation.get("last_frame_height") or presentation["render_height"],
        "fps": max(1, min(profile.get("fps", 60), renderer.get("max_fps") or renderer.get("fps", 60), 360)),
        "speed": profile.get("speed", 1.0), "msaa": max(1, profile.get("msaa_samples", 1)),
        "fill": {"cover": 0, "stretch": 1, "fit": 2, "center": 3}[profile.get("fill_mode", "cover")],
        "rotation": {"deg0": 0, "deg90": 90, "deg180": 180, "deg270": 270}[profile.get("rotation_degrees", "deg0")],
        "options": options,
    }


def png_from_bgra(raw, metadata, rotation, destination):
    args = ["/usr/bin/magick", "-size", f'{metadata["width"]}x{metadata["height"]}',
            "-depth", "8", "BGRA:" + str(raw), "-alpha", "off"]
    # The ABI leaves pixels unrotated; the Wayland consumer normally applies it.
    if rotation:
        args += ["-rotate", str(rotation)]
    run(*args, "-strip", "PNG:" + str(destination))


def rendered_still(request):
    digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    directory = STATE / "wallpaper-stills"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f'{Path(request["source"]).name}-frame-{digest[:20]}.png'
    # Separate from theme-sync.lock: a slow shader compile must not block
    # ExecStopPost restoring the user's DMS desktop and theme.
    with (STATE / "frame-capture.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not destination.exists():
            app = Path(request["library"]).parents[2]
            env = dict(ENV, LD_LIBRARY_PATH=f"{app}/usr/lib:{app}/usr/lib/we-layerd/dxc",
                       GST_REGISTRY_REUSE_PLUGIN_SCANNER="no",
                       GST_PLUGIN_SYSTEM_PATH_1_0=f"{app}/usr/lib/gstreamer-1.0",
                       GST_PLUGIN_PATH_1_0=f"{app}/usr/lib/gstreamer-1.0",
                       GST_PLUGIN_SCANNER_1_0=f"{app}/usr/lib/gstreamer1.0/gstreamer-1.0/gst-plugin-scanner",
                       GST_REGISTRY_1_0=str(HOME / ".cache/we-layerd/gstreamer-appimage-registry.bin"))
            with tempfile.TemporaryDirectory(prefix=".frame-", dir=directory) as work:
                work = Path(work)
                input_path, raw, metadata = work / "request.json", work / "frame.bgra", work / "frame.json"
                input_path.write_text(json.dumps(request))
                worker = HOME / ".local/libexec/we-layerd/capture-frame.py"
                with (STATE / "last-frame-export.log").open("w") as log:
                    subprocess.run(["/usr/bin/python3", str(worker), str(input_path), str(raw), str(metadata)],
                                   env=env, check=True, stdout=log, stderr=log, timeout=30)
                frame = json.loads(metadata.read_text())
                temporary = work / "frame.png"
                png_from_bgra(raw, frame, request["rotation"], temporary)
                temporary.chmod(0o644)
                temporary.replace(destination)
                write(destination.with_suffix(".json"), {"request": request, "frame": frame})
    return destination


def apply_still(still, output):
    # DMS notifies session readiness before every optional plugin necessarily
    # finishes loading. Avoid restarting DMS or editing its generated files.
    for attempt in range(20):
        try:
            reply = run("/usr/bin/dms", "ipc", "call", "we-wallpaper-sync", "apply", still, output)
            if reply == "SUCCESS":
                return
            raise ValueError(f"DMS static image sync refused: {reply}")
        except subprocess.CalledProcessError:
            if attempt == 19:
                raise
            time.sleep(0.2)


def sync():
    raw = os.environ.get("WE_LAYERD_SOURCE", "")
    if not raw:
        raise ValueError("WE_LAYERD_SOURCE is missing; run this script through the wallpaper hook")
    source = Path(raw).expanduser().resolve()
    STATE.mkdir(parents=True, exist_ok=True)
    request, output = capture_request(source)
    if request is None:
        print("Theme sync skipped: wallpaper no longer active")
        return
    still = rendered_still(request)
    settings = json.loads(SETTINGS.read_text())
    args = ["/usr/bin/matugen", "image", str(still), "--dry-run", "--json", "hex"]
    mode = settings.get("matugenSourceMode", "dominant")
    if mode in ("darkness", "lightness", "saturation", "less-saturation", "value"):
        args += ["--prefer", mode]
    else:
        args += ["--source-color-index", "0"]
    palette = json.loads(run(*args))
    color = palette["colors"]["source_color"]["default"]["color"].lower()
    if not re.fullmatch(r"#[0-9a-f]{6}", color):
        raise ValueError("Matugen returned an invalid seed color")
    with (STATE / "theme-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current, current_output = capture_request(source)
        if current != request or current_output != output:
            print("Theme sync skipped: wallpaper/settings changed during frame export")
            return
        settings = json.loads(SETTINGS.read_text())
        # Migrate an already-active snapshot made before theme sync was installed.
        original = json.loads(SNAPSHOT.read_text())
        for key in THEME_KEYS:
            original["settings"].setdefault(key, {"present": key in settings,
                                                  "value": settings.get(key)})
        original["settings"].setdefault("lockScreenWallpaperPath", {
            "present": "lockScreenWallpaperPath" in settings,
            "value": settings.get("lockScreenWallpaperPath")})
        session = json.loads(SESSION.read_text())
        for key in STATIC_SESSION_KEYS:
            original["session"].setdefault(key, {"present": key in session,
                                                 "value": session.get(key)})
        write(SNAPSHOT, original)
        apply_still(still, output)
        changes = {"matugenSeedColor": color, "currentThemeCategory": "dynamic",
                   "currentThemeName": "dynamic"}
        for key, value in changes.items():
            current = json.loads(run("/usr/bin/dms", "ipc", "call", "settings", "get", key))
            if current != value:
                reply = run("/usr/bin/dms", "ipc", "call", "settings", "set", key, value)
                if reply != "SETTINGS_SET_SUCCESS":
                    raise ValueError(f"DMS refused {key}: {reply}")
        write(STATE / "theme-sync.json", {"source": str(source), "method": "renderer-first-frame",
                                         "seed": color, "static_image": str(still),
                                         "width": request["width"], "height": request["height"]})
        print(f'DMS first frame {request["width"]}x{request["height"]}, seed {color}, wallpaper {source.name}')


if __name__ == "__main__":
    try:
        sync()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"Theme sync failed: {error}", file=sys.stderr)
        sys.exit(1)
