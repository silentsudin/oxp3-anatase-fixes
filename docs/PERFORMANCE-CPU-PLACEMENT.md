# CPU placement on the OneXPlayer 3 (Intel G3 Extreme / Panther Lake)

Status: research complete, **lab test pending**.  This note records why games can end up
on the wrong core, what is already fixed, and the tools/experiments added for the
P/E/LP-E placement work.  It complements `PERFORMANCE-CPU-SCHED.md` (the parked
scheduler test plan).

## Topology and current state

- P-cores cpu0-1 (4.7 GHz), E-cores cpu2-9 (3.6 GHz), LP-E cpu10-13 (3.1 GHz), no SMT.
- `intel_pstate` active, governor `powersave`, EPP `balance_power` on every CPU.
- `scx_cosmos 1.1.7`, loaded by `oxp3-gaming-sched.service` as
  `scx_cosmos -c 0 -p 0` (official scx_loader "gaming" profile).
- `intel-lpmd 0.1.0` runs, but the Panther Lake config sets
  `PerformanceDef/BalancedDef/PowersaverDef = -1` (never enter Low Power Mode), so it is
  not moving game threads to E/LP-E cores.
- Kernel 7.3.4-an02.

## What the research established

1. **Linux does not consume Intel Thread Director (ITD) hints in the kernel.**  The
   Hardware Feedback Interface is exposed to userspace; placement is left to the
   scheduler's capacity model (and optionally `intel-lpmd`).  Windows integrates ITD in
   its scheduler — that is the main reason P/E scheduling can feel better there.
   <https://unix.stackexchange.com/questions/806535/is-intel-thread-director-itd-actually-used-by-the-scheduler-on-linux>

2. **A real Intel hybrid scheduler bug existed and is fixed in 7.3.**  Cluster-aware
   load balancing (since 5.16) assumed uniform clusters and mis-distributed work on
   asymmetric P/E/LP-E topologies (Alder Lake through Panther Lake).  Ricardo Neri's
   fixes went into 7.3, plus a 7.3-rc2 fix to honour asymmetric packing over cache-aware
   scheduling on hybrid CPUs.
   <https://www.phoronix.com/news/Linux-7.3-rc2-Scheduler-Fixes>
   <https://www.pcgameshardware.de/Linux-Software-26761/News/Kernel-7-3-Intel-Scheduler-P-Cores-E-Cores-1550686/>

   **Our kernel is 7.3.4**, so these fixes are present.  The scheduler A/B results in
   `cpu-sched.md` were measured on 7.2.7 and need re-running.

3. **`scx_cosmos -c 0 -p 0` has no P-core preference.**  It keeps locality; a
   latency-critical main thread may stay on an E/LP-E core.  scx_cosmos supports
   `-m performance|turbo` (primary domain of fastest CPUs, with
   `--primary-overload-us` to spill when overloaded) and `-P` (prefer higher-ranked
   idle cores).  The official scx_loader "lowlatency" profile is gaming + fast-CPU
   preference.
   <https://github.com/sched-ext/scx/blob/main/rust/scx_utils/src/...> (see
   `scx_cosmos --help` on this machine)

4. **`scx_lavd --performance` is not safe on Intel hybrids**: it is reported to peg a
   CPU and leak ~34 GB on a Core Ultra 9 275HX (sched-ext/scx issue #3340).  Only
   `--autopower`/balanced LAVD is a candidate.
   <https://github.com/sched-ext/scx/issues/3340>

5. **Community workarounds for this symptom class** are P-core affinity or disabling
   E-cores (Elden Ring stutter), and spoofing the CPU topology to Wine instead of
   `taskset` when `taskset` breaks audio.
   <https://ngabbs.com/read.php?tid=40611808>
   <https://www.computerbase.de/forum/threads/fix-fuer-wot-unter-linux-2-fps-menue-microruckler-soundbug-bei-intel-p-e-cores.2266262/>

## Tools added

### Per-game P-core confinement (no root)

`tools/game-pcores.sh [--cpus 0-1] [--dry-run] -- COMMAND...`

Runs the whole process tree on the P-cores with `taskset`; children inherit it.
Steam Launch Options:

```
/var/home/holzr/git/linux_scratch/oxp3-anatase-fixes/tools/game-pcores.sh -- %command%
```

Verified: `tools/game-pcores.sh -- sh -c 'grep Cpus_allowed_list /proc/self/status'`
reports `0-1`.

Caveat: only two P-cores, no SMT.  Use it for titles where the main thread must stay
on a P-core; heavily threaded games can lose throughput.

### Scheduler profile switch (root)

`sudo tools/oxp3-scx-profile.sh gaming|lowlat|lowlat-fast|eevdf|status`

- `gaming`: `scx_cosmos -c 0 -p 0` (current).
- `lowlat`: `scx_cosmos -c 0 -p 0 -m performance --primary-overload-us 1000`.
- `lowlat-fast`: adds `-P` (prefer higher-ranked idle cores).
- `eevdf`: disables the unit, kernel EEVDF (for the 7.3 A/B).

It writes `/etc/systemd/system/oxp3-gaming-sched.service.d/50-profile.conf` and
restarts the unit.

## Test matrix (one variable per run)

1. `gaming` (baseline) vs `lowlat` vs `eevdf` on a CPU-bound title (Brilliant Diamond
   recomp / a Unity port) and a GPU-bound title.
2. `game-pcores.sh` wrapper for the CPU-bound title.
3. `lowlat-fast`.
4. Per-cluster EPP (P `balance_performance`/`performance`, E/LP-E `balance_power`) on
   top of the best scheduler profile.
5. Temporary LP-E offline (`cpu10-13`) for the Elden-Ring-style cases.
6. Proton games: `WINE_CPU_TOPOLOGY` spoofing as an alternative to `taskset`.

Measure with MangoHud (FPS, 1% low), per-thread CPU + `psr` for the main thread, GPU
clock/util, and package power.  Brilliant Diamond re-runs its mod setup on launch, so
avoid casual relaunches; do the A/B on a title that starts cleanly.

## First results (2026-11-16)

`sudo tools/oxp3-scx-profile.sh lowlat` (scx_cosmos -m performance primary domain,
spill at 1000 us) produced a clearly higher frame rate in **Brilliant Diamond** (Unity
recomp, the CPU-bound case with the main thread previously on an E-core).  **Elden Ring
showed no change.**

That split is expected if Elden Ring is GPU-bound or frame-capped (60) rather than
waiting on a badly placed CPU thread: the primary domain can only help when the game's
critical thread is the limiter.  Diagnose next with MangoHud/nvtop while in game:

- `gpu_load` near 100 % and GPU frame time >= wall frame time -> GPU-bound; scheduler
  changes cannot raise FPS.
- GPU load well below 100 % with frame time >> GPU time -> CPU/driver bound; then try
  `tools/game-pcores.sh` (P-cores only) or `--cpus 0-9` (drop LP-E, keep E) and compare
  1 % lows, not only average FPS.
- Windows reports for Elden Ring are about **stutter** (1 % low / frame-time spikes) and
  are fixed by P-core affinity or disabling E-cores; average FPS usually moves little.

Other Elden Ring-specific tests: `WINE_CPU_TOPOLOGY` spoofing so the game does not see
the hybrid topology, and the P-core wrapper in Steam Launch Options.

## Intelligent placement: LPE engagement and ITD

Two separate observations:

### LP-E cores stay idle (measured: cpu10-13 at 0.4-1.4 % busy on the desktop)

That is expected: EEVDF and scx_cosmos rank CPUs by capacity, so the 3.1 GHz LP-E
cores are only chosen when nothing better is free, and the `-m performance` primary
domain deliberately excludes them for games.  LP-E cores are for idle/housekeeping,
not for game threads.  To make them useful they must be given work explicitly:
housekeeping, background services, or IRQs pinned there (see below), or the LAVD
scheduler's energy-model placement in powersave/balanced mode.

### Intel Thread Director is not available to the Linux scheduler

- The kernel exposes HFI (Hardware Feedback Interface) to userspace; EEVDF and
  sched_ext do **not** read it.  Windows integrates ITD in its scheduler, which is the
  behavioural gap.
- `intel-lpmd` is the HFI consumer on Linux, but the installed 0.1.0 only uses it for
  Low Power Mode selection, and this platform's config has every mode set to `-1`
  (never enter LPM).
- The HFI → sched_ext integration was presented at LPC 2026 ("HFI plug in to
  scx_ext"): converting HFI output into scheduler-readable CPU hints for LAVD.  It is
  not in the installed scx 1.1.x, so there is no mainline ITD-driven placement today.

### Remediation options, in order of practicality

1. **`scx_lavd` EMAS** (added as `sudo tools/oxp3-scx-profile.sh lavd`): LAVD creates a
   separate scheduling domain per LLC and per core type and uses an energy model, which
   is the closest thing available to "intelligent" hybrid placement.  Test it; do not
   use `--performance` (CPU peg + ~34 GB leak, sched-ext/scx #3340).  `lavd-nc` is the
   non-compacting balanced variant.
2. **`intel-lpmd` 0.1.1 per-process cpusets** (test release, not packaged): classifies
   processes (game, interactive, background, utility) and confines them to P/E/LP-E via
   `AllowedCPUs`, uclamp, and focus-PID promotion.  This is the most direct ITD-adjacent
   userspace policy; it needs building from intel/intel-lpmd or a Fedora package update.
3. **Static housekeeping policy** (works today): confine background work to LP-E and
   keep games on P/E.  Examples: IRQ affinity for `xe`/NVMe on cpu10-13, `systemd`
   `AllowedCPUs=10-13` for non-latency slices, and `tools/game-pcores.sh` for titles
   that must stay on P-cores.  This does not make the kernel smarter, but it stops
   background work from competing and gives LP-E a defined job.
4. **Per-game confinement** (`tools/game-pcores.sh`, `WINE_CPU_TOPOLOGY`) for the titles
   where the main thread must stay on a P-core.
5. **Kernel/HFI future work**: track the LPC 2026 HFI→sched_ext work; a mainline HFI
   scheduler plugin would be the real ITD equivalent.  No supported patch exists for
   kernel 7.3.4 today.

## Elden Ring on two P-cores: scx_lavd is installed (2026-11-27)

Three Game Mode sessions recorded once a second (busy threads with their core, clocks, power):

- From about 45 s into gameplay, an unnamed `wine64` thread spins at 91-95 % of a core for the rest
  of the session. A profile puts 99.96 % of its time in a ~2.5 KB loop of a native library that was
  loaded from memory (memfd, GUID name, file deleted), the way Easy Anti-Cheat's module loads.
- With a cold shader cache `EzWorkPool_HIGH` compiles pipelines at 96 % on top of that.
- Under the kernel's EEVDF those two threads held both P-cores, and the main thread, the one that
  limits the frame rate, ran on E-cores at 83-88 % busy for the whole session: no collapse, but
  the 30s instead of the high 40s-50s.
- Smart CPU boost was at level 2 (no caps) throughout, yet the cores ran 3.8 / 2.8 GHz, not
  4.7 / 3.6: HWP with EPP `balance_power`. That also keeps the main thread's frequency-scaled load
  figure small enough to "fit" an E-core, so the kernel never moved it.

Windows avoids this with Thread Director, which recognises spin loops and moves them off the
P-cores; Linux does not consume Thread Director hints.

`tools/sched-bench.py --only eevdf,lavd --spinners 2` reproduces the case: GravityMark D3D11
640x360 (frame thread at 98 % of a core) plus two always-busy loops, mirrored order.

| scheduler | fps | 1% low | frame thread on P | package |
|---|---|---|---|---|
| EEVDF | 79.3 (78.8, 79.8) | 35.6 | 0 % | 36.0 W |
| scx_lavd (autopilot) | 95.3 (95.8, 94.7) | 48.9 | 13 % | 31.2 W |

Without spinners LAVD trails EEVDF by 1.7 % (2026-11-24); with them it is 20 % ahead at 5 W less.
Note that LAVD did not keep the frame thread on a P-core either (13 %): its gain is in how it shares
cores with the spinners, not in P-core placement.

### Follow-up: LAVD left the P-cores idle (2026-11-27, 11:09 session)

Elden Ring under LAVD was much smoother, but GPU use stayed low: the main thread ran on E-cores at
~80 % busy (one sample of 72 on a P-core), GXWorker and the anti-cheat thread on E-cores too, and
both P-cores idled down to 400 MHz. Package 22 W, GPU 5-7 W: not power-limited. Autopilot packs a
light total load (3-4 busy threads of 14 cores) onto few cores, and its energy model puts E-cores
first in that order.

`--cpu-pref-order 0-1,2-9,10-13` (P first, then E, then LP E) was tried. The bench cannot judge
it, because GravityMark's frame rate hardly depends on the core its frame thread uses:

| run | scheduler | fps | 1% low | frame thread on P | package |
|---|---|---|---|---|---|
| 2 spinners | lavd | 95.1 | 51.9 | 14 % | 32.0 W |
| 2 spinners | lavd-pfirst | 95.4 | 52.0 | 8 % | 32.5 W |
| alone | eevdf | 97.9 | 52.5 | 99 % | 31.0 W |
| alone | lavd-pfirst | 96.9 | 51.6 | 17 % | 27.0 W |

In Elden Ring (11:49 session) it changed nothing: the main thread ran on E-cores in 95 % of the
samples, the anti-cheat thread too, and both P-cores idled. LAVD keeps a task inside its core type's
domain until that domain has no idle CPU (`--xmig-min-gain-us`), and with 8 E-cores and 3 busy
threads that never happens. The option was dropped from the unit.

The same session stuttered from about 69 s to 88 s. There the main thread fell from ~80 % to
44-70 % busy and GXWorker to 16-65 %, `vkd3d_queue` (vkd3d-proton's submission thread) rose to
12-65 %, cores sat idle, and GPU power went up (8-10 W against 6 W). Busy time alone cannot say
whether the threads were waiting for a CPU, so the recorder now also logs each busy thread's
run-queue wait (schedstat).
Games rarely have one hot thread and nothing else, so the installers now load scx_lavd through
`oxp3-gaming-sched.service` (EEVDF stays where scx_lavd or sched_ext is missing), and Smart CPU
boost raises EPP to at least `balance_performance` while it is at level 2 (patches/hhd/0004).

### Run-queue wait is not the problem; LAVD's domain stickiness is (11:56 session)

With per-thread schedstat logged every second, every busy Elden Ring thread spent 0.0-0.2 % of its
time runnable but queued, for the whole session. The scheduler does not make the game wait for a
CPU. The steady state is a pipeline bound by thread speed: main thread ~80 % busy on E-cores (95 %
of samples), GXWorker ~72 %, GPU ~6 W at 1.3-1.5 GHz of 2.3, both P-cores mostly idle.

Why LAVD keeps the main thread on E-cores (scx v1.1.4 and current main, `idle.bpf.c`):
`find_sticky_cpu_and_cpdom()` considers only the previous CPU and the waker CPU. A task rated
performance-critical (`is_perf_cri()`) whose previous and waker CPUs are little cores gets a little
"sticky" domain, and it leaves it only through `migrate_to_neighbor()`, which runs when that domain
is overloaded with no idle CPU. Eight E-cores and three busy game threads never get there.

A first patch (a performance-critical task on a little domain takes an idle big core) changed
nothing: on the game-shaped workload `tools/sched-pipeline.c` it ran 74.9 / 69.7 fps against stock
LAVD's 73.0 / 69.6 (1 / 2 spinners), main thread on a P-core 3-8 % of the time. LAVD's own
performance-criticality rating does not pick out the frame threads.

### The workload and the hybrid (2026-11-27)

`tools/sched-pipeline.c` (main + render thread handing frames to each other with fixed work, a
sleep for GPU time, N spinners) reproduces Elden Ring: LAVD keeps the main thread on E-cores; EEVDF
is bimodal - with one spinner one run put it on E-cores (56 fps), the mirrored run on P-cores 100 %
of the time (74 fps, 1 % low 62.8 against LAVD's ~35); with two spinners it lost both (0 % on P).
LAVD ran the same frame rate at 8-10 W against EEVDF's 12-14 W.

`patches/experimental/0400-scx-lavd-hybrid-placement.patch` builds against scx v1.1.4
(`e7b3a21`). It reads Intel's `cpu_core` and `cpu_atom` PMU lists for hybrid placement.
A recently sleeping thread with a wait rate of at least 20 Hz and estimated duty of at least
35% can claim an idle P-core. A thread that has been runnable for at least 100 ms and has
executed for at least 90% of that interval can claim an idle E-core. When such a thread
occupies a P-core, tick and dispatch check for an idle E-core within its affinity before
ending or withholding its slice. The scheduler registers as `oxp3_hybrid`.

The revised pipeline uses private work buffers and per-thread perf task-clock counters.
The P percentages measure CPU time for main, render, and each spinner during the measured
window. Regenerate all baselines with this workload and compare like spinner counts.
The November 27 runs with the revised pipeline produced these two-run means.

| Spinners | Scheduler | FPS | 1% low | Package W | Main P% | Render P% | Spinner P% |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | EEVDF | 85.37 | 80.53 | 10.93 | 99.41 | 0.00 | 100.00 |
| 1 | Stock LAVD | 89.81 | 83.83 | 8.60 | 17.04 | 21.21 | 29.27 |
| 1 | OXP3 hybrid | 103.78 | 88.91 | 10.30 | 94.74 | 98.92 | 0.01 |
| 2 | EEVDF | 85.22 | 83.28 | 13.05 | 0.00 | 0.00 | 100.00, 100.00 |
| 2 | Stock LAVD | 91.75 | 83.58 | 10.15 | 12.40 | 31.16 | 23.21, 18.42 |
| 2 | OXP3 hybrid | 103.70 | 87.94 | 11.15 | 94.12 | 98.87 | 0.01, 0.01 |

`./oxp3-install.sh` builds the hybrid in its Fedora container, installs the binary in
`/usr/local/libexec`, and enables `oxp3-gaming-sched.service`. The hardware-only path
(`sudo tools/oxp3-hw-install.sh --sched`) installs the cached build or reuses the installed
binary. The service tries stock LAVD if the hybrid is missing or exits with an error.
Check `cat /sys/kernel/sched_ext/root/ops` for `oxp3_hybrid` with its version suffix.
Use `sudo tools/oxp3-scx-profile.sh lavd` for stock LAVD and `sudo tools/oxp3-scx-profile.sh hybrid`
to restore the default.

To repeat the comparison after installation:

```bash
sudo tools/sched-bench.py --workload pipeline --only eevdf,lavd,hybrid --spinners 1 &&
sudo tools/sched-bench.py --workload pipeline --only eevdf,lavd,hybrid --spinners 2
```
