#!/usr/bin/python3
"""Use XWayland for FlClash's Linux 0.9.5 window rendering workaround."""

from datetime import datetime
from pathlib import Path
import os
import shutil
import subprocess
import tempfile


def install(target, content, desktop=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        if not target.is_symlink() and target.read_text() == content:
            print(f"Already installed: {target}")
            return
        backup = target.with_name(
            f"{target.name}.before-flclash-x11-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
        )
        shutil.copy2(target, backup, follow_symlinks=False)
        print(f"Backup: {backup}")
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=target.suffix, dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(content)
        os.chmod(temporary, 0o644)
        if desktop:
            subprocess.run(["desktop-file-validate", temporary], check=True)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print(f"Installed: {target}")


def desktop_entry(source):
    lines = source.read_text().splitlines()
    section = None
    replaced = False
    for i, line in enumerate(lines):
        if line.startswith("["):
            section = line
        if section == "[Desktop Entry]" and line.startswith("Exec="):
            # Keep URL placeholders and arguments from the existing entry.
            command = line.removeprefix("Exec=")
            if not command.startswith("/usr/bin/env GDK_BACKEND=x11 "):
                lines[i] = f"Exec=/usr/bin/env GDK_BACKEND=x11 {command}"
            replaced = True
    if not replaced:
        raise ValueError(f"Missing desktop Exec entry: {source}")
    return "\n".join(lines) + "\n"


def main():
    if not os.access("/usr/bin/FlClash", os.X_OK):
        raise SystemExit("FlClash is not installed at /usr/bin/FlClash")
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    data = Path(os.environ.get("XDG_DATA_HOME", home / ".local/share"))
    applications = data / "applications"
    menu = applications / "FlClash.desktop"
    source = menu if menu.exists() else Path("/usr/share/applications/FlClash.desktop")
    # Prepare all entries before writing any of them.
    entries = [(menu, desktop_entry(source))]
    url = applications / "flclash-url-handler.desktop"
    if url.exists():
        entries.append((url, desktop_entry(url)))
    for target, content in entries:
        install(target, content, desktop=True)
    # FlClash can rewrite its autostart desktop entry when toggling autoLaunch.
    # A service drop-in survives that rewrite without enabling autostart itself.
    install(
        config / "systemd/user/app-FlClash@autostart.service.d/20-x11.conf",
        "[Service]\nEnvironment=GDK_BACKEND=x11\n",
    )
    subprocess.run(["update-desktop-database", str(applications)], check=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)


if __name__ == "__main__":
    main()
