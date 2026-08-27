#!/bin/bash
# run_bench_fulladdr.sh — run leak_fulladdr N times, parse the RESULT line, tally by stage.
# Usage: bash run_bench_fulladdr.sh [N=100] [core=5] [base_hex]
#
# Each run prints one line on stdout:
#   RESULT pagesize=<2M|4K|1G> stage=<0|1|2|3> leaked=0x.. gt=0x.. [MATCH|MISMATCH|DPM base=???]
# stage: 0=massage fail, 1=2MB locate(VA[31:21]) fail, 2=4KB locate(VA[20:12]) fail,
#        3=VA[31:12] leaked (MATCH=full addr correct with given base; else base/band pending).
set -u
N=${1:-100}; CORE=${2:-5}; BASE=${3:-}
CMD="./leak_fulladdr $CORE${BASE:+ $BASE}"
cd "$(cd "$(dirname "$0")" && pwd)" || exit 1
[[ -x ./leak_fulladdr ]] || { echo "build leak_fulladdr first"; exit 1; }

MASS=0 L2M=0 L4K=0 PARTIAL=0 FULL=0 ERR=0 TIME_SUM=0
LOG="benchfa_$(date +%Y%m%d_%H%M%S).log"
echo "# full RESULT lines saved to $LOG"
printf "%-4s %-10s %-6s %-6s %s\n" "run" "stage" "time" "pgsz" "detail"
echo "----------------------------------------------------------------"

for ((i=1; i<=N; i++)); do
    T0=$(date +%s.%N)
    R=$($CMD 2>/dev/null | grep -m1 '^RESULT')
    T1=$(date +%s.%N)
    ELAPSED=$(echo "$T1 - $T0" | bc); TIME_SUM=$(echo "$TIME_SUM + $ELAPSED" | bc)
    echo "$R" >> "$LOG"

    PZL=$(echo "$R" | grep -oP 'pagesize=\K\S+')
    ST=$(echo "$R" | grep -oP 'stage=\K[0-9]')
    case "$ST" in
        0) ((MASS++)); LBL="0 MASSAGE";  DETAIL="massage fail";;
        1) ((L2M++));  LBL="1 LOC2M";    DETAIL="2MB slot (VA[31:21]) wrong";;
        2) ((L4K++));  LBL="2 LOC4K";    DETAIL="sub-page (VA[20:12]) wrong";;
        3) if echo "$R" | grep -q MATCH; then
               ((FULL++)); LBL="3 FULL"; DETAIL="full addr correct (MATCH)";
           else
               ((PARTIAL++)); LBL="3 PARTIAL"; DETAIL="VA[31:12] leaked (base/band pending)";
           fi;;
        *) ((ERR++)); LBL="ERROR"; DETAIL="$R";;
    esac
    printf "%-4d %-10s %5.1fs pgsz=%-2s %s\n" "$i" "$LBL" "$ELAPSED" "$PZL" "$DETAIL"
done

echo "----------------------------------------------------------------" | tee -a "$LOG"
pct(){ [[ "$2" -gt 0 ]] && echo "scale=1; $1*100/$2" | bc || echo "n/a"; }
VA_OK=$((PARTIAL + FULL))
{
    printf "TOTAL=%d\n" "$N"
    printf "  stage0 MASSAGE    = %d (%s%%)\n" "$MASS" "$(pct $MASS $N)"
    printf "  stage1 LOC2M_FAIL = %d (%s%%)   [2MB slot VA[31:21]]\n" "$L2M" "$(pct $L2M $N)"
    printf "  stage2 LOC4K_FAIL = %d (%s%%)   [sub-page VA[20:12]]\n" "$L4K" "$(pct $L4K $N)"
    printf "  stage3 PARTIAL    = %d (%s%%)   [VA[31:12] leaked, upper bits pending]\n" "$PARTIAL" "$(pct $PARTIAL $N)"
    printf "  stage3 FULL       = %d (%s%%)   [full addr MATCH]\n" "$FULL" "$(pct $FULL $N)"
    [[ "$ERR" -gt 0 ]] && printf "  ERROR            = %d\n" "$ERR"
    echo   "  ------------------------------------------------------------"
    printf "  * VA[31:12] rate = %d/%d (%s%%)   [PARTIAL+FULL = way-pred leak accuracy]\n" "$VA_OK" "$N" "$(pct $VA_OK $N)"
    printf "  * FULL rate      = %d/%d (%s%%)   [needs correct DPM base]\n" "$FULL" "$N" "$(pct $FULL $N)"
    printf "  time: total=%.1fs avg=%ss/run\n" "$TIME_SUM" "$(echo "scale=2;$TIME_SUM/$N"|bc)"
} | tee -a "$LOG"
echo "Full log: $LOG"
