#!/usr/bin/env python3
r"""KeyDrown Fig.4-style panel for the page-size-predictor keystroke channel.

  y            = simultaneously-active slots ("active sets"), steps-post
  yellow bands = ground truth KEY-DOWN spans (press -> matching release of the
                 same keycode), full height; white = idle, so active vs idle
                 reads directly off the panel
  x            = time, unit set by --t-unit

Detector: per-slot relative band, not an absolute cycle threshold --
  in band  <=>  p10[slot]+lo <= lat <= p10[slot]+hi
A single global threshold does not work: p10 differs slot to slot and drifts
with frequency/thermals, so it is refit per capture.

steps-post in both modes: a probe round's value holds until the next round, so a
point-to-point line would invent values the probe never measured and turn
one-round spikes into triangles.

Window: unless --t0 is given, the plotted window is PICKED from the capture --
individual key-downs are invisible at full-capture scale, and a fixed --t0 does
not survive a re-capture. The pick reads GROUND TRUTH ONLY (see pick_window), so
it cannot be accused of framing the one stretch where the channel looked good.

Inputs are what run_keystroke.sh writes, one set per probe arm (pred|tlb):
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


# --- periodic-interferer mask (inlined; no cross-module imports) -------------
# Internal fold resolution. NOT a tuning knob: measured F1 is flat for _NB from
# 20 to 132 at a fixed masked fraction, because summing the adjacent bins of the
# window reconstructs the interferer's footprint at any resolution. Only frac
# matters, so _NB is pinned fine enough to quantise frac cleanly.
_NB = 200


def fit_tick(det, span, hz0=300.0, frac=0.02, ftol_span=0.06):
    """Find the periodic interferer's period and phase from detections alone.

    Unsupervised: no ground truth. Legitimate because at need>=2 the tick
    outnumbers keystrokes ~3:1 among detections and typing is uncorrelated with
    the tick, so the fold peak IS the interferer. At need>=3 that premise fails
    -- the FPs are already gone and the peak is just where keystrokes bunched --
    so masking there destroys signal. need>=2 only.

    The mask is ONE CONTIGUOUS circular window covering `frac` of the period.
    Contiguity is what matters: picking the top-k bins independently lets bin 2
    land on noise once bin 1 has taken the real peak.

    frac needs no tuning: 0.015-0.033 is one plateau, so do NOT pick it by F1
    argmax -- that fits per-capture noise. FP/s is already flat at frac=0.015,
    i.e. the tick's whole footprint fits in ONE sample period, and no mask can be
    narrower than one sample; above the footprint recall falls monotonically at
    flat FP/s. The rule is "narrowest window that still covers the tick", and the
    default adds a third of a sample of margin because the samples-per-period
    ratio is non-integer, so the tick lands on a different sub-phase each time
    and smears across about one sample period.

    The frequency is fitted rather than assumed, which costs nothing and
    self-certifies the assumption.

    hz0 is HARDCODED to 300 (this artifact's own host's timer-interrupt rate,
    i.e. its kernel's CONFIG_HZ). CONFIG_HZ is a per-machine build setting
    (100/250/300/1000 are all common), not a universal constant, and
    ftol_span=0.06 only searches +-0.06 Hz around hz0 -- so on a different
    machine this default is wrong and must be replaced with that machine's
    own tick rate (check CONFIG_HZ or /proc/interrupts' LOC: row, see README),
    passed in via hz0/--mask-hz.

    Returns (freq, lo, hi, fold, frac) -- phase window [lo,hi) in cycles, the
    peak/uniform fold strength, and the fraction of the period masked.
    """
    if len(det) < 20:
        return None
    w = max(1, round(frac * _NB))
    step = 1.0 / (span * _NB * 4)          # smear < 1/4 bin across the capture
    n = int(ftol_span / step) | 1
    best = None
    for k in range(-(n // 2), n // 2 + 1):
        f = hz0 + k * step
        h = [0] * _NB
        for t in det:
            h[int((f * t) % 1.0 * _NB) % _NB] += 1
        # rolling sum over a circular window of w bins -- O(nb), not O(nb*w)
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
    # hi must wrap: run+w can exceed _NB, and in_mask distinguishes the wrapped
    # case by lo > hi -- an unnormalised hi>1 would silently mask only the tail
    # and leave the head of the window in.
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
        # key_stroke_probe names its value columns lat_*, tlb_probe names them
        # miss_* (it inherited the predictor's header). Both hold whatever METRIC
        # selected, so take either.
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
    """Deterministic plot window, chosen from GROUND TRUTH ALONE -- the probe
    signal is never consulted here, so the frame cannot be placed where the
    channel happened to look good.

    Of every `span`-wide window in [lo, hi], stepped by span/30, keep those that
      * FULLY contain >= min_events key-down bands, and NO band straddling a
        frame edge -- a half-drawn band reads as a measurement artefact, so a
        window is only accepted if every band it touches is wholly inside,
      * have consecutive band centres >= min_sep apart, so bands stay separate
        rather than merging into one block,
      * contain an idle stretch >= min_idle with no band in it, so both the
        active and the idle state appear on the panel,
    and return the best one: most key-downs, then most raw key events (modifier
    and autorepeat events that form no band), then earliest. None if nothing
    qualifies.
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
    ap = argparse.ArgumentParser()
    ap.add_argument("-p", "--probe", default="out/probe_pred.csv")
    ap.add_argument("-k", "--kbd", default="out/kbd_pred.csv")
    ap.add_argument("-o", "--out", default="out/keydrown_pred.png")
    ap.add_argument("--lo", type=int, default=7)
    ap.add_argument("--hi", type=int, default=18)
    ap.add_argument("--need", type=int, default=3)
    ap.add_argument("--bin", type=float, default=0.0,
                    help="bin [s]; 0 = event granularity (one point per probe round)")
    ap.add_argument("--smooth", type=int, default=0,
                    help="COSMETIC: rolling-max taps over bins, so a one-sample spike is "
                         "wide enough to see. Peak HEIGHT is preserved and no statistic "
                         "changes -- but a widened spike must not be read as several "
                         "detections. Needs --bin > 0.")
    ap.add_argument("--span", type=float, default=1.8,
                    help="window width [s]. A typed word at a natural rate spans\n"
                         "~1.6-1.8s, and a window shorter than the word cannot hold\n"
                         "--auto-min-events whole key-downs, so the pick falls back")
    ap.add_argument("--t0", type=float, default=None,
                    help="window start [s]. Default: pick one automatically from "
                         "ground truth alone (see pick_window); setting this wins")
    ap.add_argument("--auto-min-events", type=int, default=4,
                    help="auto window: reject windows containing fewer whole "
                         "key-down bands than this")
    ap.add_argument("--auto-min-sep-ms", type=float, default=150.0,
                    help="auto window: minimum spacing between key-down centres, so "
                         "neighbouring bands stay visually distinct")
    ap.add_argument("--auto-min-idle-ms", type=float, default=120.0,
                    help="auto window: band-free stretch the window must contain, so "
                         "the idle state is on the panel too")
    ap.add_argument("--bands", choices=["keydown", "edges"], default="keydown",
                    help="edges: one narrow band per PRESS and per RELEASE -- shows whether "
                         "each individual edge was captured. keydown: one wide band per "
                         "press->release span, which hides which edge fired.")
    ap.add_argument("--keylabel", action="store_true", default=True,
                    help="print the typed character above each key-down band")
    ap.add_argument("--no-keylabel", dest="keylabel", action="store_false")
    ap.add_argument("--keylabel-pos", choices=["above", "inside"], default="above",
                    help="'inside' puts the character in the band's own yellow area "
                         "(above the tallest possible spike), 'above' puts it over the "
                         "axis. inside keeps the figure shorter but only reads well when "
                         "bands are wide enough for a glyph.")
    ap.add_argument("--band-min-ms", type=float, default=10.0,
                    help="minimum drawn band width [ms]. An edge is instantaneous, so a "
                         "band is a hairline; widening it only makes the marker visible and "
                         "does NOT change any detection statistic.")
    ap.add_argument("--t-unit", choices=["s", "ms", "cyc"], default="ms",
                    help="x-axis display unit. AXIS ONLY -- every threshold, window and "
                         "statistic stays in seconds, so this cannot change a number")
    ap.add_argument("--tsc-ghz", type=float, default=None,
                    help="TSC frequency, required by --t-unit cyc. The probe derives t as "
                         "(tsc-tsc_start)/tsc_hz, so cycles is an exact rescale -- but "
                         "tsc_hz is printed to stderr at capture time and NOT stored in "
                         "the CSV, so it must be supplied. TSC is invariant, so "
                         "re-measuring later gives the same value.")
    ap.add_argument("--vote-line", action="store_true",
                    help="draw the need>=N vote threshold as a red dotted line. It marks "
                         "the DECISION level: a spike touching or crossing it is a "
                         "detection, everything below is ignored by the detector.")
    ap.add_argument("--yticks", default=None,
                    help="comma list of y tick positions, e.g. 0,2,4 (default: every int)")
    ap.add_argument("--fs", type=float, default=20.0)
    ap.add_argument("--ymax", type=float, default=None,
                    help="y upper limit (default n_slots+0.9). Peaks above it are clipped, "
                         "so keep it >= the printed peak.")
    ap.add_argument("--figw", type=float, default=9.0)
    ap.add_argument("--figh", type=float, default=2.6)
    ap.add_argument("--cold", type=float, default=0.015)
    ap.add_argument("--mask-phase", action="store_true",
                    help="zero out samples in the fitted 300Hz tick phase window, so the "
                         "figure shows what the masked detector actually sees. Fitted on "
                         "the WHOLE capture, not the plotted window: the window alone "
                         "has too few detections to localise the phase, and the figure's "
                         "mask would then differ from the reported one. At 2MB "
                         "granularity this IS the detector, not a refinement -- unmasked "
                         "F1 0.175 vs masked 0.829 -- and the band was chosen with it on")
    ap.add_argument("--mask-hz", type=float, default=300.0,
                    help="search center for fit_tick's periodic-tick fit, in Hz. "
                         "HARDCODED to this artifact's own host's timer-interrupt rate "
                         "(CONFIG_HZ=300) -- CONFIG_HZ is a per-machine kernel build "
                         "setting (100/250/300/1000 all common), so on a different "
                         "machine this default is wrong: check that machine's own "
                         "CONFIG_HZ or /proc/interrupts' LOC: row and pass it here "
                         "(see README).")
    ap.add_argument("--mask-frac", type=float, default=0.02)
    a = ap.parse_args()

    t, lat, ev, slots, gap, dur = load(a.probe, a.kbd)
    S = lat.shape[1]
    p10 = np.percentile(lat, 10, axis=0)
    spike = (lat >= p10 + a.lo) & (lat <= p10 + a.hi)
    ca = spike.sum(1)
    ca = np.where(t < a.cold, 0, ca)
    if a.mask_phase:
        # Fit on full-capture detections: the plotted window alone has too few
        # detections to localise the phase, and the figure's mask would then
        # differ from the reported one.
        ft = fit_tick(list(t[ca >= a.need]), dur, a.mask_hz, a.mask_frac)
        if ft is None:
            print("# mask skipped: <20 detections in the capture")
        else:
            fr, mlo, mhi, fold, frac = ft
            m = np.array([in_mask(x, fr, mlo, mhi) for x in t], dtype=bool)
            nd = int(((ca >= a.need) & m).sum())
            # Zero rather than delete: the sample still happened, it is just not
            # trusted, and zeroing keeps the time axis uniformly sampled so the
            # steps-post curve and the max-pool bins stay correct.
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
        # Relax in stages rather than giving up. The strict criteria describe the
        # figure we WANT; when the capture cannot supply it -- a span shorter than
        # the typed word, a burst with no idle in it -- the useful answer is still
        # the busiest window, not the start of the capture, which is the one place
        # guaranteed to be empty (typing begins after the probe does).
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

    # display-time transform only: t0/t1/bands stay in seconds above, so the
    # printed summary and every threshold are untouched by --t-unit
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
