#!/usr/bin/env bash
# run_sweep_cstate.sh — C-state OFF 상태에서 9개 조합 전부 "동일 iteration"으로 재측정.
#   (원본 run_sweep_rep1.sh는 1GB 조합만 R=10으로 깎여 노이즈 컸음 → 여기선 전부 동일 R)
#   실행:  ./run_sweep_cstate.sh [R=1000]
#   출력:  ./{A}-{B}_cstate.log   →  python3 plot_individual.py cstate
set -u
R=${1:-100}       # reps for non-1GB combos
RG=${RG:-20}      # reps for combos involving 1GB (huge/slow -> fewer)
core=${CORE:-5}; b="timeout 20 ${BIN:-./bitflip3}"
declare -A NM=( [0]=4KB [1]=2MB [2]=1GB )
OUT="${OUT:-.}"; mkdir -p "$OUT"

# C-state 확인 (경고만) — 안 꺼졌으면 prep_env.sh 먼저
if [[ "$(cat /sys/devices/system/cpu/cpu$core/cpuidle/state1/disable 2>/dev/null)" != "1" ]]; then
  echo "⚠ C-state 안 꺼짐 — 먼저 'sudo bash prep_env.sh' 실행 후 다시"; exit 1; fi

THRESH=${THRESH:-100}   # 이 값 이상 샘플은 outlier로 제거 후 평균 (단 SPIKE bit는 제외)
SPIKE="44 45 46"        # L1$ cache-fold: 실제 신호가 100+ → outlier 제거 안 함
RAW="$OUT/raw"; mkdir -p "$RAW"
echo "warmup..."; for i in $(seq 500); do $b $core 33 1 0 0 >/dev/null 2>&1; done
echo "freq: $(cat /sys/devices/system/cpu/cpu$core/cpufreq/scaling_cur_freq)"
echo "START cstate R=$R (9 combos, C-state OFF, drop>=${THRESH} except bit ${SPIKE}) $(date '+%T')"
for asz in 0 1 2; do for bsz in 0 1 2; do
  combo="${NM[$asz]}-${NM[$bsz]}"
  # 1GB 포함 조합은 R=RG(적게), 나머지는 R
  if [ "$asz" -eq 2 ] || [ "$bsz" -eq 2 ]; then rr=$RG; else rr=$R; fi
  log="$OUT/${combo}_cstate.log"
  echo "# A=${NM[$asz]} B=${NM[$bsz]} touch_4x SafeSide R=$rr Cstate=OFF drop>=${THRESH}(except bit ${SPIKE})" > "$log"
  echo "# bit min median mean n   (mean = avg of samples <${THRESH}; bit44/45/46 keep all; raw/ has samples)" >> "$log"
  for bit in $(seq 12 46); do
    if ! $b $core $bit 4 $asz $bsz >/dev/null 2>&1; then printf "%3d SKIP\n" "$bit" >> "$log"; continue; fi
    vals=$(for i in $(seq $rr); do $b $core $bit 4 $asz $bsz 2>/dev/null; done | sort -n)
    n=$(printf '%s\n' "$vals"|grep -c .); [ "$n" -eq 0 ] && { printf "%3d SKIP\n" "$bit" >> "$log"; continue; }
    printf '%s\n' "$vals" > "$RAW/${combo}_bit${bit}.txt"   # sorted raw 저장
    keepall=0; for s in $SPIKE; do [ "$bit" = "$s" ] && keepall=1; done
    mn=$(printf '%s\n' "$vals"|head -1)
    md=$(printf '%s\n' "$vals"|sed -n "$(((n+1)/2))p")
    me=$(printf '%s\n' "$vals"|awk -v th=$THRESH -v ka=$keepall '{if(ka||$1<th){s+=$1;c++}}END{printf "%.1f",(c?s/c:0)}')
    printf "%3d %5s %6s %6s %4d\n" "$bit" "$mn" "$md" "$me" "$n" >> "$log"
  done
  echo "  done $combo R=$R $(date '+%T')"
done; done
echo "ALL_DONE $(date '+%T')"
