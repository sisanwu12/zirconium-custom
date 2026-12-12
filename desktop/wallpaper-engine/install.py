#!/usr/bin/env python3
"""Install a checksum-verified upstream AppImage without changing the OS image."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import tomllib
from datetime import datetime


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="0.2.10")
    parser.add_argument("--download-dir", type=Path)
    args = parser.parse_args()
    if not all(c.isdigit() or c == "." for c in args.version):
        parser.error("version must contain only digits and dots")
    home = Path.home()
    root = home / ".local/opt/we-layerd"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    root.mkdir(parents=True, exist_ok=True)

    def install_file(path, content, mode=0o644):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and not path.is_symlink() and path.read_bytes() == content.encode():
            return
        if path.exists() or path.is_symlink():
            shutil.copy2(path, str(path) + ".before-we-layerd-" + stamp)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(content)
        tmp.chmod(mode)
        tmp.replace(path)

    name = f"we-layerd-{args.version}-x86_64.AppImage"
    with tempfile.TemporaryDirectory(prefix="we-layerd-install-") as work:
        work = Path(work)
        downloads = args.download_dir or work
        if args.download_dir is None:
            base = f"https://github.com/Aromatic05/we-layerd/releases/download/v{args.version}"
            for filename in ("SHA256SUMS", name):
                run("curl", "--fail", "--location", "--retry", "3", "--connect-timeout", "20",
                    "--max-time", "900", "--output", str(downloads / filename), f"{base}/{filename}")
        image = downloads / name
        sums = (downloads / "SHA256SUMS").read_text().splitlines()
        matches = [line.split()[0] for line in sums if Path(line.split()[-1]).name == name]
        actual = hashlib.file_digest(image.open("rb"), "sha256").hexdigest()
        if matches != [actual]:
            raise SystemExit("AppImage SHA256 does not match upstream SHA256SUMS")
        target = root / args.version
        if target.exists():
            old = json.loads((target / "install.json").read_text())
            if old["sha256"] != actual:
                raise SystemExit("Installed version has a different checksum; refusing to replace")
        else:
            image.chmod(0o755)
            with (work / "extract.log").open("w") as log:
                run(str(image.resolve()), "--appimage-extract", cwd=work, stdout=log)
            target.mkdir()
            shutil.move(str(work / "squashfs-root"), target / "AppDir")
            shutil.copy2(image, target / name)
            shutil.copy2(downloads / "SHA256SUMS", target / "SHA256SUMS")
            (target / "install.json").write_text(json.dumps({
                "version": args.version, "sha256": actual,
                "source": f"https://github.com/Aromatic05/we-layerd/releases/tag/v{args.version}",
                "installed_at": stamp,
            }, indent=2) + "\n")
        current = root / "current"
        if current.exists() and not current.is_symlink():
            raise SystemExit(f"Refusing to overwrite directory: {current}")
        link = root / (".current-" + stamp)
        link.symlink_to(args.version)
        link.replace(current)

    # v0.2.10's GUI can replace an external daemon with a GUI-owned child on
    # Apply. Route only GUI-originated launches through the managed user unit.
    # Keep the upstream binary intact; the downloaded AppImage remains unchanged.
    daemon = target / "AppDir/usr/bin/we-layerd"
    real_daemon = daemon.with_name("we-layerd.real")
    if not real_daemon.exists():
        daemon.rename(real_daemon)
    install_file(daemon, '''#!/bin/sh
if [ "${WE_LAYERD_GUI_LAUNCH:-}" = 1 ] && [ "${1:-}" = run ]; then
    exec /usr/bin/env -u LD_LIBRARY_PATH -u LD_PRELOAD /usr/bin/systemctl --user restart we-layerd.service
fi
exec "$(dirname -- "$0")/we-layerd.real" "$@"
''', 0o755)

    install_file(home / ".local/bin/we-layerd",
                 '#!/bin/sh\nexec "$HOME/.local/opt/we-layerd/current/AppDir/AppRun" --cli "$@"\n', 0o755)
    install_file(home / ".local/bin/we-gui", '''#!/bin/sh
# Restore external wallpaper ownership when reopening the library from static mode.
if [ -f "$HOME/.config/we-layerd/config.toml" ]; then
    "$HOME/.local/bin/wallpaper-mode" dynamic || true
fi
export WE_LAYERD_GUI_LAUNCH=1
exec "$HOME/.local/opt/we-layerd/current/AppDir/AppRun" "$@"
''', 0o755)
    install_file(home / ".local/bin/wallpaper-mode",
                 Path(__file__).with_name("wallpaper-mode.py").read_text(), 0o755)
    install_file(home / ".local/bin/we-theme-sync",
                 Path(__file__).with_name("we-theme-sync.py").read_text(), 0o755)
    install_file(home / ".local/libexec/we-layerd/capture-frame.py",
                 Path(__file__).with_name("capture-frame.py").read_text(), 0o755)
    plugin = home / ".config/dms/plugins/weWallpaperSync"
    for filename in ("plugin.json", "WallpaperSync.qml"):
        install_file(plugin / filename, (Path(__file__).parent / "dms-plugin" / filename).read_text())
    plugin_settings = home / ".config/dms/plugin_settings.json"
    plugin_values = json.loads(plugin_settings.read_text()) if plugin_settings.exists() else {}
    plugin_values.setdefault("weWallpaperSync", {}).setdefault("enabled", True)
    install_file(plugin_settings, json.dumps(plugin_values, ensure_ascii=False, indent=2) + "\n")
    if plugin_values["weWallpaperSync"]["enabled"]:
        ready = subprocess.run(["dms", "ipc", "call", "settings", "get", "screenPreferences"],
                               capture_output=True, text=True, timeout=20)
        if ready.returncode == 0:
            run("dms", "ipc", "call", "plugin-scan", "scan", capture_output=True)
            for _ in range(20):
                enabled = subprocess.run(["dms", "ipc", "call", "plugins", "enable", "weWallpaperSync"],
                                         capture_output=True, text=True, timeout=20)
                if "PLUGIN_ENABLE_SUCCESS" in enabled.stdout:
                    break
                time.sleep(0.2)
            else:
                raise SystemExit("DMS static wallpaper sync plugin could not be enabled")
    install_file(home / ".config/niri/we-layerd.kdl",
                 Path(__file__).with_name("we-layerd.kdl").read_text())
    install_file(home / ".local/share/applications/we-gui.desktop", f"""[Desktop Entry]
Type=Application
Name=Wallpaper Engine (we-layerd)
Comment=Native Wayland wallpaper library
Exec={home}/.local/bin/we-gui
Icon={current}/AppDir/usr/share/icons/hicolor/scalable/apps/we-gui.svg
Terminal=false
Categories=Utility;Graphics;
""")
    install_file(home / ".local/share/applications/we-wallpaper-static.desktop", f"""[Desktop Entry]
Type=Application
Name=Restore DMS static wallpaper
Name[zh_CN]=恢复 DMS 静态壁纸
Exec={home}/.local/bin/wallpaper-mode static
Icon=preferences-desktop-wallpaper
Terminal=false
Categories=Utility;
""")
    unit = home / ".config/systemd/user/we-layerd.service"
    was_enabled = subprocess.run(["systemctl", "--user", "is-enabled", "--quiet",
                                  "we-layerd.service"]).returncode == 0
    install_file(unit, Path(__file__).with_name("we-layerd.service").read_text())
    old_link = home / ".config/systemd/user/graphical-session.target.wants/we-layerd.service"
    if old_link.is_symlink():
        old_link.unlink()
    run("systemctl", "--user", "daemon-reload")
    if was_enabled:
        run("systemctl", "--user", "enable", "we-layerd.service")
    config = home / ".config/we-layerd/config.toml"
    if config.exists():
        content = config.read_text()
        parsed = tomllib.loads(content)
        if not parsed.get("hooks", {}).get("wallpaper_applied"):
            install_file(config, content + '\n[hooks.wallpaper_applied]\n'
                         f'command = "{home}/.local/bin/we-theme-sync"\nargs = []\n', 0o600)
    run(str(home / ".local/bin/we-layerd"), "--version")
    print("Installed:", current, "(login autostart state unchanged)")


if __name__ == "__main__":
    main()
