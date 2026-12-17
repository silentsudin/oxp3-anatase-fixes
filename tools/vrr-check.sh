#!/bin/bash
# SPDX-License-Identifier: MIT
# vrr-check.sh - does the internal panel's refresh follow the game under VRR?
#
# Display DMC v2.36 ends a late VRR frame only at the 30 Hz maximum, which holds VRR near 74 fps;
# v2.20 does not. This runs a fullscreen GL window at fixed frame rates (MangoHud's fps_limit)
# and reads the panel's real refresh from the kernel's vblank timestamps (DRM_IOCTL_WAIT_VBLANK,
# no root needed). With a working DMC the refresh equals the frame rate; with the capped one,
# 100 and 85 fps fall to about 74 Hz or below.
#
#   tools/vrr-check.sh            # in Desktop mode (KWin, VRR "Automatic"); about 30 s, the
#                                 # screen shows spinning gears meanwhile
#
# Measured on 2026-12-17: DMC v2.20 100/85/60 fps -> 100.2/85.2/60.0 Hz, v2.38 -> 100.0/85.2/60.1 Hz.
# Exit status: 0 pass, 1 capped/not following, 2 cannot measure.
set -uo pipefail

dmc=$(journalctl -k -b --no-pager -o cat 2>/dev/null | grep -o 'Finished loading DMC firmware [^ ]* (v[0-9.]*)' | tail -1)
echo "DMC: ${dmc:-unknown (no kernel log line)}"

conn=$(ls -d /sys/class/drm/card*-eDP-* 2>/dev/null | head -1)
[[ -n $conn ]] || { echo "no internal panel (eDP) found" >&2; exit 2; }
card=/dev/dri/$(basename "$conn" | cut -d- -f1)
for t in glxgears mangohud python3; do
    command -v $t >/dev/null || { echo "missing $t" >&2; exit 2; }
done
[[ ${XDG_SESSION_TYPE:-} == wayland && -z $(pgrep -x gamescope) ]] ||
    echo "note: meant for Desktop mode (KWin with VRR \"Automatic\"); results elsewhere may not apply" >&2

# median refresh in Hz of the panel (CRTC index 0) over N seconds
sample() {
    python3 -I - "$card" "$1" <<'EOF'
import fcntl, os, struct, sys, time, statistics
IOC = (3 << 30) | (24 << 16) | (ord('d') << 8) | 0x3a   # DRM_IOCTL_WAIT_VBLANK
fd = os.open(sys.argv[1], os.O_RDWR); end = time.monotonic() + float(sys.argv[2]); ts = []
while time.monotonic() < end:
    buf = bytearray(struct.pack('IIQQ', 0x1, 1, 0, 0))      # relative, one vblank, CRTC 0
    fcntl.ioctl(fd, IOC, buf)
    _, _, sec, usec = struct.unpack('IIqq', bytes(buf)); ts.append(sec + usec / 1e6)
d = [b - a for a, b in zip(ts, ts[1:]) if b > a]
print(f"{statistics.median(1 / x for x in d):.1f}" if d else "0")
EOF
}

idle=$(sample 2)
echo "idle refresh: $idle Hz"
fail=0
for fps in 100 85 60; do
    MANGOHUD=1 MANGOHUD_DLSYM=1 MANGOHUD_CONFIG="fps_limit=$fps,no_display" vblank_mode=0 \
        timeout 10 mangohud glxgears -fullscreen >/dev/null 2>&1 &
    pid=$!
    sleep 3
    hz=$(sample 5)
    wait $pid 2>/dev/null
    ok=$(awk -v h="$hz" -v f="$fps" 'BEGIN { print (h >= f * 0.97 && h <= f * 1.03) ? 1 : 0 }')
    if (( ok )); then echo "  $fps fps -> $hz Hz  follows"
    else echo "  $fps fps -> $hz Hz  DOES NOT FOLLOW"; (( fps > 74 )) && fail=1; fi
    sleep 1
done
awk -v h="$idle" 'BEGIN { exit !(h > 0) }' || { echo "no vblank timestamps from $card" >&2; exit 2; }
if (( fail )); then echo "RESULT: VRR does not follow above 74 fps (the v2.36-style cap)"; exit 1; fi
echo "RESULT: VRR follows the frame rate (no cap)"
