#!/usr/bin/env bash
# prep_env.sh — bit_sweep 재실험 환경: C-state OFF + hugepage 할당 + freq governor.
#   실행:     sudo bash prep_env.sh
#   되돌리기: sudo bash prep_env.sh revert
set -u
CORE=5

if [[ "${1:-}" == "revert" ]]; then
  for c in /sys/devices/system/cpu/cpu*/cpuidle/state[1-9]*/disable; do echo 0 > "$c"; done
  echo "[*] C-state 전부 enable(복구)"
  echo 0 > /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null && echo "[*] turbo ON(복구)"
  for c in /sys/devices/system/cpu/cpu*/cpufreq; do
    echo "$(cat $c/cpuinfo_max_freq)" > "$c/scaling_max_freq" 2>/dev/null
    echo "$(cat $c/cpuinfo_min_freq)" > "$c/scaling_min_freq" 2>/dev/null
  done
  echo "[*] freq 제한 해제(복구)"
  exit 0
fi

# 1. C-state OFF (전 코어 state1 이상 disable → POLL/C0만 사용)
for c in /sys/devices/system/cpu/cpu*/cpuidle/state[1-9]*/disable; do echo 1 > "$c"; done
echo "[*] C-state OFF — core$CORE 상태:"
for s in /sys/devices/system/cpu/cpu$CORE/cpuidle/state*/; do
  printf "    %-10s disable=%s\n" "$(cat $s/name)" "$(cat $s/disable)"; done

# 2. hugepage 할당 (2MB + 1GB). 1GB 런타임 할당은 단편화로 실패할 수 있음.
echo 1024 > /sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages
echo 4    > /sys/kernel/mm/hugepages/hugepages-1048576kB/nr_hugepages
f2=$(cat /sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages)
n2=$(cat /sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages)
f1=$(cat /sys/kernel/mm/hugepages/hugepages-1048576kB/free_hugepages)
n1=$(cat /sys/kernel/mm/hugepages/hugepages-1048576kB/nr_hugepages)
echo "[*] hugepage:  2MB free/nr=$f2/$n2   1GB free/nr=$f1/$n1"
if [[ "$f1" -lt 1 ]]; then
  echo "    ⚠ 1GB hugepage 확보 실패(런타임 단편화). 부팅 cmdline 필요:"
  echo "      default_hugepagesz=1G hugepagesz=1G hugepages=4"
  echo "    → 1GB 조합은 그때까지 SKIP됨."
fi

# 3. freq FIXED 3.9GHz (= P-core base). turbo OFF로 base에 고정 → FIXED3.9G 재현.
command -v cpupower >/dev/null 2>&1 && cpupower frequency-set -g performance >/dev/null 2>&1
echo 1 > /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null && echo "[*] turbo OFF (no_turbo=1)"
for c in /sys/devices/system/cpu/cpu*/cpufreq; do
  echo 3900000 > "$c/scaling_max_freq" 2>/dev/null
  echo 3900000 > "$c/scaling_min_freq" 2>/dev/null
done
echo "[*] freq FIXED → core$CORE max/min = $(cat /sys/devices/system/cpu/cpu$CORE/cpufreq/scaling_max_freq)/$(cat /sys/devices/system/cpu/cpu$CORE/cpufreq/scaling_min_freq) kHz"
echo "[*] freq core$CORE now = $(cat /sys/devices/system/cpu/cpu$CORE/cpufreq/scaling_cur_freq) kHz"
echo "    (측정 전 warmup 루프로 데워진 뒤 값이 안정적인지 run 로그의 freq: 줄로 재확인)"
