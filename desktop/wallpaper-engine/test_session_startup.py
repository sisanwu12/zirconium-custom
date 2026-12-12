"""Regression tests for the DMS / graphical-session cold-start transaction."""
import configparser
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


UNIT = Path(__file__).with_name("we-layerd.service").read_text()


def verify_transaction(wallpaper_unit):
    with tempfile.TemporaryDirectory(prefix="we-layerd-unit-test-") as root:
        root = Path(root)
        # Preserve the important installed DMS semantics: it requires an
        # already-active graphical-session target, then signals readiness.
        (root / "dms.service").write_text("""[Unit]
Description=DMS ordering fixture
PartOf=graphical-session.target
After=graphical-session.target
Requisite=graphical-session.target
[Service]
Type=notify
ExecStart=/usr/bin/true
""")
        (root / "graphical-session.target").write_text("""[Unit]
Description=Graphical session ordering fixture
Wants=dms.service
""")
        for name in ("basic.target", "shutdown.target"):
            (root / name).write_text("[Unit]\nDescription=Test fixture\nDefaultDependencies=no\n")
        for name in ("app.slice", "-.slice"):
            (root / name).write_text("[Unit]\nDescription=Test fixture\nDefaultDependencies=no\n")
        (root / "we-layerd.service").write_text(wallpaper_unit)
        parsed = configparser.ConfigParser(interpolation=None)
        parsed.read_string(wallpaper_unit)
        for parent in parsed["Install"]["WantedBy"].split():
            wants = root / (parent + ".wants")
            wants.mkdir(exist_ok=True)
            (wants / "we-layerd.service").symlink_to(root / "we-layerd.service")
        env = dict(os.environ, SYSTEMD_UNIT_PATH=str(root))
        return subprocess.run(["systemd-analyze", "--user", "--man=no", "--generators=no",
                               "verify", "graphical-session.target"],
                              env=env, text=True, capture_output=True, timeout=20)


class SessionOrderingTests(unittest.TestCase):
    def test_cold_graphical_session_has_no_ordering_cycle(self):
        result = verify_transaction(UNIT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ordering cycle", result.stderr.lower())

    def test_old_graphical_target_install_reproduces_dms_cycle(self):
        # Recreate the two edges of the installed pre-fix unit, before DMS
        # ordering and graphical-session target ordering were corrected.
        old = UNIT.replace("WantedBy=dms.service", "WantedBy=graphical-session.target")
        old = old.replace("After=graphical-session.target dms.service",
                          "After=graphical-session-pre.target dms.service")
        result = verify_transaction(old)
        # systemd may return success after breaking a Wants= cycle by deleting
        # a startup job. The diagnostic, not the exit code, catches this bug.
        self.assertIn("ordering cycle", result.stderr.lower())

    def test_static_recovery_survives_dms_ipc_being_offline(self):
        spec = importlib.util.spec_from_file_location("wallpaper_mode",
                                                     Path(__file__).with_name("wallpaper-mode.py"))
        mode = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mode)
        with tempfile.TemporaryDirectory(prefix="we-layerd-recovery-test-") as root:
            home = Path(root)
            with mock.patch.multiple(mode, HOME=home, STATE=home,
                                     SETTINGS=home / "settings.json", SESSION=home / "session.json",
                                     SNAPSHOT=home / "snapshot.json"):
                mode.SETTINGS.write_text(json.dumps({"screenPreferences": {"wallpaper": [],
                                                     "lockScreen": ["eDP-1"]}, "panelSize": 47}))
                mode.SESSION.write_text(json.dumps({"wallpaperPath": "/original.jpg"}))
                mode.SNAPSHOT.write_text(json.dumps({"settings": {
                    "screenPreferences": {"present": True, "value": {"wallpaper": ["all"]}},
                    "matugenSeedColor": {"present": False, "value": None}},
                    "session": {}, "carousel_enabled": True}))
                with mock.patch.object(mode, "run", return_value=subprocess.CompletedProcess([], 1, "", "offline")):
                    mode.restore()
                settings = mode.load(mode.SETTINGS)
                self.assertEqual(settings["screenPreferences"], {"wallpaper": ["all"],
                                                                 "lockScreen": ["eDP-1"]})
                self.assertEqual(settings["panelSize"], 47)
                self.assertEqual(mode.load(mode.SESSION)["wallpaperPath"], "/original.jpg")
                self.assertTrue(mode.load(home / ".config/dms/plugin_settings.json")
                                ["wallpaperCarousel"]["enabled"])
                self.assertFalse(mode.SNAPSHOT.exists())


if __name__ == "__main__":
    unittest.main()
