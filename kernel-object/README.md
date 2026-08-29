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
  counts as a collision when scanning the 2048 candidate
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

### Stages with no threshold

The two locate stages after phase1 pick a **winner by rank** instead of comparing
against a fixed cycle count, so neither has a CPU-specific constant to tune.

- **phase2 sub-page locate** (`locate_subpage()` → `VA[20:12]`) — take the median
  of the 512 sub-page deltas, then pick `argmax |d[s] - median|`. Absolute
  deviation, because the polarity flips with the target's page size: a 2MB-mapped
  target makes every sub-page collide and only the true page read *low*
  (`argmin`); a 4KB/1GB target collides nowhere and only the true page spikes
  (`argmax`).
- **upper_bit_leak** (`upper_bit_leak()` → `VA[35:32]`) — `prefetcht0` timing for
  each of the 16 candidate 4GB bands, then pick `argmin` over the 16 medians.
  There is no accept/reject cut, so a wrong pick surfaces as `MISMATCH` rather
  than as a failure to decide.

The only microarchitecture-specific value here is `UBL_NEV` (24), the THP
eviction-set size needed to evict one 2MB TLB set.

## Requirements

- Root — for `insmod`, hugepage allocation, and reading kernel logs.
- Kernel headers matching the running kernel, to build `gt/msg_gt.ko`.
- For full address leak, the DPM base address is needed. In a LASS-disabled
  environment, you can recover it with a prefetch side-channel attack. If DPM base address is not given, then the code leaks only partial address VA[31:0]
  (Gruss et al., "Prefetch Side-Channel Attacks: Bypassing SMAP and Kernel
  ASLR", CCS 2016 — https://doi.org/10.1145/2976749.2978356).

## Stages / output

Each run prints one `RESULT` line:

```
RESULT pagesize=<2M|4K|1G> stage=<0|1|2|3> leaked=0x.. gt=0x.. [MATCH|MISMATCH|DPM base=???]
```

The `stage` field is how far the pipeline got before diverging from ground truth:

- **stage 0** — MASSAGE failed (no fresh-slab spike found).
- **stage 1** — 2MB-slot locate failed: leaked `VA[31:21]`  is wrong.
- **stage 2** — 4KB sub-page locate failed: `VA[20:12]` (phase2 sub-page scan)
  is wrong.
- **stage 3** — `VA[31:12]` leaked correctly. Then:
  - **with** a DPM base given → `upper_bit_leak()` (TLB hit/miss over the 16
    possible 4GB bands) recovers `VA[35:32]` and reconstructs the full address;
    the line ends with `MATCH` or `MISMATCH` vs GT.
  - **without** a base → only the partial `VA[31:12]` is reported and the line
    ends with `DPM base=???` (upper bits unknown).

`leaked` is the recovered address, `gt` is the ground-truth address read from
`msg_gt`. Reaching stage 3 = way-predictor `VA[31:12]` leak succeeded; a
full-address `MATCH` additionally requires the correct DPM base.

## Build

```bash
make            # builds leak_fulladdr + gt/msg_gt.ko
```

## Run

```bash
sudo bash setup.sh                         # loads msg_gt.ko, allocates hugepages
./leak_fulladdr <core> [base_hex] [rounds]
# VA[31:12] only (no base):    ./leak_fulladdr 5
# full address (base known):   ./leak_fulladdr 5 0xffff888000000000

```

`base_hex` is the DPM base (`page_offset_base`). If given, it is used to run
`upper_bit_leak()` and reconstruct the full address (compared against GT as
`MATCH`/`MISMATCH`); if omitted, only `VA[31:12]` is leaked and the upper bits
print as `DPM base=???`. With KASLR enabled the base is randomized and must be
recovered separately (see Requirements). `rounds` defaults to 1500. Set
`VERBOSE=1` for detailed per-stage logging.
