# Flat battery: the firmware forgets the enrolled key

When the battery runs completely flat, the BIOS (5.09) resets its variables. Every enrolled MOK is
lost, and enrolling one needs a keyboard at the blue MokManager screen.

## Evidence (journal, 2026-12-06 to 2026-12-17)

| | before | first boot after |
|---|---|---|
| RTC | correct | `2025-01-01T00:01:26`, the same value both times |
| enrolled MOKs | Ventoy, local test key, OXP3 | none |
| Anatase's CA, Fedora CA | trusted | trusted: not enrolled keys, they come with the shim |
| modules refused | 0 | 11 |

Both times the journal ends at `PM: suspend entry` with the battery at 80 %. Sleep drains
0.6-0.9 %/h here (12 sleeps of 6-44 h, November and December), so 80 % lasts about five days.

Anatase itself still boots without help. The dark screen was ours: refused modules in `updates/`
shadow the stock `xe`, `iwlwifi` and `btintel`, so nothing drove the GPU, Wi-Fi or Bluetooth.

The existing protection did not work. hhd sets the ACPI battery alarm to wake at 5 %, but there was
no wake in either case. Hibernation is blocked by Secure Boot lockdown.

## What we do

1. **`oxp3-kmod-fallback`** (boot, before the login screen): when our modules are refused because of
   the key, load Anatase's by path. The device is usable without a keyboard, minus our driver fixes.
   `/run/oxp3-kmod-fallback` lists the modules it replaced. Does nothing while the key is enrolled.
2. **`oxp3-suspend-guard`** (drop-in for `systemd-suspend.service`): arm an RTC alarm before
   sleeping, check the battery when it fires, power off cleanly at 8 % or go back to sleep. From 80 %
   the first check comes after 48 h, and about seven follow before the power-off. Any other wake is a
   normal resume. An alarm set by something else is left alone.

To get our drivers back after a reset: `./oxp3-install.sh`, reboot, enrol the key (keyboard).

## Not proven

- Neither part has been through a real flat battery; both are tested offline
  (`tests/unit/test_flat_battery.py`).
- A device that is switched off still drains slowly. 8 % delays the reset, it does not rule it out;
  the fallback is what covers that case.

## Limits of a script-only fix

Everything here is installed by `./oxp3-install.sh`; manual BIOS steps are not an option for this
project. What a script cannot do is make the firmware trust our key again after a reset: `MokList` is
not writable from a running system, an enrolment request has to be confirmed in MokManager, and
changes to `db` must be signed by the holder of the platform or exchange keys. So after a reset the
device runs on Anatase's drivers until the key is enrolled again. Only drivers signed by Anatase, that
is our patches merged there, would remove that step.

## Undo

`sudo tools/oxp3-hw-install.sh --uninstall --sleep` removes the guard, `./oxp3-fixes.sh uninstall`
the fallback.
