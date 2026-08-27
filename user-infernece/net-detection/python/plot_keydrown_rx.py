#!/usr/bin/env python3
# KeyDrown Fig.4-style plot for RX event tracing with net_probe.
#   y = number of simultaneously-active slots ("active sets"), binned + widened
#   x = time (s) relative to net_probe's mono_start_abs
#   yellow vertical bands = GROUND TRUTH RX bursts (ftrace netif_receive_skb clusters),
#                           labelled with the packet count in the burst
#   optional grey shade = the page-load window (--shade-load, from the mark file)
#
# Window: with --auto-window-ms N the N-ms window is PICKED from the capture rather
# than given. Individual arrivals are invisible at full-capture scale, and a fixed
# --tmin does not survive a re-capture (arrival timing shifts every run), so the
# pick is deterministic and reproducible from the trace itself.
#
# Inputs are exactly what run_hr_arrival.sh already writes:
#   probe csv : out/hr_net_probe.csv   (header carries mono_start_abs + slot names)
#   pkt trace : out/pkt_trace_net.txt  (ftrace, trace_clock=mono -> same clock)
#   mark      : out/stim_mark_net.txt  (optional)
#
# Usage:
#   python3 plot_keydrown_rx.py out/hr_net_probe.csv out/pkt_trace_net.txt \
#       --mark out/stim_mark_net.txt --metric lat --out out/keydrown_rx.png
#
# Metric note: net_probe's CSV columns are named miss_* even when METRIC=lat, so the
# spike model comes from --metric, not from the column name.
#   lat  : spike = rdtsc in [floor(p10)+rel_lo, floor+rel_hi]  (PER-SLOT floor; slot
#          floors differ by ~5cyc, so a single global threshold does not work here)
#   miss : spike = DTLB miss-count >= 1  (rdpmc validation oracle, not the channel)
# Reading a lat capture as --metric miss reports every round as a spike (100%), so
# the metric must match how the capture was taken.
import argparse, re, sys
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


# --- loaders (inlined; no cross-module imports so this file is standalone) -------------

def load_probe(path):
    """net_probe wide CSV -> (mono_start_abs, t_rel[rounds], val[rounds, slots], names)."""
    mono0 = None
    names = None
    t, cols = [], []
    with open(path) as f:
        for line in f:
            if line.startswith("#"):
                if "mono_start_abs=" in line:
                    mono0 = float(line.split("mono_start_abs=")[1].split()[0])
                elif line.startswith("# slots:"):
                    names = line.split(":", 1)[1].split()
                continue
            if line.startswith("t,") or line.startswith("t\t"):
                continue
            p = line.split(",")
            if len(p) < 2:
                continue
            try:
                t.append(float(p[0]))
                cols.append([float(x) for x in p[1:]])
            except ValueError:
                continue
    if mono0 is None:
        sys.exit("ERROR: no mono_start_abs in probe CSV header")
    t = np.array(t)
    cols = np.array(cols)            # (rounds, n_slots+1[+1 loop])
    nsl = len(names) if names else cols.shape[1] - 1
    lat = cols[:, :nsl]              # per-slot value
    if names is None:
        names = [f"slot{i}" for i in range(nsl)]
    return mono0, t, lat, names


ARR_RE = re.compile(r"\s(\d+\.\d+):\s+netif_receive_skb")


def load_arrivals(path):
    """ftrace trace_pipe (trace_clock=mono): absolute CLOCK_MONOTONIC arrival times."""
    a = []
    with open(path, errors="replace") as f:
        for line in f:
            m = ARR_RE.search(line)
            if m:
                a.append(float(m.group(1)))
    return np.array(sorted(a))


def load_mark(path):
    """one_load.py stimulus marks -> (START, END) absolute mono, or (None, None)."""
    s = e = None
    if not path:
        return s, e
    try:
        for line in open(path):
            p = line.split()
            if len(p) == 2 and p[0] == "START": s = float(p[1])
            elif len(p) == 2 and p[0] == "END": e = float(p[1])
    except FileNotFoundError:
        pass
    return s, e


def bursts(arr_rel, gap, dur, min_pkts):
    """cluster arrival times into (start, end, npkts) bands; gap = max intra-burst gap [s]"""
    a = arr_rel[(arr_rel >= 0) & (arr_rel <= dur)]
    out = []
    if len(a) == 0:
        return out
    s = p = a[0]
    n = 1
    for x in a[1:]:
        if x - p <= gap:
            n += 1
        else:
            out.append((s, p, n))
            s, n = x, 1
        p = x
    out.append((s, p, n))
    return [(b0, b1, n) for b0, b1, n in out if n >= min_pkts]


ap = argparse.ArgumentParser()
ap.add_argument("probe_csv", nargs="?", default="out/hr_net_probe.csv")
ap.add_argument("pkt_trace", nargs="?", default="out/pkt_trace_net.txt")
ap.add_argument("--mark", default="")
ap.add_argument("--metric", choices=["lat", "miss"], default="lat")
ap.add_argument("--rel-lo", type=float, default=8.0, help="lat: spike if val >= floor+rel_lo cyc")
ap.add_argument("--rel-hi", type=float, default=120.0, help="lat: clip preemption stalls above floor+rel_hi")
ap.add_argument("--bin", type=float, default=0.001,
                help="bin width [s] (1ms like KeyDrown). 0 = NO BINNING: one point per probe\n"
                     "round (native ~50us) and one vline per RX packet -- event granularity")
ap.add_argument("--smooth", type=int, default=1, help="rolling-max taps over bins (widen 1-round spikes)")
ap.add_argument("--burst-gap-ms", type=float, default=5.0, help="max intra-burst arrival gap")
ap.add_argument("--min-pkts", type=int, default=3, help="drop bursts smaller than this")
ap.add_argument("--label-min", type=int, default=0, help="label bursts with >= this many packets (0 = no labels)")
ap.add_argument("--band-ms", type=float, default=0.0,
                help="minimum drawn band width [ms]. An RX arrival is instantaneous, so a\n                     single-packet band is a hairline; widening it to ~5ms only makes the\n                     event marker visible (it does NOT change the detection statistics)")
ap.add_argument("--cold", type=float, default=0.015, help="drop cold-start artifact window [s]")
ap.add_argument("--rate", action="store_true", help="overlay ground-truth RX rate (pkt/ms) on a twin axis")
ap.add_argument("--auto-window-ms", type=float, default=0.0,
                help="pick an N-ms window automatically instead of using --tmin/--tmax\n"
                     "(0 = off). Deterministic: inside the page-load window when --mark is\n"
                     "given, cluster arrivals at --burst-gap-ms, keep only windows whose\n"
                     "event centres are >= --auto-min-sep-ms apart (so bands stay visually\n"
                     "distinct) with >= --auto-min-events events, then take the most events,\n"
                     "tie -> most packets, tie -> earliest. Explicit --tmin/--tmax wins.")
ap.add_argument("--auto-min-sep-ms", type=float, default=0.3,
                help="auto-window: minimum spacing between event centres")
ap.add_argument("--auto-min-events", type=int, default=4,
                help="auto-window: reject windows with fewer clustered events than this")
ap.add_argument("--shade-load", action="store_true",
                help="grey the page-load window (needs --mark). Off by default: a zoom\n"
                     "usually sits entirely INSIDE the load, so the shade covers everything")
ap.add_argument("--tmin", type=float, default=0.0)
ap.add_argument("--tmax", type=float, default=0.0, help="0 = end of capture")
ap.add_argument("--t-origin", action="store_true",
                help="label the x axis relative to --tmin (first sample = 0) instead of using\n"
                     "the absolute offset from mono_start_abs. Shortens tick labels on a zoom\n"
                     "panel, where the absolute offset carries no meaning anyway")
ap.add_argument("--t-unit", choices=["s", "ms", "us"], default="s",
                help="x-axis display unit. A 15ms span in seconds reads '3.760'; in ms it reads\n"
                     "'0'..'15'. AXIS ONLY -- every threshold, window and statistic stays in\n"
                     "seconds, so switching this cannot change a single number")
ap.add_argument("--fs", type=float, default=20.0,
                help="axis-label font size (ticks are 0.85x). The default suits a\n"
                     "full-width figure; drop to ~14 for a KeyDrown Fig.4-sized panel")
ap.add_argument("--out", default="out/keydrown_rx.png")
a = ap.parse_args()

mono0, t, val, names = load_probe(a.probe_csv)
nslot = val.shape[1]

# ---- per-slot spike detection -> simultaneously-active slots per round ----
if a.metric == "lat":
    floors = np.percentile(val, 10, axis=0)
    d = val - floors
    spike = (d >= a.rel_lo) & (d <= a.rel_hi)
    for i, nm in enumerate(names):
        print(f"# {nm:14s} floor={floors[i]:.0f}cyc  spike-rate={spike[:,i].mean()*100:.2f}%")
else:
    spike = val >= 1.0
    for i, nm in enumerate(names):
        print(f"# {nm:14s} miss-rate={spike[:,i].mean()*100:.2f}%")
ca = spike.sum(1)
ca = np.where(t < a.cold, 0, ca)

# ---- ground truth: RX arrivals in the probe's clock (needed to pick the window) ----
arr_rel = load_arrivals(a.pkt_trace) - mono0
s_mark, e_mark = load_mark(a.mark)


def pick_window(arr, span, gap, min_sep, min_events, lo, hi, step=None):
    """Deterministic zoom window: of every `span`-wide window in [lo,hi], keep those
    whose arrivals cluster (at `gap`) into >= min_events events spaced >= min_sep
    apart, and return the start of the best one (most events, then most packets,
    then earliest). None if nothing qualifies."""
    if step is None:
        step = span / 30.0
    best = None
    tw = lo
    while tw + span <= hi:
        w = arr[(arr >= tw) & (arr <= tw + span)]
        if len(w) >= min_events:
            ev = [[w[0]]]
            for x in w[1:]:
                if x - ev[-1][-1] <= gap:
                    ev[-1].append(x)
                else:
                    ev.append([x])
            cen = np.array([(g[0] + g[-1]) / 2.0 for g in ev])
            if len(cen) >= min_events and (len(cen) == 1 or np.diff(cen).min() >= min_sep):
                key = (-len(cen), -len(w), tw)
                if best is None or key < best[0]:
                    best = (key, tw, len(cen), len(w))
        tw += step
    return best


if a.auto_window_ms > 0 and a.tmin == 0.0 and a.tmax <= 0:
    span = a.auto_window_ms * 1e-3
    lo = max((s_mark - mono0) if s_mark else t[0], a.cold)
    hi = min((e_mark - mono0) if e_mark else t[-1], t[-1])
    got = pick_window(arr_rel, span, a.burst_gap_ms * 1e-3, a.auto_min_sep_ms * 1e-3,
                      a.auto_min_events, lo, hi)
    if got:
        _, a.tmin, _nev, _npk = got
        a.tmax = a.tmin + span
        print(f"# auto-window: {a.tmin:.4f}..{a.tmax:.4f}s  "
              f"({_nev} events, {_npk} packets, searched {lo:.3f}..{hi:.3f}s)")
    else:
        print(f"# auto-window: NO window in {lo:.3f}..{hi:.3f}s has >= "
              f"{a.auto_min_events} events >= {a.auto_min_sep_ms}ms apart -- "
              f"showing the full capture", file=sys.stderr)

dur = t[-1] if a.tmax <= 0 else a.tmax
t0 = a.tmin

# Display-time transform. Applied at DRAW time only: tc/arr_rel/bands stay in absolute
# seconds so the analysis above and the printed summary are untouched by --t-unit.
_off = t0 if a.t_origin else 0.0
_scale = {"s": 1.0, "ms": 1e3, "us": 1e6}[a.t_unit]
X = lambda v: (np.asarray(v, dtype=float) - _off) * _scale
_ulab = {"s": "s", "ms": "ms", "us": "\u00b5s"}[a.t_unit]

# ---- bin -> MAX simultaneously-active slots per bin, then widen (height preserved) ----
sel = (t >= t0) & (t <= dur)
if a.bin <= 0:
    # EVENT GRANULARITY: no bins. one sample per probe round, as measured.
    tc, active = t[sel], ca[sel].astype(float)
    edges = np.append(t[sel], dur)          # only used by the --rate overlay
else:
    edges = np.arange(t0, dur + a.bin, a.bin)
    idx = np.clip(np.digitize(t[sel], edges) - 1, 0, len(edges) - 2)
    active = np.zeros(len(edges) - 1)
    np.maximum.at(active, idx, ca[sel])
    if a.smooth > 1:
        aw = active.copy()
        for s in range(1, a.smooth + 1):
            aw = np.maximum(aw, np.roll(active, s))
            aw = np.maximum(aw, np.roll(active, -s))
        active = aw
    tc = (edges[:-1] + edges[1:]) / 2

# ---- ground truth: cluster arrivals into the bands that get drawn ----
bands = bursts(arr_rel, a.burst_gap_ms * 1e-3, dur, a.min_pkts)
bands = [(b0, b1, n) for b0, b1, n in bands if b1 >= t0]

plt.rcParams.update({"font.size": 13})
fig, ax = plt.subplots(figsize=(9, 2.6))
if a.shade_load and s_mark and e_mark:                  # page-load window (context)
    ax.axvspan(X(s_mark - mono0), X(e_mark - mono0), color="0.85", alpha=0.6, lw=0, zorder=0)
if a.bin <= 0:                                          # per-PACKET ground truth
    for x in arr_rel[(arr_rel >= t0) & (arr_rel <= dur)]:
        ax.axvline(X(x), color="#F4C430", lw=1.2, alpha=0.9, zorder=1)
for b0, b1, n in (bands if a.bin > 0 else []):          # ground-truth RX bursts
    w = max(b1 - b0, a.band_ms * 1e-3, a.bin)
    c = (b0 + b1) / 2
    ax.axvspan(X(c - w / 2), X(c + w / 2), color="#F4C430", alpha=0.35, lw=0, zorder=1)
    if a.label_min and n >= a.label_min:
        ax.text(X(c), nslot + 0.45, str(n), ha="center", va="center",
                fontsize=12, fontweight="bold", color="red")
# steps-post in BOTH modes: a bin's value holds for the whole bin, and a probe round's
# value holds until the next round -- drawing either as a point-to-point line invents
# intermediate values the probe never measured (and turns 1-bin spikes into triangles).
ax.plot(X(tc), active, color="#1f4e9c", lw=0.9, zorder=2, drawstyle="steps-post",
        marker="." if a.bin <= 0 else "None", ms=2.5)
if a.rate:
    ax2 = ax.twinx()
    h, _ = np.histogram(arr_rel, bins=edges)
    ax2.plot(X(tc[:len(h)]), h / max(a.bin, 1e-9) / 1000.0, color="#c0392b", lw=0.6, alpha=0.6)
    ax2.set_ylabel("RX [pkt/ms]", fontsize=14); ax2.spines["top"].set_visible(False)
ax.set_xlim(X(t0), X(dur)); ax.set_ylim(0, nslot + 0.9)
ax.set_yticks(range(nslot + 1))
ax.set_xlabel(f"Runtime [{_ulab}]", fontsize=a.fs); ax.set_ylabel("Active slots", fontsize=a.fs)
ax.tick_params(axis="both", labelsize=a.fs * 0.85)
ax.margins(x=0)
for sp in ("top", "right"): ax.spines[sp].set_visible(False)
fig.tight_layout()
fig.savefig(a.out, dpi=200, bbox_inches="tight")
print(f"wrote {a.out} | slots={nslot} bands(RX bursts)={len(bands)} "
      f"pkts={int(((arr_rel>=t0)&(arr_rel<=dur)).sum())} peak active={active.max():.0f}")
