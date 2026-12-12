#!/usr/bin/env python3
"""Install persistent wallpaper snapshots for the packaged DMS greeter."""
import argparse
import datetime
import grp
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import tomllib


def install_system(username):
    if os.geteuid() != 0:
        raise SystemExit("System setup requires root")
    account = pwd.getpwnam(username)
    cache = Path('/var/cache/dms-greeter')
    target = cache / 'wallpaper-cache' / username
    group = grp.getgrnam('greeter').gr_gid
    target.mkdir(parents=True, exist_ok=True)
    os.chown(target, account.pw_uid, group)
    target.chmod(0o2750)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    backup = Path('/etc/greetd') / ('desktop-sync-backup-' + stamp)
    backup.mkdir(mode=0o700)
    config = Path('/etc/greetd/config.toml')
    shutil.copy2(config, backup / 'config.toml')
    parsed = tomllib.loads(config.read_text())
    command = parsed['default_session']['command']
    # DMS 2.0's status/sync parser leaves the closing single quote in cache-dir.
    # TOML double quotes preserve the same command and avoid this parser bug.
    import json
    lines = config.read_text().splitlines(keepends=True)
    section = ''
    for i, line in enumerate(lines):
        if line.strip().startswith('['):
            section = line.strip()
        if section == '[default_session]' and line.strip().startswith('command ='):
            lines[i] = 'command = ' + json.dumps(command) + '\n'
    updated = ''.join(lines)
    assert tomllib.loads(updated) == parsed
    config.write_text(updated)
    for slot in (cache, cache / 'users' / username):
        slot.mkdir(parents=True, exist_ok=True)
        for name in ('session.json', 'settings.json', 'colors.json'):
            link = slot / name
            if link.exists() or link.is_symlink():
                saved = backup / ('root-' + name if slot == cache else 'user-' + name)
                if link.is_symlink():
                    saved.symlink_to(os.readlink(link))
                else:
                    shutil.copy2(link, saved)
            temporary = slot / ('.desktop-sync-' + name)
            temporary.symlink_to(target / name)
            temporary.replace(link)
    subprocess.run(['restorecon', '-RF', str(cache)], check=True)
    print(f'System links installed. Backup: {backup}')


def install_user():
    home = Path.home()
    username = pwd.getpwuid(os.getuid()).pw_name
    script = home / '.config/niri/sync-greeter-wallpapers.py'
    units = home / '.config/systemd/user'
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    for path in (script, *(units / ('dms-greeter-wallpapers.' + ext)
                           for ext in ('service', 'path', 'timer'))):
        if path.exists():
            shutil.copy2(path, path.with_name(path.name + '.before-' + stamp))
    script.parent.mkdir(parents=True, exist_ok=True)
    units.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(__file__).with_name('sync-greeter-wallpapers.py'), script)
    (units / 'dms-greeter-wallpapers.service').write_text(
        '[Unit]\nDescription=Snapshot DMS theme and wallpapers for login\n\n'
        '[Service]\nType=oneshot\nUMask=0027\n'
        'ExecStart=/usr/bin/python3 "%h/.config/niri/sync-greeter-wallpapers.py" '
        f'--cache-dir "/var/cache/dms-greeter/wallpaper-cache/{username}"\n')
    (units / 'dms-greeter-wallpapers.path').write_text(
        '[Unit]\nDescription=Watch DMS session and theme selections\n\n'
        '[Path]\nPathChanged=%h/.local/state/dms/session.json\n'
        'PathChanged=%h/.config/dms/settings.json\n'
        'PathChanged=%h/.cache/dms/dms-colors.json\n'
        'Unit=dms-greeter-wallpapers.service\n\n[Install]\nWantedBy=default.target\n')
    (units / 'dms-greeter-wallpapers.timer').write_text(
        '[Unit]\nDescription=Refresh DMS login snapshots\n\n'
        '[Timer]\nOnStartupSec=30s\nOnUnitInactiveSec=5min\n'
        'Unit=dms-greeter-wallpapers.service\n\n[Install]\nWantedBy=timers.target\n')
    # Publish valid snapshots before switching the greeter links.
    subprocess.run(['/usr/bin/python3', str(script), '--cache-dir',
                    f'/var/cache/dms-greeter/wallpaper-cache/{username}'], check=True)
    subprocess.run(['pkexec', '/usr/bin/python3', str(Path(__file__).resolve()),
                    '--system', username], check=True)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', '--now',
                    'dms-greeter-wallpapers.path', 'dms-greeter-wallpapers.timer'], check=True)
    subprocess.run(['systemctl', '--user', 'restart', 'dms-greeter-wallpapers.path'], check=True)
    subprocess.run(['systemctl', '--user', 'start', 'dms-greeter-wallpapers.service'], check=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--system', metavar='USERNAME')
    args = parser.parse_args()
    if args.system:
        install_system(args.system)
    else:
        install_user()
