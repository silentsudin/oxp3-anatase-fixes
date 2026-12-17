# SPDX-License-Identifier: MIT
"""A flat battery wipes the enrolled MOK (docs/hw/flat-battery.md).

oxp3-kmod-fallback must bring up the stock drivers when ours are refused, and must do nothing
otherwise. oxp3-suspend-guard must power off before the battery is empty, and must never get in
the way of an ordinary suspend. Both run here against stub commands and a synthetic sysfs.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

FILES = Path(__file__).resolve().parents[2] / "files"
MODULES = {
    "xe": "drivers/gpu/drm/xe/xe",
    "iwlwifi": "drivers/net/wireless/intel/iwlwifi/iwlwifi",
    "iwlmld": "drivers/net/wireless/intel/iwlwifi/mld/iwlmld",
    "btintel": "drivers/bluetooth/btintel",
    "btintel_pcie": "drivers/bluetooth/btintel_pcie",
}


class Sandbox(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="oxp3-flat-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "log"
        self.log.touch()

    def write(self, rel: str, text: str = "") -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def stub(self, name: str, body: str) -> Path:
        path = self.bin / name
        path.write_text(f'#!/bin/bash\nR="{self.root}"\necho "{name} $*" >> "$R/log"\n{body}\n')
        path.chmod(0o755)
        return path

    def run_file(self, name: str, **env: object) -> subprocess.CompletedProcess:
        full = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}",
                **{k: str(v) for k, v in env.items()}}
        return subprocess.run([str(FILES / name)], env=full, capture_output=True, text=True, timeout=30)

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


class KmodFallback(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        for rel in MODULES.values():
            self.write(f"mod/updates/{rel}.ko.xz")
            self.write(f"mod/kernel/{rel}.ko.xz")
        (self.root / "sys").mkdir()
        self.mark = self.root / "mark"

    def go(self, modprobe: str) -> subprocess.CompletedProcess:
        self.stub("modprobe", modprobe)
        return self.run_file("oxp3-kmod-fallback", OXP3_MODDIR=self.root / "mod",
                             OXP3_SYSMOD=self.root / "sys", OXP3_FALLBACK_MARK=self.mark)

    # Like the real thing: by name finds updates/ (refused); by path loads that file, but only
    # when the modules it depends on are in already, because those are looked up by name.
    REFUSED = r'''
deny() { echo "modprobe: ERROR: could not insert '$1': Key was rejected by service" >&2; exit 1; }
case $1 in /*) ;; *) deny "$1" ;; esac
m=${1##*/}; m=${m%.ko.xz}
case $m in iwlmld) d=iwlwifi ;; btintel_pcie) d=btintel ;; *) d= ;; esac
[[ -z $d || -e $R/sys/$d ]] || deny "$d"
mkdir "$R/sys/$m"'''

    def test_refused_modules_are_replaced_by_stock(self) -> None:
        res = self.go(self.REFUSED)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual({p.name for p in (self.root / "sys").iterdir()}, set(MODULES))
        self.assertEqual(self.mark.read_text().split(), list(MODULES))

    def test_loaded_modules_are_left_alone(self) -> None:
        for name in MODULES:
            (self.root / "sys" / name).mkdir()
        self.mark.write_text("xe\n")
        self.assertEqual(self.go("exit 1").returncode, 0)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.mark.exists())

    def test_trusted_key_never_loads_stock(self) -> None:
        self.assertEqual(self.go("exit 0").returncode, 0)
        self.assertEqual(self.calls(), [f"modprobe {m}" for m in MODULES])
        self.assertFalse(self.mark.exists())

    def test_other_errors_do_not_trigger_the_fallback(self) -> None:
        self.go('echo "modprobe: ERROR: could not insert: No such device" >&2; exit 1')
        self.assertFalse(any("/" in c for c in self.calls()))

    def test_stock_failure_is_reported(self) -> None:
        res = self.go('echo "Key was rejected by service" >&2; exit 1')
        self.assertEqual(res.returncode, 1)
        self.assertFalse(self.mark.exists())


class SuspendGuard(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.write("rtc/since_epoch", "1000000\n")
        self.alarm = self.write("rtc/wakealarm")
        self.battery(80)
        self.write("ps/ADP1/online", "0\n")
        self.stub("systemctl", "")

    def battery(self, cap: int, status: str = "Discharging") -> None:
        self.write("ps/BAT0/capacity", f"{cap}\n")
        self.write("ps/BAT0/status", f"{status}\n")

    # one suspend ended by the alarm, draining 0.7 %/h (rounded up) for as long as it lasted
    TO_ALARM = r'''
a=$(<"$R/rtc/wakealarm"); n=$(<"$R/rtc/since_epoch"); c=$(<"$R/ps/BAT0/capacity")
echo "$a" > "$R/rtc/since_epoch"
echo $(( c - ((a - n) * 7 + 35999) / 36000 )) > "$R/ps/BAT0/capacity"'''

    def go(self, sleep: str) -> subprocess.CompletedProcess:
        return self.run_file("oxp3-suspend-guard", OXP3_SYSTEMD_SLEEP=self.stub("sd-sleep", sleep),
                             OXP3_RTC=self.root / "rtc", OXP3_POWER_SUPPLY=self.root / "ps", OXP3_SETTLE=0)

    def sleeps(self) -> int:
        return self.calls().count("sd-sleep suspend")

    def test_user_wake_is_a_plain_resume(self) -> None:
        res = self.go('echo 1030000 > "$R/rtc/since_epoch"')
        self.assertEqual((res.returncode, self.calls()), (0, ["sd-sleep suspend"]))
        self.assertEqual(self.alarm.read_text(), "0\n")     # disarmed

    def test_first_check_is_two_days_out_from_80_percent(self) -> None:
        self.go('cp "$R/rtc/wakealarm" "$R/armed"')
        self.assertEqual(int((self.root / "armed").read_text()) - 1000000, 48 * 3600)

    def test_drained_while_asleep_powers_off_with_few_wakes(self) -> None:
        self.go(self.TO_ALARM)
        self.assertEqual(self.calls()[-1], "systemctl --no-block poweroff")
        self.assertLessEqual(self.sleeps(), 9)
        self.assertGreaterEqual(int((self.root / "ps/BAT0/capacity").read_text()), 6)

    def test_low_on_the_charger_does_not_power_off(self) -> None:
        self.battery(4, "Charging")
        self.write("ps/ADP1/online", "1\n")
        self.go('n=$(grep -c sd-sleep "$R/log"); (( n > 2 )) || cp "$R/rtc/wakealarm" "$R/rtc/since_epoch"')
        self.assertEqual(self.calls(), ["sd-sleep suspend"] * 3)

    def test_failed_suspend_is_passed_on(self) -> None:
        self.assertEqual(self.go("exit 3").returncode, 3)
        self.assertEqual(self.sleeps(), 1)

    def test_foreign_alarm_is_not_touched(self) -> None:
        self.alarm.write_text("1000600\n")
        self.go("")
        self.assertEqual((self.sleeps(), self.alarm.read_text()), (1, "1000600\n"))

    def test_unreadable_battery_or_clock_still_suspends(self) -> None:
        for rel in ("ps/BAT0/capacity", "rtc/since_epoch"):
            with self.subTest(rel):
                self.log.write_text("")
                self.write(rel, "\n")
                self.assertEqual(self.go("").returncode, 0)
                self.assertEqual(self.sleeps(), 1)


class Wiring(unittest.TestCase):
    def test_drop_in_replaces_exec_and_survives_a_missing_script(self) -> None:
        lines = (FILES / "oxp3-suspend-guard.conf").read_text().splitlines()
        execs = [l for l in lines if l.startswith("ExecStart=")]
        self.assertEqual(execs[0], "ExecStart=")
        self.assertIn("exec /usr/lib/systemd/systemd-sleep suspend", execs[1])

    def test_bluetooth_reload_waits_for_the_fallback(self) -> None:
        self.assertIn("oxp3-kmod-fallback.service", (FILES / "oxp3-bt-reload.service").read_text())


if __name__ == "__main__":
    unittest.main()
