#!/usr/bin/env bash
# Record RX timestamps on CLOCK_MONOTONIC and restore tracing settings on exit.
#
# MUST run as root.  Usage:  sudo ./lib/rx_ftrace_capture.sh IFACE DUR CPU OUT
set -euo pipefail
IFACE="${1:?iface}"; DUR="${2:?dur_s}"; CPU="${3:?probe_cpu}"; OUT="${4:?out}"
[ "$(id -u)" = 0 ] || { echo "ERROR: must be root" >&2; exit 1; }

T=/sys/kernel/tracing; [ -d "$T/events" ] || T=/sys/kernel/debug/tracing
EV="$T/events/net/netif_receive_skb"
[ -d "$EV" ] || { echo "ERROR: no net:netif_receive_skb tracepoint at $EV" >&2; exit 1; }

OLD_CLK="$(tr ' ' '\n' < "$T/trace_clock" | sed -n 's/^\[\(.*\)\]$/\1/p')"
OLD_MASK="$(cat "$T/tracing_cpumask")"
MASK=$(printf '%x' $((1 << CPU)))   # record only events on the probe CPU

cleanup() {
    echo 0 > "$EV/enable" 2>/dev/null || true
    echo 0 > "$T/tracing_on" 2>/dev/null || true
    : > "$EV/filter" 2>/dev/null || true
    echo "${OLD_CLK:-local}" > "$T/trace_clock" 2>/dev/null || true
    echo "$OLD_MASK" > "$T/tracing_cpumask" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo 0 > "$EV/enable"
echo nop > "$T/current_tracer" 2>/dev/null || true
echo mono > "$T/trace_clock"
echo "$MASK" > "$T/tracing_cpumask"
# in-kernel filter to this iface (best-effort: field is 'name' on this tracepoint)
if ! echo "name == \"$IFACE\"" > "$EV/filter" 2>/dev/null; then
    echo "[ftrace] WARN: dev filter rejected; relying on cpumask only" >&2
    : > "$EV/filter" || true
fi
echo > "$T/trace"           # clear
echo 1 > "$EV/enable"
echo 1 > "$T/tracing_on"

echo "[ftrace] iface=$IFACE cpu=$CPU (mask 0x$MASK) clock=mono dur=${DUR}s -> $OUT" >&2
# trace_pipe drains live; cap by duration. timeout SIGTERMs cat -> trap restores.
timeout "$DUR" cat "$T/trace_pipe" > "$OUT" || true
# Skip the final count for FIFO output.
if [ -p "$OUT" ]; then
    echo "[ftrace] capture ended (OUT is a pipe; event count skipped) -> $OUT" >&2
else
    n=$(grep -c netif_receive_skb "$OUT" 2>/dev/null || echo 0)
    echo "[ftrace] captured $n arrival events -> $OUT" >&2
fi
