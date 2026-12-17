#!/bin/bash
# SPDX-License-Identifier: MIT
# Run in the unprivileged Fedora build container. Publish only a completed release build.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
cache=${1:?usage: build-scx-hybrid.sh CACHE}
rev=e7b3a219617472cf78880ac424714e52c932db61
patch=$here/patches/experimental/0400-scx-lavd-hybrid-placement.patch
mkdir -p "$cache/out"
cache=$(cd "$cache" && pwd)
objects=$cache/scx-hybrid.git
git init -q --bare "$objects"
if ! git -C "$objects" cat-file -e "$rev^{commit}" 2>/dev/null; then
    git -C "$objects" fetch --depth=1 https://github.com/sched-ext/scx.git "$rev"
fi
work=$(mktemp -d "$cache/scx-hybrid.XXXXXX")
git -C "$objects" worktree add --quiet --detach "$work" "$rev"
trap 'git -C "$objects" worktree remove --force "$work"' EXIT
cd "$work"
git apply "$patch"
cargo build --locked --release -p scx_lavd
install -m0755 target/release/scx_lavd "$work/scx_oxp3-hybrid"
mv -fT "$work/scx_oxp3-hybrid" "$cache/out/scx_oxp3-hybrid"
