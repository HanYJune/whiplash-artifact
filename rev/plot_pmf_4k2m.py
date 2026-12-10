#!/usr/bin/env python3
# plot_pmf_4k2m.py — A=4KB/B=2MB: x=latency, y=probability.
#   The bit-region determines the resulting tier: 12-20=double(+14), 21-31=none(hit), 32-43=single(+6)
#   x-axis upper bound 80: 13.5% of the bits12-20 mass lies >80, so that tail is clipped in the figure.
#     pmf() divides by the total sample count, so bar heights are still exact and the clipped
#     mass is not redistributed into other bars (bits 12-20 bar sum = 0.865).
#   All annotations (mode/tier text) removed; only tier separators kept.
#   run:    python3 plot_pmf_4k2m.py [combo=4KB-2MB]
#   output: pmf_{combo}.png
import os, sys
import numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt

C   = sys.argv[1] if len(sys.argv) > 1 else "4KB-2MB"
LO, HI = 50, 80
REG = [("Bits 21-31", range(21, 32), "#55A868"),
       ("Bits 32-43", range(32, 44), "#4C72B0"),
       ("Bits 12-20", range(12, 21), "#C44E52")]
SETS = [("C-state OFF", os.environ.get("RAW", "raw"), "-")]

def pool(d, rg):
    v = []
    for b in rg:
        p = f"{d}/{C}_bit{b}.txt"
        if os.path.exists(p): v += [int(x) for x in open(p).read().split()]
    return np.array(v)

def pmf(v):
    x = np.arange(LO, HI + 1)
    inb = v[(v >= LO) & (v <= HI)]
    return x, np.bincount(inb - LO, minlength=len(x)).astype(float) / v.size

fig, ax = plt.subplots(figsize=(15, 7))
W = 1.0                                      # full-width: no gaps between ticks (groups overlap via alpha)
for lab, rg, col in REG:
    for sname, d, ls in SETS:
        v = pool(d, rg)
        if not v.size: continue
        x, p = pmf(v)
        if ls == "-":                        # prefetch ON = bars
            ax.bar(x, p, W, color=col, edgecolor=col, lw=.4, alpha=.55,
                   label=lab, zorder=2)

ax.set_xlim(LO, HI); ax.set_ylim(0, .30)
ax.set_xticks(range(LO, HI + 1, 2))
ax.tick_params(labelsize=24)
ax.set_xlabel("Latency", fontsize=34, labelpad=12)
ax.set_ylabel("Probability", fontsize=30, labelpad=14)
ax.set_title("Timing Histograms", fontsize=32, pad=14)
ax.grid(True, axis="y", alpha=.3, zorder=0)
ax.spines["top"].set_visible(False); ax.spines["right"].set_visible(False)
ax.legend(fontsize=21, loc="upper right", framealpha=.93)
fig.tight_layout()
fn = f"pmf_{C}.png"; fig.savefig(fn, dpi=150, bbox_inches="tight", pad_inches=0.3); print("Saved", fn)
