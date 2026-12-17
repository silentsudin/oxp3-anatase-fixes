# SPDX-License-Identifier: MIT
"""oxp3-mesa-keep must restore the Flatpak runtime overrides before Anatase copies them.

anatase-flatpak-extensions builds Game Mode Steam's runtime as an overlay whose top layer is a
copy of the overrides directory, taken once when the service starts. Every boot clears the /usr
overlay, so the overrides hold the image's Mesa until oxp3-mesa-keep puts ours back. Without an
ordering between the two, registration won the race on every boot from 2026-11-23 to 2026-11-27
(finished 10:01:39, overrides restored 10:01:44) and every Game Mode game ran the image's Mesa
26.2.6 until the next install.
"""
from __future__ import annotations

import configparser
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[2] / "files"
UNIT = FILES / "oxp3-mesa-keep.service"
SCRIPT = FILES / "oxp3-mesa-keep.sh"


def unit_list(key: str) -> list[str]:
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    cp.read(UNIT)
    return cp.get("Unit", key, fallback="").split()


class MesaKeepOrder(unittest.TestCase):
    def test_runs_before_runtime_registration(self) -> None:
        self.assertIn("anatase-flatpak-extensions.service", unit_list("Before"))

    def test_still_runs_before_the_session(self) -> None:
        self.assertIn("display-manager.service", unit_list("Before"))

    def test_not_ordered_after_registration(self) -> None:
        # an After= on it would turn the Before= into an ordering cycle
        self.assertNotIn("anatase-flatpak-extensions.service", unit_list("After"))

    def test_late_restore_asks_for_reregistration_without_blocking(self) -> None:
        text = SCRIPT.read_text()
        self.assertIn("systemctl --no-block try-restart anatase-flatpak-extensions.service", text)
        # and only when no Flatpak app holds the runtime mounted
        self.assertIn("flatpak ps --columns=application", text)


if __name__ == "__main__":
    unittest.main()
