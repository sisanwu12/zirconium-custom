#!/usr/bin/env python3
"""Read public update metadata and notify; never invoke bootc or gain privileges."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import html
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request


INFO = Path("/usr/share/zirconium-custom")
DEFAULT_REPOSITORY = "sisanwu12/zirconium-custom"
WAIT_DAYS = 7


def read_info(name, default=""):
    try:
        return (INFO / name).read_text().strip()
    except FileNotFoundError:
        return default


def parse_time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamp has no timezone")
    return result


def fetch_state(repository, *, on_retry=None):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        raise ValueError("Invalid repository")
    raw = f"https://raw.githubusercontent.com/{repository}/update-state/updates.json"
    api = f"https://api.github.com/repos/{repository}/contents/updates.json?ref=update-state"
    # Both official endpoints read the same branch/file. Do not rely solely on
    # repeated connections to a failing raw-content host.
    urls = (raw, api, api)
    for attempt, url in enumerate(urls):
        request = urllib.request.Request(url, headers={"User-Agent": "zirconium-custom-notifier",
                                                     "Cache-Control": "no-cache",
                                                     "Accept": "application/vnd.github.raw+json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                data = response.read(8 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code not in (500, 502, 503, 504):
                raise
            failure = error
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                ssl.SSLError, http.client.IncompleteRead) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise
            failure = error
        else:
            break
        if attempt == len(urls) - 1:
            raise RuntimeError("系统元数据连接失败（已尝试 3 次，含 GitHub 官方备用入口）："
                               + str(failure)) from failure
        if on_retry:
            on_retry(attempt + 1, 2 ** attempt)
        time.sleep(2 ** attempt)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("Update metadata is too large")
    state = json.loads(data)
    if state.get("schema") != 1 or state.get("repository") != repository:
        raise ValueError("Unexpected update metadata")
    return state


def available_update(state, now, current_id, current_built_at=""):
    stable = state.get("stable")
    if not stable:
        return None
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", stable["digest"]):
        raise ValueError("Invalid stable image digest")
    if not re.fullmatch(r"[0-9a-f]{64}", stable["input_id"]):
        raise ValueError("Invalid stable input ID")
    # Recheck age locally instead of relying solely on the server's ready_at label.
    if stable.get("blocked") or parse_time(stable["built_at"]) + timedelta(days=WAIT_DAYS) > now:
        return None
    if any(item["digest"] == stable["digest"] and item.get("blocked")
           for item in state.get("candidates", [])):
        return None
    if stable["input_id"] == current_id:
        return None
    if current_built_at and current_built_at != "local":
        if parse_time(current_built_at) >= parse_time(stable["built_at"]):
            return None  # Never advertise a downgrade to a user testing a newer image.
    return stable


def send_once(repository, update):
    """Share durable notification receipts between the timer and update --notify."""
    suffix = hashlib.sha256(repository.encode()).hexdigest()[:12]
    directory = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "zirconium-custom"
    directory.mkdir(parents=True, exist_ok=True)
    receipt = directory / f"notification-{suffix}.json"
    legacy = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "zirconium-custom" / receipt.name
    with receipt.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            previous = json.loads((receipt if receipt.exists() else legacy).read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            previous = {}
        seen = set(previous.get("digests", []))
        if previous.get("digest"):
            seen.add(previous["digest"])
        if update["digest"] not in seen:
            subprocess.run(["notify-send", "--app-name=Zirconium Custom", "--icon=software-update-available",
                            "系统更新可手动安装", html.escape(update_message(update))], check=True, timeout=20)
            seen.add(update["digest"])
        elif receipt.exists():
            return
        temporary = receipt.with_suffix(".tmp")
        temporary.write_text(json.dumps({"digests": sorted(seen)}))
        temporary.replace(receipt)


def update_message(update):
    local_time = parse_time(update["built_at"]).astimezone().strftime("%Y-%m-%d %H:%M")
    return (f"定制镜像 {update['tag']} 已观察至少 7 天。\n"
            f"构建时间：{local_time}\n"
            f"FlClash：{update['inputs']['flclash']['version']}\n"
            "请在终端执行 update system，预览并单独确认系统更新，完成后自行重启。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notify", action="store_true", help="Show a desktop notification")
    parser.add_argument("--repository", default=read_info("repository", DEFAULT_REPOSITORY))
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    state = fetch_state(args.repository)
    update = available_update(state, now, read_info("update-id"), read_info("built-at"))
    if not update:
        print("没有需要安装的已满 7 天的更新。")
        return
    print(update_message(update))
    if args.notify:
        send_once(args.repository, update)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"检查更新失败（未执行安装）：{error}", file=sys.stderr)
        sys.exit(1)
