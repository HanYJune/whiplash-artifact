#!/usr/bin/env python3
"""
csv_to_dataset.py -- convert net_probe page-load captures into the prepared .npz
(x, y, domains) that bf_torch.py consumes. One CSV = one labeled trace.

Layout expected:  ROOT/<domain>/<anything>.csv     (subdir name = class label)
Each CSV is a net_probe dump with header  t,miss_0[,miss_1..],count_above.

Per arm (select the signal column(s)):
  --signal lat   : the attack channel -- a METRIC=lat capture (col is still named
                   miss_<slot> but holds rdtsc
                   CYCLES, not a 0/1 count). We FIRST convert each round to a 0/1
                   eviction-spike (val >= floor(p10)+--rel-lo, clipped at
                   +--rel-hi), THEN decimate. This
                   is REQUIRED for lat: summing raw cycles is baseline-dominated (the
                   floor is paid every round, evicted or not) so the eviction signal
                   vanishes after max-normalize.
  --signal miss  : a METRIC=miss capture (rdpmc eviction count) -- the validation
                   oracle, not the attacker channel

The raw ~20kHz trace is decimated to a fixed --length by summing contiguous chunks
(np.array_split into L parts), making variable-duration page loads uniform length;
then scaled per --norm (default per-trace max, the Bigger Fish convention; use
--norm none/global to PRESERVE absolute RX-rate magnitude across traces). Output
x is (N,L) for one channel or (N,L,C) for several; y int labels; domains the names.

Usage:
  python3 ml/csv_to_dataset.py --root captures/ --signal lat --slot 0 --out wf.npz
  python3 ml/csv_to_dataset.py --root captures/ --signal lat --slots 0,1,2 \
      --max-per-class 32 --out wf_32.npz                  # fast 32/class subset
"""
import argparse, os, sys, time
import numpy as np


def load_csv(path):
    """Return (colnames, data ndarray) for a net_probe CSV (skips '#' comments)."""
    with open(path) as f:
        lines = f.readlines()
    hi = None
    for i, l in enumerate(lines):
        if l.startswith("t,"):
            hi = i; break
    if hi is None:
        raise ValueError(f"{path}: no 't,' header")
    cols = lines[hi].strip().split(",")
    rows = []
    for l in lines[hi + 1:]:
        if not l or l[0] == "#":
            continue
        parts = l.split(",")
        if len(parts) != len(cols):
            continue
        try:
            rows.append([float(x) for x in parts])
        except ValueError:
            continue
    if not rows:
        raise ValueError(f"{path}: no data rows")
    return cols, np.asarray(rows, dtype=np.float64)


def decimate(sig, L, reduce="sum"):
    """Aggregate a 1-D signal into exactly L bins (np.array_split chunks)."""
    n = len(sig)
    if n == 0:
        return np.zeros(L)
    if n < L:                                   # short trace -> zero-pad
        out = np.zeros(L); out[:n] = sig; return out
    parts = np.array_split(sig, L)
    fn = np.sum if reduce == "sum" else np.mean
    return np.array([fn(p) for p in parts], dtype=np.float64)


def lat_to_spike(v, rel_lo, rel_hi):
    """Convert a per-round rdtsc-latency series to a 0/1 eviction-spike series using a
    per-trace relative floor: spike where the reload is
    floor(p10)+rel_lo .. floor(p10)+rel_hi cycles -- catching the TLB-miss walk while
    rejecting interrupt-preemption outliers above the band."""
    floor = np.percentile(v, 10)
    return ((v >= floor + rel_lo) & (v <= floor + rel_hi)).astype(np.float64)


def extract(path, signal, slots, length, skip_s, reduce, rel_lo=8.0, rel_hi=120.0,
            norm="maxabs"):
    """`slots` is a list of slot indices -> one channel per slot (in order). A single
    slot yields a 1-D (L,) trace; multiple yield (L, len(slots)).

    norm controls scale handling (the bins hold per-window eviction COUNTS, i.e. an
    RX-rate/occupancy proxy):
      maxabs : per-trace, per-channel /max (Bigger Fish convention) -- keeps timeline
               SHAPE but DESTROYS absolute rate (two traces of same shape, different
               peak rate, become identical).
      none   : raw counts; cross-trace rate magnitude is preserved and the classifier's
               global train-mean/std standardize handles scaling.
      global : leave raw here; main() divides by a dataset-wide per-channel max -- same
               information as `none` (cross-trace scale kept) but bounded to ~[0,1]."""
    cols, arr = load_csv(path)
    t = arr[:, 0]
    if skip_s > 0:
        arr = arr[t >= skip_s]
        if len(arr) == 0:
            raise ValueError(f"{path}: empty after skip_s={skip_s}")
    def col(name):
        if name not in cols:
            raise ValueError(f"{path}: column '{name}' absent (have {cols})")
        return arr[:, cols.index(name)]
    chans = []
    if signal in ("miss", "both"):
        for s in slots:
            chans.append(decimate(col(f"miss_{s}"), length, reduce))
    if signal == "lat":
        # col is named miss_<slot> but holds latency cycles -> threshold to spikes first,
        # then SUM-decimate (eviction count per bin), regardless of --reduce. One channel
        # per slot, each thresholded against its OWN per-trace floor.
        for s in slots:
            spike = lat_to_spike(col(f"miss_{s}"), rel_lo, rel_hi)
            chans.append(decimate(spike, length, "sum"))
    if not chans:
        raise ValueError(f"unknown signal '{signal}'")
    x = np.stack(chans, axis=-1)                 # (L, C)
    if norm == "maxabs":                         # per-trace, per-channel max-normalize
        mx = x.max(axis=0, keepdims=True)
        mx[mx == 0] = 1.0
        x = x / mx
    # norm in ("none","global"): leave raw; `global` is rescaled dataset-wide in main()
    return x if x.shape[1] > 1 else x[:, 0]      # (L,) for single channel


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="ROOT/<domain>/*.csv")
    ap.add_argument("--signal", choices=["lat", "miss"],
                    required=True)
    ap.add_argument("--slot", type=int, default=0, help="single miss_<slot> column for predictor")
    ap.add_argument("--slots", default=None,
                    help="comma list e.g. 0,1,2 -> one channel per slot (overrides --slot); "
                         "with 3 clean-triple slots gives x=(N,L,3)")
    ap.add_argument("--length", type=int, default=5000)
    ap.add_argument("--skip-s", type=float, default=0.0)
    ap.add_argument("--reduce", choices=["sum", "mean"], default="sum")
    ap.add_argument("--rel-lo", type=float, default=8.0,
                    help="lat: spike if cyc >= floor(p10)+rel-lo")
    ap.add_argument("--rel-hi", type=float, default=120.0,
                    help="lat: clip (reject outlier) above floor(p10)+rel-hi")
    ap.add_argument("--norm", choices=["maxabs", "none", "global"], default="maxabs",
                    help="scale handling for the per-bin RX-rate counts: maxabs=per-trace "
                         "max (default, destroys absolute rate); none=raw (classifier "
                         "standardize keeps cross-trace rate); global=dataset-wide per-channel "
                         "max (cross-trace rate kept, bounded ~[0,1])")
    ap.add_argument("--max-per-class", type=int, default=0,
                    help="cap traces kept per class (0 = all). A class with fewer is kept "
                         "whole. Parsing is the cost here, so the cap is applied BEFORE "
                         "extract() -- 32/class over 98 classes reads 3136 CSVs, not 11760")
    ap.add_argument("--sample", choices=["first", "random"], default="random",
                    help="which files the --max-per-class cap keeps: random (default, "
                         "seeded) or first N in filename order. Captures are written in "
                         "chronological rep order, so a `first` prefix shares time-of-day "
                         "/ link conditions and can bias a class systematically")
    ap.add_argument("--seed", type=int, default=0, help="RNG seed for --sample random")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    try:
        slots = ([int(s) for s in args.slots.split(",") if s.strip() != ""]
                 if args.slots else [args.slot])
    except ValueError:
        sys.exit(f"--slots must be a comma list of ints, got '{args.slots}'")
    if not slots:
        sys.exit("--slots parsed to empty")

    domains = sorted(d for d in os.listdir(args.root)
                     if os.path.isdir(os.path.join(args.root, d)))
    if not domains:
        sys.exit(f"no class subdirs under {args.root}")
    X, y = [], []
    per_class = {}
    nd = len(domains)
    t0 = time.monotonic()
    print(f"extracting {nd} classes from {args.root}  signal={args.signal} "
          f"slots={slots} length={args.length} norm={args.norm}", file=sys.stderr, flush=True)
    rng = np.random.default_rng(args.seed)
    short = []
    for ci, dom in enumerate(domains):
        ddir = os.path.join(args.root, dom)
        n_ok = 0
        files = sorted(fn for fn in os.listdir(ddir) if fn.endswith(".csv"))
        if args.max_per_class and len(files) > args.max_per_class:
            if args.sample == "first":
                files = files[:args.max_per_class]
            else:
                pick = np.sort(rng.choice(len(files), args.max_per_class, replace=False))
                files = [files[i] for i in pick]
        elif args.max_per_class:
            short.append((dom, len(files)))
        for fn in files:
            try:
                x = extract(os.path.join(ddir, fn), args.signal, slots,
                            args.length, args.skip_s, args.reduce,
                            args.rel_lo, args.rel_hi, norm=args.norm)
            except ValueError as e:
                print(f"  skip {dom}/{fn}: {e}", file=sys.stderr, flush=True); continue
            X.append(x); y.append(ci); n_ok += 1
        per_class[dom] = n_ok
        el = time.monotonic() - t0
        eta = el / (ci + 1) * (nd - ci - 1)
        print(f"  [{ci+1:>2}/{nd}] {dom:<28} {n_ok:>4} traces  "
              f"(total {len(X)}, {el:.0f}s elapsed, ETA {eta:.0f}s)",
              file=sys.stderr, flush=True)
    if short:
        print(f"{len(short)} class(es) had < {args.max_per_class} CSVs, kept whole: "
              + ", ".join(f"{d}({n})" for d, n in short[:10])
              + (" ..." if len(short) > 10 else ""), file=sys.stderr)
    if not X:
        sys.exit("no traces extracted")
    X = np.asarray(X); y = np.asarray(y)
    if args.norm == "global":                    # dataset-wide per-channel max (cross-trace scale kept)
        if X.ndim == 3:
            gmx = X.max(axis=(0, 1), keepdims=True)   # (1,1,C)
        else:
            gmx = X.max()
        gmx = np.where(gmx == 0, 1.0, gmx)
        X = X / gmx
    np.savez(args.out, x=X, y=y, domains=np.array(domains, dtype=object))
    chans = X.shape[2] if X.ndim == 3 else 1
    print(f"\nwrote {args.out}: x={X.shape} (channels={chans}) "
          f"classes={len(domains)} traces={len(X)} "
          f"min/class={min(per_class.values())} max/class={max(per_class.values())}")


if __name__ == "__main__":
    main()
