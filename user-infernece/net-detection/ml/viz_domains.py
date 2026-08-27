#!/usr/bin/env python3
"""Visualize per-domain RX-eviction timelines from a prepared npz (csv_to_dataset output),
one row per domain, mean only. Reads x,(N,L,C) y,domains -- no CSV re-extraction (fast).

Usage:
  python3 ml/viz_domains.py lat.npz google.com bbc.com naver.com
  python3 ml/viz_domains.py lat10k.npz google.com bbc.com --slot 0 --tmax 10 --out out/ev.png
"""
import sys, argparse
import numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt

ap = argparse.ArgumentParser()
ap.add_argument("data", help="npz with x (N,L,C), y, domains")
ap.add_argument("domains", nargs="+")
ap.add_argument("--slot", type=int, default=0, help="channel index (0=net_hotdata)")
ap.add_argument("--window", type=float, default=18.0, help="full probe window (s) the bins span")
ap.add_argument("--tmin", type=float, default=0.1, help="trim: drop first tmin seconds (common open spike)")
ap.add_argument("--tmax", type=float, default=10.0, help="trim: keep only up to tmax seconds")
ap.add_argument("--ymax", type=float, default=20.0, help="fixed y-axis max (0=auto)")
ap.add_argument("--ylabel", default="collisions/bin",
                help="y-axis label. 'collisions/bin' fits a --signal lat npz: each bin holds\n"
                     "a COUNT of collision rounds")
ap.add_argument("--fs", type=float, default=15.0,
                help="base font size (ticks 0.85x). Size the figure near its PRINTED\n"
                     "width and keep this >=13, or it is illegible in a paper column")
ap.add_argument("--figw", type=float, default=7.0, help="figure width [in]")
ap.add_argument("--panel-h", type=float, default=1.9, help="per-panel height [in]")
ap.add_argument("--out", default="out/ev_domains.png")
args = ap.parse_args()

d = np.load(args.data, allow_pickle=True)
X, y, dom = d["x"], d["y"], list(d["domains"])
L = X.shape[1]
lo = int(round(L * args.tmin / args.window))           # drop bins before tmin
hi = int(round(L * args.tmax / args.window))           # drop bins past tmax
t = np.linspace(args.tmin, args.tmax, hi - lo)

sig = {}
for name in args.domains:
    if name not in dom:
        sys.exit(f"ERROR: '{name}' not in {args.data} domains")
    a = X[y == dom.index(name)][:, lo:hi, args.slot]    # (n, hi-lo)
    sig[name] = a
    print(f"{name}: {a.shape}  mean evictions/trace={a.sum(1).mean():.0f}")

ymax = args.ymax if args.ymax > 0 else max(s.mean(0).max() for s in sig.values()) * 1.05
plt.rcParams.update({"font.size": args.fs})
fig, axes = plt.subplots(len(args.domains), 1,
                         figsize=(args.figw, args.panel_h * len(args.domains)),
                         sharex=True, sharey=True)
if len(args.domains) == 1:
    axes = [axes]
for ax, name in zip(axes, args.domains):
    ax.plot(t, sig[name].mean(0), "#1a5276", lw=1.2)
    ax.set_title(name, fontsize=args.fs)
    ax.set_ylabel(args.ylabel, fontsize=args.fs)
    ax.tick_params(axis="both", labelsize=args.fs * 0.85)
    ax.margins(x=0); ax.set_ylim(0, ymax)
axes[-1].set_xlabel("time (s)", fontsize=args.fs)
fig.tight_layout()
fig.savefig(args.out, dpi=120, bbox_inches="tight")
print("wrote", args.out)
