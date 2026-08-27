#!/bin/bash
# Pin ONLY the USB keyboard hardirq to the attack core. Every other IRQ is left
# where it is, so that core keeps its normal background noise.
#
# The BH workqueue that runs hid_irq_in -> input_event -> kbd_event is
# WQ_BH|WQ_HIGHPRI|WQ_PERCPU (kernel/workqueue.c:7913). __queue_work() picks
# raw_smp_processor_id() and kick_pool() raises HI_SOFTIRQ on the local CPU
# (workqueue.c:1246), drained by tasklet_hi_action -> workqueue_softirq_action
# (softirq.c:957). So pinning the hardirq pins the whole chain. There is no
# separate softirq affinity knob.
#
# This is a REQUIREMENT of the channel, not a noise-reduction step: the probe can
# only observe kernel work that runs in its own PCID context, so if the keyboard
# BH runs on another core the probe sees nothing. No core isolation is used --
# the core keeps its scheduler tick and every other interrupt source.
#
# Usage:  sudo ./lib/pin_kbd_core.sh [--core N]
#         sudo ./lib/pin_kbd_core.sh verify
#         sudo ./lib/pin_kbd_core.sh restore

set -u

TARGET=6          # attack core; the validated captures used core 6
MODE=apply

while [[ $# -gt 0 ]]; do
    case "$1" in
    verify | restore | apply) MODE="$1" ;;
    --core)
        TARGET="$2"
        shift
        ;;
    *)
        echo "unknown arg: $1"
        exit 1
        ;;
    esac
    shift
done

# --- discover the keyboard's IRQ instead of hardcoding it -------------------
read -r KBD_PCI KBD_IRQ < <(
    sysfs=$(awk '
        /^S: Sysfs=/ {s=substr($0,10)}
        /^H: Handlers=/ {if (s ~ /\/usb[0-9]+\// && $0 ~ /(^| )kbd( |$)/) {print s; exit}}
    ' /proc/bus/input/devices)
    pci=$(echo "$sysfs" | grep -oE '0000:[0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f]' | head -1)
    [[ -n "$pci" ]] && echo "$pci $(cat /sys/bus/pci/devices/$pci/irq 2>/dev/null)"
)
if [[ -z "${KBD_IRQ:-}" || ! -d /proc/irq/${KBD_IRQ:-x} ]]; then
    echo "cannot resolve USB keyboard IRQ (got pci='${KBD_PCI:-}' irq='${KBD_IRQ:-}')"
    exit 1
fi

col=$((TARGET + 2)) # /proc/interrupts and /proc/softirqs: field 1 is the label

case "$MODE" in
verify)
    echo "kbd IRQ=$KBD_IRQ ($KBD_PCI)"
    echo "  smp_affinity_list       = $(cat /proc/irq/$KBD_IRQ/smp_affinity_list)"
    echo "  effective_affinity_list = $(cat /proc/irq/$KBD_IRQ/effective_affinity_list)"
    echo
    echo "type for 5s..."
    a_irq=$(awk -v i="$KBD_IRQ:" -v c=$col '$1==i{print $c}' /proc/interrupts)
    a_hi=$(awk -v c=$col '/^ *HI:/{print $c}' /proc/softirqs)
    sleep 5
    b_irq=$(awk -v i="$KBD_IRQ:" -v c=$col '$1==i{print $c}' /proc/interrupts)
    b_hi=$(awk -v c=$col '/^ *HI:/{print $c}' /proc/softirqs)
    echo "  IRQ$KBD_IRQ  on cpu$TARGET : +$((b_irq - a_irq))"
    echo "  HI_SOFTIRQ  on cpu$TARGET : +$((b_hi - a_hi))   (shared with other BH-highpri users)"
    echo
    echo "other IRQs whose effective affinity includes cpu$TARGET (left alone by design):"
    for d in /proc/irq/[0-9]*; do
        irq="${d##*/}"
        [[ "$irq" == "$KBD_IRQ" ]] && continue
        eff=$(cat "$d/effective_affinity_list" 2>/dev/null) || continue
        [[ -z "$eff" ]] && continue
        awk -v c="$TARGET" -v l="$eff" 'BEGIN{n=split(l,a,",");for(i=1;i<=n;i++){
            if(a[i]+0==c && a[i] !~ /-/){exit 0}
            if(index(a[i],"-")){split(a[i],b,"-"); if(c+0>=b[1]+0&&c+0<=b[2]+0)exit 0}}
            exit 1}' && printf "  IRQ %-5s eff=%-8s %s\n" "$irq" "$eff" \
            "$(awk -v i="$irq:" '$1==i{print $(NF-1), $NF}' /proc/interrupts)"
    done
    echo
    echo "devices sharing IRQ $KBD_IRQ (same high_prio_bh -> same code path):"
    for d in /sys/bus/usb/drivers/usbhid/*/; do
        [[ "$(readlink -f "$d")" == *"$KBD_PCI"* ]] && echo "  $(basename "$d")"
    done
    exit 0
    ;;
restore)
    [[ $EUID -ne 0 ]] && {
        echo "need root"
        exit 1
    }
    all="0-$(($(nproc) - 1))"
    echo "$all" >/proc/irq/$KBD_IRQ/smp_affinity_list &&
        echo "IRQ $KBD_IRQ affinity restored to $all"
    exit 0
    ;;
esac

[[ $EUID -ne 0 ]] && {
    echo "need root"
    exit 1
}

echo "[kbd]  IRQ $KBD_IRQ ($KBD_PCI) -> core $TARGET  (all other IRQs untouched)"
if ! echo "$TARGET" >/proc/irq/$KBD_IRQ/smp_affinity_list 2>/dev/null; then
    echo "[FAIL] /proc/irq/$KBD_IRQ/smp_affinity_list not writable (managed IRQ?)"
    exit 1
fi
eff=$(cat /proc/irq/$KBD_IRQ/effective_affinity_list)
if [[ "$eff" == "$TARGET" ]]; then
    echo "[ok]   effective_affinity_list=$eff"
else
    echo "[wait] effective_affinity_list=$eff — xHCI retargets on the NEXT interrupt;"
    echo "       press a key once, then re-check."
fi

pgrep -x irqbalance >/dev/null &&
    echo "[WARN] irqbalance running — it will move IRQ $KBD_IRQ back. systemctl stop irqbalance"

echo "[note] devices sharing IRQ $KBD_IRQ — same BH, same kbd_event/input_pool writes:"
for d in /sys/bus/usb/drivers/usbhid/*/; do
    [[ "$(readlink -f "$d")" == *"$KBD_PCI"* ]] && echo "         $(basename "$d")"
done
