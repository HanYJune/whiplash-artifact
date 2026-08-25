#!/bin/bash
# setup.sh — prepare the leak-fulladdr environment (module load only).
#   Doesn't remove queues or allocate hugepages (queues are managed manually; band uses THP so hugepages aren't required).
# Usage: sudo bash setup.sh
set -u
GT_KO="gt/msg_gt.ko"
NR_HUGE=512          # 2MB hugepages (for phase1 2MB-probe fallback + band_evict hugetlb)
FAIL=0

echo "=== Preparing leak-fulladdr environment (module load + hugepages) ==="

# 0) Check kernel (must match module vermagic)
KREL=$(uname -r)
echo "[0] kernel: $KREL"
if [[ "$KREL" != "7.0.9-bitsweep" ]]; then
    echo "    ✗ not 7.0.9-bitsweep → reselect in GRUB (module vermagic mismatch)"
    FAIL=1
fi

# 1) Load the GT module (skip if already loaded) — the grading oracle
if [[ -d /sys/module/msg_gt ]]; then
    echo "[1] msg_gt already loaded (skipping)"
else
    if insmod "$GT_KO" target_len=64 max_log=2 2>/dev/null; then
        echo "[1] msg_gt loaded (target_len=64 max_log=2)"
    else
        echo "[1] ✗ msg_gt insmod failed — check path/kernel: $GT_KO"
        FAIL=1
    fi
fi

# 1.1) Clear kernel log left over from module load (doesn't touch benchfa logs)
if sudo truncate -s 0 /var/log/kern.log; then
    echo "[1.1] /var/log/kern.log cleared"
else
    echo "[1.1] ✗ failed to clear /var/log/kern.log"
    FAIL=1
fi

# 2) Allocate hugepages (2MB)
sysctl -w vm.nr_hugepages=$NR_HUGE >/dev/null 2>&1
HT=$(grep HugePages_Total /proc/meminfo | awk '{print $2}')
echo "[2] hugepages(2MB): HugePages_Total=$HT (target $NR_HUGE)"
[[ "$HT" -lt 1 ]] && { echo "    ✗ hugepage allocation failed (fragmentation? retry right after reboot)"; FAIL=1; }

# ── Verification ──
LA=$(cat /sys/module/msg_gt/parameters/last_addr 2>/dev/null || echo "N/A")
echo "  msg_gt last_addr = $LA"
echo "  HugePages_Total  = $HT"
echo "  msg queue count  = $(ipcs -q | awk 'NR>3' | wc -l)  (clean up manually: ipcrm --all=msg)"

if [[ "$FAIL" == 0 ]]; then
    echo "=== Setup complete ✅ ==="
    echo "  end-to-end : ./leak_fulladdr 5 0xffff888000000000"
    echo "  bench      : bash run_bench_fulladdr.sh 100 5"
else
    echo "=== ✗ Some steps failed ==="
    exit 1
fi
