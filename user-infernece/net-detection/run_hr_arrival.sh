#!/usr/bin/env bash
# run_hr_arrival.sh -- HIGH-RESOLUTION single-request arrival test. ONE website is
# loaded once (real Chromium) while net_probe samples a few slots at its native
# ~50us round rate (UNBINNED). A root ftrace capture records every RX packet handed
# to the stack on the probe core, in the SAME CLOCK_MONOTONIC domain -> we can ask,
# per packet: does a latency spike land right when it arrives?
#
# Three streams, one monotonic clock:
#   net_probe (few slots, rdtsc latency)   -> per-round per-slot value, ~50us
#   rx_ftrace_capture.sh (root)            -> per-packet arrival timestamps
#   one_load.py (single Chromium page)     -> the one active window (START/END marks)
#
# Only the ftrace capture needs root; it is the single sudo here (will prompt once).
# Prereq (once/boot): sudo ./lib/setup_core5_net.sh 5 ; sudo ./lib/resolve_syms.sh
# Usage:  ./run_hr_arrival.sh [CORE] [DUR] [STIM_AT]
# Env: URL(bbc) SYMS("net_hotdata ptype_base tcp_hashinfo") IFACE(enp129s0)
#      BCORE(3) GAP(0.05) WAIT(networkidle) METRIC(lat|miss) PROBE(net|tlb)
# The figure is a ZOOM_MS-wide window PICKED from the capture: single arrivals are
# invisible at full-capture scale, and a fixed window does not survive a re-capture
# (arrival timing shifts every run). The pick is deterministic -- inside the page
# load, cluster arrivals, keep windows whose events stay visually distinct, take the
# most events. Whole capture instead: ZOOM_MS=0 TUNIT=s SHADE=1.
#      figure window: ZOOM_MS(15 ms; 0 = full capture, no auto-pick)
#                     TMIN/TMAX (s; setting TMIN overrides the auto-pick)
#                     TUNIT(s|ms|us) TORIGIN(0|1; 1 = label x from 0 at TMIN)
#      figure detail:  BIN(0.00005 s = one bin per probe round) MIN_PKTS(1)
#                      BURST_GAP(0.5 ms cluster gap) BAND_MS(0.2 ms band width)
#                      FS(20 font size) SHADE(0|1; 1 = grey the page-load window)
set -euo pipefail
cd "$(dirname "$0")"
source lib/resolve_lib.sh

CORE="${1:-5}"
DUR="${2:-12}"
STIM_AT="${3:-3}"
URL="${URL:-https://www.bbc.com}"
SYMS="${SYMS:-net_hotdata ptype_base tcp_hashinfo}"
IFACE="${IFACE:-enp129s0}"
BCORE="${BCORE:-3}"
GAP="${GAP:-0.05}"
WAIT="${WAIT:-networkidle}"
METRIC="${METRIC:-lat}" # lat = rdtsc latency (the attack channel); miss = rdpmc
# DTLB miss-count (validation oracle, needs perf_event_paranoid)
# PROBE selects the channel under test:
#   net = net_probe  (page-size PREDICTOR: 4KB user page aliased to a kernel 2MB target
#                     via VA[21:31]; per-2MB-page specific)
#   tlb = tlb_probe  (NAIVE TLBleed eviction set: 4 user 2MB hugepages filling the kernel
#                     target's L2-STLB-2MB set VA[24:21]; set-granular, 16 sets)
PROBE="${PROBE:-net}"
# latency spike band (cyc above per-slot floor); ignored for miss. Defaults clear the
# L1-hit jitter (~floor+4) and exclude preemption stalls (hundreds). The figure prints
# each slot's floor and spike-rate; run_wf_collect.sh prints floor+p90/p99 to size the
# band from data.
REL_LO="${REL_LO:-8}"
REL_HI="${REL_HI:-120}"
# --- figure defaults ----------------------------------------------------------
# Tuned so single RX arrivals are resolvable: BIN=0.00005 is one bin per probe
# round at GAP=0.05 (a 1ms bin maxes over 20 rounds, and a few-%-per-round spike
# rate then fills most bins -- an unreadable picket fence); BURST_GAP=0.5 clusters
# arrivals into events; BAND_MS=0.2 (~4 rounds) is a visible marker still well
# below the inter-packet gap; MIN_PKTS=1 so every arrival in frame gets a band.
ZOOM_MS="${ZOOM_MS:-15}"
BIN="${BIN:-0.00005}"
BURST_GAP="${BURST_GAP:-0.5}"
MIN_PKTS="${MIN_PKTS:-1}"
BAND_MS="${BAND_MS:-0.2}"
FS="${FS:-20}"
TUNIT="${TUNIT:-ms}"
# Window: auto-pick a ZOOM_MS-wide one unless TMIN is set explicitly. ZOOM_MS=0
# disables both (full capture). TMAX defaults to TMIN+ZOOM_MS when TMIN is given.
AUTO_ARG=""
TMIN="${TMIN:-0}"
if [ "$ZOOM_MS" = "0" ]; then
    TMAX="${TMAX:-0}"
elif [ "$TMIN" = "0" ]; then
    AUTO_ARG="--auto-window-ms $ZOOM_MS"
    TMAX="${TMAX:-0}"
else
    TMAX="${TMAX:-$(awk -v a="$TMIN" -v w="$ZOOM_MS" 'BEGIN{printf "%.5f", a + w / 1000}')}"
fi
# x axis from 0 at TMIN (the absolute offset carries no meaning on a zoom)
TORIGIN_ARG=""
[ "${TORIGIN:-1}" = "1" ] && TORIGIN_ARG="--t-origin"
# --mark is always passed: it bounds the auto-pick to the page load. The grey load
# shade is separate and off by default (a zoom sits INSIDE the load, so it would
# cover everything); SHADE=1 draws it, useful at ZOOM_MS=0 for context.
SHADE_ARG=""
[ "${SHADE:-0}" = "1" ] && SHADE_ARG="--shade-load"
OUTDIR="out"
mkdir -p "$OUTDIR"
TF="$OUTDIR/targets_hr.txt"
# per-PROBE filenames so paired net/tlb runs don't clobber each other's ftrace/mark
CSV="$OUTDIR/hr_${PROBE}_probe.csv"
PKT="$OUTDIR/pkt_trace_${PROBE}.txt"
MARK="$OUTDIR/stim_mark_${PROBE}.txt"
PNG="$OUTDIR/keydrown_${PROBE}.png"
[ "$BCORE" != "$CORE" ] || {
    echo "ERROR: BCORE must differ from CORE" >&2
    exit 1
}
make -s

echo "== resolving slots ==" >&2
: >"$TF"
# NOTE: this truncates and REGENERATES $TF on every run, so hand-edits to
# out/targets_hr.txt do not survive.
# Probe page size (column 6) is the cross-size alias 'opp' the predictor needs,
# except for a 4KB target, where 'opp' would demand a 2MB hugepage -- probe 4KB.
emit_slot() {
    local s="$1" A SZ PSZ
    read -r A SZ <<<"$(sym_lookup "$s")" || {
        echo "  MISSING: $s" >&2
        return 1
    }
    PSZ="opp"
    [ "$SZ" = "4KB" ] && PSZ="4KB"
    printf '%s  %s  %s  21  0  %s\n' "$A" "$SZ" "$s" "$PSZ" >>"$TF"
    echo "  $s -> $A ($SZ) probe=$PSZ" >&2
}
for s in $SYMS; do emit_slot "$s" || exit 1; done
NSLOT=$(wc -l <"$TF")
echo "core=$CORE browser-core=$BCORE dur=${DUR}s stim_at=${STIM_AT}s url=$URL slots=$NSLOT gap=${GAP}ms" >&2
[ "$NSLOT" -le 6 ] || echo "WARN: $NSLOT slots -- >6 inflates round period & risks self-interference" >&2

# --- root ftrace per-packet arrival capture (the only sudo) ---
# Prime the sudo timestamp in the FOREGROUND first: the capture below is launched
# with '&', and a background job cannot read a password prompt -- it would either
# stall the run or fail the capture while the probe and page load carry on, giving
# a probe CSV with no ground truth to compare against.
echo "== ftrace arrival capture needs root ==" >&2
sudo -v || {
    echo "ERROR: sudo authentication failed -- ftrace ground truth cannot start" >&2
    exit 1
}
echo "== starting ftrace arrival capture ==" >&2
sudo ./lib/rx_ftrace_capture.sh "$IFACE" "$(awk -v d="$DUR" 'BEGIN{print d+2}')" "$CORE" "$PKT" &
FTP=$!
sleep 1.2 # let the tracer arm before the probe window

# --- probe (unprivileged), continuous over DUR ---
PROBE_BIN="./net_probe"
[ "$PROBE" = "tlb" ] && PROBE_BIN="./tlb_probe"
echo "== $PROBE ($PROBE_BIN, metric=$METRIC), continuous over ${DUR}s ==" >&2
METRIC="$METRIC" "$PROBE_BIN" "$CORE" 1 -1 "$GAP" "$TF" "$DUR" >"$CSV" 2>"${CSV%.csv}.stderr" &
NPP=$!

# --- fire the single page load at STIM_AT into the probe window ---
sleep "$STIM_AT"
echo "== single page load: $URL ==" >&2
python3 python/one_load.py --url "$URL" --core "$BCORE" --wait "$WAIT" --mark "$MARK" \
    2>"$OUTDIR/one_load.log" || echo "WARN: one_load returned nonzero (see one_load.log)" >&2

wait "$NPP" 2>/dev/null || true
wait "$FTP" 2>/dev/null || true

echo
# analyzer spike model: 'lat' uses the floor-relative band; everything else (walk-count
# 'miss', L1-evict 'l1') is a count where spike = val>=1, so map to the analyzer's 'miss'.
AMETRIC=miss
[ "$METRIC" = "lat" ] && AMETRIC=lat
echo "============== KEYDROWN-STYLE ARRIVAL FIGURE (probe=$PROBE metric=$METRIC) =============="
python3 python/plot_keydrown_rx.py "$CSV" "$PKT" --metric "$AMETRIC" --mark "$MARK" \
    --rel-lo "$REL_LO" --rel-hi "$REL_HI" $SHADE_ARG \
    --t-unit "$TUNIT" --tmin "$TMIN" --tmax "$TMAX" $TORIGIN_ARG $AUTO_ARG \
    --bin "$BIN" --burst-gap-ms "$BURST_GAP" --min-pkts "$MIN_PKTS" \
    --band-ms "$BAND_MS" --fs "$FS" \
    --out "$PNG"
echo "====================================================================="
echo "  figure: $PNG"
echo "  raw:    $CSV  $PKT  $MARK"
echo "  window:   see the '# auto-window:' line above (${ZOOM_MS}ms wide)"
echo "  pin it:   TMIN=<s> ./$(basename "$0") $CORE $DUR $STIM_AT"
echo "  full:     ZOOM_MS=0 TUNIT=s SHADE=1 ./$(basename "$0") $CORE $DUR $STIM_AT"
