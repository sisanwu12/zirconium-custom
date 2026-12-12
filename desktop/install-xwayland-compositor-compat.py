#!/usr/bin/python3
"""Install the niri/satellite compositing compatibility helper for this user."""

from datetime import datetime
from pathlib import Path
import os
import shutil
import subprocess
import tempfile


def install(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or target.exists():
        if not target.is_symlink() and target.read_bytes() == source.read_bytes():
            return
        backup = target.with_name(f"{target.name}.before-ime-fix-{datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}")
        shutil.copy2(target, backup, follow_symlinks=False)
        print(f"Backup: {backup}")
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(source.read_bytes())
        os.chmod(temporary, 0o644)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    print(f"Installed: {target}")


def main():
    source = Path(__file__).resolve().parent
    subprocess.run(["/usr/bin/python3", str(source / "xwayland-compositor-compat.py"), "--check"], check=True)
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    install(source / "xwayland-compositor-compat.py", home / ".local/bin/xwayland-compositor-compat.py")
    install(source / "xwayland-compositor-compat.service", config / "systemd/user/xwayland-compositor-compat.service")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "xwayland-compositor-compat.service"], check=True)


if __name__ == "__main__":
    main()
