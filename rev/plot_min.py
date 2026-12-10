#!/usr/bin/env python3
# plot_min.py — render bitflip3 sweep logs as a per-combo PNG (MIN latency plot).
#   Log columns: bit  min  median  mean  n   → min = col2(t[1])
#   Run:   python3 plot_min.py [suffix]      e.g. python3 plot_min.py cstate
#   Input: {A}-{B}[_suffix].log              Output: single_min_A{A}_B{B}[_suffix].png
import os, sys
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt

D = "."
SIZES = ["4KB", "2MB", "1GB"]
COL = {"4KB": "#1f77b4", "2MB": "#d62728", "1GB": "#2ca02c"}
REP = sys.argv[1] if len(sys.argv) > 1 else ""
SUF = f"_{REP}" if REP else ""

def parse(a, b):
    p = os.path.join(D, f"{a}-{b}{SUF}.log")
    bits, mn = [], []
    if not os.path.exists(p):
        return bits, mn
    for ln in open(p):
        if ln.startswith("#") or not ln.strip():
            continue
        t = ln.split()
        if len(t) < 2 or not t[0].isdigit():
            continue
        try:
            bi, v = int(t[0]), float(t[1])  # col2 = min; skip rows like "12 SKIP"
        except ValueError:
            continue
        bits.append(bi)                     # append both only after both parse,
        mn.append(v)                        # so bits/mn stay the same length
    return bits, mn

for a in SIZES:
    for b in SIZES:
        bb, vv = parse(a, b)
        if not bb:
            print("MISSING", a, b); continue
        fig, ax = plt.subplots(figsize=(7, 5.2))
        ax.plot(bb, vv, color=COL[b], lw=1.8, marker="o", ms=5)
        # hit floor = the minimum of the data itself (the de-alias/hit floor), drawn as a dashed line
        floor = min(vv)
        ax.axhline(floor, color="k", lw=1.0, ls="--")
        # ylim: floor to p90 (clip extreme spikes)
        s = sorted(vv)
        hi = s[int(len(s) * 0.9)] + 5
        ax.set_ylim(floor - 3, max(hi, floor + 15))
        ax.set_title(f"A={a} / B={b}  (min)", fontsize=22)
        ax.set_xlabel("flipped VA bit of B", fontsize=22)
        ax.set_ylabel("min latency (cyc)", fontsize=22)
        ax.tick_params(labelsize=17)
        ax.grid(True, alpha=0.3)
        fig.tight_layout()
        fn = os.path.join(D, f"single_min_A{a}_B{b}{SUF}.png")
        fig.savefig(fn, dpi=130); plt.close(fig)
        print("Saved", fn)
