#!/usr/bin/env bash
set -euo pipefail

RUNS=${1:-100}
OFFSET=${2:-0x8a00}
TRIALS=${3:-100}
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BIN=${HARNESS_BIN:-"$SCRIPT_DIR/harness"}

if ! [[ $RUNS =~ ^[1-9][0-9]*$ ]]; then
    echo "RUNS must be a positive integer" >&2
    exit 1
fi
if ! [[ $TRIALS =~ ^[1-9][0-9]*$ ]]; then
    echo "TRIALS must be a positive integer" >&2
    exit 1
fi
if [[ ! -x $BIN ]]; then
    echo "harness binary not found or not executable: $BIN" >&2
    exit 1
fi
if (( EUID != 0 )); then
    echo "run this script with sudo: sudo $0 [$RUNS] [$OFFSET] [$TRIALS]" >&2
    exit 1
fi

correct=0
ground_truth=""
elapsed_sum=0

for ((run = 1; run <= RUNS; run++)); do
    output=$("$BIN" "$OFFSET" "$TRIALS")
    elapsed=$(awk -F= '$1 == "elapsed_ms" {print $2}' <<<"$output")
    candidate_list=$(awk -F= '$1 == "candidate_list" {print $2}' <<<"$output")
    gt=$(awk -F= '$1 == "ground_truth" {print $2}' <<<"$output")

    if [[ -z $elapsed || -z $candidate_list || -z $gt ]]; then
        echo "invalid harness output on run $run:" >&2
        printf '%s\n' "$output" >&2
        exit 1
    fi
    elapsed_sum=$(awk -v total="$elapsed_sum" -v current="$elapsed" \
        'BEGIN { printf "%.6f", total + current }')
    if [[ -z $ground_truth ]]; then
        ground_truth=$gt
    elif [[ $ground_truth != "$gt" ]]; then
        echo "ground truth changed: $ground_truth vs $gt" >&2
        exit 1
    fi

    candidates=${candidate_list#[}
    candidates=${candidates%]}
    candidate_array=()
    if [[ -n $candidates ]]; then
        IFS=',' read -r -a candidate_array <<<"$candidates"
    fi

    if (( ${#candidate_array[@]} > 1 )); then
        result=FAIL
    elif (( ${#candidate_array[@]} == 1 )) && [[ ${candidate_array[0]} == "$gt" ]]; then
        ((correct += 1))
        result=OK
    else
        result=MISS
    fi
    echo "run=$run/$RUNS result=$result candidates=$candidate_list ground_truth=$gt"
done

accuracy=$(awk -v correct="$correct" -v total="$RUNS" \
    'BEGIN { printf "%.2f%%", 100.0 * correct / total }')
average_elapsed=$(awk -v total="$elapsed_sum" -v runs="$RUNS" \
    'BEGIN { printf "%.2f", total / runs }')
echo "correct=$correct/$RUNS"
echo "accuracy=$accuracy"
echo "average_elapsed_ms=$average_elapsed"
