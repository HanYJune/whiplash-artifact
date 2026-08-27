#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <time.h>
#include <sys/mman.h>
#include <sched.h>
#include <unistd.h>
#include <errno.h>
#include <x86intrin.h>

#define PAGE_4KB        4096UL
#define PAGE_2MB        (2UL * 1024 * 1024)

#ifndef MAP_HUGE_SHIFT
#define MAP_HUGE_SHIFT  26
#endif
#ifndef MAP_HUGE_2MB
#define MAP_HUGE_2MB    (21 << MAP_HUGE_SHIFT)
#endif

#define MASK_31_21      0xFFE00000UL
#define MASK_31_12      0xFFFFF000UL

/*
 * Multi-slot prime+probe targeting several kernel pages on the keyboard
 * interrupt path simultaneously. Latency is stored RAW, per slot per round:
 * this program does not decide what a detection is. The detector lives in
 * python/plot_keydrown.py -- a per-slot band relative to that slot's own p10,
 * with a vote across slots -- so a capture can be re-scored offline with any
 * band or vote. The argv threshold only fills the count_above column.
 *
 * For each slot we use the OPPOSITE userspace page size from the kernel target:
 *   kernel 2MB page   ->   user probe with 4KB page  (cross-size alias via L2 STLB)
 *   kernel 4KB page   ->   user probe with 2MB page  (cross-size alias via L2 STLB)
 *
 * Per round, per slot:
 *   prime x N_REPS  ->   wait (gap_ms)   ->   probe x N_REPS (single fence bracket,
 *                                                            sum cyc reported)
 *
 * targets file format (one slot per line; '#' for comment, blanks skipped):
 *      ADDR  PAGE_SIZE  NAME  [MATCH_BITS]  [THRESHOLD]
 * PAGE_SIZE is the KERNEL side; the probe maps the opposite. Trailing fields
 * default to 21 (broad VA[31:21]) and 0 (inherit argv), which is what
 * run_keystroke.sh emits:
 *      0xffffffff99812f60  2MB  input_max_code   21  0
 *      0xffffffff9a80b768  2MB  kbd              21  0
 * Generate it with lib/resolve_syms.sh (kallsyms + pgsize.ko -> out/resolved.tsv).
 */
#define N_REPS          1                  /* prime x1 / probe x1 per slot — single load probe */
#define MAX_SLOTS       32
#define MAX_NAME        48

#define DURATION_SEC    2.0
#define WARMUP_ROUNDS   200
#define MAX_EVENTS      (1 << 23)          /* one event per prime+probe round  */
#define HIST_MAX        2048               /* per-slot stats histogram cap (cyc) */

/* Keyboard hardirq to steer onto the probe core. Default -1 = "do not touch an
 * IRQ here": lib/pin_kbd_core.sh already did it, discovering the IRQ from
 * /proc/bus/input/devices instead of hardcoding a number that differs per host. */
#define DEFAULT_KBD_IRQ (-1)
#define DEFAULT_GAP_MS  0.05               /* fractional ms; 0.05 -> ~20 kHz    */
#define DEFAULT_THRESH  120                /* count_above cutoff (cyc), not the
                                              detector -- see the header       */
#define DEFAULT_TARGETS "out/targets_kbd.txt"

struct slot {
    uintptr_t target_va;
    uintptr_t target_page_sz;          /* 4KB or 2MB on the kernel side       */
    uintptr_t probe_va;
    uintptr_t probe_page_sz;           /* OPPOSITE of target_page_sz          */
    int       match_bits;              /* 21 = VA[31:21]-only (mismatched lo,
                                          fires on any access in the 2MB);
                                          12 = VA[31:12] matched (fires on
                                          exact 4KB access only)            */
    uint32_t  threshold;               /* per-slot threshold (cyc); 0 = use
                                          global threshold from argv         */
    void     *probe_ptr;
    char      name[MAX_NAME];
};

struct event {
    uint64_t tsc;
    uint32_t lat[MAX_SLOTS];           /* sum of N_REPS timed loads per slot  */
    uint8_t  count_above;              /* slots whose lat >= threshold        */
};

static struct slot g_slots[MAX_SLOTS];
static int         g_n_slots = 0;

static inline void busy_wait_cycles(uint64_t cyc)
{
    uint64_t end = __rdtsc() + cyc;
    while (__rdtsc() < end) _mm_pause();
}

/* Coarse TSC-Hz calibration via a 100ms mono_now window. */
static uint64_t calibrate_tsc_hz(void)
{
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    uint64_t t0 = __rdtsc();
    struct timespec wait = { .tv_sec = 0, .tv_nsec = 100 * 1000 * 1000 };
    nanosleep(&wait, NULL);
    uint64_t t1 = __rdtsc();
    clock_gettime(CLOCK_MONOTONIC, &b);
    double sec = (b.tv_sec - a.tv_sec) + (b.tv_nsec - a.tv_nsec) * 1e-9;
    return (uint64_t)((double)(t1 - t0) / sec);
}

/* Single fence bracket, N back-to-back loads to the SAME address.  Returns the
 * total cycle count -- a miss on the first load adds the page-walk penalty to
 * the sum; the subsequent N-1 loads see hits (entry reloaded). */
static inline __attribute__((always_inline))
uint32_t timed_load_n_same(volatile void *p, int n)
{
    uint64_t t0, t1;
    _mm_mfence(); _mm_lfence();
    t0 = __rdtsc();
    _mm_lfence();
    for (int i = 0; i < n; i++)
        *(volatile uint64_t *)p;
    _mm_mfence(); _mm_lfence();
    t1 = __rdtsc();
    _mm_lfence();
    uint64_t d = t1 - t0;
    return d > UINT32_MAX ? UINT32_MAX : (uint32_t)d;
}

static void pin_to_core(int core)
{
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(core, &set);
    if (sched_setaffinity(0, sizeof(set), &set))
        perror("sched_setaffinity");
}

static int read_irq_affinity(int irq, char *buf, size_t buflen)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/irq/%d/smp_affinity_list", irq);
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    if (!fgets(buf, buflen, f)) { fclose(f); return -1; }
    fclose(f);
    size_t n = strlen(buf);
    while (n && (buf[n-1] == '\n' || buf[n-1] == ' ')) buf[--n] = '\0';
    return 0;
}

static int write_irq_affinity(int irq, const char *list)
{
    char path[64];
    snprintf(path, sizeof path, "/proc/irq/%d/smp_affinity_list", irq);
    FILE *f = fopen(path, "w");
    if (!f) return -1;
    int rc = fprintf(f, "%s\n", list);
    fclose(f);
    return (rc < 0) ? -1 : 0;
}

static int  g_kbd_irq           = -1;
static char g_kbd_orig_aff[64]  = {0};

static void restore_irq_affinity(void)
{
    if (g_kbd_irq < 0 || g_kbd_orig_aff[0] == '\0') return;
    if (write_irq_affinity(g_kbd_irq, g_kbd_orig_aff) == 0)
        fprintf(stderr, "[irq]      restored IRQ %d affinity_list -> %s\n",
                g_kbd_irq, g_kbd_orig_aff);
    else
        fprintf(stderr, "[irq]      WARN: failed to restore IRQ %d affinity_list (%s)\n",
                g_kbd_irq, strerror(errno));
}

static void pin_irq_to_core(int irq, int core)
{
    if (irq < 0) return;
    if (read_irq_affinity(irq, g_kbd_orig_aff, sizeof g_kbd_orig_aff) != 0) {
        fprintf(stderr, "[irq]      WARN: cannot read /proc/irq/%d/smp_affinity_list (%s)\n",
                irq, strerror(errno));
        g_kbd_orig_aff[0] = '\0';
        return;
    }
    char target[16];
    snprintf(target, sizeof target, "%d", core);
    if (write_irq_affinity(irq, target) != 0) {
        fprintf(stderr, "[irq]      WARN: cannot write /proc/irq/%d/smp_affinity_list "
                        "(%s) -- run as root, IRQ may also be managed/non-steerable\n",
                irq, strerror(errno));
        g_kbd_orig_aff[0] = '\0';
        return;
    }
    g_kbd_irq = irq;
    atexit(restore_irq_affinity);

    char eff[64] = {0};
    char path[64];
    snprintf(path, sizeof path, "/proc/irq/%d/effective_affinity_list", irq);
    FILE *f = fopen(path, "r");
    if (f) { if (fgets(eff, sizeof eff, f)) {
        size_t n = strlen(eff); while (n && (eff[n-1]=='\n'||eff[n-1]==' ')) eff[--n] = '\0';
    } fclose(f); }

    fprintf(stderr, "[irq]      IRQ %d  affinity_list: %s -> %d  (effective: %s)\n",
            irq, g_kbd_orig_aff, core, eff[0] ? eff : "?");
}

static double mono_now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

/* Parse "4KB" / "2MB" (case-insensitive).  Returns 0 on failure. */
static uintptr_t parse_page_size(const char *s)
{
    if (!s) return 0;
    if (!strcasecmp(s, "4KB") || !strcasecmp(s, "4K"))    return PAGE_4KB;
    if (!strcasecmp(s, "2MB") || !strcasecmp(s, "2M"))    return PAGE_2MB;
    return 0;
}

/* Load targets from a text file.  Returns the number of slots populated. */
static int load_targets(const char *path)
{
    FILE *f = fopen(path, "r");
    if (!f) return -1;

    char line[256];
    int  n = 0;
    while (fgets(line, sizeof line, f) && n < MAX_SLOTS) {
        char *s = line;
        while (*s == ' ' || *s == '\t') s++;
        if (*s == '#' || *s == '\n' || *s == '\0') continue;

        uintptr_t va    = 0;
        char      sz[8] = "2MB";
        char      nm[MAX_NAME] = "";
        int       mb    = 21;                 /* default = broad VA[31:21] mode */
        int       thr   = 0;                  /* 0 = inherit global threshold   */
        int got = sscanf(s, "%lx %7s %47s %d %d", &va, sz, nm, &mb, &thr);
        if (got < 1 || va == 0) continue;
        if (mb != 12 && mb != 21) {
            fprintf(stderr, "[targets]  WARN: bad match_bits %d at line, must be 12 or 21; using 21\n", mb);
            mb = 21;
        }
        if (thr < 0) thr = 0;

        uintptr_t kpz = parse_page_size(sz);
        if (kpz == 0) {
            fprintf(stderr, "[targets]  WARN: bad page size '%s' at line, skipping\n", sz);
            continue;
        }
        g_slots[n].target_va      = va;
        g_slots[n].target_page_sz = kpz;
        g_slots[n].probe_page_sz  = (kpz == PAGE_4KB) ? PAGE_2MB : PAGE_4KB;
        g_slots[n].match_bits     = mb;
        g_slots[n].threshold      = (uint32_t)thr;
        snprintf(g_slots[n].name, sizeof(g_slots[n].name), "%s",
                 nm[0] ? nm : "?");
        n++;
    }
    fclose(f);
    return n;
}

/* Assign a probe VA per slot and mmap each one. */
static int init_probes(void)
{
    for (int i = 0; i < g_n_slots; i++) {
        struct slot *s = &g_slots[i];

        /* Probe VA: lives in a distinct userspace region per slot
         * (different VA[47:32]) so slots never collide with each other.
         * L0 dTLB indexes at 4KB granularity by (VA[31:21], VA[20:12]).
         *
         * Per-slot mask (match_bits):
         *   21  -> VA[31:21] only.  Probe lands at VA[20:12]=0; almost always
         *          mismatched against kernel access lo bits.  In single-A
         *          form (one primed probe per 2MB), mismatched still fires
         *          with ~+10 cyc, so this captures *any* kernel access in
         *          the 2MB region (broad detector).  Use for symbols whose
         *          exact 4KB you don't trust (kallsyms addr vs. actual touch).
         *
         *   12  -> VA[31:12] matched.  Probe shares exact 4KB with target.
         *          Fires only when the kernel accesses *that* 4KB. Finer than
         *          the 2MB-granular apparatus this artifact ships, and only
         *          usable for a target whose exact 4KB page is known to be the
         *          one touched.
         *
         * 2MB user probes (kernel 4KB targets) always use VA[31:21] because
         * the user page itself spans all VA[20:12]. */
        uintptr_t probe_mask;
        if (s->probe_page_sz == PAGE_2MB) {
            probe_mask = MASK_31_21;
        } else {
            probe_mask = (s->match_bits == 12) ? MASK_31_12 : MASK_31_21;
        }
        /* Region comes from the TARGET page, not the slot index.  With an
         * index-derived region, adding / removing / reordering a slot moves the
         * probe VA of every slot after it, and a slot's behaviour depends on its
         * probe VA -- so any per-slot screening (e.g. keystroke-vs-timer-tick
         * response) silently stops applying.  Keying on the target instead means
         * a symbol always gets the same probe VA for a given match_bits. */
        uintptr_t region = 0x6UL + ((s->target_va >> 12) & 0x3FUL);
        s->probe_va = (region << 32) | (s->target_va & probe_mask);

        /* The index-derived scheme could never collide; this one can.  probe_va's
         * low bits are (target_va & probe_mask) and every kernel-image symbol
         * shares VA[63:32], so two slots collide exactly when they resolve to the
         * same masked target page.  Such slots would share one predictor entry
         * and carry the same signal anyway, and because the mapping below uses
         * MAP_FIXED the second mmap would silently replace the first rather than
         * fail -- two slots probing one page while the banner shows two.  Refuse. */
        for (int j = 0; j < i; j++) {
            if (g_slots[j].probe_va == s->probe_va) {
                fprintf(stderr,
                        "[probe]    slot %d (%s) and slot %d (%s) both map to probe VA "
                        "0x%012lx\n"
                        "           (masked target page 0x%08lx, match_bits=%d).\n"
                        "           Keep one symbol per page in the targets file.\n",
                        i, s->name, j, g_slots[j].name, s->probe_va,
                        (unsigned long)(s->target_va & probe_mask), s->match_bits);
                return -1;
            }
        }

        int flags = MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED | MAP_NORESERVE;
        if (s->probe_page_sz == PAGE_2MB)
            flags |= MAP_HUGETLB | MAP_HUGE_2MB;

        s->probe_ptr = mmap((void *)s->probe_va, s->probe_page_sz,
                            PROT_READ | PROT_WRITE, flags, -1, 0);
        if (s->probe_ptr == MAP_FAILED) {
            fprintf(stderr, "[probe]    slot %d (%s) mmap %s @ 0x%012lx FAILED: %s\n",
                    i, s->name,
                    s->probe_page_sz == PAGE_2MB ? "2MB hugepage" : "4KB",
                    s->probe_va, strerror(errno));
            if (s->probe_page_sz == PAGE_2MB)
                fprintf(stderr, "           hint: sudo sysctl -w vm.nr_hugepages=128\n");
            return -1;
        }
        if (s->probe_page_sz == PAGE_4KB) {
            if (madvise(s->probe_ptr, PAGE_4KB, MADV_NOHUGEPAGE))
                perror("madvise(MADV_NOHUGEPAGE)");
        }
        *(volatile uint8_t *)s->probe_ptr = 0;     /* fault in */

        fprintf(stderr, "[probe]    slot %d  %-18s  kernel %s @ 0x%012lx  ->  "
                        "user %s @ 0x%012lx  match=VA[31:%d]\n",
                i, s->name,
                s->target_page_sz == PAGE_2MB ? "2MB" : "4KB", s->target_va,
                s->probe_page_sz  == PAGE_2MB ? "2MB" : "4KB", s->probe_va,
                (s->probe_page_sz == PAGE_4KB) ? s->match_bits : 21);
    }
    return 0;
}

int main(int argc, char *argv[])
{
    int         core        = (argc >= 2) ? atoi(argv[1]) : 0;
    uint32_t    threshold   = (argc >= 3) ? (uint32_t)atoi(argv[2]) : DEFAULT_THRESH;
    int         kbd_irq     = (argc >= 4) ? atoi(argv[3]) : DEFAULT_KBD_IRQ;
    double      gap_ms      = (argc >= 5) ? atof(argv[4]) : DEFAULT_GAP_MS;
    const char *targets     = (argc >= 6) ? argv[5] : DEFAULT_TARGETS;
    double      duration_s  = (argc >= 7) ? atof(argv[6]) : DURATION_SEC;

    pin_to_core(core);
    pin_irq_to_core(kbd_irq, core);

    g_n_slots = load_targets(targets);
    if (g_n_slots < 0) {
        /* No silent fallback: probing a bogus hardcoded VA could fabricate a
         * "signal". Refuse to run instead. */
        fprintf(stderr, "[targets]  ERROR: cannot open %s (%s)\n"
                "           needs an explicit targets file (run "
                "sudo ./lib/resolve_syms.sh). Refusing to run on a fallback "
                "address.\n", targets, strerror(errno));
        return 1;
    } else if (g_n_slots == 0) {
        fprintf(stderr, "[targets]  %s has no slots -- aborting\n", targets);
        return 1;
    }
    fprintf(stderr, "[targets]  %d slots loaded from %s\n", g_n_slots, targets);

    if (init_probes() != 0)
        return 1;

    struct event *events = mmap(NULL, MAX_EVENTS * sizeof(*events),
                                PROT_READ | PROT_WRITE,
                                MAP_PRIVATE | MAP_ANONYMOUS | MAP_POPULATE,
                                -1, 0);
    if (events == MAP_FAILED) { perror("mmap events"); return 1; }
    if (mlock(events, MAX_EVENTS * sizeof(*events)))
        perror("mlock events (continuing)");

    static char stdout_buf[4 * 1024 * 1024];
    setvbuf(stdout, stdout_buf, _IOFBF, sizeof stdout_buf);

    fprintf(stderr, "[core]     pinned to core %d\n", core);
    fprintf(stderr, "[duration] %g s, prime/probe reps = %d, gap = %g ms "
                    "(~%.0f rounds expected), per-slot threshold = %u cyc\n",
            duration_s, N_REPS, gap_ms,
            gap_ms > 0 ? duration_s * 1000.0 / gap_ms : 0.0, threshold);
    fflush(stderr);

    uint64_t tsc_hz  = calibrate_tsc_hz();
    uint64_t gap_cyc = (uint64_t)(gap_ms / 1000.0 * (double)tsc_hz);
    fprintf(stderr, "[calib]    TSC = %.3f GHz   gap = %lu cyc\n",
            tsc_hz / 1e9, gap_cyc);

    /* warmup: a few rounds of prime+probe to settle TLB/cache state */
    for (int r = 0; r < WARMUP_ROUNDS; r++) {
        for (int i = 0; i < g_n_slots; i++)
            for (int k = 0; k < N_REPS; k++)
                *(volatile uint64_t *)g_slots[i].probe_ptr;
        for (int i = 0; i < g_n_slots; i++)
            (void)timed_load_n_same(g_slots[i].probe_ptr, N_REPS);
    }

    fprintf(stderr, ">>> START typing now (measuring %g s)\n", duration_s);
    fflush(stderr);

    /* Inline per-slot accumulators. */
    uint64_t n_rounds = 0, n_events = 0, n_dropped = 0, n_consensus = 0;
    uint64_t s_sum[MAX_SLOTS]    = {0};
    uint32_t s_min[MAX_SLOTS], s_max[MAX_SLOTS];
    uint64_t s_above[MAX_SLOTS]  = {0};
    uint64_t hist_count_above[MAX_SLOTS + 1] = {0};
    for (int i = 0; i < g_n_slots; i++) { s_min[i] = UINT32_MAX; s_max[i] = 0; }

    double   mono_start = mono_now();
    uint64_t tsc_start  = __rdtsc();
    double   t_end      = mono_start + duration_s;

    for (;;) {
        if (mono_now() >= t_end) break;

        /* PRIME: each slot, N_REPS loads */
        for (int i = 0; i < g_n_slots; i++)
            for (int k = 0; k < N_REPS; k++)
                *(volatile uint64_t *)g_slots[i].probe_ptr;
        _mm_mfence(); _mm_lfence();

        uint64_t prime_tsc = __rdtsc();
        busy_wait_cycles(gap_cyc);

        /* PROBE: each slot, N_REPS loads inside a single fence bracket.
         * count_above uses per-slot threshold if set in targets.txt, else
         * falls back to the global threshold from argv. Raw lat is stored
         * unfiltered so the CSV can be re-analyzed offline with any threshold. */
        uint32_t lat[MAX_SLOTS];
        uint8_t  count_above = 0;
        for (int i = 0; i < g_n_slots; i++) {
            lat[i] = timed_load_n_same(g_slots[i].probe_ptr, N_REPS);
            s_sum[i] += lat[i];
            if (lat[i] < s_min[i]) s_min[i] = lat[i];
            if (lat[i] > s_max[i]) s_max[i] = lat[i];
            uint32_t thr_i = g_slots[i].threshold ? g_slots[i].threshold : threshold;
            if (lat[i] >= thr_i) { s_above[i]++; count_above++; }
        }
        n_rounds++;
        hist_count_above[count_above]++;
        if (count_above == g_n_slots) n_consensus++;

        if (n_events < MAX_EVENTS) {
            events[n_events].tsc = prime_tsc;
            for (int i = 0; i < g_n_slots; i++)
                events[n_events].lat[i] = lat[i];
            events[n_events].count_above = count_above;
            n_events++;
        } else {
            n_dropped++;
        }
    }

    uint64_t tsc_end  = __rdtsc();
    double   mono_end = mono_now();
    double   elapsed  = mono_end - mono_start;

    fprintf(stderr, "<<< STOP  (elapsed %.3fs, %lu rounds, %lu events, %lu over-buf)\n",
            elapsed, n_rounds, n_events, n_dropped);
    fprintf(stderr, "[done]      rate=%.1f rounds/s\n",
            elapsed > 0 ? n_rounds / elapsed : 0.0);

    fprintf(stderr, "[per-slot stats]\n");
    fprintf(stderr, "    %2s  %-18s  %5s  %5s  %7s  %7s  %7s  %s\n",
            "id", "name", "min", "max", "mean", "thr", "above", "above%");
    for (int i = 0; i < g_n_slots; i++) {
        double mean = n_rounds ? (double)s_sum[i] / n_rounds : 0.0;
        double frac = n_rounds ? 100.0 * (double)s_above[i] / n_rounds : 0.0;
        uint32_t thr_i = g_slots[i].threshold ? g_slots[i].threshold : threshold;
        fprintf(stderr, "    %2d  %-18s  %5u  %5u  %7.1f  %7u  %7lu  %.2f%%\n",
                i, g_slots[i].name, s_min[i], s_max[i], mean, thr_i, s_above[i], frac);
    }
    fprintf(stderr, "[consensus] rounds where ALL %d slots above per-slot threshold: %lu  (%.4f%%)\n",
            g_n_slots, n_consensus,
            n_rounds ? 100.0 * n_consensus / n_rounds : 0.0);
    fprintf(stderr, "[count_above histogram]\n");
    for (int k = 0; k <= g_n_slots; k++)
        fprintf(stderr, "    %d: %lu\n", k, hist_count_above[k]);

    double tsc_to_sec = (tsc_end > tsc_start)
                        ? elapsed / (double)(tsc_end - tsc_start)
                        : 0.0;

    /* ---- event dump on stdout: wide CSV ---- */
    printf("# mono_start_abs=%.9f\n", mono_start);
    printf("# n_slots=%d  threshold=%u  gap_ms=%g  reps=%d\n",
           g_n_slots, threshold, gap_ms, N_REPS);
    printf("# slots:");
    for (int i = 0; i < g_n_slots; i++) printf(" %s", g_slots[i].name);
    printf("\n");
    printf("t");
    for (int i = 0; i < g_n_slots; i++) printf(",lat_%d", i);
    printf(",count_above\n");

    for (uint64_t e = 0; e < n_events; e++) {
        double t = (double)(events[e].tsc - tsc_start) * tsc_to_sec;
        printf("%.9f", t);
        for (int i = 0; i < g_n_slots; i++) printf(",%u", events[e].lat[i]);
        printf(",%u\n", events[e].count_above);
    }
    fflush(stdout);
    fprintf(stderr, "[dump]     wrote %lu events  (tsc->sec scale = %.3e)\n",
            n_events, tsc_to_sec);
    fflush(stderr);

    for (int i = 0; i < g_n_slots; i++)
        munmap(g_slots[i].probe_ptr, g_slots[i].probe_page_sz);
    munmap(events, MAX_EVENTS * sizeof(*events));
    (void)HIST_MAX;
    return 0;
}
