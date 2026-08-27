# net-trace — reproduction artifact

Page-size-predictor side channel on the kernel network RX path, on an unmodified
kernel, from an **unprivileged** attacker process. Two results reproduce here:

* **A — network activity detection.** The channel resolves individual RX packet
  arrivals, shown against `ftrace` ground truth (`out/keydrown_net.png`).
* **B — website fingerprinting.** The same channel yields per-load traces that a
  CNN-LSTM classifies by site.

Root is needed twice, both one-time-per-boot: the KASLR symbol resolve and the
ftrace ground-truth capture. The probe itself never needs it.

## Layout

```
run_hr_arrival.sh     entry: A — capture + figure
run_wf_collect.sh     entry: B — unattended trace collection
Makefile              builds src/*.c -> ./net_probe, ./tlb_probe
src/                  probe C sources (+ pgsize/ kernel module)
lib/                  setup + KASLR resolve + ftrace ground truth (shell)
python/               victim drivers (Playwright) and the figure
ml/                   dataset builder + classifier + per-domain plot
out/  captures/       outputs
```

## Setup

Machine used: Intel Arrow Lake Core Ultra 7 265K, attack core 5 (P-core, no SMT), 
NIC `enp129s0` (r8169, single RX queue, non-managed IRQ).

### Evaluation conditions — NIC IRQ steered, no core isolation

No `isolcpus`, `nohz_full`, `rcu_nocbs`, or `irqaffinity`. The attack core therefore
keeps its scheduler tick, is load-balanced onto like any other core, and shares
interrupt service with the rest of the system — on the evaluation machine `nvme0q6`
(irq 151) is assigned to core 5 alongside the NIC. Traces contain that noise by
design; the channel is not measured under artificially quiet conditions.

The **one** thing that is arranged is NIC IRQ steering: `lib/setup_core5_net.sh` pins
the NIC IRQ (and RPS) to the attack core, so the NET_RX softirq executes there. This
is not a noise-reduction measure and is not optional — the channel observes the RX
softirq service window in the attacker's own context, so if RX is serviced on another
core the probe sees nothing. An attacker can arrange this, or simply target the core
the NIC already uses.

`tlb_probe` needs a 2MB hugetlb pool. With no `hugepagesz=` on the cmdline, allocate
it at runtime (`sysctl vm.nr_hugepages`, below). The predictor probe (`net_probe`)
needs no hugepages.

Python env:

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

Once per boot:

```
sudo ./lib/setup_core5_net.sh 5 <iface>    # steer NIC IRQ + RPS -> core 5
sudo ./lib/resolve_syms.sh                 # KASLR slide -> out/resolved.tsv
sudo sysctl -w vm.nr_hugepages=128         # tlb_probe only (MAP_HUGETLB)
make                                       # net_probe + tlb_probe
```

For latency runs (`METRIC=lat`) also pin frequency, since rdtsc counts invariant ticks
and drift shifts the floor: `cpupower frequency-set -g performance` and
`intel_pstate/no_turbo=1`. This applies to the default metric.

## A — network activity detection

```
./run_hr_arrival.sh 5 12 3
```

Three streams in one `CLOCK_MONOTONIC` domain: `net_probe` (unprivileged, ~50us
rounds, unbinned), `lib/rx_ftrace_capture.sh` (root, per-packet `netif_receive_skb`),
and `python/one_load.py` (one Chromium cold load, START/END marks). Writes
`out/keydrown_net.png`.

The figure: y = simultaneously-active slots, blue = probe spikes, yellow bands =
ground-truth RX bursts (labelled with their packet count), x rebased to 0 at the
window start.

Env: `PROBE` (`net` = predictor, `tlb` = TLBleed-style baseline), `METRIC`
(`lat` = rdtsc latency, the default and the attack channel; `miss` = rdpmc DTLB
miss-count, the validation oracle), `SYMS` for slots, `URL`, `BCORE`.

The figure is a **15 ms window picked from the capture**, not a fixed one:
individual arrivals are invisible at full-capture scale, and a fixed window does
not survive a re-capture, since arrival timing shifts every run. The pick is
deterministic and reported on stdout as `# auto-window: ...` — inside the page-load
window, arrivals are clustered at `BURST_GAP`, windows whose event centres fall
closer than `--auto-min-sep-ms` are rejected so bands stay visually distinct, and
the most-events window wins (ties: most packets, then earliest).

Pin a window with `TMIN=<s>` (overrides the pick), resize with `ZOOM_MS=25`, or use
`ZOOM_MS=0 TUNIT=s SHADE=1` for the whole capture with the page-load window shaded
grey (`SHADE=1` is what draws that shade; a zoom sits inside the load, so it is off
by default).

`REL_LO`/`REL_HI` set the latency spike band in cycles above each slot's own floor
(default 8..120). The figure prints every slot's floor and spike-rate, and
`run_wf_collect.sh` prints floor + p90/p99, so the band can be sized from data.
Detail knobs: `BIN`, `BURST_GAP`, `MIN_PKTS`, `BAND_MS`, `FS`, `TORIGIN`.

## B — website fingerprinting

```
./run_wf_collect.sh 5 120                       # -> captures/<domain>/<domain>__<rep>.csv
python3 ml/csv_to_dataset.py --root captures/ --signal lat --out wf.npz
python3 ml/bf_torch.py --data wf.npz
```

No ftrace in the probe path, so a multi-hour run is fully unprivileged and never
blocks on sudo; the wrapper fail-fast-checks the per-boot preconditions first. Site
list in `wf_urls.txt`. `ml/bf_torch.py` is a PyTorch port of Bigger Fish (Cook et al.),
one architecture across all arms so comparisons are apples-to-apples.

## Gotchas

* **CSV column names lie under `METRIC=lat`**: columns stay `miss_0..N` but hold rdtsc
  cycles, so `threshold` / `count_above` in the header and the `[consensus]` / `above%`
  stderr lines are meaningless for lat captures (they report 100%). Pass
  `--signal lat` to `csv_to_dataset.py`, which thresholds to 0/1 first; clip outliers
  before max-normalizing.
* **KASLR rerolls every boot.** Re-run `lib/resolve_syms.sh`, and never pair a probe CSV
  with an ftrace from a different boot — you get disjoint monotonic ranges.
* **`tlb_probe` slots need distinct VA[24:22]**, else they evict each other and saturate
  (it warns).
* **`GAP` is the sampling period**: 0.02ms ≈ 50k rounds/s, 0.05ms (default) ≈ 20k. Keep
  it fixed across runs you intend to compare.
* Multi-slot probes interfere — validate a target in isolation before trusting it.
* The channel times the **NET_RX softirq service window**, not wire arrival: same
  granularity as tcpdump, no length or direction. A valid but lossy activity timeline,
  which is exactly what the WF classifier consumes.

Authorized research on the operator's own machine.
