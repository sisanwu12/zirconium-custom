#!/usr/bin/env python3
"""Switch DMS wallpaper ownership while preserving unrelated shell settings."""
import argparse
from datetime import datetime
import fcntl
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tomllib

HOME = Path.home()
STATE = HOME / ".local/state/we-layerd-desktop"
SETTINGS = HOME / ".config/dms/settings.json"
SESSION = HOME / ".local/state/dms/session.json"
CONFIG = HOME / ".config/we-layerd/config.toml"
SNAPSHOT = STATE / "active-static-settings.json"
SETTING_KEYS = ("screenPreferences", "blurredWallpaperLayer", "blurWallpaperOnOverview",
                "currentThemeName", "currentThemeCategory", "matugenSeedColor",
                "lockScreenWallpaperPath")
SESSION_KEYS = ("wallpaperCyclingEnabled", "monitorCyclingSettings", "wallpaperPath",
                "wallpaperPathLight", "wallpaperPathDark", "monitorWallpapers",
                "monitorWallpapersLight", "monitorWallpapersDark")


def run(*args, check=True):
    return subprocess.run([str(x) for x in args], check=check, capture_output=True, text=True, timeout=20)


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".we-layerd-tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o600)
    tmp.replace(path)


def select(data, keys):
    return {k: {"present": k in data, "value": data.get(k)} for k in keys}


def dms_ready():
    result = run("dms", "ipc", "call", "settings", "get", "screenPreferences", check=False)
    if result.returncode:
        return False
    try:
        return isinstance(json.loads(result.stdout), dict)
    except ValueError:
        return False


def external():
    # Account content must exist before suppressing the working static wallpaper.
    cfg = tomllib.loads(CONFIG.read_text())
    renderer = cfg.get("renderer", {})
    assets = Path(renderer.get("assets_path", "")).expanduser()
    source = renderer.get("source", "")
    sources = [source] if source else []
    sources += [v["source"] for v in cfg.get("outputs", {}).values() if v.get("source")]
    sources += [i["source"] for p in cfg.get("playlists", {}).get("definitions", {}).values()
                for i in p.get("items", []) if i.get("source")]
    if not renderer.get("assets_path") or not assets.is_dir():
        raise SystemExit("Wallpaper Engine assets are missing; static wallpaper remains active")
    if not any((Path(s).expanduser() / "project.json").is_file() for s in sources):
        raise SystemExit("No downloaded wallpaper is configured; static wallpaper remains active")
    deadline = time.monotonic() + 20
    while not dms_ready():
        if time.monotonic() >= deadline:
            raise SystemExit("DMS IPC not ready; static wallpaper settings remain unchanged")
        time.sleep(0.2)
    settings, session = load(SETTINGS), load(SESSION)
    if not SNAPSHOT.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = STATE / ("backup-" + stamp)
        backup.mkdir(parents=True)
        for path in (SETTINGS, SESSION, HOME / ".config/dms/plugin_settings.json"):
            if path.exists():
                shutil.copy2(path, backup / path.name)
        plugins = run("dms", "ipc", "call", "plugins", "list").stdout
        # Plugin status is stored separately by DMS and queried again below.
        (backup / "plugins.txt").write_text(plugins)
        plugin_data = load(HOME / ".config/dms/plugin_settings.json")
        write(SNAPSHOT, {"settings": select(settings, SETTING_KEYS),
                         "session": select(session, SESSION_KEYS),
                         "carousel_enabled": plugin_data.get("wallpaperCarousel", {}).get("enabled", False),
                         "backup": str(backup)})
    run("dms", "ipc", "call", "wallpaperCarousel", "close", check=False)
    for plugin in ("wallpaperCarousel", "linuxWallpaperEngine"):
        run("dms", "ipc", "call", "plugins", "disable", plugin)
    # screenPreferences is an object; this DMS version deliberately rejects objects
    # over IPC. Its user settings file supports atomic external edits and hot reload.
    settings = load(SETTINGS)
    settings.setdefault("screenPreferences", {})["wallpaper"] = []
    settings["blurredWallpaperLayer"] = False
    settings["blurWallpaperOnOverview"] = False
    write(SETTINGS, settings)
    session = load(SESSION)
    session["wallpaperCyclingEnabled"] = False
    for value in session.get("monitorCyclingSettings", {}).values():
        value["enabled"] = False
    write(SESSION, session)
    for _ in range(30):
        result = run("dms", "ipc", "call", "settings", "get", "screenPreferences")
        if json.loads(result.stdout).get("wallpaper") == []:
            print("DMS external wallpaper mode active")
            return
        time.sleep(0.1)
    raise SystemExit("DMS did not acknowledge external wallpaper mode")


def restore():
    with (STATE / "theme-sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _restore()


def _restore():
    if not SNAPSHOT.exists():
        print("DMS settings already restored")
        return
    original = load(SNAPSHOT)
    settings = load(SETTINGS)
    old = original["settings"].get("screenPreferences", {})
    # Only restore wallpaper display selection; retain changes to panel/lockscreen.
    prefs = settings.setdefault("screenPreferences", {})
    if old.get("present") and "wallpaper" in (old.get("value") or {}):
        prefs["wallpaper"] = old["value"]["wallpaper"]
    else:
        prefs.pop("wallpaper", None)
    if not prefs and not old.get("present"):
        settings.pop("screenPreferences", None)
    for key in SETTING_KEYS[1:]:
        value = original["settings"].get(key)
        if value is None:
            continue
        if value["present"]:
            settings[key] = value["value"]
        else:
            settings.pop(key, None)
    write(SETTINGS, settings)
    session = load(SESSION)
    for key, value in original["session"].items():
        if value["present"]:
            session[key] = value["value"]
        else:
            session.pop(key, None)
    write(SESSION, session)
    ready = dms_ready()
    if ready and "wallpaperPath" in original["session"]:
        values = {}
        for key, value in original["session"].items():
            default = ({} if key.startswith("monitor") else
                       False if key == "wallpaperCyclingEnabled" else "")
            values[key] = value["value"] if value["present"] else default
        result = run("dms", "ipc", "call", "we-wallpaper-sync", "restore",
                     json.dumps(values), check=False)
        if result.returncode or result.stdout.strip() != "SUCCESS":
            raise SystemExit("DMS wallpaper restore IPC failed; original recovery snapshot retained")
    if original.get("carousel_enabled"):
        result = run("dms", "ipc", "call", "plugins", "enable", "wallpaperCarousel",
                     check=False) if ready else None
        if result is None or result.returncode:
            # Shutdown can make IPC unavailable. Restore the persisted plugin
            # state so the next DMS startup still loads the original carousel.
            path = HOME / ".config/dms/plugin_settings.json"
            plugins = load(path)
            plugins.setdefault("wallpaperCarousel", {})["enabled"] = True
            write(path, plugins)
    expected = settings.get("screenPreferences", {}).get("wallpaper", ["all"])
    for _ in range(30 if ready else 0):
        result = run("dms", "ipc", "call", "settings", "get", "screenPreferences")
        if json.loads(result.stdout).get("wallpaper", ["all"]) == expected:
            break
        time.sleep(0.1)
    else:
        if ready:
            raise SystemExit("DMS has not acknowledged static settings; recovery snapshot retained")
    SNAPSHOT.unlink()
    print("Original DMS static wallpaper, cycling and overview settings restored")


def verify():
    """A live daemon can still have failed output workers; require presented frames."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status = run(HOME / ".local/bin/we-layerd", "ctl", "status", check=False)
        counts = re.findall(r"^presented = (\d+)$", status.stdout, re.M)
        widths = re.findall(r"^render_width = (\d+)$", status.stdout, re.M)
        errors = re.findall(r'^last_error = "(.*)"$', status.stdout, re.M)
        if (status.returncode == 0 and counts and widths
                and all(int(x) >= 3 for x in counts)
                and all(int(x) > 0 for x in widths) and not any(errors)):
            print("Wallpaper is presenting frames on all active outputs")
            return
        time.sleep(0.5)
    raise SystemExit("Wallpaper did not present frames within 20s; restoring static wallpaper")


def main():
    global CONFIG
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("dynamic", "static", "external", "restore-settings", "verify", "status"))
    parser.add_argument("--config", type=Path, default=CONFIG,
                        help="config to validate for external mode (default: normal we-layerd config)")
    args = parser.parse_args()
    CONFIG = args.config
    STATE.mkdir(parents=True, exist_ok=True)
    if args.mode == "external":
        external()
    elif args.mode == "restore-settings":
        restore()
    elif args.mode == "verify":
        verify()
    elif args.mode == "dynamic":
        result = run("systemctl", "--user", "start", "we-layerd.service", check=False)
        if result.returncode:
            restore()
            raise SystemExit(result.stderr)
        print("Wallpaper started; login autostart is unchanged")
    elif args.mode == "static":
        run("systemctl", "--user", "disable", "--now", "we-layerd.service", check=False)
        run(HOME / ".local/bin/we-layerd", "ctl", "stop", check=False)
        restore()
    else:
        for command in (("systemctl", "--user", "is-enabled", "we-layerd.service"),
                        (HOME / ".local/bin/we-layerd", "ctl", "status")):
            result = run(*command, check=False)
            print(result.stdout or result.stderr, end="")
        print("DMS external mode:", SNAPSHOT.exists())


if __name__ == "__main__":
    try:
        main()
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
