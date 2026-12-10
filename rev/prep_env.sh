#!/usr/bin/env bash
# prep_env.sh — bit_sweep re-measurement environment: C-state OFF + hugepage alloc + freq governor.
#   run:    sudo bash prep_env.sh
#   revert: sudo bash prep_env.sh revert
set -u
CORE=5

if [[ "${1:-}" == "revert" ]]; then
  for c in /sys/devices/system/cpu/cpu*/cpuidle/state[1-9]*/disable; do echo 0 > "$c"; done
  echo "[*] all C-states enabled (restored)"
  echo 0 > /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null && echo "[*] turbo ON (restored)"
  for c in /sys/devices/system/cpu/cpu*/cpufreq; do
    echo "$(cat $c/cpuinfo_max_freq)" > "$c/scaling_max_freq" 2>/dev/null
    echo "$(cat $c/cpuinfo_min_freq)" > "$c/scaling_min_freq" 2>/dev/null
  done
  echo "[*] freq limits cleared (restored)"
  exit 0
fi

# 1. C-state OFF (disable state1+ on all cores -> only POLL/C0 used)
for c in /sys/devices/system/cpu/cpu*/cpuidle/state[1-9]*/disable; do echo 1 > "$c"; done
echo "[*] C-state OFF — core$CORE states:"
for s in /sys/devices/system/cpu/cpu$CORE/cpuidle/state*/; do
  printf "    %-10s disable=%s\n" "$(cat $s/name)" "$(cat $s/disable)"; done

# 2. hugepage alloc (2MB + 1GB). Runtime 1GB alloc may fail due to fragmentation.
echo 1024 > /sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages
echo 4    > /sys/kernel/mm/hugepages/hugepages-1048576kB/nr_hugepages
f2=$(cat /sys/kernel/mm/hugepages/hugepages-2048kB/free_hugepages)
n2=$(cat /sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages)
f1=$(cat /sys/kernel/mm/hugepages/hugepages-1048576kB/free_hugepages)
n1=$(cat /sys/kernel/mm/hugepages/hugepages-1048576kB/nr_hugepages)
echo "[*] hugepage:  2MB free/nr=$f2/$n2   1GB free/nr=$f1/$n1"
if [[ "$f1" -lt 1 ]]; then
  echo "    WARN: failed to reserve 1GB hugepage (runtime fragmentation). Boot cmdline required:"
  echo "      default_hugepagesz=1G hugepagesz=1G hugepages=4"
  echo "    -> 1GB combos are SKIPped until then."
fi

# 3. freq FIXED 3.9GHz (= P-core base). turbo OFF pins to base -> reproduces FIXED 3.9G.
command -v cpupower >/dev/null 2>&1 && cpupower frequency-set -g performance >/dev/null 2>&1
echo 1 > /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null && echo "[*] turbo OFF (no_turbo=1)"
for c in /sys/devices/system/cpu/cpu*/cpufreq; do
  echo 3900000 > "$c/scaling_max_freq" 2>/dev/null
  echo 3900000 > "$c/scaling_min_freq" 2>/dev/null
done
echo "[*] freq FIXED → core$CORE max/min = $(cat /sys/devices/system/cpu/cpu$CORE/cpufreq/scaling_max_freq)/$(cat /sys/devices/system/cpu/cpu$CORE/cpufreq/scaling_min_freq) kHz"
echo "[*] freq core$CORE now = $(cat /sys/devices/system/cpu/cpu$CORE/cpufreq/scaling_cur_freq) kHz"
echo "    (after the warmup loop heats things up, re-check stability via the 'freq:' line in the run log)"
