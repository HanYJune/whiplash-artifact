#!/usr/bin/env python3
r"""KeyDrown Fig.4-style panel for the page-size-predictor keystroke channel.

The curve counts active slots. A slot is active when its latency is within
[p10 + lo, p10 + hi], with p10 computed per slot for the capture.
Yellow bands show ground-truth key-down spans by default.
Unless --t0 is given, the window is selected from keyboard events alone.

Inputs from run_keystroke.sh, one set per probe arm (pred|tlb):
  probe csv : out/probe_pred.csv  (header carries mono_start_abs + slot names)
  kbd csv   : out/kbd_pred.csv    (kbd_log: mono_t,keycode,value)

Usage:
  python3 python/plot_keydrown.py -p out/probe_pred.csv -k out/kbd_pred.csv \
      -o out/keydrown_pred.png
"""
from __future__ import annotations
import argparse, csv, re, sys
import numpy as np

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


# linux/input-event-codes.h, enough to label ordinary typing
KEYNAME = {
    1: "esc", 14: "bksp", 15: "tab", 28: "\u21b5", 29: "ctrl", 42: "shift",
    54: "shift", 56: "alt", 57: "space", 100: "altgr",
    **{c: ch for c, ch in zip(range(2, 12), "1234567890")},
    **{c: ch for c, ch in zip(range(16, 26), "qwertyuiop")},
    **{c: ch for c, ch in zip(range(30, 39), "asdfghjkl")},
    **{c: ch for c, ch in zip(range(44, 51), "zxcvbnm")},
}


# Number of phase bins.
_NB = 200


def fit_tick(det, span, hz0=300.0, frac=0.02, ftol_span=0.06):
    """Fit a contiguous phase mask from detections dominated by the interferer.

    Return (freq, lo, hi, fold, frac), with phase bounds in cycles and fold
    measured relative to a uniform phase distribution.
    """
    if len(det) < 20:
        return None
    w = max(1, round(frac * _NB))
    step = 1.0 / (span * _NB * 4)
    n = int(ftol_span / step) | 1
    best = None
    for k in range(-(n // 2), n // 2 + 1):
        f = hz0 + k * step
        h = [0] * _NB
        for t in det:
            h[int((f * t) % 1.0 * _NB) % _NB] += 1
        # Rolling sum over a circular window of w bins.
        cur = sum(h[:w])
        run, cnt = 0, cur
        for i in range(1, _NB):
            cur += h[(i + w - 1) % _NB] - h[i - 1]
            if cur > cnt:
                run, cnt = i, cur
        if best is None or cnt > best[0]:
            best = (cnt, f, run)
    cnt, f, run = best
    uniform = len(det) * w / _NB
    # in_mask identifies a wrapped window by lo > hi.
    return f, run / _NB, ((run + w) % _NB) / _NB, cnt / uniform, w / _NB


def in_mask(t, freq, lo, hi):
    p = (freq * t) % 1.0
    return lo <= p < hi if lo < hi else (p >= lo or p < hi)


def load(probe, kbd):
    meta, slots = {}, None
    for line in open(probe):
        if not line.startswith("#"):
            break
        if line.startswith("# slots:"):
            slots = line[len("# slots:"):].split(); continue
        for k, v in re.findall(r"(\w+)\s*=\s*(\S+)", line):
            meta[k] = v
    t0 = float(meta["mono_start_abs"]); gap = float(meta["gap_ms"]) / 1e3
    ts, lats = [], []
    with open(probe, newline="") as fh:
        rd = csv.reader(l for l in fh if not l.startswith("#"))
        hdr = next(rd); ti = hdr.index("t")
        # key_stroke_probe uses lat_* and tlb_probe uses miss_*.
        li = [i for i, n in enumerate(hdr)
              if n.startswith("lat_") or n.startswith("miss_")]
        if not li:
            raise SystemExit(f"{probe}: no lat_*/miss_* columns in header {hdr}")
        for row in rd:
            if not row:
                continue
            try:
                ts.append(float(row[ti])); lats.append([int(row[i]) for i in li])
            except (ValueError, IndexError):
                continue
    t = np.asarray(ts); lat = np.asarray(lats, dtype=np.int32)
    dur = t[-1] - t[0]
    ev = [(float(d["mono_t"]) - t0, int(d["keycode"]), int(d["value"]))
          for d in csv.DictReader(open(kbd))]
    ev = [e for e in ev if 0 <= e[0] <= dur]
    if slots is None or len(slots) != lat.shape[1]:
        slots = [f"slot{i}" for i in range(lat.shape[1])]
    return t, lat, ev, slots, gap, dur


def keydowns(ev, dur, min_ms):
    """press -> next release of the SAME keycode; that span is the key-down band."""
    out, open_ = [], {}
    for x, code, val in ev:
        if val == 1:
            open_.setdefault(code, x)
        elif val == 0 and code in open_:
            out.append((open_.pop(code), x, code))
    for code, x in open_.items():             # held at end of capture
        out.append((x, dur, code))
    return [(a, max(b, a + min_ms * 1e-3), c) for a, b, c in sorted(out)]



def pick_window(bands, ev, span, min_sep, min_events, min_idle, lo, hi, step=None):
    """Pick a window from keyboard events alone.

    Require whole bands and enforce the minimum count, spacing, and idle gap.
    Prefer more bands, then more raw key events, then the earliest start.
    Return None if no window qualifies.
    """
    if step is None:
        step = span / 30.0
    ev_t = np.array([e[0] for e in ev], dtype=float) if ev else np.zeros(0)
    best = None
    tw = lo
    while tw + span <= hi:
        tz = tw + span
        w = sorted((b0, b1) for b0, b1, _ in bands if b0 >= tw and b1 <= tz)
        straddle = any(b1 > tw and b0 < tz and not (b0 >= tw and b1 <= tz)
                       for b0, b1, _ in bands)
        if len(w) >= min_events and not straddle:
            cen = np.array([(b0 + b1) / 2.0 for b0, b1 in w])
            sep_ok = len(cen) == 1 or np.diff(cen).min() >= min_sep
            # widest band-free stretch, counting the two frame edges
            e = [tw] + [x for b in w for x in b] + [tw + span]
            idle = max(e[i + 1] - e[i] for i in range(0, len(e) - 1, 2))
            if sep_ok and idle >= min_idle:
                nev = int(((ev_t >= tw) & (ev_t <= tw + span)).sum())
                key = (-len(w), -nev, tw)
                if best is None or key < best[0]:
                    best = (key, tw, len(w), nev, idle)
        tw += step
    return best


def main():
    ap = argparse.ArgumentParser(
        description="Plot active probe slots alongside keyboard events."
    )
    ap.add_argument("-p", "--probe", default="out/probe_pred.csv",
                    help="probe CSV (default: %(default)s)")
    ap.add_argument("-k", "--kbd", default="out/kbd_pred.csv",
                    help="keyboard event CSV (default: %(default)s)")
    ap.add_argument("-o", "--out", default="out/keydrown_pred.png",
                    help="output image path (default: %(default)s)")
    ap.add_argument("--lo", type=int, default=7,
                    help="lower latency bound above the slot's 10th percentile (cycles)")
    ap.add_argument("--hi", type=int, default=18,
                    help="upper latency bound above the slot's 10th percentile (cycles)")
    ap.add_argument("--need", type=int, default=3,
                    help="minimum active slots for a detection")
    ap.add_argument("--bin", type=float, default=0.0,
                    help="plot bin width in seconds (0 uses one point per probe round)")
    ap.add_argument("--smooth", type=int, default=0,
                    help="widen plotted spikes by up to this many bins on each side "
                         "(requires --bin > 0)")
    ap.add_argument("--span", type=float, default=1.8,
                    help="plot window width in seconds (default: %(default)s)")
    ap.add_argument("--t0", type=float, default=None,
                    help="window start in seconds (default: selected from keyboard events)")
    ap.add_argument("--auto-min-events", type=int, default=4,
                    help="initial minimum number of whole bands for auto window selection")
    ap.add_argument("--auto-min-sep-ms", type=float, default=150.0,
                    help="initial minimum spacing between band centers for auto "
                         "window selection (ms)")
    ap.add_argument("--auto-min-idle-ms", type=float, default=120.0,
                    help="initial minimum band-free gap for auto window selection (ms)")
    ap.add_argument("--bands", choices=["keydown", "edges"], default="keydown",
                    help="show press-to-release spans or mark individual key events "
                         "(default: %(default)s)")
    ap.add_argument("--keylabel", action="store_true", default=True,
                    help="show key labels on key-down bands (default)")
    ap.add_argument("--no-keylabel", dest="keylabel", action="store_false",
                    help="hide key labels")
    ap.add_argument("--keylabel-pos", choices=["above", "inside"], default="above",
                    help="place key labels above the plot or inside the bands "
                         "(default: %(default)s)")
    ap.add_argument("--band-min-ms", type=float, default=10.0,
                    help="minimum band width in milliseconds")
    ap.add_argument("--t-unit", choices=["s", "ms", "cyc"], default="ms",
                    help="x-axis unit (default: %(default)s)")
    ap.add_argument("--tsc-ghz", type=float, default=None,
                    help="capture TSC frequency in GHz (required for --t-unit cyc)")
    ap.add_argument("--vote-line", action="store_true",
                    help="draw a dotted line at the --need threshold")
    ap.add_argument("--yticks", default=None,
                    help="comma-separated y-axis ticks (default: every integer)")
    ap.add_argument("--fs", type=float, default=20.0,
                    help="axis label font size in points, also used to scale ticks and key labels")
    ap.add_argument("--ymax", type=float, default=None,
                    help="y-axis upper limit (default: slot count plus 0.9)")
    ap.add_argument("--figw", type=float, default=9.0,
                    help="figure width in inches")
    ap.add_argument("--figh", type=float, default=2.6,
                    help="figure height in inches")
    ap.add_argument("--cold", type=float, default=0.015,
                    help="seconds at the start with detections suppressed and excluded "
                         "from auto window selection")
    ap.add_argument("--mask-phase", action="store_true",
                    help="zero samples in the interferer phase window fitted over the full capture")
    ap.add_argument("--mask-hz", type=float, default=300.0,
                    help="center frequency of the phase fit in Hz (requires --mask-phase)")
    ap.add_argument("--mask-frac", type=float, default=0.02,
                    help="fraction of each period to mask (requires --mask-phase)")
    a = ap.parse_args()

    t, lat, ev, slots, gap, dur = load(a.probe, a.kbd)
    S = lat.shape[1]
    p10 = np.percentile(lat, 10, axis=0)
    spike = (lat >= p10 + a.lo) & (lat <= p10 + a.hi)
    ca = spike.sum(1)
    ca = np.where(t < a.cold, 0, ca)
    if a.mask_phase:
        # Fit the mask over the full capture.
        ft = fit_tick(list(t[ca >= a.need]), dur, a.mask_hz, a.mask_frac)
        if ft is None:
            print("# mask skipped: <20 detections in the capture")
        else:
            fr, mlo, mhi, fold, frac = ft
            m = np.array([in_mask(x, fr, mlo, mhi) for x in t], dtype=bool)
            nd = int(((ca >= a.need) & m).sum())
            # Zero masked values to preserve sample times.
            ca = np.where(m, 0, ca)
            print(f"# mask {fr:.4f}Hz phase {mlo:.3f}-{mhi:.3f} fold {fold:.1f}x "
                  f"cut {100*frac:.1f}% of period, dropped {nd} detections")
    for i, nm in enumerate(slots):
        print(f"# {nm:24s} p10={p10[i]:.0f}cyc  in-band-rate={spike[:,i].mean()*100:.2f}%")

    if a.bands == "keydown":
        bands = keydowns(ev, dur, a.band_min_ms)
    else:
        half = a.band_min_ms * 1e-3 / 2
        bands = [(x - half, x + half, k) for x, k, v in ev]

    if a.t0 is None:
        # Relax the idle, spacing, and band-count criteria in that order.
        sep, idle, mev = a.auto_min_sep_ms * 1e-3, a.auto_min_idle_ms * 1e-3, a.auto_min_events
        stages = [(sep, idle, mev, "")]
        stages += [(sep, 0.0, mev, "no idle-gap requirement")]
        stages += [(0.0, 0.0, mev, "no spacing or idle requirement")]
        stages += [(0.0, 0.0, k, f"no spacing or idle requirement, >= {k} key-downs")
                   for k in range(mev - 1, 0, -1)]
        got, why = None, ""
        for _sep, _idle, _mev, _why in stages:
            got = pick_window(bands, ev, a.span, _sep, _mev, _idle, a.cold, dur)
            if got:
                why = _why
                break
        if got:
            _, a.t0, _nb, _nev, _idle_got = got
            relaxed = f"  [RELAXED: {why}]" if why else ""
            print(f"# auto-window: {a.t0:.4f}..{a.t0 + a.span:.4f}s  "
                  f"({_nb} key-downs, {_nev} key events, widest idle "
                  f"{_idle_got * 1e3:.0f}ms, searched {a.cold:.3f}..{dur:.3f}s)"
                  f"{relaxed}")
            if why:
                print(f"# auto-window: no window met the full criteria (>= {mev} whole "
                      f"key-downs >= {a.auto_min_sep_ms}ms apart with a "
                      f"{a.auto_min_idle_ms}ms idle stretch). A --span shorter than one "
                      f"typed word is the usual cause.", file=sys.stderr)
        else:
            a.t0 = a.cold
            print(f"# auto-window: no key-down fits in a {a.span * 1e3:.0f}ms window "
                  f"anywhere in {a.cold:.3f}..{dur:.3f}s -- showing from "
                  f"t={a.cold:g}s. Was anything typed while the probe ran?",
                  file=sys.stderr)
    t0, t1 = a.t0, a.t0 + a.span

    sel = (t >= t0) & (t <= t1)
    if a.bin <= 0:
        tc, active = t[sel], ca[sel].astype(float)
    else:
        edges = np.arange(t0, t1 + a.bin, a.bin)
        idx = np.clip(np.digitize(t[sel], edges) - 1, 0, len(edges) - 2)
        active = np.zeros(len(edges) - 1)
        np.maximum.at(active, idx, ca[sel])
        if a.smooth > 0:
            aw = active.copy()
            for k in range(1, a.smooth + 1):
                aw = np.maximum(aw, np.roll(active, k))
                aw = np.maximum(aw, np.roll(active, -k))
            active = aw
        tc = (edges[:-1] + edges[1:]) / 2

    det_t = t[(ca >= a.need) & (t >= t0) & (t <= t1)]

    # Convert time for display only.
    if a.t_unit == "cyc":
        if a.tsc_ghz is None:
            raise SystemExit("--t-unit cyc needs --tsc-ghz (see [calib] line from the "
                             "capture, or re-measure: TSC is invariant)")
        sc = a.tsc_ghz  # ns^-1 * 1e9 s -> cycles, then displayed in units of 1e9
    else:
        sc = 1e3 if a.t_unit == "ms" else 1.0
    X = lambda v: (np.asarray(v, dtype=float) - t0) * sc
    plt.rcParams.update({"font.size": 13})
    fig, ax = plt.subplots(figsize=(a.figw, a.figh))
    for b0, b1, code in bands:            # fill between press and release, full height
        if b1 <= t0 or b0 >= t1:
            continue
        x0, x1 = X(max(b0, t0)), X(min(b1, t1))
        ax.axvspan(x0, x1, color="#F4C430", alpha=.45, lw=0, zorder=1)
        if a.keylabel and a.bands == "keydown":
            inside = a.keylabel_pos == "inside"
            ax.text((x0 + x1) / 2, 0.93 if inside else 1.06,
                    KEYNAME.get(code, str(code)),
                    transform=ax.get_xaxis_transform(), clip_on=False,
                    ha="center", va="top" if inside else "bottom",
                    fontsize=a.fs * .8, fontweight="bold", color="#333")
    ax.plot(X(tc), active, color="#1f4e9c", lw=1.1, zorder=2, drawstyle="steps-post")
    if a.vote_line:
        ax.axhline(a.need, color="#cc2222", ls=":", lw=1.6, zorder=3)
    ymax = S + 0.9 if a.ymax is None else a.ymax
    ax.set_xlim(0, (t1 - t0) * sc); ax.set_ylim(0, ymax)
    if a.yticks:
        ax.set_yticks([float(x) for x in a.yticks.split(",")])
    else:
        ax.set_yticks(range(0, int(ymax) + 1))
    xlab = {"s": "Runtime [s]", "ms": "Runtime [ms]",
            "cyc": r"Runtime [$\times 10^{9}$ cycles]"}[a.t_unit]
    ax.set_xlabel(xlab, fontsize=a.fs)
    ax.set_ylabel("Active slots", fontsize=a.fs)
    ax.tick_params(axis="both", labelsize=a.fs * .85)
    ax.margins(x=0)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    fig.tight_layout()
    fig.savefig(a.out, dpi=200, bbox_inches="tight")
    nb = sum(1 for b0, b1, _ in bands if b1 > t0 and b0 < t1)
    if a.smooth and a.bin > 0:
        print(f"  NOTE cosmetic max-pool: bin={a.bin*1e3:g}ms, smooth=+-{a.smooth} bins "
              f"-> each spike drawn {a.bin*1e3*(2*a.smooth+1):g}ms wide; heights unchanged")
    if a.ymax is not None and active.max() > a.ymax:
        print(f"  WARN peak {active.max():.0f} exceeds --ymax {a.ymax:g}: clipped in the plot")
    print(f"wrote {a.out} | window {t0:.3f}-{t1:.3f}s ({a.span*1e3:.0f} ms)  "
          f"key-downs={nb}  detections(vote>={a.need})={len(det_t)}  "
          f"peak active={active.max():.0f}  slots={S}")


if __name__ == "__main__":
    main()
