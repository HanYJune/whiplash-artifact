#!/usr/bin/env bash
# Collect a probe trace and RX arrival timestamps during a single page load.
# Only the ftrace capture needs root; it is the single sudo here (will prompt once).
# Prereq (once/boot): sudo ./lib/setup_core5_net.sh 5 ; sudo ./lib/resolve_syms.sh
# Usage:  ./run_hr_arrival.sh [CORE] [DUR] [STIM_AT]
# Env: URL(bbc) SYMS("net_hotdata ptype_base tcp_hashinfo") IFACE(enp129s0)
#      BCORE(3) GAP(0.05) WAIT(networkidle) METRIC(lat|miss) PROBE(net|tlb)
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
PROBE="${PROBE:-net}"
# Latency band above the per-slot floor, in cycles.
REL_LO="${REL_LO:-8}"
REL_HI="${REL_HI:-120}"
# --- figure defaults ----------------------------------------------------------
ZOOM_MS="${ZOOM_MS:-15}"
BIN="${BIN:-0.00005}"
BURST_GAP="${BURST_GAP:-0.5}"
MIN_PKTS="${MIN_PKTS:-1}"
BAND_MS="${BAND_MS:-0.2}"
FS="${FS:-20}"
TUNIT="${TUNIT:-ms}"
# Set ZOOM_MS=0 for the full capture. TMIN overrides automatic window selection.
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
TORIGIN_ARG=""
[ "${TORIGIN:-1}" = "1" ] && TORIGIN_ARG="--t-origin"
# The load markers bound automatic window selection. SHADE controls shading.
SHADE_ARG=""
[ "${SHADE:-0}" = "1" ] && SHADE_ARG="--shade-load"
OUTDIR="out"
mkdir -p "$OUTDIR"
TF="$OUTDIR/targets_hr.txt"
# Keep output files per probe.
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
# out/targets_hr.txt is regenerated on each run.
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
# Refresh sudo credentials before starting the background capture.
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
# Pass either latency or count mode to the plotter.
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
