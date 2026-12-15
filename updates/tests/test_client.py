from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import ssl
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import cli, core, local, nix, system, chat
from client.nix_progress import NixProgress, run_nix


NOW = datetime(2026, 10, 23, tzinfo=timezone.utc)


def candidate(age, number=1, **kwargs):
    return {"digest": "sha256:" + f"{number:064x}", "input_id": f"{number:064x}",
            "built_at": (NOW - timedelta(days=age)).isoformat(), "tag": f"candidate-{number}",
            "inputs": {}, **kwargs}


class WorkflowTests(unittest.TestCase):
    def test_default_plan_is_compact_but_verbose_preserves_every_detail(self):
        change = core.Change("home-manager", "hash1", "hash2",
                             [f"pkg{i}: 1 → 2" for i in range(12)] + ["flake/nixpkgs: old-hash → new-hash"])
        core.configure_output()
        self.addCleanup(core.configure_output)
        cli.show_plan([(self.a, change)], [])
        self.assertIn("另有 8 项细节", self.output.getvalue())
        self.assertNotIn("pkg5:", self.output.getvalue())
        self.assertNotIn("old-hash", self.output.getvalue())
        self.output.seek(0)
        self.output.truncate()
        core.configure_output(True)
        cli.show_plan([(self.a, change)], [])
        self.assertIn("pkg11:", self.output.getvalue())
        self.assertIn("old-hash", self.output.getvalue())

    def setUp(self):
        self.a, self.b, self.os = Mock(), Mock(), Mock()
        self.app = core.Change("code", "1", "2")
        self.system = core.Change("system", "old", "new", system=True)
        self.plan = [(self.a, self.app), (self.os, self.system)]
        self.output = patch("sys.stdout", new_callable=io.StringIO).start()
        self.addCleanup(patch.stopall)

    def test_decline_prevents_every_install_including_system(self):
        with patch.object(cli, "confirm", return_value=False):
            self.assertEqual(cli.execute(self.plan, []), 0)
        self.a.apply.assert_not_called()
        self.os.apply.assert_not_called()

    def test_system_is_last_even_when_plan_order_is_reversed(self):
        events = []
        self.a.apply.side_effect = lambda _: events.append("app")
        self.os.apply.side_effect = lambda _: events.append("system")
        with patch.object(cli, "confirm", side_effect=lambda _: events.append("confirm") or True):
            self.assertEqual(cli.execute(self.plan[::-1], []), 0)
        self.assertEqual(events, ["confirm", "app", "confirm", "system"])

    def test_application_failure_skips_system_but_continues_other_apps(self):
        self.a.apply.side_effect = RuntimeError("download failed")
        with patch.object(cli, "confirm", return_value=True):
            code = cli.execute([*self.plan, (self.b, self.app)], [])
        self.assertEqual(code, 1)
        self.b.apply.assert_called_once()
        self.os.apply.assert_not_called()

    def test_incomplete_detection_prevents_system(self):
        with patch.object(cli, "confirm", return_value=True):
            self.assertEqual(cli.execute([(self.os, self.system)], ["nix"]), 1)
        self.os.apply.assert_not_called()

    def test_system_only_requires_its_own_confirmation(self):
        with patch.object(cli, "confirm", return_value=False) as confirm:
            cli.execute([(self.os, self.system)], [])
        confirm.assert_called_once()
        self.os.apply.assert_not_called()

    def test_noninteractive_input_never_authorizes(self):
        with patch("sys.stdin.isatty", return_value=False), patch("builtins.input") as input_:
            self.assertFalse(core.confirm("install?"))
        input_.assert_not_called()

    def test_check_and_notify_never_apply(self):
        for flags in (["--check"], ["--notify"], ["--check", "--notify"]):
            with tempfile.TemporaryDirectory() as directory, \
                 patch.dict("os.environ", {"XDG_STATE_HOME": directory}), \
                 patch.object(cli.os, "geteuid", return_value=1000), \
                 patch.object(cli, "providers", return_value=([], True)), \
                 patch.object(cli, "collect", return_value=(self.plan, [])), \
                 patch.object(cli.notify, "send_once") as send, \
                 patch.object(cli, "capture") as capture, patch.object(cli, "execute") as execute:
                self.assertEqual(cli.main([*flags, "--config", directory + "/missing"]), 0)
                execute.assert_not_called()
                self.assertEqual(send.call_count, int("--notify" in flags))
                if "--notify" in flags:
                    self.assertNotIn("system:", capture.call_args.args[0][-1])

    def test_selectors_are_exact_deduplicated_and_reject_unknown(self):
        self.assertEqual(cli.selectors(["vscode,helium", "code", "wechat"]), ["code", "helium", "chat:wechat"])
        for bad in ("xmcl", "--all", "$(touch /tmp/bad)", "home-manager:kitty", "coed"):
            with self.assertRaises(ValueError):
                cli.selectors([bad])

    def test_selected_software_does_not_enroll_unrelated_providers(self):
        with tempfile.TemporaryDirectory() as directory:
            backends, all_mode = cli.providers(["code", "chat:wechat"], Path(directory), {})
        self.assertFalse(all_mode)
        self.assertEqual([b.key for b in backends], ["code", "chat:wechat"])
        self.assertEqual(backends[-1].selected, ["wechat"])


class SystemTests(unittest.TestCase):
    def test_countdown_boundaries_and_blocked(self):
        items = [candidate(6, 1), candidate(1, 2), candidate(5, 3, blocked=True)]
        result = system.pending_candidates({"candidates": items}, NOW, "old")
        self.assertEqual([int((date - NOW).total_seconds()) for _, date in result],
                         [86400 + 1980, 6 * 86400 + 1980])
        item = candidate(7)
        expected = NOW + timedelta(minutes=33)
        self.assertEqual(system.pending_candidates({"candidates": [item]}, NOW, "old")[0][1], expected)

    def test_weekly_forecast_skips_superseded_candidates_and_accounts_for_delay(self):
        stable = candidate(20, 1, promoted_at=(NOW - timedelta(days=4)).isoformat())
        a, b, c = candidate(8, 2), candidate(4, 3), candidate(3, 4)
        data = {"stable": stable, "release_interval_days": 7,
                "candidates": [c, b, a, candidate(4, 5, blocked=True)]}
        slot = NOW + timedelta(days=3, minutes=33)
        self.assertEqual(system.pending_candidates(data, NOW, "old"),
                         [(a, None), (b, slot), (c, slot + timedelta(days=7, hours=6))])
        self.assertEqual(system.pending_candidates(data, NOW + timedelta(days=5), "old"),
                         [(a, None), (b, None), (c, slot)])

    def test_estimated_publication_uses_next_utc_check_plus_ten_minutes(self):
        cases = [
            ("2026-10-29T03:30:23Z", "2026-10-29T06:33:00Z"),
            ("2026-10-29T06:22:59Z", "2026-10-29T06:33:00Z"),
            ("2026-10-29T06:23:00Z", "2026-10-29T06:33:00Z"),
            ("2026-10-29T06:23:01Z", "2026-10-29T12:33:00Z"),
            ("2026-10-29T23:59:59Z", "2026-10-30T00:33:00Z"),
            ("2026-10-29T11:30:23+08:00", "2026-10-29T06:33:00Z"),
        ]
        for ready_at, expected in cases:
            with self.subTest(ready_at=ready_at):
                built = system.notify.parse_time(ready_at) - timedelta(days=7)
                item = candidate(7, built_at=built.isoformat())
                self.assertEqual(system.estimated_publication(item), system.notify.parse_time(expected))

    def test_publication_display_rounds_up_and_reports_delay_without_resetting(self):
        item = candidate(7)
        expected = NOW + timedelta(minutes=33)
        before = system.publication_status(item, expected - timedelta(seconds=1))
        self.assertIn("7 天观察已满", before)
        self.assertIn("预计还有 0 天 0 小时 1 分钟发布 stable", before)
        self.assertIn(expected.astimezone().strftime("%Y-%m-%d %H:%M %Z%z"), before)
        for now in (expected, expected + timedelta(hours=7)):
            with self.subTest(now=now):
                after = system.publication_status(item, now)
                self.assertIn("已超过预计发布时间", after)
                self.assertIn("等待云端发布 stable（尚不可安装）", after)
                self.assertNotIn("预计还有", after)
                self.assertEqual(system.pending_candidates({"candidates": [item]}, now, "old")[0][1], expected)
                self.assertIsNone(system.notify.available_update({"candidates": [item]}, now, "old"))

    def test_before_observation_ends_display_counts_down_to_publication(self):
        status = system.publication_status(candidate(6), NOW)
        self.assertIn("预计还有 1 天 0 小时 33 分钟发布 stable", status)
        self.assertNotIn("7 天观察已满", status)

    def test_forged_ready_date_does_not_shorten_wait(self):
        item = candidate(1, ready_at="2000-01-01T00:00:00Z")
        result = system.pending_candidates({"candidates": [item]}, NOW, "old")
        self.assertEqual(result[0][1], NOW + timedelta(days=6, minutes=33))

    def test_installed_and_older_candidates_do_not_count_down(self):
        a, b, c = candidate(12, 1), candidate(10, 2), candidate(1, 3)
        result = system.pending_candidates({"candidates": [a, b, c]}, NOW, b["input_id"], b["built_at"])
        self.assertEqual([item for item, _ in result], [c])

    def test_stable_not_yet_promoted_is_not_an_install(self):
        item = candidate(20)
        self.assertIsNone(system.notify.available_update({"candidates": [item]}, NOW, "old"))

    def test_blocking_after_preview_prevents_any_sudo(self):
        provider = system.System({"repository": "example/custom"})
        provider.current_id, provider.built_at, provider.digest = "old", "", "old-digest"
        change = core.Change("system", "old", "new", data=candidate(20), system=True)
        with patch.object(system.notify, "fetch_state", return_value={}), \
             patch.object(system, "live") as live:
            with self.assertRaises(RuntimeError):
                provider.apply(change)
        live.assert_not_called()

    def test_pins_reviewed_digest_and_reauthenticates_without_reboot(self):
        item = candidate(30)
        provider = system.System({"repository": "example/custom"})
        provider.current_id, provider.built_at, provider.digest = "old", "", "old-digest"
        provider.staged = None
        with patch.object(system.notify, "fetch_state", return_value={"stable": item}), \
             patch.object(system.notify, "available_update", return_value=item), \
             patch.object(provider, "local_status", return_value="old-digest"), \
             patch.object(system, "capture", return_value='{"status":{"staged":null}}'), \
             patch.object(system, "live") as live, patch("sys.stdout", io.StringIO()):
            provider.apply(core.Change("system", "old", "new", data=item))
        self.assertEqual(live.call_args_list[0].args[0], ["sudo", "-k", "-v"])
        self.assertEqual(live.call_args_list[1].args[0],
                         ["sudo", "bootc", "switch", "ghcr.io/example/custom@" + item["digest"]])

    def test_snapshot_diff_reports_add_remove_and_version(self):
        old = {"rpm": {"a": ["a-1"], "b": ["b-1"]}, "flclash": {"version": "1"}}
        new = {"rpm": {"a": ["a-2"], "c": ["c-1"]}, "flclash": {"version": "2"}}
        output = "\n".join(system.image_changes(old, new))
        self.assertIn("a-1 → a-2", output)
        self.assertIn("b-1 → 移除", output)
        self.assertIn("FlClash: 1 → 2", output)


class ProxyTests(unittest.TestCase):
    def test_configured_proxy_reaches_python_metadata_and_subprocess_environment(self):
        proxy = "http://127.0.0.1:7890"
        with patch.dict(os.environ, {"https_proxy": "http://old:8080"}, clear=True), \
             patch.object(core.urllib.request, "install_opener") as install:
            core.configure_network({"proxy": proxy})
            self.assertEqual(core.urllib.request.getproxies(), {"http": proxy, "https": proxy})
            self.assertEqual(os.environ["HTTPS_PROXY"], proxy)
            # Both the system notifier and application fetchers use this shared urllib opener.
            install.assert_called_once()

    def test_no_proxy_config_preserves_environment_and_bypass_rules(self):
        env = {"https_proxy": "http://proxy:8080", "no_proxy": "localhost,example.org"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(core.urllib.request, "install_opener") as install:
            core.configure_network({})
            self.assertEqual(dict(os.environ), env)
            core.configure_network({"proxy": "http://127.0.0.1:7890"})
            self.assertEqual(os.environ["no_proxy"], env["no_proxy"])
            self.assertEqual(install.call_count, 1)

    def test_invalid_proxy_fails_before_changing_network(self):
        for value in (None, 7890, "", "socks5://localhost:7890", "http://localhost",
                      "http://localhost:bad", "http://localhost:7890/path",
                      "http://localhost:7890?token=secret", "http://localhost:7890\n"):
            with self.subTest(value=value), patch.dict(os.environ, {}, clear=True), \
                 self.assertRaises(ValueError) as error:
                core.configure_network({"proxy": value})
            self.assertNotIn("secret", str(error.exception))

    def test_chat_check_and_install_inherit_proxy_values_without_logging_credentials(self):
        env = {"http_proxy": "http://user:secret@127.0.0.1:7890", "HTTPS_PROXY": "http://proxy:7890",
               "no_proxy": "localhost"}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(chat.source, "command", return_value="ok") as run, \
             patch("sys.stdout.isatty", return_value=True):
            self.assertEqual(chat.source.in_chat("apt-get", "update"), "ok")
            check = run.call_args.args[0]
            install = chat.container_command(["apt-get", "install", "package=1"])
        for args in (check, install):
            for name in env:
                self.assertIn(["--env", name], [args[i:i + 2] for i in range(len(args) - 1)])
            self.assertNotIn("secret", " ".join(args))
            self.assertNotIn("https_proxy", args)
        self.assertIn("--tty", install)
        self.assertNotIn("--tty", check)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch.object(core.time, "sleep").start()
        self.addCleanup(patch.stopall)

    def test_metadata_retries_handshake_and_interrupted_body_then_uses_same_url(self):
        broken = Mock()
        broken.__enter__ = Mock(return_value=broken)
        broken.__exit__ = Mock(return_value=False)
        broken.read.side_effect = ssl.SSLEOFError("TLS EOF")
        with patch.object(core, "request", side_effect=[
                urllib.error.URLError(ssl.SSLEOFError("TLS EOF")), broken, io.BytesIO(b'{"version":"2"}')]) as request, \
             patch("sys.stdout", io.StringIO()):
            self.assertEqual(core.get_json("https://example.org/latest"), {"version": "2"})
        self.assertEqual(request.call_args_list, [(("https://example.org/latest",),)] * 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_invalid_metadata_certificate_and_http_403_are_not_retried(self):
        for value in (io.BytesIO(b'not json'),
                      urllib.error.URLError(ssl.SSLCertVerificationError("bad certificate")),
                      urllib.error.HTTPError("https://example.org", 403, "denied", {}, None)):
            with self.subTest(value=value):
                kwargs = {"side_effect": value} if isinstance(value, Exception) else {"return_value": value}
                with patch.object(core, "request", **kwargs) as request, self.assertRaises(Exception):
                    core.get_json("https://example.org/latest")
                request.assert_called_once()
        self.sleep.assert_not_called()

    def test_interrupted_download_restarts_same_asset_and_hash_without_partial_prefix(self):
        class Interrupted(io.BytesIO):
            def read(self, size=-1):
                if self.tell():
                    raise ssl.SSLEOFError("TLS EOF")
                return super().read(size)
        first = Interrupted(b"partial-old-data")
        first.headers = {"Content-Length": "100"}
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", new_callable=io.StringIO) as output, \
             patch.object(core, "request", side_effect=[first, self.response(b"new")]) as request:
            path = Path(directory) / "asset"
            expected = hashlib.sha256(b"new").hexdigest()
            self.assertEqual(core.download("https://example.org/v2", path, "test", expected), expected)
            self.assertEqual(path.read_bytes(), b"new")
            self.assertEqual(output.getvalue().count("100%"), 1)
        self.assertTrue(first.closed)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(request.call_args_list[0], request.call_args_list[1])

    def test_hash_mismatch_is_not_retried_and_exhausted_tls_still_fails(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", io.StringIO()):
            path = Path(directory) / "asset"
            with patch.object(core, "request", return_value=self.response(b"bad")) as request, \
                 self.assertRaisesRegex(ValueError, "SHA-256"):
                core.download("https://example.org/v2", path, "test", "0" * 64)
            request.assert_called_once()
            self.sleep.assert_not_called()
            with patch.object(core, "request", side_effect=ssl.SSLEOFError("TLS EOF")) as request, \
                 self.assertRaises(ssl.SSLEOFError):
                core.download("https://example.org/v2", path, "test")
            self.assertEqual(request.call_count, 3)

    def test_complete_local_update_keeps_old_install_and_switches_atomically(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", io.StringIO()):
            provider = local.Local("localsend", Path(directory))
            old = provider.base / "LocalSend-1.0.0"
            old.mkdir(parents=True)
            (old / "localsend_app").write_text("old executable")
            (provider.base / "current").symlink_to(old)
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
                info = tarfile.TarInfo("localsend_app")
                info.mode = 0o755
                info.size = 3
                archive.addfile(info, io.BytesIO(b"new"))
            payload = buffer.getvalue()
            digest = hashlib.sha256(payload).hexdigest()
            with patch.object(core, "request", return_value=self.response(payload)):
                provider.apply(core.Change("localsend", "1.0.0", "2.0.0",
                                           data={"url": "https://example.org/app", "sha256": digest}))
            self.assertEqual(provider.current(), "2.0.0")
            self.assertEqual((provider.base / "current/localsend_app").read_text(), "new")
            self.assertEqual((old / "localsend_app").read_text(), "old executable")

    def response(self, payload, length=None):
        response = io.BytesIO(payload)
        response.headers = {"Content-Length": str(length if length is not None else len(payload))}
        return response

    def test_truncated_download_and_hash_mismatch_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", io.StringIO()):
            path = Path(directory) / "download"
            for response, sha in ((self.response(b"abc", 100), None), (self.response(b"abc"), "0" * 64)):
                with patch.object(core, "request", return_value=response), self.assertRaises(ValueError):
                    core.download("https://example.org/file", path, "test", sha)

    def test_real_byte_progress_reaches_100_only_after_verification(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", new_callable=io.StringIO) as output, \
             patch.object(core, "request", return_value=self.response(b"abc")):
            core.download("https://example.org/file", Path(directory) / "download", "test",
                          hashlib.sha256(b"abc").hexdigest())
            self.assertIn("100%", output.getvalue())

    def test_vscode_uses_exact_commit_and_reads_real_installed_version(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = local.Local("code", Path(directory))
            target = provider.base / "code-stable-x64"
            package = target / "VSCode-linux-x64/resources/app/package.json"
            package.parent.mkdir(parents=True)
            package.write_text('{"version":"1.0.0"}')
            (provider.base / "current").symlink_to(target)
            with patch.object(local, "get_json", return_value={"productVersion": "1.1.0", "version": "a" * 40,
                                                               "sha256hash": "b" * 64}):
                change = provider.plan()[0]
            self.assertEqual(change.old, "1.0.0")
            self.assertIn("commit:" + "a" * 40, change.data["url"])
            self.assertNotIn("latest", change.data["url"])

    def test_helium_pins_official_xz_asset_and_activates_wrapped_directory(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", io.StringIO()):
            provider = local.Local("helium", Path(directory))
            old = provider.base / "helium-0.20.0.1"
            old.mkdir(parents=True)
            (provider.base / "current").symlink_to(old)
            payload = io.BytesIO()
            with tarfile.open(fileobj=payload, mode="w:xz") as tar:
                for name in ("helium", "helium-wrapper", "product_logo_256.png"):
                    info = tarfile.TarInfo("helium-0.21.1.1-x86_64_linux/" + name)
                    info.mode, info.size = 0o755, 3
                    tar.addfile(info, io.BytesIO(b"new"))
            digest = hashlib.sha256(payload.getvalue()).hexdigest()
            url = "https://github.com/imputnet/helium-linux/releases/download/0.21.1.1/helium-0.21.1.1-x86_64_linux.tar.xz"
            release = {"tag_name": "0.21.1.1", "assets": [
                {"name": "helium-0.21.1.1-x86_64_linux.tar.xz", "browser_download_url": url,
                 "digest": "sha256:" + digest}]}
            with patch.object(local, "get_json", return_value=release) as metadata:
                change = provider.plan()[0]
            metadata.assert_called_once_with("https://api.github.com/repos/imputnet/helium-linux/releases/latest")
            self.assertEqual(change.data, {"url": url, "sha256": digest})
            with patch.object(core, "request", return_value=self.response(payload.getvalue())):
                provider.apply(change)
            self.assertEqual(provider.current(), "0.21.1.1")
            self.assertEqual((provider.base / "current/helium-wrapper").read_bytes(), b"new")
            self.assertTrue(old.is_dir())

    def test_bad_archive_never_replaces_current(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", io.StringIO()):
            provider = local.Local("localsend", Path(directory))
            target = provider.base / "LocalSend-1.0.0"
            target.mkdir(parents=True)
            (provider.base / "current").symlink_to(target)
            def archive(_, path, *args):
                with tarfile.open(path, "w") as tar:
                    info = tarfile.TarInfo("../../escape")
                    info.size = 3
                    tar.addfile(info, io.BytesIO(b"bad"))
                return "a" * 64
            with patch.object(local, "download", side_effect=archive), self.assertRaises(tarfile.FilterError):
                provider.apply(core.Change("localsend", "1.0.0", "2.0.0", data={"url": "https://x", "sha256": "a" * 64}))
            self.assertEqual((provider.base / "current").resolve(), target)
            self.assertFalse((provider.base / "escape").exists())


class HomeManagerTests(unittest.TestCase):
    def test_activation_uses_local_built_generation_and_preserves_existing_nix_config(self):
        with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", io.StringIO()):
            root = Path(directory)
            source, snapshot, target = (root / name for name in ("source", "work/home-manager", "generation"))
            for path in (source, snapshot, target):
                path.mkdir(parents=True)
            (source / "flake.lock").write_text("old")
            (snapshot / "flake.lock").write_text("new")
            (snapshot / "result").symlink_to(target)
            provider = nix.HomeManager(root / "work", {"home_manager_dir": str(source)})
            provider.ref, provider.generation, provider.original_lock = "ref", "old-generation", b"old"
            provider.original_hash = nix.tree_hash(source)
            provider.state = root / "state"
            with patch.object(provider, "check_unchanged"), patch.object(nix, "run_nix") as build, \
                 patch.object(nix, "live") as live, patch.dict(os.environ, {"NIX_CONFIG": "max-jobs = 2"}):
                provider.apply(core.Change("home-manager", "old", "new", data={"target": str(target)}))
                config = live.call_args.kwargs["env"]["NIX_CONFIG"]
                self.assertIn("max-jobs = 2\nsubstitute = false", config)
                self.assertEqual(os.environ["NIX_CONFIG"], "max-jobs = 2")
            build.assert_called_once()
            live.assert_called_once()
            self.assertEqual((source / "flake.lock").read_text(), "new")

    def test_runtime_already_latest_format_is_not_a_check_failure(self):
        text = ("Determinate Nixd daemon version: 3.23.3\n"
                "Determinate Nixd client version: 3.23.3\n"
                "You are running the latest version of Determinate Nix.\n")
        with patch.object(nix, "capture", side_effect=["nix (Determinate Nix 3.23.3) 2.35.3", text]):
            self.assertEqual(nix.NixRuntime().plan(), [])

    def test_missing_latest_version_does_not_hide_network_or_path_problem(self):
        for text in ("Failed to check latest version", "You are running the latest version of Determinate Nix."):
            with patch.object(nix, "capture", side_effect=["nix (Determinate Nix 3.23.3) 2.35.3", text]), \
                 self.assertRaises(ValueError):
                nix.NixRuntime().plan()

    def test_runtime_drift_prevents_sudo_and_downgrade(self):
        with patch.object(nix, "capture", return_value="nix (Determinate Nix 5.0.0) 2.99"), \
             patch.object(nix, "live") as live, self.assertRaises(RuntimeError):
            nix.NixRuntime().apply(core.Change("nix", "3.0.0", "4.0.0"))
        live.assert_not_called()

    def test_preview_never_changes_original_lock_or_activates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            original = '{"nodes":{"nixpkgs":{"locked":{"rev":"old"}}}}'
            (source / "flake.nix").write_text("{}")
            (source / "flake.lock").write_text(original)
            generation = root / "old-generation"
            generation.mkdir()
            provider = nix.HomeManager(root, {"home_manager_dir": str(source)})
            provider.profile = generation
            def command(args, **kwargs):
                if "update" in args:
                    (provider.snapshot / "flake.lock").write_text('{"nodes":{"nixpkgs":{"locked":{"rev":"new"}}}}')
                    return ""
                if "--raw" in args:
                    return "/nix/store/new-generation"
                if "--references" in args:
                    return "/nix/store/aaa-kitty-1.0"
                return '["/nix/store/bbb-kitty-2.0"]'
            with patch.object(nix, "capture", side_effect=command), patch.object(nix, "live") as live, \
                 patch("sys.stdout", io.StringIO()):
                changes = provider.plan()
            self.assertEqual((source / "flake.lock").read_text(), original)
            self.assertIn("kitty: 1.0 → 2.0", changes[0].details)
            live.assert_not_called()

    def test_source_edit_prevents_activation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "flake.lock").write_text("old")
            provider = nix.HomeManager(root / "work", {"home_manager_dir": str(source)})
            provider.original_hash = nix.tree_hash(source)
            provider.generation = str(provider.profile.resolve())
            (source / "flake.lock").write_text("new")
            with patch.object(nix, "live") as live, self.assertRaises(RuntimeError):
                provider.apply(core.Change("home-manager", "old", "new"))
            live.assert_not_called()

    def test_failed_build_does_not_activate_or_change_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "flake.lock").write_text("old")
            provider = nix.HomeManager(root / "work", {"home_manager_dir": str(root)})
            provider.ref = "ref"
            with patch.object(provider, "check_unchanged"), \
                 patch.object(nix, "run_nix", side_effect=RuntimeError("build failed")) as live, \
                 patch("sys.stdout", io.StringIO()), self.assertRaises(RuntimeError):
                provider.apply(core.Change("home-manager", "old", "new"))
            self.assertEqual((root / "flake.lock").read_text(), "old")
            live.assert_called_once()

    def test_same_version_rebuild_is_detectable(self):
        a = nix.store_packages(["/nix/store/aaaa-kitty-1.0"])
        b = nix.store_packages(["/nix/store/bbbb-kitty-1.0"])
        self.assertEqual(a["kitty"][0], b["kitty"][0])
        self.assertNotEqual(a["kitty"], b["kitty"])

    def test_outputs_are_merged_instead_of_overwriting_versions(self):
        packages = nix.store_packages(["/nix/store/aaaa-kitty-1.0", "/nix/store/bbbb-kitty-1.0-terminfo",
                                       "/nix/store/cccc-home-manager-path"])
        self.assertEqual(packages["kitty"][0], "1.0")
        self.assertEqual(len(packages["kitty"][1]), 2)
        self.assertNotIn("home-manager-path", packages)


class ProgressTests(unittest.TestCase):
    def test_nix_ansi_color_is_removed_without_question_mark_escape_fragments(self):
        self.assertEqual(core.clean_text("\x1b[35;1mwarning:\x1b[0m TLS EOF"), "warning: TLS EOF")

    def setUp(self):
        core.configure_output()
        self.addCleanup(core.configure_output)

    def test_progress_reuses_terminal_row_and_prints_one_completion_line(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output, \
             patch.object(output, "isatty", return_value=True), \
             patch.object(core.time, "monotonic", side_effect=range(1000)):
            progress = core.Progress("软件 下载", 100)
            for value in range(100):
                progress.show(value)
            self.assertEqual(output.getvalue().count("\n"), 0)
            progress.show(100, finished=True)
            self.assertEqual(output.getvalue().count("\n"), 1)
            self.assertIn("\r\033[2K", output.getvalue())
            self.assertIn("100%", output.getvalue())

    def test_redirected_progress_only_emits_completion(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            progress = core.Progress("下载", 100)
            for value in range(100):
                progress.show(value)
            self.assertEqual(output.getvalue(), "")
            progress.show(100, finished=True)
            self.assertEqual(output.getvalue().count("\n"), 1)
            self.assertNotIn("\r", output.getvalue())

    def test_narrow_terminal_accounts_for_chinese_width_and_clears_before_errors(self):
        import os
        with patch("sys.stdout", new_callable=io.StringIO) as output, \
             patch.object(output, "isatty", return_value=True), \
             patch.object(core.shutil, "get_terminal_size", return_value=os.terminal_size((10, 24))):
            core.status("中" * 20)
            self.assertEqual(output.getvalue(), "\r\033[2K" + "中" * 4)
            core.say("失败")
            self.assertTrue(output.getvalue().endswith("\r\033[2K失败\n"))

    def test_nix_transfer_uses_byte_counters_and_parent_package(self):
        renderer = NixProgress()
        events = [
            {"action": "start", "id": 1, "type": 100, "fields": ["/nix/store/aaa-kitty-1.0"]},
            {"action": "start", "id": 2, "type": 101, "parent": 1},
            {"action": "result", "id": 2, "type": 105, "fields": [50, 100, 0, 0]},
            {"action": "stop", "id": 2}]
        with patch("sys.stdout", new_callable=io.StringIO) as output, \
             patch.object(output, "isatty", return_value=True), \
             patch.object(core.time, "monotonic", side_effect=range(1000)):
            for event in events:
                renderer.line("@nix " + json.dumps(event))
        self.assertIn("kitty-1.0 下载/写入: 50%", output.getvalue())
        self.assertNotIn("100%", output.getvalue())

    def test_nix_unknown_lines_are_visible(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            renderer = NixProgress()
            renderer.line("real error")
            renderer.line("@nix broken-json")
        self.assertIn("real error", output.getvalue())
        self.assertIn("broken-json", output.getvalue())

    def test_nix_network_warnings_collapse_html_and_different_store_paths(self):
        with patch.object(core, "VERBOSE", False), patch("sys.stdout", new_callable=io.StringIO) as output:
            renderer = NixProgress()
            for name in ("first", "second", "first"):
                message = (f"warning: unable to download 'https://cache.example/{name}.narinfo': HTTP error 429\n"
                           "\nresponse body:\n<!DOCTYPE html>\n<html>Rate limited</html>; retrying in 100 ms (attempt 1/5)")
                renderer.line("@nix " + json.dumps({"action": "msg", "level": 1, "msg": message}))
            renderer.finish()
            renderer.line('@nix {"action":"msg","level":0,"msg":"signature verification failed"}')
        text = output.getvalue()
        self.assertIn("cache.example", text)
        self.assertIn("HTTP error 429", text)
        self.assertIn("共 3 次警告", text)
        self.assertNotIn("<html>", text)
        self.assertNotIn("<html>", "\n".join(renderer.logs))
        self.assertIn("signature verification failed", text)
        self.assertEqual(text.count("重复警告将汇总"), 1)

    def test_nix_distinct_network_failures_remain_visible_and_verbose_is_complete(self):
        messages = ["warning: unable to download 'https://cache.example/a': HTTP error 429\nresponse body:\n<html>limit</html>",
                    "warning: unable to download 'https://other.example/a': HTTP error 429",
                    "warning: unable to download 'https://cache.example/b': HTTP error 200 (curl error: Timeout was reached)"]
        for verbose in (False, True):
            with self.subTest(verbose=verbose), patch.object(core, "VERBOSE", verbose), \
                 patch("sys.stdout", new_callable=io.StringIO) as output:
                renderer = NixProgress()
                for message in messages:
                    renderer.line("@nix " + json.dumps({"action": "msg", "level": 1, "msg": message}))
                renderer.finish()
                text = output.getvalue()
                self.assertIn("other.example", text)
                self.assertIn("Timeout was reached", text)
                self.assertEqual("<html>limit</html>" in text, verbose)

    def test_nix_failure_tail_does_not_expand_html_again(self):
        message = "warning: unable to download 'https://cache.example/a': HTTP error 429\nresponse body:\n<html>limit</html>"
        process = Mock()
        process.stdout = io.StringIO("@nix " + json.dumps({"action": "msg", "level": 1, "msg": message}) + "\n")
        process.wait.return_value = 1
        with patch.object(core, "VERBOSE", False), \
             patch("client.nix_progress.subprocess.Popen", return_value=process), \
             patch("sys.stdout", new_callable=io.StringIO) as output, self.assertRaises(RuntimeError):
            run_nix(["nix", "build", "example"])
        self.assertIn("HTTP error 429", output.getvalue())
        self.assertNotIn("<html>", output.getvalue())
        self.assertNotIn("100%", output.getvalue())

    def test_nix_process_failure_is_not_reported_as_success(self):
        process = Mock()
        process.stdout = io.StringIO('@nix {"action":"msg","msg":"build failed"}\n')
        process.wait.return_value = 1
        with patch("client.nix_progress.subprocess.Popen", return_value=process), \
             patch("sys.stdout", new_callable=io.StringIO) as output, self.assertRaises(RuntimeError):
            run_nix(["nix", "build", "example"])
        self.assertNotIn("100%", output.getvalue())


class ChatTests(unittest.TestCase):
    URL = "https://qqdl.gtimg.cn/qqfile/QQNTV2/release/QQ_3.2.34_amd64.deb"

    def test_apt_retries_transient_network_failure_before_using_index(self):
        for message in ("Could not handshake: TLS connection terminated", "502 Bad Gateway"):
            with self.subTest(message=message), \
                 patch.object(chat.source, "in_chat", side_effect=[RuntimeError(message), ""]) as run, \
                 patch.object(chat.source.time, "sleep") as sleep:
                chat.source.refresh_apt()
                self.assertEqual(run.call_count, 2)
                sleep.assert_called_once_with(1)

    def test_apt_exhausted_network_failure_and_signature_failure_still_fail(self):
        for message, count in (("Connection failed", 3), ("The following signatures were invalid", 1)):
            with self.subTest(message=message), \
                 patch.object(chat.source, "in_chat", side_effect=RuntimeError(message)) as run, \
                 patch.object(chat.source.time, "sleep"), self.assertRaises(RuntimeError):
                chat.source.refresh_apt()
            self.assertEqual(run.call_count, count)

    def test_qq_signing_matches_official_api_and_keeps_same_installer(self):
        signed = self.URL + "?sign=abc&t=123"
        with patch.object(chat.source, "fetch", return_value=json.dumps({"retcode": 0, "data": {"url": signed}}).encode()) as fetch:
            self.assertEqual(chat.source.qq_signed_url(self.URL), signed)
        args, kwargs = fetch.call_args
        self.assertEqual(args[0], "https://im.qq.com/http2rpc/gotrpc/noauth/trpc.qqntv2.urlsign.UrlSign/GetSign")
        self.assertEqual(json.loads(kwargs["data"]), {"url": self.URL})
        self.assertEqual(json.loads(kwargs["headers"]["x-oidb"])["uint32_command"], "0x9b8e")

    def test_qq_signing_rejects_wrong_host_path_missing_signature_or_api_failure(self):
        for url, code in [(self.URL.replace("qqdl.gtimg.cn", "example.org") + "?sign=x&t=1", 0),
                          (self.URL.replace("3.2.34", "9.9.9") + "?sign=x&t=1", 0),
                          (self.URL, 0), (self.URL + "?sign=x&t=1", 1)]:
            with self.subTest(url=url, code=code), \
                 patch.object(chat.source, "fetch", return_value=json.dumps({"retcode": code, "data": {"url": url}}).encode()), \
                 self.assertRaises(ValueError):
                chat.source.qq_signed_url(self.URL)

    def test_qq_check_reads_signed_deb_and_remembers_unsigned_source(self):
        signed = self.URL + "?sign=x&t=1"
        response = Mock()
        response.geturl.return_value = signed
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.object(chat.source, "vendor_source", return_value={"url": self.URL}), \
             patch.object(chat.source, "qq_signed_url", return_value=signed), \
             patch.object(chat.source.urllib.request, "urlopen", return_value=response) as open_, \
             patch.object(chat.source, "read_deb_control", return_value={"Package": "linuxqq", "Version": "3.2.34", "Architecture": "amd64"}):
            result = chat.source.official_release("linuxqq")
        self.assertEqual(open_.call_args.args[0].full_url, signed)
        self.assertEqual(result["source_url"], self.URL)

    def test_qq_apply_renews_same_url_and_retries_403_once_without_resolving_latest(self):
        provider = chat.Chat(["linuxqq"])
        change = core.Change("chat:linuxqq", "1", "2", data={"source_url": self.URL, "url": "expired"})
        with patch.object(chat.source, "installed_packages", side_effect=[{"linuxqq": "1"}, {"linuxqq": "2"}]), \
             patch.object(chat.source, "qq_signed_url", side_effect=["fresh-1", "fresh-2"]) as sign, \
             patch.object(chat.source, "vendor_source") as latest, \
             patch.object(chat, "download", side_effect=[urllib.error.HTTPError("url", 403, "expired", {}, None), None]) as download, \
             patch.object(chat.source, "validate_download") as validate, \
             patch.object(chat.source, "in_chat", return_value="/var/tmp/opt-updater.ABC"), \
             patch.object(chat, "live"), patch("sys.stdout", io.StringIO()):
            provider.apply(change)
        self.assertEqual([c.args[0] for c in sign.call_args_list], [self.URL, self.URL])
        self.assertEqual([c.args[0] for c in download.call_args_list], ["fresh-1", "fresh-2"])
        latest.assert_not_called()
        self.assertEqual(validate.call_args.args[1:3], ("linuxqq", "2"))

    def test_qq_second_403_stops_before_container_install(self):
        with patch.object(chat.source, "installed_packages", return_value={"linuxqq": "1"}), \
             patch.object(chat.source, "qq_signed_url", return_value="signed") as sign, \
             patch.object(chat, "download", side_effect=urllib.error.HTTPError("url", 403, "denied", {}, None)), \
             patch.object(chat.source, "in_chat") as container, self.assertRaises(urllib.error.HTTPError):
            chat.Chat(["linuxqq"]).apply(core.Change("chat:linuxqq", "1", "2", data={"source_url": self.URL}))
        self.assertEqual(sign.call_count, 2)
        container.assert_not_called()

    def test_vendor_failure_does_not_discard_other_plans(self):
        good, bad = Mock(), Mock()
        good.key, bad.key = "chat:wechat", "chat:feishu"
        good.available.return_value = bad.available.return_value = True
        good.plan.return_value = [core.Change("chat:wechat", "1", "2")]
        bad.plan.side_effect = RuntimeError("HTTP 403")
        with patch("sys.stdout", io.StringIO()):
            plan, errors = cli.collect([good, bad], True)
        self.assertEqual(len(plan), 1)
        self.assertEqual(errors, ["chat:feishu"])

    def test_apt_dependency_drift_prevents_install(self):
        provider = chat.Chat(["apt"])
        change = core.Change("chat:apt", "old", "new", data={"packages": ["a=2"], "rows": [("a", "1", "2")]})
        with patch.object(chat.source, "in_chat", return_value="Inst a [1] (2 repo)\nInst b (3 repo)"), \
             patch.object(chat, "live") as live, self.assertRaises(RuntimeError):
            provider.apply(change)
        live.assert_not_called()


class InstallerTests(unittest.TestCase):
    def test_installer_keeps_original_and_installs_working_entrypoint(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            (prefix / "bin").mkdir()
            (prefix / "bin/update").write_text("original")
            import os
            env = {**os.environ, "UPDATE_INSTALL_PREFIX": directory}
            if os.geteuid() == 0:
                self.skipTest("user installer intentionally refuses root")
            subprocess.run(["bash", str(root / "install-update.sh")], env=env, check=True, capture_output=True)
            result = subprocess.run([str(prefix / "bin/update"), "--list"], check=True, text=True, capture_output=True)
            self.assertIn("home-manager", result.stdout)
            self.assertEqual((prefix / "bin/update.before-unified-update").read_text(), "original")
            subprocess.run(["bash", str(root / "install-update.sh")], env=env, check=True, capture_output=True)
            self.assertEqual((prefix / "bin/update.before-unified-update").read_text(), "original")


if __name__ == "__main__":
    unittest.main()
