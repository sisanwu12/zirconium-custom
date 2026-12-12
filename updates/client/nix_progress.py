"""Render Nix's structured activities using actual byte and task counters.

Protocol: Nix libutil logging.hh (ActivityType / ResultType). Unknown events
fall back to text so a newer Nix release does not silently hide diagnostics.
"""
import json
import re
from urllib.parse import urlsplit
from pathlib import Path
import subprocess
from collections import deque

from . import core
from .core import Progress, say, detail, status, clear_status


class NixProgress:
    def __init__(self):
        self.activities = {}
        self.transfers = {}
        self.counters = {}
        self.logs = deque(maxlen=30)
        self.network_warnings = {}

    def diagnostic(self, message, level=0):
        # A single daemon warning can contain a complete HTML error page.
        # Group network failures across store paths, retaining full text in -v.
        match = re.search(r"unable to download ['\"](https?://[^'\"]+)['\"]: ([^\n]+)", message)
        if not core.VERBOSE and level == 1 and match:
            host = urlsplit(match[1]).hostname
            reason = re.split(r"; retrying", match[2], maxsplit=1)[0]
            key = (host, reason)
            self.network_warnings[key] = self.network_warnings.get(key, 0) + 1
            if self.network_warnings[key] == 1:
                compact = f"warning: Nix 缓存 {host}: {reason}（重复警告将汇总；--verbose 查看完整日志）"
                self.logs.append(compact)
                say(compact)
            return
        self.logs.append(message)
        if level <= 1 or core.VERBOSE:
            say(message)

    def finish(self):
        for (host, reason), count in self.network_warnings.items():
            if count > 1:
                say(f"  Nix 缓存 {host}: {reason} · 共 {count} 次警告（含重试）")

    def line(self, line):
        if not line.startswith("@nix "):
            if line.strip():
                say(line.rstrip())
            return
        try:
            event = json.loads(line[5:])
        except (ValueError, TypeError):
            say(line.rstrip())
            return
        action, identity = event.get("action"), event.get("id")
        if action == "start":
            self.activities[identity] = event
            if event.get("type") in (100, 105, 108):
                status("  Nix: " + (event.get("text") or self.label(identity)))
        elif action == "msg":
            message = event.get("msg", "")
            self.diagnostic(message, event.get("level", 0))
        elif action == "result":
            fields = event.get("fields", [])
            kind = event.get("type")
            activity = self.activities.get(identity, {})
            if kind == 105 and len(fields) >= 2 and all(isinstance(v, int) for v in fields[:2]):
                done, total = fields[:2]
                if activity.get("type") in (100, 101) and total:
                    progress = self.transfers.setdefault(identity, Progress(self.label(identity) + " 下载/写入", total))
                    progress.total = total
                    progress.show(done)
                elif activity.get("type") in (103, 104) and total:
                    value = (done, total)
                    if self.counters.get(identity) != value:
                        self.counters[identity] = value
                        status(f"  Nix 已完成任务：{done}/{total} ({min(100, done * 100 // total)}%)")
            elif kind in (101, 104, 107) and fields:
                message = f"  {self.label(identity)}: {fields[0]}"
                self.logs.append(message)
                if kind == 104:
                    status(message)
                else:
                    detail(message)
        elif action == "stop":
            # stop also occurs on failure/cancellation; never infer success from it.
            pass

    def label(self, identity):
        visited = set()
        while identity in self.activities and identity not in visited:
            visited.add(identity)
            activity = self.activities[identity]
            for value in activity.get("fields", []):
                if isinstance(value, str) and value.startswith("/nix/store/"):
                    return Path(value).name.split("-", 1)[-1]
            identity = activity.get("parent")
        return "Nix 传输"


def run_nix(args):
    clear_status()
    detail("执行：" + " ".join(args))
    renderer = NixProgress()
    process = subprocess.Popen([*args, "--log-format", "internal-json", "-L"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for line in process.stdout:
            renderer.line(line)
        code = process.wait()
        renderer.finish()
        if code:
            if not core.VERBOSE and renderer.logs:
                say("Nix 最近日志：\n" + "\n".join(renderer.logs))
            raise RuntimeError(f"Nix 下载/构建失败 ({code})，未激活新配置")
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        raise
    finally:
        clear_status()
        process.stdout.close()
    say("  Nix 下载/构建任务：100%")
