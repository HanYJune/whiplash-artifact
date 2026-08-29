# key-stroke — reproduction artifact

Page-size-predictor side channel on the kernel **keyboard input path**, on an
unmodified kernel, from an **unprivileged** attacker process. One result
reproduces here: the channel fires on individual keystrokes, shown against
evdev ground truth (`out/keydrown_pred.png`).

Root is needed twice, both one-time-per-boot: the KASLR symbol resolve and the
keyboard IRQ pin. Recording ground truth needs root as well (it reads
`/dev/input`). The probe itself never does.

## Layout

```
run_keystroke.sh       entry: capture + figure
Makefile              builds src/*.c -> ./key_stroke_probe, ./kbd_log, ./tlb_probe
src/                  probes + ground-truth logger (+ pgsize/ kernel module)
lib/                  IRQ pin + KASLR resolve (shell)
python/               the figure
out/                  outputs
```

## Setup

Machine used: Intel Arrow Lake Core Ultra 7 265K (the same host as the net-trace
artifact), attack core 6 (P-core, no SMT), USB keyboard on `xhci_hcd` (IRQ
discovered at run time, not hardcoded).

### Evaluation conditions — keyboard IRQ pinned, no core isolation

No `isolcpus`, `nohz_full`, `rcu_nocbs`, or `irqaffinity`. The attack core keeps
its scheduler tick, is load-balanced onto like any other core, and shares
interrupt service with the rest of the system. Traces contain that noise by
design — visibly so: a periodic interferer shows up in the detections and is
handled explicitly (see the detector below), not engineered away.

This is the core's local timer interrupt — the scheduler tick that
`nohz_full`/`isolcpus` would otherwise suppress. Its rate is the kernel's
`CONFIG_HZ` (commonly 100/250/300/1000), which is a **per-machine build-time
setting, not a constant** — a different kernel means a different tick rate.

**The tick rate is hardcoded to 300 Hz in this codebase** (`hz0`/`--mask-hz`
default in `python/plot_keydrown.py`, matching this artifact's own host). On
any other machine, check that machine's actual rate — `grep CONFIG_HZ
/boot/config-$(uname -r)`, or watch the `LOC:` row for the attack core in
`/proc/interrupts` over a few seconds *while it's kept busy* (NO_HZ throttles
it toward zero at idle, so an idle read proves nothing) — and pass that value
via `--mask-hz` instead of relying on the default.

The **one** thing that is arranged is keyboard IRQ pinning: `lib/pin_kbd_core.sh`
pins the USB keyboard hardirq to the attack core. This is not a noise-reduction
measure and is not optional — the probe only observes kernel work that runs in
its own PCID context, so if the keyboard BH runs elsewhere the probe sees nothing.
Pinning the hardirq pins the whole chain: the BH workqueue behind
`hid_irq_in -> input_event -> kbd_event` is `WQ_BH|WQ_HIGHPRI|WQ_PERCPU`, so
`__queue_work()` raises HI_SOFTIRQ on the local CPU. There is no separate softirq
affinity knob. An attacker can arrange this, or simply target the core the
keyboard controller already lands on.

Python env:

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
```

Once per boot:

```
sudo ./lib/pin_kbd_core.sh --core 6          # kbd IRQ -> core 6
sudo ./lib/resolve_syms.sh                   # KASLR slide -> out/resolved.tsv
sudo sysctl -w vm.nr_hugepages=128           # PROBE=tlb only (see below)
make                                         # the two probes + kbd_log
```

Check the pin took effect with `sudo ./lib/pin_kbd_core.sh verify`, 
which counts the IRQ on the target core while you type. 
If `irqbalance` is running it will undo the pin.

## Run

```
./run_keystroke.sh 6 30
```

Two streams in one `CLOCK_MONOTONIC` domain: `key_stroke_probe` (unprivileged,
~50us rounds, unbinned) and `kbd_log` (root, per-event press/release from
`/dev/input/eventN`). The script prompts you to type for the capture window —
type words with pauses, since the figure needs whole key-downs with idle either
side. Writes `out/keydrown_pred.png` (outputs are per probe arm; see below).

The figure: y = simultaneously-active slots, blue = probe spikes, yellow bands =
ground-truth key-down spans (press to release of the same keycode), labelled with
the character, x rebased to 0 at the window start.

Env: `SYMS` for slots, `DEV` for the evdev keyboard, `GAP`, `THR`, `CORE`/`DUR`
as positional args.

### The baseline arm

```
PROBE=tlb ./run_keystroke.sh 6 30
```

`PROBE=pred` (default) runs `key_stroke_probe`, the page-size predictor: a 4KB
user page aliased to a kernel 2MB target through VA[31:21]. `PROBE=tlb` runs
`tlb_probe`, a naive TLBleed-style eviction set: `WAYS` user 2MB hugepages
filling the target's TLB set, re-walked each round. Same targets, same slots,
same ground truth, same figure — the arms differ only in the channel, so the
comparison is not an artefact of the harness. Outputs are per-probe
(`out/probe_tlb.csv`, `out/keydrown_tlb.png`), so a paired run does not clobber
itself.

`tlb_probe` knobs: `EVSET` (`stlb`, 8 ways over 128 sets indexed VA[27:21], the
default; `l1`, 4 ways over 8 sets indexed VA[24:22]), `WAYS` to override the way
count, `METRIC` (`lat` re-walk TSC ticks, `miss`/`l1` PMU counts — the counting
metrics need `perf_event_paranoid` to permit rdpmc). Two slots sharing a set
index evict each other and saturate; the probe warns and the runner reprints the
warning, since the votes are then not independent.

**The detector config does not transfer to the baseline.** `tlb_probe`
re-walks eight pages per sample, so its latencies sit on a different scale
entirely — on this host the predictor floors at ~67 cycles and the baseline at
~131-173 ticks with a much wider spread. Running the baseline without setting
`LO`/`HI` prints that capture's per-slot percentiles and a notice, so a band can
be chosen from data. No band for the baseline arm is committed here.

The window is **picked from the capture**, not fixed: individual key-downs are
invisible at full-capture scale, and a fixed start does not survive a re-capture.
The pick reads **ground truth alone** — it never looks at the probe signal, so
the frame cannot be placed where the channel happened to look good. Of every
`SPAN`-wide window it keeps those that hold at least `--auto-min-events` (4)
*whole* key-downs with none straddling a frame edge, with centres at least
`--auto-min-sep-ms` (150) apart so bands stay separate, and containing an idle
stretch of at least `--auto-min-idle-ms` (120) so the idle state is on the panel
too; the winner is the one with the most key-downs (ties: most raw key events,
then earliest). It is reported on stdout as `# auto-window: ...`.

Pin a window with `T0=<s>`, resize with `SPAN=2.3`, or switch the axis with
`TUNIT=cyc` (the TSC rate comes from the probe's own `[calib]` line, so it needs
no extra input). Detail knobs: `LO`, `HI`, `NEED`, `MASK`, `KEYPOS`, `FS`,
`BANDMIN`.

## Gotchas

* **KASLR rerolls every boot.** Re-run `lib/resolve_syms.sh`, and never pair a
  probe CSV with a `kbd_log` CSV from a different boot — disjoint monotonic ranges.
* **Only exact kallsyms names resolve.** gcc gives function-local statics a `.N`
  discriminator, and a bare name can collide with another translation unit's, so
  a symbol outside the default `SYMS` must be passed as `/proc/kallsyms` shows it.
* **`GAP` is the sampling period**: 0.05ms (default) is ~20k rounds/s. Keep it
  fixed across runs you intend to compare.
* Multi-slot probes interfere — validate a target in isolation before trusting it.
* The channel sees the **BH that services the keystroke**, not the key press
  itself: a detection means "kernel keyboard work ran here", with no keycode.
* `--rt-ksoftirqd`-style quieting is deliberately absent: it would suppress the
  background noise these traces are supposed to contain.

Authorized research on the operator's own machine.
