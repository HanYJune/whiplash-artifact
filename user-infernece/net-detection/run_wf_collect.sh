#!/usr/bin/env bash
# run_wf_collect.sh -- unattended WF trace collector for LSTM training.
#
# Captures ONE net_probe predictor trace per (URL x repeat) into
#   captures/<domain>/<domain>__<rep>.csv     (the layout ml/csv_to_dataset.py reads).
#
# NO ftrace, NO ground truth -> the collection loop is fully UNPRIVILEGED, so a
# multi-hour run can NEVER block on a sudo password prompt. All privileged work is
# ONE-TIME-PER-BOOT and must be done up front (you, interactively):
#     sudo ./lib/setup_core5_net.sh 5            # steer RX softirq -> probe core
#     sudo ./lib/resolve_syms.sh                 # KASLR slide -> out/resolved.tsv
#     sudo sysctl -w vm.nr_hugepages=128         # tlb_probe only (see check 3)
# This script does a FAIL-FAST precondition check for all three (unprivileged reads
# only) and refuses to start -- printing the exact sudo line to run -- rather than
# discovering a misconfig hours into an unattended run.
#
# Usage:  ./run_wf_collect.sh [CORE] [REPEATS]
# Env: URLS(wf_urls.txt) BCORE(3) WINDOW(15) GAP(0.05) METRIC(lat|miss; l1 is
#      tlb_probe-only)
#      SYMS(clean triple) IFACE(enp129s0) OUTDIR(captures) WAIT(networkidle)
#      PROBE(./net_probe|./tlb_probe)  and, for tlb_probe only:
#      EVSET(stlb|l1) WAYS(1..8)
# These reach the probe because wf_collect.py passes os.environ through to it, but they
# are exported here so they also appear in the log and in the precondition checks.
set -euo pipefail
cd "$(dirname "$0")"
source lib/resolve_lib.sh

CORE="${1:-5}"
REPEATS="${2:-100}"
URLS="${URLS:-wf_urls.txt}"
BCORE="${BCORE:-3}"
WINDOW="${WINDOW:-15}"
GAP="${GAP:-0.05}"
METRIC="${METRIC:-lat}"                             # lat = attack channel; miss = rdpmc validation oracle
SYMS="${SYMS:-net_hotdata ptype_base tcp_hashinfo}" # clean independent RX slots
IFACE="${IFACE:-enp129s0}"
OUTDIR="${OUTDIR:-captures}"
WAIT="${WAIT:-networkidle}"
PROBE="${PROBE:-./net_probe}" # ./net_probe (predictor) or ./tlb_probe (naive TLBleed arm)
# Python launcher. Point PY at the interpreter/venv holding the requirements.txt
# deps if the default is not it:  PY=".venv/bin/python" ./run_wf_collect.sh 5 120
PY="${PY:-python3}"
# tlb_probe geometry knobs; exported so the probe (spawned by wf_collect.py) sees them.
export EVSET="${EVSET:-stlb}"
# Export WAYS only when actually set: an exported empty value is still present
# in the environment, and the probe would have to special-case "" to mean unset.
[ -n "${WAYS:-}" ] && export WAYS || true
# 2MB hugepages consumed per slot. A probe maps a hugepage only where the USER side
# is 2MB: net_probe probes the opposite size, so a 2MB target costs 0 and only a 4KB
# target costs 1; tlb_probe always builds a 2MB evset, one page per way, and the way
# count differs by evset (stlb 8 -- 128 sets x 8, and 8 pages exactly fill the set;
# l1 4). WAYS=n overrides the tlb_probe count. Get this wrong and check 3 passes
# while the probe later fails to map its evset.
case "$PROBE" in
*tlb_probe*)
    case "$EVSET" in l1) _w="${WAYS:-4}" ;; *) _w="${WAYS:-8}" ;; esac
    PPS="${PPS:-$_w}"
    ;;
*) PPS="${PPS:-1}" ;;
esac
TF="out/targets_collect.txt"
mkdir -p out "$OUTDIR"

[ "$BCORE" != "$CORE" ] || {
    echo "ERROR: BCORE must differ from CORE" >&2
    exit 1
}
[ -f "$URLS" ] || {
    echo "ERROR: URL list '$URLS' not found" >&2
    exit 1
}

die() {
    echo "" >&2
    echo "PRECONDITION FAILED: $1" >&2
    echo "  fix: $2" >&2
    exit 1
}

# expand a cpu list like "5" or "0-4,5" and test membership of $1 in $2
_in_cpulist() {
    local core="$1" list="$2" part lo hi i
    local IFS=','
    read -ra parts <<<"$list"
    for part in "${parts[@]}"; do
        if [[ "$part" == *-* ]]; then
            lo="${part%-*}"
            hi="${part#*-}"
            for ((i = lo; i <= hi; i++)); do [ "$i" = "$core" ] && return 0; done
        else
            [ "$part" = "$core" ] && return 0
        fi
    done
    return 1
}

make -s

# ---- precondition 1: KASLR resolve cache present & matches THIS boot; build targets ----
# sym_lookup validates out/resolved.tsv exists and its boot_id == current boot.
echo "== check 1/4: KASLR-resolved targets ($SYMS) ==" >&2
: >"$TF"
N2MB=0
N4KB=0
for s in $SYMS; do
    read -r A SZ <<<"$(sym_lookup "$s")" ||
        die "symbol '$s' not resolved for this boot" "sudo ./lib/resolve_syms.sh"
    PSZ="opp"
    [ "$SZ" = "4KB" ] && PSZ="4KB"
    printf '%s  %s  %s  21  0  %s\n' "$A" "$SZ" "$s" "$PSZ" >>"$TF"
    if [ "$SZ" = "2MB" ]; then N2MB=$((N2MB + 1)); else N4KB=$((N4KB + 1)); fi
    echo "   $s -> $A ($SZ)" >&2
done

# ---- precondition 2: RX IRQ(s) for IFACE actually steered to CORE ----
echo "== check 2/4: $IFACE RX IRQ steered to core $CORE ==" >&2
mapfile -t IRQS < <(awk -v ifc="$IFACE" '$0 ~ ifc {gsub(":","",$1); if ($1 ~ /^[0-9]+$/) print $1}' /proc/interrupts)
[ "${#IRQS[@]}" -gt 0 ] || die "no IRQ lines match iface '$IFACE' in /proc/interrupts" \
    "check IFACE, or run: sudo ./lib/setup_core5_net.sh $CORE $IFACE"
STEERED=0
for irq in "${IRQS[@]}"; do
    eff="$(cat "/proc/irq/$irq/effective_affinity_list" 2>/dev/null || echo '?')"
    if _in_cpulist "$CORE" "$eff"; then
        echo "   IRQ $irq -> core $CORE (effective: $eff)" >&2
        STEERED=1
    fi
done
[ "$STEERED" -eq 1 ] || die "no $IFACE RX IRQ has effective affinity on core $CORE" \
    "sudo ./lib/setup_core5_net.sh $CORE $IFACE"

# ---- precondition 3: enough FREE 2MB hugepages for the probe's slots ----
# tlb_probe: one 2MB evset per 2MB target, PPS pages each. net_probe: the user side
# is the OPPOSITE size, so only a 4KB target maps a hugepage -- with the default
# 2MB slots the requirement is zero and this check is a no-op.
case "$PROBE" in
*tlb_probe*) NEED=$((N2MB * PPS)); WHY="$N2MB 2MB slots x $PPS ways" ;;
*) NEED=$((N4KB * PPS)); WHY="$N4KB 4KB slots x $PPS (2MB targets need none)" ;;
esac
echo "== check 3/4: hugepages (need >= $NEED free 2MB pages: $WHY) ==" >&2
if [ "$NEED" -eq 0 ]; then
    echo "   no 2MB hugepages required by $PROBE for these slots" >&2
else
    HFREE="$(awk '/^HugePages_Free:/{print $2}' /proc/meminfo)"
    HFREE="${HFREE:-0}"
    [ "$HFREE" -ge "$NEED" ] || die "only $HFREE free 2MB hugepages, need >= $NEED" \
        "sudo sysctl -w vm.nr_hugepages=128"
    echo "   HugePages_Free=$HFREE" >&2
fi

# ---- precondition 4: a 1s dry probe actually produces a valid trace ----
echo "== check 4/4: 1s dry probe $PROBE (targets, mmap, and PMC if METRIC=miss) ==" >&2
DRY="$(mktemp)"
DRYE="$(mktemp)"
trap 'rm -f "$DRY" "$DRYE"' EXIT
if ! METRIC="$METRIC" "$PROBE" "$CORE" 1 -1 "$GAP" "$TF" 1 >"$DRY" 2>"$DRYE"; then
    echo "---- $PROBE stderr ----" >&2
    tail -n 20 "$DRYE" >&2
    die "dry $PROBE exited nonzero" "inspect the stderr above (PMC/perf_event_paranoid, hugepages, targets)"
fi
grep -q '^t,' "$DRY" || {
    tail -n 20 "$DRYE" >&2
    die "dry probe emitted no CSV header" "inspect $PROBE stderr above"
}
DROWS="$(grep -cE '^[0-9]' "$DRY" || true)"
[ "${DROWS:-0}" -gt 0 ] || {
    tail -n 20 "$DRYE" >&2
    die "dry probe emitted 0 data rows" "inspect $PROBE stderr above"
}
# a tlb_probe evset collision (slots sharing VA[24:22]) only WARNs -- it still emits rows but
# they saturate. Fail here rather than collect thousands of useless traces.
if grep -q '^\[WARN\]' "$DRYE"; then
    grep '^\[WARN\]' "$DRYE" >&2
    die "probe reported an evset collision (saturated slots)" \
        "pick SYMS with distinct set indices for THIS geometry (stlb=VA[27:21], l1=VA[24:22]; see the WARN), or drop a colliding slot"
fi
echo "   dry probe OK: $DROWS rows in 1s, metric=$METRIC, probe=$PROBE" >&2
case "$PROBE" in *tlb_probe*)
    echo "   geometry: EVSET=$EVSET WAYS=${WAYS:-default} -> $PPS hugepages/slot" >&2
    sed -n 's/^# evset=/   /p' "$DRY" >&2
    ;;
esac
# A lat capture stores rdtsc cycles in columns still named miss_<slot>, and its floor is
# per-slot and geometry-dependent (net_probe ~36cyc, tlb stlb 8-way ~97cyc). The dataset
# builder must therefore be told: ml/csv_to_dataset.py --signal lat --rel-lo N. Print the
# floors now so N is chosen from data instead of guessed months later.
if [ "$METRIC" = "lat" ]; then
    echo "   METRIC=lat: columns are named miss_<slot> but hold CYCLES. Build with" >&2
    echo "     ml/csv_to_dataset.py --signal lat --rel-lo <N> --rel-hi <M>" >&2
    $PY - "$DRY" <<'EOF' >&2 || true
import sys, numpy as np
rows = [l.split(",") for l in open(sys.argv[1]) if l[0].isdigit()]
v = np.array([[float(x) for x in r[1:-1]] for r in rows])
if len(v):
    f = np.percentile(v, 10, axis=0)
    print("   per-slot floor(p10) / +p90 / +p99 cyc: " + "  ".join(
        f"{f[i]:.0f}/+{np.percentile(v[:,i],90)-f[i]:.0f}/+{np.percentile(v[:,i],99)-f[i]:.0f}"
        for i in range(v.shape[1])))
EOF
fi

# ---- all green: launch the unattended (unprivileged) collection ----
NURL="$(grep -cvE '^\s*(#|$)' "$URLS")"
TOTAL=$((NURL * REPEATS))
PER=$(awk -v w="$WINDOW" 'BEGIN{print w + 3 + 3 + 1}') # window + margin + launch + gap_loads
ETA=$(awk -v t="$TOTAL" -v p="$PER" 'BEGIN{s=int(t*p); printf "%dh%02dm", s/3600, (s%3600)/60}')
echo "" >&2
echo "== ALL PRECONDITIONS GREEN ==" >&2
echo "   $NURL URLs x $REPEATS reps = $TOTAL traces  (~${PER%.*}s/trace -> rough ETA $ETA)" >&2
echo "   no sudo from here on; safe to detach (nohup/tmux). resumable: re-run to continue." >&2
echo "" >&2

exec $PY python/wf_collect.py \
    --urls "$URLS" --targets "$TF" --probe "$PROBE" \
    --core "$CORE" --bcore "$BCORE" --repeats "$REPEATS" \
    --window "$WINDOW" --gap "$GAP" --metric "$METRIC" \
    --wait "$WAIT" --timeout-ms "$((WINDOW * 1000 + 5000))" --outdir "$OUTDIR"
