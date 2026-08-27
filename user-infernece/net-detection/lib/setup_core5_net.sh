#!/usr/bin/env bash
# setup_core5_net.sh -- steer a NIC's RX softirq onto the attacker core, so that
# inline RX processing runs in the attacker's PCID context (the only kernel work
# the predictor can observe). Run as root, once per boot.
#
# This is a REQUIREMENT of the channel, not a noise-reduction step: no core
# isolation is used or expected, and the core stays shared with the scheduler
# and other interrupt sources.
#
# Usage:
#   sudo ./lib/setup_core5_net.sh [CORE] [IFACE]
#     CORE  : attacker core (default 5)
#     IFACE : interface to steer (default: the default-route iface)
#
# Pins the iface's RX IRQ(s) to CORE, forces RPS to CORE, and disables RFS (so it
# can't re-steer flows to the browser's core). Prints the resulting affinities. To
# confirm steering works, generate traffic and watch the IRQ counter climb on CORE
# in /proc/interrupts.
set -euo pipefail

CORE="${1:-5}"
IFACE="${2:-$(ip route show default 2>/dev/null | awk '/default/{print $5; exit}')}"
MASK_HEX=$(printf '%x' $((1 << CORE)))

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: run as root (sudo)." >&2
    exit 1
fi
if [ -z "${IFACE:-}" ]; then
    echo "ERROR: could not detect interface; pass IFACE." >&2
    exit 1
fi

echo "== attacker CORE=$CORE  IFACE=$IFACE  cpumask=0x$MASK_HEX =="

# --- 1. steer the iface RX IRQ(s) to CORE ---
echo "[irq] IRQs for $IFACE in /proc/interrupts:"
mapfile -t IRQS < <(awk -v ifc="$IFACE" '
    $0 ~ ifc { gsub(":","",$1); if ($1 ~ /^[0-9]+$/) print $1 }' /proc/interrupts)
if [ ${#IRQS[@]} -eq 0 ]; then
    echo "[irq] WARN: no IRQ lines matched '$IFACE' (virtio/managed IRQs may differ)." >&2
fi
for irq in "${IRQS[@]}"; do
    if echo "$CORE" >"/proc/irq/$irq/smp_affinity_list" 2>/dev/null; then
        eff="$(cat /proc/irq/$irq/effective_affinity_list 2>/dev/null || echo '?')"
        echo "[irq]   IRQ $irq -> core $CORE (effective: $eff)"
    else
        echo "[irq]   IRQ $irq: cannot set affinity (managed/non-steerable?)" >&2
    fi
done

# --- 2. RPS -> CORE, RFS off ---
echo 0 >/proc/sys/net/core/rps_sock_flow_entries 2>/dev/null || true # RFS off
for q in /sys/class/net/"$IFACE"/queues/rx-*; do
    [ -e "$q/rps_cpus" ] || continue
    echo "$MASK_HEX" >"$q/rps_cpus" 2>/dev/null &&
        echo "[rps]   $(basename "$q")/rps_cpus = 0x$MASK_HEX" ||
        echo "[rps]   $(basename "$q"): cannot set rps_cpus" >&2
    [ -e "$q/rps_flow_cnt" ] && echo 0 >"$q/rps_flow_cnt" 2>/dev/null || true
done

echo "== done. Verify under load:  watch -n0.5 \"grep -E 'CPU|$IFACE' /proc/interrupts\""
echo "   (the $IFACE RX counter should climb on column CPU$CORE)"
