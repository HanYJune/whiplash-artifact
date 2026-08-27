#!/usr/bin/env bash
# resolve_syms.sh -- ONE-TIME (per boot) privileged resolve of kernel symbols to
# (address, page-size), cached to out/resolved.tsv so the measurement scripts can
# run UNPRIVILEGED afterward.
#
# Root is needed ONLY here, for two reasons:
#   1. /proc/kallsyms hides addresses from non-root (CAP_SYSLOG) even at
#      kptr_restrict=0.
#   2. pgsize.ko (lookup_address) needs insmod to report the true page size
#      (2MB image globals vs 4KB), which varies per symbol.
# Addresses move every boot (KASLR), so the cache is tagged with boot_id and must
# be regenerated each boot; page size is boot-invariant but re-checked anyway.
#
# Usage: sudo ./lib/resolve_syms.sh [sym1 sym2 ...]
#   default list = the keystroke-path slots run_keystroke.sh probes. Pass symbols
#   on argv to resolve others.
#
# Only exact kallsyms names resolve. gcc gives function-local statics a .N
# discriminator (input_timer_state.4), and a base name can collide with a
# different translation unit's -- so a symbol not in the default list must be
# passed by the name /proc/kallsyms actually shows.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="out/resolved.tsv"
mkdir -p out

SYMS=("$@")
[ ${#SYMS[@]} -gt 0 ] || SYMS=(input_max_code kbd system_bh_highpri_wq keyboard_notifier_list)

[ "$(id -u)" -eq 0 ] || {
    echo "run as root (sudo) -- resolve needs kallsyms addrs + insmod pgsize" >&2
    exit 1
}
(cd src/pgsize && make -s) || {
    echo "ERROR: building pgsize.ko failed" >&2
    exit 1
}
rmmod pgsize 2>/dev/null || true

BOOT="$(cat /proc/sys/kernel/random/boot_id)"
resolve_one() {
    local sym="$1" addr lvlsz ins
    addr="$(awk -v s="$sym" '$3==s{print "0x"$1; exit}' /proc/kallsyms)"
    [ -n "${addr:-}" ] && ! [[ "$addr" =~ ^0x0+$ ]] || {
        echo "  WARN: '$sym' unresolved (need root + kptr_restrict=0)" >&2
        return 1
    }
    rmmod pgsize 2>/dev/null || true
    ins="$(insmod src/pgsize/pgsize.ko addr="$addr" 2>&1)" || {
        echo "  WARN: insmod '$sym': ${ins:-?}" >&2
        return 1
    }
    lvlsz="$(dmesg | grep -F "pgsize: $addr" | tail -1 | sed -n 's/.*size=\([0-9A-Za-z]*\).*/\1/p')"
    rmmod pgsize 2>/dev/null || true
    case "$lvlsz" in 2MB | 4KB) printf '%s\t%s\t%s\n' "$sym" "$addr" "$lvlsz" ;; *)
        echo "  WARN: '$sym' bad pagesize '${lvlsz:-?}'" >&2
        return 1
        ;;
    esac
}

{
    echo "# boot_id=$BOOT"
    echo "# generated $(date -u +%FT%TZ) by resolve_syms.sh -- columns: sym<TAB>addr<TAB>pagesize"
    for s in "${SYMS[@]}"; do resolve_one "$s" || true; done
} >"$OUT"

echo "wrote $OUT (boot_id=$BOOT):" >&2
grep -v '^#' "$OUT" | sed 's/^/  /' >&2
n="$(grep -cvE '^[[:space:]]*#' "$OUT" || true)"
[ "$n" -gt 0 ] || {
    echo "ERROR: nothing resolved" >&2
    exit 1
}
echo "resolved $n symbol(s). Measurement scripts (latency metric) now run unprivileged this boot." >&2
