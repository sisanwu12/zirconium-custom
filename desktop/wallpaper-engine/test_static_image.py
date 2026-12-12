"""Verify native-frame decoding, rendering settings, and stale-hook recovery."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from PIL import Image


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync = load("we_theme_sync", "we-theme-sync.py")
worker = load("we_frame_worker", "capture-frame.py")


class RenderedStillTests(unittest.TestCase):
    def test_padded_shm_bgra_is_single_png_with_correct_colors_and_rotation(self):
        frame = worker.Frame()
        frame.kind, frame.width, frame.height, frame.n_planes = 2, 2, 1, 1
        frame.shm_stride, frame.shm_size = 12, 12
        fd = os.memfd_create("frame-test")
        try:
            os.write(fd, b"prefix" + bytes([0, 0, 255, 255, 255, 0, 0, 255]) + b"pad!")
            frame.planes[0].fd, frame.planes[0].offset = fd, 6
            packed = worker.packed_bgra(frame)
            self.assertEqual(len(packed), 8)
            with tempfile.TemporaryDirectory() as directory:
                raw, image = Path(directory) / "frame.bgra", Path(directory) / "frame.png"
                raw.write_bytes(packed)
                sync.png_from_bgra(raw, {"width": 2, "height": 1}, 90, image)
                with Image.open(image) as png:
                    self.assertEqual(png.n_frames, 1)
                    self.assertEqual(png.size, (1, 2))
                    self.assertEqual(png.convert("RGB").getpixel((0, 0)), (255, 0, 0))
                    self.assertEqual(png.convert("RGB").getpixel((0, 1)), (0, 0, 255))
            frame.shm_size = 7
            with self.assertRaises(ValueError):
                worker.packed_bgra(frame)
        finally:
            os.close(fd)

    def test_request_uses_output_resolution_and_custom_scene_properties_without_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            source = home / "123"
            source.mkdir()
            (source / "project.json").write_text('{"type":"scene","file":"scene.pkg"}')
            app = home / ".local/opt/we-layerd/current"
            app.mkdir(parents=True)
            (app / "install.json").write_text('{"version":"0.2.10","sha256":"pinned"}')
            config = {"renderer": {"source": "/old-fallback", "assets_path": "/assets", "max_fps": 30,
                                   "options_json": '{"scene":{"other":true}}'},
                      "wallpapers": {"123": {"fill_mode": "fit", "rotation_degrees": "deg90",
                                             "user_properties": {"color": "0.1 0.2 0.3"}}}}
            with mock.patch.object(sync, "HOME", home):
                request = sync.build_request(source, config, {"last_frame_width": 2880,
                                                              "last_frame_height": 1800})
            self.assertEqual(request["source"], str(source))
            self.assertEqual((request["width"], request["height"]), (2880, 1800))
            self.assertEqual((request["fps"], request["fill"], request["rotation"]), (30, 2, 90))
            self.assertEqual(request["options"]["scene"]["userProperties"], {"color": "0.1 0.2 0.3"})
            self.assertTrue(request["options"]["scene"]["other"])

    def test_slow_capture_does_not_block_restore_or_apply_after_wallpaper_changed(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            settings = state / "settings.json"
            settings.write_text("{}")

            def capture(request):
                # The restore lock must remain available while the GPU is busy.
                with (state / "theme-sync.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return state / "first-frame.png"

            with mock.patch.multiple(sync, STATE=state, SETTINGS=settings), \
                    mock.patch.dict(os.environ, WE_LAYERD_SOURCE="/wallpaper"), \
                    mock.patch.object(sync, "capture_request", side_effect=[({"test": 1}, "eDP-1"), (None, "")]), \
                    mock.patch.object(sync, "rendered_still", side_effect=capture), \
                    mock.patch.object(sync, "run", return_value=json.dumps({"colors": {
                        "source_color": {"default": {"color": "#123456"}}}})), \
                    mock.patch.object(sync, "apply_still") as apply:
                sync.sync()
                apply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
