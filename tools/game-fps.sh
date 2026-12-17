#!/bin/bash
# SPDX-License-Identifier: MIT
# game-fps.sh - launch a title headlessly and measure it, so a configuration can be compared
# without the user reading an overlay or a screen.
#
# Runs the game under its own Proton through a headless gamescope (nothing appears on the desktop),
# with MangoHud's log started automatically and stopped after N seconds, so no clean exit is needed.
# The CSV is parsed into mean fps, mean frametime and a 1% low.
#
#   tools/game-fps.sh --dir "<game dir>" --exe sora_2nd.exe --appid 4225980 --seconds 40
#   tools/game-fps.sh ... --env ANV_CM_HELPER=/path/to/helper     # extra environment
#   tools/game-fps.sh ... --label before --out /tmp/ab
#
# Notes that cost hours to learn: gamescope takes -W/-H (output) and -w/-h (window); the game needs
# SteamAppId/SteamGameId to take the Steam path, and Proton needs STEAM_COMPAT_DATA_PATH to exist
# before it starts (otherwise filelock fails on pfx.lock).
set -uo pipefail
dir=""; exe=""; appid=""; seconds=40; label="run"; out=""; proton=""
envs=()
while (( $# )); do
    case $1 in
        --dir) dir=${2:-}; shift 2 ;;
        --exe) exe=${2:-}; shift 2 ;;
        --appid) appid=${2:-}; shift 2 ;;
        --seconds) seconds=${2:-}; shift 2 ;;
        --label) label=${2:-}; shift 2 ;;
        --out) out=${2:-}; shift 2 ;;
        --proton) proton=${2:-}; shift 2 ;;
        --env) envs+=( "${2:-}" ); shift 2 ;;
        -h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done
[[ -n $dir && -n $exe ]] || { echo "usage: $0 --dir <game dir> --exe <exe> [--appid N]" >&2; exit 2; }
[[ -x $dir/$exe ]] || { echo "no $dir/$exe" >&2; exit 1; }
proton=${proton:-$HOME/.local/share/Steam/steamapps/common/Proton - Experimental/proton}
[[ -x $proton ]] || { echo "no proton at $proton" >&2; exit 1; }

cache=${OXP3_GPU_BENCH_CACHE:-$HOME/.cache/oxp3-fixes/gpu-bench}
out=${out:-$cache/results/game-fps-$(date +%Y%m%d-%H%M%S)}
dest="$out/$label"; rm -rf "$dest"; mkdir -p "$dest"
export STEAM_COMPAT_DATA_PATH="$cache/trails-prefix" STEAM_COMPAT_CLIENT_INSTALL_PATH="$HOME/.local/share/Steam"
mkdir -p "$STEAM_COMPAT_DATA_PATH"
[[ -n $appid ]] && { export SteamAppId=$appid SteamGameId=$appid; }
export MANGOHUD=1
export MANGOHUD_CONFIG="output_folder=$dest,autostart_log=1,log_duration=$seconds,no_display"
for kv in "${envs[@]:-}"; do [[ -n $kv ]] && export "${kv?}"; done

echo "run: $label (${seconds}s) -> $dest"
cd "$dir" || exit 1
setsid gamescope --backend headless -W 1920 -H 1200 -w 1920 -h 1200 -r 60 -- \
    "$proton" run "./$exe" >"$dest/run.log" 2>&1 &
gpid=$!
# MangoHud stops itself after log_duration; give it the parse window and then reap by identity
for _ in $(seq 1 $((seconds + 30))); do
    sleep 1
    compgen -G "$dest/*.csv" >/dev/null && break
done
sleep 2
for sig in TERM KILL; do
    kill -"$sig" -- -"$gpid" 2>/dev/null
    sleep 2
done
for p in $(ps -eo pid,args | awk -v x="$exe" '$0 ~ x && !/awk/ {print $1}'); do kill -9 "$p" 2>/dev/null; done
for p in $(pgrep -x gamescopereaper 2>/dev/null); do kill -9 "$p" 2>/dev/null; done

csv=$(ls "$dest"/*.csv 2>/dev/null | head -1)
if [[ -z $csv ]]; then
    echo "  no MangoHud log (the overlay may not have loaded in this prefix)" >&2
    echo "  see $dest/run.log" >&2
    exit 1
fi
python3 - "$csv" "$label" <<'PY'
import csv, sys, statistics
path, label = sys.argv[1], sys.argv[2]
rows, col = [], None
with open(path, newline="", errors="replace") as f:
    r = csv.DictReader(f)
    for name in r.fieldnames or []:
        if name.lower() in ("frametime", "frametimes", "ftime"):
            col = name
    for row in r:
        try:
            rows.append(float(row[col]))
        except (TypeError, ValueError, KeyError):
            continue
rows = [r for r in rows if 0 < r < 1000]
if not rows:
    print(f"  {label}: no frametime data in {path}")
    raise SystemExit(1)
mean = statistics.fmean(rows)
slow = sorted(rows, reverse=True)[: max(1, len(rows) // 100)]
print(f"  {label:16s} frames={len(rows):6d}  fps={1000/mean:7.2f}  ft={mean:6.2f} ms  1%low={1000/statistics.fmean(slow):7.2f}")
PY
