#!/usr/bin/env bash
# rx_ftrace_capture.sh -- high-resolution per-packet RX arrival ground truth via
# kernel ftrace, in the SAME CLOCK_MONOTONIC domain net_probe stamps with (so no
# clock reconciliation: ftrace trace_clock=mono == clock_gettime(CLOCK_MONOTONIC)).
#
# Records net:netif_receive_skb (one event per skb handed to the stack) restricted
# to the probe CPU via tracing_cpumask -- i.e. exactly the packets whose RX softirq
# runs on, and evicts the TLB of, the probe core. ~1us timestamp precision, far
# finer than the 50us probe round. Saves & restores trace_clock / cpumask / enable
# on exit so the system is left untouched.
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
# OUT may be a FIFO (caller pipes to gzip): re-reading it for a count would block
# forever (writer is gone), so only count when OUT is a regular file.
if [ -p "$OUT" ]; then
    echo "[ftrace] capture ended (OUT is a pipe; event count skipped) -> $OUT" >&2
else
    n=$(grep -c netif_receive_skb "$OUT" 2>/dev/null || echo 0)
    echo "[ftrace] captured $n arrival events -> $OUT" >&2
fi
