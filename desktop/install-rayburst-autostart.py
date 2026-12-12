#!/usr/bin/python3
"""Install a host-visible login entry for the Flatpak version of Rayburst."""

from datetime import datetime
from pathlib import Path
import os
import shutil
import subprocess
import tempfile


ENTRY = """[Desktop Entry]
Type=Application
Version=1.0
Name=Rayburst
Exec=/usr/bin/flatpak run --command=rayburst dev.aninsomniacy.rayburst --autostart
Icon=dev.aninsomniacy.rayburst
StartupNotify=false
Terminal=false
X-Flatpak=dev.aninsomniacy.rayburst
"""


def main():
    subprocess.run(["/usr/bin/flatpak", "info", "dev.aninsomniacy.rayburst"],
                   check=True, stdout=subprocess.DEVNULL)
    config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    target = config / "autostart/Rayburst.desktop"
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        if not target.is_symlink() and target.read_text() == ENTRY:
            print(f"Already installed: {target}")
            return
        backup = target.with_name(
            f"{target.name}.before-flatpak-autostart-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
        )
        shutil.copy2(target, backup, follow_symlinks=False)
        print(f"Backup: {backup}")
    descriptor, temporary = tempfile.mkstemp(prefix=".Rayburst-", suffix=".desktop", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(ENTRY)
        os.chmod(temporary, 0o644)
        subprocess.run(["desktop-file-validate", temporary], check=True)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    print(f"Installed: {target}")


if __name__ == "__main__":
    main()
