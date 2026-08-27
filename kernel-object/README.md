# kernel-object

`msg_msg` kernel-object address leak PoC. Extends the WGKDGB
location-disclosure attack (`msgsnd`/`msgrcv` massaging + differential TLB
filtering) with the Whiplash side channel to leak a security-critical
kernel object's address from ordinary 2MB-mapped kernel memory, without
relying on any kernel-hardening page split.

`leak_fulladdr.c` is the fully **blind** version: massaging never checks
ground truth before proceeding to leak, so the reported accuracy is the
true end-to-end success rate (see the file header for the reasoning).

## Paper

Whiplash, §5.3 "Security-Critical Kernel Object Address Leak".

## Module (`gt/msg_gt.ko`)

Ground-truth oracle, **not part of the attack** — an attacker without kernel
access could not use it. It kretprobes `load_msg()` and exposes the real
kernel VA of each allocated `msg_msg` at
`/sys/module/msg_gt/parameters/last_addr`. `leak_fulladdr` reads this to
grade its own leak at the end. It must stay loaded before running the PoC.

- Must be built against the exact running kernel (vermagic match).
- `target_len` (default 64) must match the PoC's message payload size so the
  module only logs the objects the PoC cares about.

## Threshold

Two latency thresholds in `leak_fulladdr.c` are hardcoded and CPU-specific
(current values are tuned for an **Intel Core Ultra 7 265K**, same as
`../kaslr-break`).

- **SLUB(Stick) fresh-slab band** — `BAND_LO_ABS`/`BAND_HI_ABS` (2700..4000
  raw TSC cycles). During MASSAGE, a `msgsnd()` that lands on a brand-new
  buddy-allocated slab page takes distinctly longer than one that reuses a
  partial slab; this fixed cycle band isolates that "clean fresh page" spike
  from both no-spike allocations and "dirty" spikes (page already shared with
  unrelated objects). It's an *absolute* cycle count rather than a multiple
  of the measured median specifically because a relative band (e.g.
  `median * SPIKE_MULT`) drifts upward when the median inflates under CPU
  frequency drop, letting high-latency dirty allocations get miscounted as
  clean (see the comment above `BAND_LO_ABS`).
- **Collision threshold** — `POSITIVE_THRESHOLD` (4.0 cycles) in
  `find_candidates()`. This is the minimum median reload-latency gap that
  counts as a way-predictor/TLB collision when scanning the 2048 candidate
  2MB slots — the same underlying signal characterized in `../rev`.

Both are raw TSC-cycle magnitudes tied to this specific CPU's memory-allocator
and TLB-collision timings, so a different CPU (or even a different core with
a different sustained frequency) needs its own values:

1. The per-attempt `dt` is only logged once it already passes the current
   `in_clean_band()` filter (`massage-blind: clean=%d ... dt=%lu ...`), so on
   a new CPU nothing may print at all if the hardcoded band doesn't fit yet.
   Temporarily widen the filter (e.g. make `in_clean_band()` always return
   true, or set `BAND_LO_ABS=0`/`BAND_HI_ABS=UINT64_MAX`) so every attempt's
   `dt` and its GT-checked `clean=%d` get logged, run with `VERBOSE=1`, and
   use `calibrate_spike_threshold()`'s `med/p90/p99` print as a rough
   starting point for where the slow tail begins. Then find the cycle range
   where `clean=1` samples cluster and set `BAND_LO_ABS`/`BAND_HI_ABS` to
   that range, excluding the higher `clean=0` (dirty) cluster.
2. Re-run the `rev/` bit-flip sweep (or watch `d0`/`d1` in `VERBOSE=1` mode)
   to find the real collision-vs-no-collision gap, and set
   `POSITIVE_THRESHOLD` safely above the no-collision noise floor.

## Requirements

- Root — for `insmod`, hugepage allocation, and reading kernel logs.
- Kernel headers matching the running kernel, to build `gt/msg_gt.ko`.

## Build

```bash
make            # builds leak_fulladdr + gt/msg_gt.ko
```

## Run

```bash
sudo bash setup.sh                              # loads msg_gt.ko, allocates hugepages
./leak_fulladdr <core> <dpm_base_hex> [rounds]
# e.g. ./leak_fulladdr 5 0xffff888000000000
```

`dpm_base_hex` only labels the leaked VA[47:32] bits for output — it is not
required by the leak primitive itself. `rounds` defaults to 1500 if omitted.
Set `VERBOSE=1` for detailed per-stage logging.
