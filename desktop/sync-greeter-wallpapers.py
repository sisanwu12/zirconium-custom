#!/usr/bin/env python3
"""Cache desktop wallpapers on the system disk for the pre-login greeter."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile


def atomic_write(path, data):
    fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), 0o640)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _sync(session_file, cache_dir, settings_file=None, colors_file=None):
    session = json.loads(session_file.read_text())
    settings = json.loads(settings_file.read_text()) if settings_file else {}
    paths = set()
    for key in ("wallpaperPath", "wallpaperPathLight", "wallpaperPathDark"):
        paths.add(session.get(key, ""))
    for key in ("monitorWallpapers", "monitorWallpapersLight", "monitorWallpapersDark"):
        paths.update((session.get(key) or {}).values())
    paths.add(settings.get("lockScreenWallpaperPath", ""))
    paths = {p for p in paths if isinstance(p, str) and p and not p.startswith("#")}
    cache_dir.mkdir(parents=True, exist_ok=True)
    index = cache_dir / "index.json"
    try:
        previous = json.loads(index.read_text())
    except (OSError, ValueError):
        previous = {}
    mapping = {}
    failures = []
    for source in sorted(paths):
        try:
            data = Path(source).expanduser().read_bytes()
            # Content-based names avoid stale Qt image caches after a file changes.
            destination = cache_dir / (hashlib.sha256(data).hexdigest() + ".img")
            if not destination.exists():
                atomic_write(destination, data)
            mapping[source] = str(destination)
        except OSError as error:
            if source in previous and Path(previous[source]).is_file():
                mapping[source] = previous[source]
            failures.append(f"{source}: {error}")
    encoded = (json.dumps(mapping, ensure_ascii=False, indent=2) + "\n").encode()
    if not index.exists() or index.read_bytes() != encoded:
        atomic_write(index, encoded)
    # The packaged greeter no longer reads wallpapers.json. Publish snapshots
    # with cache paths directly, without modifying its embedded QML.
    def remap(value):
        if isinstance(value, str):
            return mapping.get(value, value)
        if isinstance(value, dict):
            return {key: remap(item) for key, item in value.items()}
        if isinstance(value, list):
            return [remap(item) for item in value]
        return value

    for name, value in (("session.json", session), ("settings.json", settings)):
        if name == "settings.json" and not settings_file:
            continue
        data = (json.dumps(remap(value), ensure_ascii=False, indent=2) + "\n").encode()
        target = cache_dir / name
        if not target.exists() or target.read_bytes() != data:
            atomic_write(target, data)
    if colors_file:
        data = colors_file.read_bytes()
        json.loads(data)
        target = cache_dir / "colors.json"
        if not target.exists() or target.read_bytes() != data:
            atomic_write(target, data)
    # Keep only files referenced by the published index.
    retained = set(mapping.values())
    for old in cache_dir.glob("*.img"):
        if str(old) not in retained:
            old.unlink()
    print(f"已缓存 {len(mapping)} 张登录壁纸。")
    if failures:
        raise RuntimeError("\n".join(failures))


def sync(session_file, cache_dir, settings_file=None, colors_file=None):
    cache_dir.mkdir(parents=True, exist_ok=True)
    with (cache_dir / ".sync.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _sync(session_file, cache_dir, settings_file, colors_file)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=Path, default=Path.home() / ".local/state/dms/session.json")
    parser.add_argument("--settings", type=Path, default=Path.home() / ".config/dms/settings.json")
    parser.add_argument("--colors", type=Path, default=Path.home() / ".cache/dms/dms-colors.json")
    parser.add_argument("--cache-dir", type=Path, required=True)
    args = parser.parse_args()
    sync(args.session, args.cache_dir, args.settings, args.colors)
