# SPDX-License-Identifier: MIT
"""Exercise scheduler upgrades and fallback without touching the host scheduler."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTALLER = REPO / "tools/oxp3-hw-install.sh"
LAUNCHER = REPO / "files/oxp3-gaming-sched"
UNIT = "oxp3-gaming-sched.service"


class GamingScheduler(unittest.TestCase):
    def test_prefixed_install_upgrade_reinstall_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root, cache = base / "root", base / "cache"
            root.mkdir()
            cache_out = cache / "out"
            cache_out.mkdir(parents=True)
            binary = cache_out / "scx_oxp3-hybrid"
            binary.write_text("#!/bin/sh\nexit 0\n")
            binary.chmod(0o755)
            unit = root / "etc/systemd/system" / UNIT
            dropins = unit.with_suffix(".service.d")
            dropins.mkdir(parents=True)
            unit.write_text("[Service]\nExecStart=/usr/bin/scx_lavd\n")
            profile = dropins / "50-profile.conf"
            profile.touch()
            custom = dropins / "10-local.conf"
            custom.touch()
            cmd = [str(INSTALLER), "--root", str(root), "--sched"]
            env = dict(os.environ, OXP3_CACHE=str(cache))
            subprocess.run(cmd, env=env, check=True, capture_output=True)
            deployed = root / "usr/local/libexec" / binary.name
            launcher = root / "usr/local/libexec" / LAUNCHER.name
            self.assertEqual(binary.read_bytes(), deployed.read_bytes())
            self.assertEqual(LAUNCHER.read_bytes(), launcher.read_bytes())
            self.assertIn("ExecStart=/usr/local/libexec/oxp3-gaming-sched", unit.read_text())
            self.assertFalse(profile.exists())
            self.assertTrue(custom.exists())
            before = deployed.stat().st_mtime_ns
            subprocess.run(cmd, env=env, check=True, capture_output=True)
            self.assertEqual(before, deployed.stat().st_mtime_ns)
            binary.write_text("#!/bin/sh\nexit 1\n")
            subprocess.run(cmd, env=env, check=True, capture_output=True)
            self.assertEqual(binary.read_bytes(), deployed.read_bytes())
            subprocess.run([*cmd, "--uninstall"], env=env, check=True, capture_output=True)
            for file in (unit, deployed, launcher):
                self.assertFalse(file.exists())
            self.assertTrue(custom.exists())

    def test_launcher_prefers_hybrid_and_falls_back_on_failure_or_absence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hybrid, stock = root / "hybrid", root / "stock"
            script = LAUNCHER.read_text().replace("/usr/local/libexec/scx_oxp3-hybrid", str(hybrid))
            script = script.replace("/usr/bin/scx_lavd", str(stock))
            stock.write_text("#!/bin/sh\necho stock\n")
            stock.chmod(0o755)
            for code, expected in ((0, "hybrid"), (1, "hybrid\nstock"), (None, "stock")):
                with self.subTest(code=code):
                    if code is None:
                        hybrid.unlink()
                    else:
                        hybrid.write_text(f"#!/bin/sh\necho hybrid\nexit {code}\n")
                        hybrid.chmod(0o755)
                    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(result.stdout.strip(), expected)


if __name__ == "__main__":
    unittest.main()
