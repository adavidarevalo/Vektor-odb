"""Carpetas de usuario y detección de puertos en Linux, macOS y Windows."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vektor_obd import config
from vektor_obd.obd import transport


def _env(**values: str) -> dict[str, str]:
    clean = {k: v for k, v in os.environ.items() if k not in {"XDG_CONFIG_HOME", "XDG_DATA_HOME", "APPDATA",
                                                              "LOCALAPPDATA", "VEKTOR_DATA_DIR"}}
    clean.update(values)
    return clean


class UserDirsTest(unittest.TestCase):
    def test_linux_keeps_xdg_defaults(self) -> None:
        with mock.patch.object(config.sys, "platform", "linux"), mock.patch.dict(os.environ, _env(), clear=True):
            self.assertEqual(config.user_data_dir(), Path.home() / ".local" / "share" / "vektor-obd")
            self.assertEqual(config.user_config_dir(), Path.home() / ".config" / "vektor-obd")

    def test_xdg_variables_win_everywhere(self) -> None:
        env = _env(XDG_DATA_HOME="/x/data", XDG_CONFIG_HOME="/x/conf")
        with mock.patch.object(config.sys, "platform", "darwin"), mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(config.user_data_dir(), Path("/x/data/vektor-obd"))
            self.assertEqual(config.user_config_dir(), Path("/x/conf/vektor-obd"))

    def test_macos_application_support(self) -> None:
        with mock.patch.object(config.sys, "platform", "darwin"), mock.patch.dict(os.environ, _env(), clear=True):
            expected = Path.home() / "Library" / "Application Support" / "vektor-obd"
            self.assertEqual(config.user_data_dir(), expected)
            self.assertEqual(config.user_config_dir(), expected)

    def test_windows_appdata(self) -> None:
        env = _env(APPDATA="C:/Users/u/AppData/Roaming", LOCALAPPDATA="C:/Users/u/AppData/Local")
        with mock.patch.object(config.sys, "platform", "win32"), mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(config.user_data_dir(), Path("C:/Users/u/AppData/Local/vektor-obd"))
            self.assertEqual(config.user_config_dir(), Path("C:/Users/u/AppData/Roaming/vektor-obd"))

    def test_explicit_data_dir_still_wins(self) -> None:
        with mock.patch.dict(os.environ, _env(VEKTOR_DATA_DIR="/elsewhere"), clear=True):
            self.assertEqual(config._default_data_dir(), Path("/elsewhere"))


def _port(device: str, description: str = "", vid: int | None = None, pid: int | None = None) -> SimpleNamespace:
    return SimpleNamespace(device=device, description=description, manufacturer=None, product=None, vid=vid, pid=pid)


class PortDetectionTest(unittest.TestCase):
    def _detect(self, platform: str, ports: list[SimpleNamespace]) -> list[str]:
        with mock.patch.object(transport.sys, "platform", platform), \
                mock.patch.object(transport.list_ports, "comports", return_value=ports):
            return [c.device for c in transport.detect_ports()]

    def test_macos_uses_cu_and_skips_tty_and_bluetooth(self) -> None:
        devices = self._detect("darwin", [
            _port("/dev/tty.usbserial-A1"), _port("/dev/cu.usbserial-A1"),
            _port("/dev/cu.Bluetooth-Incoming-Port"), _port("/dev/cu.debug-console"),
        ])
        self.assertEqual(devices, ["/dev/cu.usbserial-A1"])

    def test_windows_com_ports_ranked_by_known_bridge(self) -> None:
        bridge = next(iter(transport._KNOWN_USB_BRIDGES))
        devices = self._detect("win32", [_port("COM1", "Puerto de comunicaciones"),
                                         _port("COM4", "USB Serial Port", vid=bridge[0], pid=bridge[1])])
        self.assertEqual(devices[0], "COM4")

    def test_hint_matches_platform(self) -> None:
        with mock.patch.object(transport.sys, "platform", "win32"):
            self.assertIn("COM", transport.not_found_hint())
        with mock.patch.object(transport.sys, "platform", "darwin"):
            self.assertIn("/dev/cu.", transport.not_found_hint())


if __name__ == "__main__":
    unittest.main()
