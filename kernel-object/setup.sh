#!/bin/bash
# setup.sh — leak-fulladdr 환경 준비 (모듈 로드만).
#   큐 제거·hugepage 할당은 안 함 (큐는 직접 관리, band는 THP라 hugepage 불필요).
# Usage: sudo bash setup.sh
set -u
GT_KO="gt/msg_gt.ko"
NR_HUGE=512          # 2MB hugepage (phase1 2MB-probe fallback + band_evict hugetlb용)
FAIL=0

echo "=== leak-fulladdr 환경 준비 (모듈 로드 + hugepage) ==="

# 0) 커널 확인 (모듈 vermagic 일치용)
KREL=$(uname -r)
echo "[0] kernel: $KREL"
if [[ "$KREL" != "7.0.9-bitsweep" ]]; then
    echo "    ✗ 7.0.9-bitsweep 아님 → GRUB 재선택 필요 (모듈 vermagic 불일치)"
    FAIL=1
fi

# 1) GT 모듈 로드 (이미 있으면 스킵) — 채점용 오라클
if [[ -d /sys/module/msg_gt ]]; then
    echo "[1] msg_gt 이미 로드됨 (스킵)"
else
    if insmod "$GT_KO" target_len=64 max_log=2 2>/dev/null; then
        echo "[1] msg_gt 로드 완료 (target_len=64 max_log=2)"
    else
        echo "[1] ✗ msg_gt insmod 실패 — 경로/커널 확인: $GT_KO"
        FAIL=1
    fi
fi

# 1.1) 모듈 로드 중 남은 커널 로그 제거 (benchfa 로그는 건드리지 않음)
if sudo truncate -s 0 /var/log/kern.log; then
    echo "[1.1] /var/log/kern.log 비움"
else
    echo "[1.1] ✗ /var/log/kern.log 비우기 실패"
    FAIL=1
fi

# 2) hugepage 할당 (2MB)
sysctl -w vm.nr_hugepages=$NR_HUGE >/dev/null 2>&1
HT=$(grep HugePages_Total /proc/meminfo | awk '{print $2}')
echo "[2] hugepages(2MB): HugePages_Total=$HT (목표 $NR_HUGE)"
[[ "$HT" -lt 1 ]] && { echo "    ✗ hugepage 할당 실패 (단편화? 재부팅 직후 재시도)"; FAIL=1; }

# ── 확인 ──
LA=$(cat /sys/module/msg_gt/parameters/last_addr 2>/dev/null || echo "N/A")
echo "  msg_gt last_addr = $LA"
echo "  HugePages_Total  = $HT"
echo "  msg 큐 개수       = $(ipcs -q | awk 'NR>3' | wc -l)  (정리는 직접: ipcrm --all=msg)"

if [[ "$FAIL" == 0 ]]; then
    echo "=== 준비 완료 ✅ ==="
    echo "  end-to-end : ./leak_fulladdr 5 0xffff888000000000"
    echo "  벤치       : bash run_bench_fulladdr.sh 100 5"
else
    echo "=== ✗ 일부 실패 ==="
    exit 1
fi
