# resolve_lib.sh -- sourced by the run_* measurement scripts. Reads the cache
# built by resolve_syms.sh (out/resolved.tsv) so measurements need NO root.
# Verifies the cache matches the current boot, since KASLR moves addresses.
#
#   source lib/resolve_lib.sh
#   read -r ADDR SIZE <<<"$(sym_lookup net_hotdata)" || exit 1
RESOLVED="${RESOLVED:-out/resolved.tsv}"

_resolve_cache_ok() {
    [ -f "$RESOLVED" ] || { echo "ERROR: $RESOLVED missing -- run once per boot: sudo ./lib/resolve_syms.sh" >&2; return 1; }
    local cb cur
    cb="$(awk -F= '/^# boot_id=/{print $2; exit}' "$RESOLVED")"
    cur="$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || echo '?')"
    [ "$cb" = "$cur" ] || { echo "ERROR: $RESOLVED is STALE (cached boot_id $cb != current $cur)." >&2
                            echo "       KASLR moved the addresses -- re-run: sudo ./lib/resolve_syms.sh" >&2; return 1; }
}

# sym_lookup SYM -> echoes "addr size"; nonzero return + message if missing/stale
sym_lookup() {
    _resolve_cache_ok || return 1
    local sym="$1" line
    line="$(awk -F'\t' -v s="$sym" '$1==s{print $2" "$3; exit}' "$RESOLVED")"
    [ -n "$line" ] || { echo "ERROR: '$sym' not in $RESOLVED -- add it: sudo ./lib/resolve_syms.sh $sym ..." >&2; return 1; }
    echo "$line"
}
