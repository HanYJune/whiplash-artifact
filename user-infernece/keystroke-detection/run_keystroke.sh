#!/usr/bin/env bash
# run_keystroke.sh -- KeyDrown-style keystroke-detection figure. key_stroke_probe
# samples a few kernel keyboard-path pages while you type; kbd_log records every
# key event from the evdev device as ground truth, in the SAME CLOCK_MONOTONIC
# domain -> we can ask, per keystroke: does a latency spike land inside its
# key-down span?
#
# Two streams, one monotonic clock:
#   key_stroke_probe (unprivileged)  -> per-round per-slot latency, ~50us rounds
#     (or, with PROBE=tlb, the TLBleed-style 2MB eviction-set baseline)
#   kbd_log (root, /dev/input/eventN) -> per-event press/release timestamps
#
# Only kbd_log needs root; it is the single sudo here (will prompt once).
# Prereq (once/boot): sudo ./lib/pin_kbd_core.sh --core 6
#                     sudo ./lib/resolve_syms.sh
# Usage:  ./run_keystroke.sh [CORE] [DUR]
# Env: SYMS("input_max_code kbd system_bh_highpri_wq keyboard_notifier_list")
#      PROBE(pred|tlb) -- pred = key_stroke_probe (page-size PREDICTOR: a 4KB user
#        page aliased to a kernel 2MB target via VA[31:21], no hugepages);
#        tlb = tlb_probe (NAIVE TLBleed eviction set: WAYS user 2MB hugepages
#        filling the target's set, so it needs a hugetlb pool). Both write the
#        same CSV shape and are read by the same figure, so the arms differ only
#        in the channel. For tlb only: EVSET(stlb|l1) WAYS(1..8) METRIC(lat|miss|l1)
#      DEV(auto-detected evdev keyboard) GAP(0.05) THR(120)
# The figure is a SPAN-wide window PICKED from the capture: single key-downs are
# invisible at full-capture scale, and a fixed window does not survive a
# re-capture. The pick reads GROUND TRUTH ONLY -- it never looks at the probe
# signal, so the frame cannot be placed where the channel happened to look good.
#      figure window: SPAN(1.2 s) T0 (s; setting T0 overrides the auto-pick)
#                     TUNIT(s|ms|cyc) -- cyc takes the TSC rate from the probe's
#                     own [calib] line, so it needs no extra input
#      figure detail: LO/HI(7/18 cyc band above each slot's p10) NEED(3 of 4)
#                     MASK(1|0; 1 = blank the fitted tick phase, searched around
#                     a HARDCODED 300Hz (plot_keydrown.py --mask-hz) -- this is
#                     this artifact's own host's timer-interrupt rate (CONFIG_HZ),
#                     NOT a universal constant: on another machine, check its
#                     CONFIG_HZ / /proc/interrupts LOC: rate and pass --mask-hz
#                     accordingly (see README). Leave MASK ON; the band above
#                     was selected with it on)
#                     KEYPOS(inside|above) FS(20) BANDMIN(10 ms)
set -euo pipefail
cd "$(dirname "$0")"
source lib/resolve_lib.sh

CORE="${1:-6}"
DUR="${2:-30}"
SYMS="${SYMS:-input_max_code kbd system_bh_highpri_wq keyboard_notifier_list}"
GAP="${GAP:-0.05}"
# argv[2] of the probe. Only fills the CSV's count_above column and the stderr
# summary: the figure re-derives spikes from each slot's own p10, so this cannot
# change what is plotted.
THR="${THR:-120}"
# --- figure defaults ----------------------------------------------------------
# SPAN=1.8 holds one typed word at a conversational rate with visible idle either
# side. Do NOT shrink it below the word: the pick needs >= 4 WHOLE key-downs in the
# window, and "hello" typed normally already spans ~1.6s.
SPAN="${SPAN:-1.8}"
# The band is the committed one for the PREDICTOR arm. tlb_probe re-walks a whole
# eviction set, so its latencies live on a different scale entirely and this band
# does not carry over -- remember whether the caller chose one.
BAND_SET=1
[ -z "${LO:-}${HI:-}" ] && BAND_SET=0
LO="${LO:-7}"
HI="${HI:-18}"
NEED="${NEED:-3}"
TUNIT="${TUNIT:-s}"
KEYPOS="${KEYPOS:-inside}"
FS="${FS:-20}"
BANDMIN="${BANDMIN:-10}"
T0_ARG=""
[ -n "${T0:-}" ] && T0_ARG="--t0 $T0"
MASK_ARG=""
[ "${MASK:-1}" = "1" ] && MASK_ARG="--mask-phase"

# --- probe under test ---------------------------------------------------------
PROBE="${PROBE:-pred}"
case "$PROBE" in
pred) PROBE_BIN="./key_stroke_probe" ;;
tlb) PROBE_BIN="./tlb_probe" ;;
*)
    echo "ERROR: PROBE must be 'pred' or 'tlb', got '$PROBE'" >&2
    exit 1
    ;;
esac
# tlb_probe geometry, exported so the probe sees them. stlb (default) fills an
# sTLB-2M set with 8 hugepages; l1 fills an L1 dTLB-2M set with 4.
export EVSET="${EVSET:-stlb}"
export METRIC="${METRIC:-lat}"
# Export WAYS only when actually set: an exported empty value is still present in
# the environment, and the probe would have to special-case "" to mean unset.
[ -n "${WAYS:-}" ] && export WAYS || true

OUTDIR="out"
mkdir -p "$OUTDIR"
TF="$OUTDIR/targets_kbd.txt"
# per-PROBE filenames so a paired pred/tlb comparison does not clobber itself
CSV="$OUTDIR/probe_${PROBE}.csv"
KBD="$OUTDIR/kbd_${PROBE}.csv"
PNG="$OUTDIR/keydrown_${PROBE}.png"

# --- ground-truth device ------------------------------------------------------
# evdev nodes of USB devices exposing a 'kbd' handler -- the same filter
# lib/pin_kbd_core.sh uses to find the IRQ, so ground truth comes from the
# keyboard whose interrupt was actually pinned. Several devices qualify on a
# typical host (a mouse's HID interface often claims kbd too), so the list is
# printed and the first is taken; pass DEV=/dev/input/eventN to choose.
kbd_candidates() {
    awk '
        /^N: Name=/       { nm = substr($0, 9) }
        /^S: Sysfs=/      { sf = substr($0, 10) }
        /^H: Handlers=/   { if (sf ~ /\/usb[0-9]+\// && $0 ~ /[= ]kbd[ ]/)
                                for (i = 1; i <= NF; i++)
                                    if ($i ~ /^event[0-9]+$/) print "/dev/input/" $i "  " nm
        }' /proc/bus/input/devices
}
if [ -z "${DEV:-}" ]; then
    echo "== evdev keyboards (USB, kbd handler) ==" >&2
    kbd_candidates | sed 's/^/   /' >&2
    DEV="$(kbd_candidates | awk 'NR==1{print $1}')"
fi
[ -n "$DEV" ] && [ -e "$DEV" ] || {
    echo "ERROR: no USB evdev keyboard found -- pass DEV=/dev/input/eventN" >&2
    echo "       list: grep -E 'Name|Handlers' /proc/bus/input/devices | grep -B1 -i kbd" >&2
    exit 1
}

make -s

echo "== resolving slots ==" >&2
: >"$TF"
# NOTE: this truncates and REGENERATES $TF on every run, so hand-edits to
# out/targets_kbd.txt do not survive.
# match_bits=21 -- the probe carries only the target's VA[31:21] and lands at
# VA[20:12]=0, so a slot fires on ANY kernel access inside that 2MB page. The
# detector is therefore 2MB-granular, directly comparable to a TLBleed-style
# eviction set, and the symbol is a label: every symbol on a page yields the
# same probe VA and the same detector.
emit_slot() {
    local s="$1" A SZ
    read -r A SZ <<<"$(sym_lookup "$s")" || {
        echo "  MISSING: $s" >&2
        return 1
    }
    # The PAGE_SZ column selects the USER probe size (the probe takes the
    # opposite), not what the kernel does. Declare 2MB so the probe is a 4KB
    # page and no hugetlb pool is needed.
    printf '%s  %s  %s  21  0\n' "$A" "2MB" "$s" >>"$TF"
    echo "  $s -> $A (2MB page ${A%?????}00000)" >&2
}
for s in $SYMS; do emit_slot "$s" || exit 1; done
NSLOT=$(wc -l <"$TF")

# ONE SLOT PER 2MB PAGE. At match_bits=21 two symbols sharing a page produce the
# same probe VA[31:21] and both land at VA[20:12]=0, so they resolve to the SAME
# predictor index and differ only in VA[47:32], which is not an index bit: they
# are replicas of one detector, not two, and the vote stops meaning anything.
# Measured -- inter-slot latency correlation 0.15 mean / 0.47 max and per-slot
# response swinging 18-24 points between captures, against 0.033 mean
# correlation with distinct pages.
DUP="$(awk '{ print substr($1, 1, length($1) - 5) }' "$TF" | sort | uniq -d | wc -l)"
[ "$DUP" -eq 0 ] || {
    echo "ERROR: $DUP 2MB page(s) carry more than one slot -- at match_bits=21 those" >&2
    echo "       slots are replicas of a single detector. Use one symbol per page:" >&2
    awk '{ print "         " $3 "  page " substr($1, 1, length($1) - 5) "00000" }' "$TF" >&2
    exit 1
}
# tlb_probe maps one 2MB hugepage per way per slot; the predictor probes with
# 4KB pages and needs none. Check before capturing rather than after typing for
# 30s: the probe would exit on a failed mmap and the run would be wasted.
if [ "$PROBE" = "tlb" ]; then
    case "$EVSET" in l1) PPS="${WAYS:-4}" ;; *) PPS="${WAYS:-8}" ;; esac
    NEEDHP=$((NSLOT * PPS))
    HFREE="$(awk '/^HugePages_Free:/{print $2}' /proc/meminfo)"
    HFREE="${HFREE:-0}"
    [ "$HFREE" -ge "$NEEDHP" ] || {
        echo "ERROR: tlb_probe needs >= $NEEDHP free 2MB hugepages ($NSLOT slots x" >&2
        echo "       $PPS ways, EVSET=$EVSET), only $HFREE free" >&2
        echo "  fix: sudo sysctl -w vm.nr_hugepages=128" >&2
        exit 1
    }
    echo "hugepages: need $NEEDHP (${NSLOT}x${PPS}), free $HFREE" >&2
fi
echo "core=$CORE dur=${DUR}s slots=$NSLOT gap=${GAP}ms kbd=$DEV probe=$PROBE" >&2
[ "$NSLOT" -le 6 ] || echo "WARN: $NSLOT slots -- >6 inflates the round period & risks self-interference" >&2

# --- root ground-truth logger (the only sudo) ---
# Prime the sudo timestamp in the FOREGROUND first: the logger below is launched
# with '&', and a background job cannot read a password prompt -- it would either
# stall the run or leave the probe capturing with no ground truth to compare to.
echo "== kbd_log needs root (reads $DEV) ==" >&2
sudo -v || {
    echo "ERROR: sudo authentication failed -- ground truth cannot start" >&2
    exit 1
}
sudo ./kbd_log "$DEV" "$(awk -v d="$DUR" 'BEGIN{print d+2}')" >"$KBD" &
KLP=$!
sleep 0.5

# --- probe (unprivileged), continuous over DUR ---
"$PROBE_BIN" "$CORE" "$THR" -1 "$GAP" "$TF" "$DUR" >"$CSV" 2>"${CSV%.csv}.stderr" &
NPP=$!
sleep 1.5 # TSC calibration + warmup rounds

cat >&2 <<MSG

  >>> TYPE NOW, for ${DUR}s. Focus any window and type words with pauses --
      "hello", wait, "hello", wait. The figure needs whole key-downs with idle
      either side; holding a key or typing continuously leaves no idle to show.

MSG
wait "$NPP" 2>/dev/null || true
wait "$KLP" 2>/dev/null || true

echo
NEV=$(grep -cE '^[0-9]' "$KBD" || true)
echo "== captured: $(grep -cE '^[0-9]' "$CSV" || true) probe rounds, $NEV key events ==" >&2
# tlb_probe only WARNs when two slots share an eviction-set index: it still emits
# rows, but the colliding slots evict each other and saturate, so their votes are
# not independent. Surface it -- it is easy to miss in a long stderr.
if grep -q '^\[WARN\]' "${CSV%.csv}.stderr" 2>/dev/null; then
    echo "" >&2
    echo "WARNING from $PROBE_BIN -- slots are not independent:" >&2
    grep '^\[WARN\]' "${CSV%.csv}.stderr" | sed 's/^/   /' >&2
    echo "   pick SYMS on distinct set indices (stlb=VA[27:21], l1=VA[24:22])" >&2
    echo "" >&2
fi
[ "${NEV:-0}" -gt 0 ] || {
    echo "ERROR: kbd_log recorded 0 events on $DEV -- nothing was typed, or this is" >&2
    echo "       not the keyboard you typed on. Pick another:" >&2
    kbd_candidates | sed 's/^/         DEV=/' >&2
    exit 1
}

# --t-unit cyc rescales the axis by the TSC rate. The probe derives t as
# (tsc-tsc_start)/tsc_hz and does NOT store tsc_hz in the CSV, so take it from
# the probe's own [calib] line rather than asking for it.
GHZ_ARG=""
if [ "$TUNIT" = "cyc" ]; then
    GHZ="$(sed -n 's/.*TSC = \([0-9.]*\) GHz.*/\1/p' "${CSV%.csv}.stderr" | head -1)"
    [ -n "$GHZ" ] || {
        echo "ERROR: no [calib] TSC line in ${CSV%.csv}.stderr" >&2
        exit 1
    }
    GHZ_ARG="--tsc-ghz $GHZ"
fi

if [ "$PROBE" = "tlb" ] && [ "$BAND_SET" = "0" ]; then
    echo "" >&2
    echo "NOTE: LO/HI default to the band validated for the PREDICTOR arm (p10+$LO..+$HI)." >&2
    echo "      tlb_probe re-walks a whole $((${WAYS:-8}))-page eviction set per sample, so its" >&2
    echo "      latencies are on a different scale and that band does not transfer." >&2
    echo "      This capture's per-slot percentiles, to pick one from data:" >&2
    python3 - "$CSV" >&2 <<'PY' || true
import sys
import numpy as np
rows = [l.split(",") for l in open(sys.argv[1]) if l[:1].isdigit()]
v = np.array([[float(x) for x in r[1:-1]] for r in rows])
if len(v):
    f = np.percentile(v, 10, axis=0)
    print("      floor(p10) / +p50 / +p90 / +p99 ticks: " + "   ".join(
        f"{f[i]:.0f}/+{np.percentile(v[:,i],50)-f[i]:.0f}"
        f"/+{np.percentile(v[:,i],90)-f[i]:.0f}/+{np.percentile(v[:,i],99)-f[i]:.0f}"
        for i in range(v.shape[1])))
PY
    echo "" >&2
fi
echo "============== KEYDROWN-STYLE KEYSTROKE FIGURE =============="
python3 python/plot_keydrown.py -p "$CSV" -k "$KBD" -o "$PNG" \
    --lo "$LO" --hi "$HI" --need "$NEED" $MASK_ARG \
    --span "$SPAN" $T0_ARG --t-unit "$TUNIT" $GHZ_ARG \
    --keylabel-pos "$KEYPOS" --band-min-ms "$BANDMIN" --fs "$FS"
echo "============================================================="
echo "  figure: $PNG"
echo "  raw:    $CSV  $KBD"
echo "  window:   see the '# auto-window:' line above (${SPAN}s wide)"
echo "  pin it:   T0=<s> ./$(basename "$0") $CORE $DUR"
echo "  in cycles: TUNIT=cyc ./$(basename "$0") $CORE $DUR"
