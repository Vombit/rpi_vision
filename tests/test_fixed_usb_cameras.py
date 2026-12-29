import os
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import cv2
import numpy as np
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import camera
import config
import main
import v4l2
from camera_panel import NO_CAMERA
from processing import STATUS_NORMAL, STATUS_NO_REFERENCE


LEFT = "/dev/v4l/by-path/left-video-index0"
RIGHT = "/dev/v4l/by-path/right-video-index0"


class VideoDevice:
    def __init__(self, source, connected):
        self.source = source
        self.connected = connected

    def isOpened(self):
        return self.source in self.connected

    def set(self, *_):
        return True

    def get(self, _):
        return 64

    def getBackendName(self):
        return "V4L2"

    def read(self):
        if not self.isOpened():
            return False, None
        brightness = 80 if self.source == LEFT else 160
        return True, np.full((64, 64, 3), brightness, dtype=np.uint8)

    def release(self):
        pass


class FixedUSBCameraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or QApplication([])

    def wait_for(self, condition):
        for _ in range(100):
            if condition():
                return
            QTest.qWait(20)
        self.assertTrue(condition())

    def test_disconnect_and_refresh_keep_both_panel_assignments(self):
        connected = {LEFT, RIGHT}
        with (
            patch.object(camera.sys, "platform", "linux"),
            patch.object(config, "CAMERA_BACKEND", "opencv"),
            patch.object(config, "CAMERA_COUNT", 1),
            patch.object(config, "USB_CAMERA_DEVICES", (LEFT, RIGHT)),
            patch.object(camera.os.path, "realpath", side_effect=lambda path: path),
            patch.object(v4l2, "available", return_value=True),
            patch.object(v4l2, "apply_for_index", return_value=True) as apply_controls,
            patch.object(cv2, "VideoCapture", side_effect=lambda path, _: VideoDevice(path, connected)) as open_capture,
            patch.object(main, "gpio") as gpio,
        ):
            window = main.MainWindow()
            try:
                left, right = window._panels
                self.wait_for(lambda: left.status == right.status == STATUS_NO_REFERENCE)
                self.assertIn((LEFT, cv2.CAP_V4L2), [call.args for call in open_capture.call_args_list])
                self.assertIn((RIGHT, cv2.CAP_V4L2), [call.args for call in open_capture.call_args_list])
                self.assertCountEqual([call.args for call in apply_controls.call_args_list], [(LEFT,), (RIGHT,)])
                self.assertFalse(left.camera_combo.isEnabled())
                self.assertFalse(right.camera_combo.isEnabled())
                right._change_roi((0.2, 0.2, 0.8, 0.8))
                left._set_status(STATUS_NORMAL)
                right._set_status(STATUS_NORMAL)
                gpio.set_ready.assert_called_with(True)

                connected.remove(RIGHT)
                self.wait_for(lambda: right.status == NO_CAMERA)
                gpio.set_ready.assert_called_with(False)
                left_generation = left._generation

                connected.add(RIGHT)
                window.refresh_button.click()
                self.wait_for(lambda: right.status == STATUS_NO_REFERENCE)
                self.assertEqual(left.camera_combo.currentData(), LEFT)
                self.assertEqual(right.camera_combo.currentData(), RIGHT)
                self.assertEqual(left._generation, left_generation)
                self.assertEqual(right.roi, (0.2, 0.2, 0.8, 0.8))
                self.assertEqual(open_capture.call_count, 3)
                gpio.set_ready.assert_called_with(False)
            finally:
                window.close()

    def test_aliases_of_the_same_device_cannot_fill_both_panels(self):
        with patch.object(camera.os.path, "realpath", return_value="/dev/video0"):
            self.assertEqual(camera.usb_capture_sources((LEFT, RIGHT)), (None, None))

    def test_settings_use_the_configured_path(self):
        with patch.object(v4l2, "load_saved", return_value={LEFT: {"brightness": 20}}):
            self.assertEqual(v4l2.device_for_index(LEFT), LEFT)
            self.assertEqual(v4l2.controls_for_index(LEFT)["brightness"], 20)
            self.assertNotIn("brightness", v4l2.controls_for_index(RIGHT))

    def test_saving_each_camera_preserves_other_saved_controls(self):
        path = Path.cwd() / f".test-v4l2-{uuid4().hex}.json"
        self.addCleanup(path.unlink, missing_ok=True)
        with (
            patch.object(v4l2, "SETTINGS_PATH", path),
            patch.object(config, "V4L2_CONTROLS", {}),
            patch.object(v4l2, "set_controls", return_value=(True, [])) as apply,
        ):
            self.assertTrue(v4l2.apply_values(LEFT, {"brightness": 20})[0])
            self.assertTrue(v4l2.apply_values(RIGHT, {"brightness": 45})[0])
            self.assertTrue(v4l2.apply_values(LEFT, {"gain": 4})[0])
            self.assertEqual(v4l2.load_saved(), {
                LEFT: {"brightness": 20, "gain": 4},
                RIGHT: {"brightness": 45},
            })
            self.assertEqual([call.args[0] for call in apply.call_args_list], [LEFT, RIGHT, LEFT])
