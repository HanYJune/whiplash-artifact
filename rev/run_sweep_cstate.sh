#!/usr/bin/env bash
# run_sweep_cstate.sh — re-measure all 9 combos with the SAME iteration count, with C-states OFF.
#   (The original run_sweep_rep1.sh cut R to 10 for 1GB combos only, causing high noise
#    → here everything uses the same R)
#   Run:    ./run_sweep_cstate.sh [R=1000]
#   Output: ./{A}-{B}_cstate.log   →  python3 plot_individual.py cstate
set -u
R=${1:-100}       # reps for non-1GB combos
RG=${RG:-20}      # reps for combos involving 1GB (huge/slow -> fewer)
core=${CORE:-5}; b="timeout 20 ${BIN:-./bitflip3}"
declare -A NM=( [0]=4KB [1]=2MB [2]=1GB )
OUT="${OUT:-.}"; mkdir -p "$OUT"
# free 1GB hugepages: combos needing more than this are skipped up front (else bitflip3 SIGBUSes)
HAVE1G=$(cat /sys/kernel/mm/hugepages/hugepages-1048576kB/free_hugepages 2>/dev/null || echo 0)

# Check C-states (warning only) — if not disabled, run prep_env.sh first
if [[ "$(cat /sys/devices/system/cpu/cpu$core/cpuidle/state1/disable 2>/dev/null)" != "1" ]]; then
  echo "WARN: C-states not disabled — run 'sudo bash prep_env.sh' first, then retry"; exit 1; fi

RAW="$OUT/raw"; mkdir -p "$RAW"
echo "warmup..."; for i in $(seq 500); do $b $core 33 1 0 0 >/dev/null 2>&1; done
echo "freq: $(cat /sys/devices/system/cpu/cpu$core/cpufreq/scaling_cur_freq)"
echo "START cstate R=$R (9 combos, C-state OFF) $(date '+%T')"
for asz in 0 1 2; do for bsz in 0 1 2; do
  combo="${NM[$asz]}-${NM[$bsz]}"
  # combos involving 1GB use R=RG (fewer), the rest use R
  if [ "$asz" -eq 2 ] || [ "$bsz" -eq 2 ]; then rr=$RG; else rr=$R; fi
  log="$OUT/${combo}_cstate.log"
  # skip 1GB combos cleanly when not enough 1GB hugepages are reserved (avoids SIGBUS spam)
  need1g=$(( (asz==2) + (bsz==2) ))
  if [ "$need1g" -gt 0 ] && [ "${HAVE1G:-0}" -lt "$need1g" ]; then
    echo "# A=${NM[$asz]} B=${NM[$bsz]} SKIP: needs $need1g x 1GB hugepage, only $HAVE1G free (boot cmdline: hugepagesz=1G hugepages=4)" > "$log"
    echo "  skip $combo (no 1GB hugepage)"; continue
  fi
  echo "# A=${NM[$asz]} B=${NM[$bsz]} touch_4x SafeSide R=$rr Cstate=OFF" > "$log"
  echo "# bit min   (raw/ has samples)" >> "$log"
  for bit in $(seq 12 46); do
    if ! $b $core $bit 4 $asz $bsz >/dev/null 2>&1; then printf "%3d SKIP\n" "$bit" >> "$log"; continue; fi
    vals=$(for i in $(seq $rr); do $b $core $bit 4 $asz $bsz 2>/dev/null; done | sort -n)
    n=$(printf '%s\n' "$vals"|grep -c .); [ "$n" -eq 0 ] && { printf "%3d SKIP\n" "$bit" >> "$log"; continue; }
    printf '%s\n' "$vals" > "$RAW/${combo}_bit${bit}.txt"   # save sorted raw samples
    mn=$(printf '%s\n' "$vals"|head -1)
    printf "%3d %5s\n" "$bit" "$mn" >> "$log"
  done
  echo "  done $combo R=$R $(date '+%T')"
done; done
echo "ALL_DONE $(date '+%T')"
