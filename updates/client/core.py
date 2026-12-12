"""Shared plan, transport, progress and process primitives; no shell evaluation."""
from dataclasses import dataclass, field
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import shutil
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request


@dataclass
class Change:
    key: str
    old: str
    new: str
    details: list = field(default_factory=list)
    data: dict = field(default_factory=dict)
    system: bool = False


VERBOSE = False
_output_lock = threading.RLock()
_status_stream = None
_last_status = 0.0


def clean_text(message):
    # Metadata is untrusted terminal text, not terminal control sequences.
    message = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(message))
    return "".join(c if c in "\n\t" or not unicodedata.category(c).startswith("C") else "?"
                   for c in message)


def clear_status():
    global _status_stream
    with _output_lock:
        if _status_stream is sys.stdout:
            sys.stdout.write("\r\033[2K")
            sys.stdout.flush()
        _status_stream = None


def configure_output(verbose=False):
    global VERBOSE, _last_status
    clear_status()
    VERBOSE = verbose
    _last_status = 0.0


def say(message):
    with _output_lock:
        clear_status()
        print(clean_text(message), flush=True)


def detail(message):
    if VERBOSE:
        say(message)


def status(message, *, finished=False):
    """One shared, throttled terminal row, including concurrent Nix activities.

    Redirected logs contain completion lines only; never carriage-return spam.
    Leave one column unused so narrow terminals cannot wrap the status row.
    """
    global _status_stream, _last_status
    with _output_lock:
        if finished:
            say(message)
            return
        if not sys.stdout.isatty():
            return
        now = time.monotonic()
        if _status_stream is sys.stdout and now - _last_status < .15:
            return
        width = max(1, shutil.get_terminal_size(fallback=(80, 24)).columns - 1)
        rendered, used = [], 0
        for char in clean_text(message).replace("\n", " ").replace("\t", " "):
            cells = 0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1
            if used + cells > width:
                break
            rendered.append(char)
            used += cells
        sys.stdout.write("\r\033[2K" + "".join(rendered))
        sys.stdout.flush()
        _status_stream, _last_status = sys.stdout, now


def capture(args, *, cwd=None, timeout=180, env=None):
    result = subprocess.run([str(x) for x in args], cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{args[0]} 失败 ({result.returncode}): "
                           + (result.stderr or result.stdout)[-3000:].strip())
    return result.stdout.strip()


def live(args, *, cwd=None, env=None):
    """Inherit the terminal, including native percentage bars and sudo prompts."""
    clear_status()
    detail("执行：" + " ".join(map(str, args)))
    process = subprocess.Popen([str(x) for x in args], cwd=cwd, env=env)
    try:
        code = process.wait()
    except BaseException:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise
    if code:
        raise RuntimeError(f"{args[0]} 失败 ({code})")


class IncompleteDownload(ValueError):
    pass


def retry_network(operation, label):
    """Retry an entire read, never installation, validation, or a version lookup."""
    for attempt in range(3):
        try:
            return operation()
        except (urllib.error.URLError, ssl.SSLError, TimeoutError, ConnectionError,
                http.client.IncompleteRead, http.client.RemoteDisconnected, IncompleteDownload) as error:
            reason = error.reason if isinstance(error, urllib.error.URLError) else error
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise
            if isinstance(error, urllib.error.HTTPError):
                error.close()
                if error.code not in (500, 502, 503, 504):
                    raise
            if attempt == 2:
                raise
            say(f"  {label}：网络中断，{2 ** attempt} 秒后重试 {attempt + 1}/2")
            time.sleep(2 ** attempt)


def request(url, headers=None, *, data=None, timeout=45):
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("下载地址必须使用 HTTPS")
    response = urllib.request.urlopen(urllib.request.Request(url, data=data, headers={
        "User-Agent": "zirconium-updater/2", "Cache-Control": "no-cache", **(headers or {})}), timeout=timeout)
    if urllib.parse.urlsplit(response.geturl()).scheme != "https":
        response.close()
        raise ValueError("下载重定向离开 HTTPS")
    return response


def configure_network(config):
    """Use an explicit updater proxy for Python and inherited subprocesses."""
    if "proxy" not in config:
        return
    proxy = config["proxy"]
    try:
        parsed = urllib.parse.urlsplit(proxy) if isinstance(proxy, str) else None
        valid = (parsed and parsed.scheme == "http" and parsed.hostname and parsed.port
                 and parsed.path in ("", "/") and not parsed.query and not parsed.fragment
                 and not any(c.isspace() or ord(c) < 32 for c in proxy))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("proxy 必须是包含端口的 HTTP 代理地址，例如 http://127.0.0.1:7890")
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        os.environ[name] = proxy
    # urlopen caches its default opener, possibly created before configuration.
    urllib.request.install_opener(urllib.request.build_opener())


def get_json(url):
    def read():
        with request(url) as response:
            return response.read(8 * 1024 * 1024 + 1)
    data = retry_network(read, "元数据")
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("元数据过大")
    return json.loads(data)


class Progress:
    def __init__(self, label, total=0):
        self.label, self.total = label, total
        self.started = time.monotonic()
        self.last = -1

    def show(self, done, *, finished=False):
        percent = min(100 if finished else 99, int(done * 100 / self.total)) if self.total else None
        bucket = percent if percent is not None else int(done / 1048576)
        if bucket == self.last and not finished:
            return
        self.last = bucket
        elapsed = max(time.monotonic() - self.started, .001)
        amount = f"{done / 1048576:.1f} MiB"
        if self.total:
            amount += f" / {self.total / 1048576:.1f} MiB"
        state = f"{percent}%" if percent is not None else "完成" if finished else "总量未知"
        status(f"  {self.label}: {state} · {amount} · {done / elapsed / 1048576:.1f} MiB/s", finished=finished)


def download(url, path, label, expected=None):
    # Each attempt truncates the partial file and resets the hash and byte count.
    # The URL/digest stay pinned to the preview; callers activate only on success.
    return retry_network(lambda: _download_once(url, path, label, expected), label + " 下载")


def _download_once(url, path, label, expected):
    digest = hashlib.sha256()
    with request(url) as response, path.open("wb") as output:
        total = int(response.headers.get("Content-Length") or 0)
        progress = Progress(label + " 下载", total)
        done = 0
        progress.show(0)
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            progress.show(done)
        if not done or total and total != done:
            raise IncompleteDownload("下载不完整")
        if expected and digest.hexdigest().lower() != expected.lower():
            raise ValueError("SHA-256 校验失败，保留旧版本")
        progress.show(done, finished=True)
    return digest.hexdigest()


def atomic_link(link, target):
    temporary = link.with_name(link.name + ".update-new")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(target)
    temporary.replace(link)


def confirm(prompt):
    clear_status()
    if not sys.stdin.isatty():
        say("非交互终端：未授权安装。请在终端运行 update，或使用 --check 查看。")
        return False
    try:
        return input(prompt + " [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def versions(value):
    import re
    if not re.fullmatch(r"v?\d+(?:\.\d+){1,3}", value):
        raise ValueError("无法识别正式版本：" + value)
    return tuple(map(int, value.removeprefix("v").split(".")))


def config_home():
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
