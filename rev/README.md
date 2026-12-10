# rev

TLB way-predictor reverse-engineering: flips one VA bit of B while touching A,
then measures A's reload latency to find which bit affects TLB/cache placement.

## Paper

Whiplash, §3 "Virtual-Address Aliasing and the Page-Size-Prediction Hypothesis"
(§3.1 "Observing Virtual-Address Aliasing with 4KB Pages", §3.3 "Aliasing
Across Page-Size Configurations", §Appendix C "Timing Distributions under System Noise").

## Requirements

- Root — needed for `prep_env.sh` (hugepages, C-states, CPU frequency).
- 1GB hugepages must be reserved **at boot** for the 1GB page-size combos.
  Runtime allocation almost always fails from fragmentation, so add this to the
  kernel command line and reboot:

  ```
  default_hugepagesz=1G hugepagesz=1G hugepages=4
  ```

  Without it, the sweep runs fine but every combo involving 1GB is skipped
  (reported as `SKIP` / `MISSING`). 2MB hugepages are allocated at runtime by
  `prep_env.sh` and need no boot flag.


## Build

```bash
make
```

## Run

```bash
sudo bash prep_env.sh          # disable C-states, fix freq, allocate hugepages
./run_sweep_cstate.sh [R]      # sweep bits 12-46 across all 9 page-size combos
python3 plot_min.py cstate     # plot the logs
sudo bash prep_env.sh revert   # restore environment
```

`R` is the number of reload-latency measurements taken per bit (more reps =
less noise, longer run); it defaults to `100`. Combos involving 1GB pages use
`RG` reps instead (default `20`, since 1GB is slow). The CPU core is not a
positional argument — set it with the `CORE` environment variable (default `5`):

```bash
CORE=5 ./run_sweep_cstate.sh 1000        # non-1GB combos: 1000 reps/bit; 1GB combos: default 20
RG=50 CORE=5 ./run_sweep_cstate.sh 1000  # same, but raise 1GB-combo reps from 20 to 50
```

## Timing histograms

Per-bit reload-latency distributions, grouped by bit region, show the three
latency tiers for the A=4KB / B=2MB configuration (bits 21-31 = TLB hit, bits
32-43 = single mispredict +6, bits 12-20 = double mispredict +14).

`run_sweep_cstate.sh` already writes per-bit raw latency samples (one sample per
line) to `raw/<combo>_bit{12..46}.txt`, so the histogram reuses that output:

```bash
./run_sweep_cstate.sh 1000         # produces raw/4KB-2MB_bit{12..46}.txt (among others)
python3 plot_pmf_4k2m.py 4KB-2MB   # -> pmf_4KB-2MB.png
```

`plot_pmf_4k2m.py <combo>` reads `raw/<combo>_bit{12..46}.txt` (override the
directory with the `RAW` environment variable).
