#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <sys/mman.h>
#include <unistd.h>
#include <sched.h>
#include <x86intrin.h>

/*
 * bitflip3 -- 3-size (4KB/2MB/1GB) cold fresh-process bit-flip sweep.
 * ONE sequence per process, NO iter loop / preload / baseline:
 *     A(1 touch) -> B×b_repeat -> measure A     (raw latency of last A)
 * A @ A_ADDR (size a_sz), B = A ^ (1<<REF_BIT) ^ (1<<bit) (size b_sz).
 * size code: 0=4KB 1=2MB 2=1GB.  Statistical rep = runner relaunches R times.
 * args: core bit b_repeat a_sz b_sz
 */
#define PAGE_4KB 4096UL
#define PAGE_2MB (2UL * 1024 * 1024)
#define PAGE_1GB (1024UL * 1024 * 1024)

/* 2^40, aligned for every supported page size. */
#define A_ADDRESS 0x10000000000UL
#define REFERENCE_BIT 45
#ifndef MAP_HUGE_2MB
#define MAP_HUGE_2MB (21<<26)
#endif
#ifndef MAP_HUGE_1GB
#define MAP_HUGE_1GB (30<<26)
#endif

enum page_size_code {
  PAGE_SIZE_4KB = 0,
  PAGE_SIZE_2MB = 1,
  PAGE_SIZE_1GB = 2,
};

struct experiment_config {
  int core;
  int varying_bit;
  int b_repetitions;
  size_t a_size;
  size_t b_size;
};

static void print_usage(const char *program) {
  fprintf(stderr,
          "Usage: %s core bit b_repeat a_sz b_sz  "
          "(sz 0=4KB 1=2MB 2=1GB)\n",
          program);
}

static size_t page_size_from_code(int code) {
  switch (code) {
    case PAGE_SIZE_4KB: return PAGE_4KB;
    case PAGE_SIZE_2MB: return PAGE_2MB;
    case PAGE_SIZE_1GB: return PAGE_1GB;
    /* Keep the original fallback for out-of-range size codes. */
    default: return PAGE_1GB;
  }
}

/* SafeSide pattern: mfence+lfence OUTSIDE the [start,end] window (drains prior
 * incl. store buffer); inside the window only lfence;load;lfence;rdtsc so the
 * store-buffer-drain cost is NOT charged to every measurement. */
static inline uint64_t timed_load(volatile void *address) {
  uint64_t start;
  uint64_t end;

  _mm_mfence();                            /* outside window */
  _mm_lfence();
  start = __rdtsc();                        /* start */
  _mm_lfence();                             /* start rdtsc done before load */
  (void)*(volatile uint64_t *)address;      /* measured load */
  _mm_lfence();                             /* load retired before end rdtsc */
  end = __rdtsc();                          /* end */
  return end - start;
}

/* Single serialized load: fence before AND after the movq. */
static inline __attribute__((always_inline)) void load_once(
    volatile void *address) {
  asm volatile(
      "mfence\n\t"
      "lfence\n\t"
      "movq (%[address]), %%rax\n\t"
      "mfence\n\t"
      "lfence\n\t"
      :
      : [address] "r"(address)
      : "rax", "memory", "cc");
}

/* Exactly 4 loads, fully UNROLLED (no jmp/dec loop), each movq surrounded by a
 * fence before and after. This removes all branch/loop-control confounds. */
static inline __attribute__((always_inline)) void load_4_times(
    volatile void *address) {
  asm volatile(
      "mfence\n\t lfence\n\t movq (%[address]), %%rax\n\t mfence\n\t lfence\n\t"
      "mfence\n\t lfence\n\t movq (%[address]), %%rax\n\t mfence\n\t lfence\n\t"
      "mfence\n\t lfence\n\t movq (%[address]), %%rax\n\t mfence\n\t lfence\n\t"
      "mfence\n\t lfence\n\t movq (%[address]), %%rax\n\t mfence\n\t lfence\n\t"
      :
      : [address] "r"(address)
      : "rax", "memory", "cc");
}

static void *map_page(uintptr_t base, size_t size) {
  int flags = MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED | MAP_POPULATE;

  if (size == PAGE_2MB)
    flags |= MAP_NORESERVE | MAP_HUGETLB | MAP_HUGE_2MB;
  else if (size == PAGE_1GB)
    flags |= MAP_NORESERVE | MAP_HUGETLB | MAP_HUGE_1GB;

  return mmap((void *)base, size, PROT_READ | PROT_WRITE, flags, -1, 0);
}

int main(int argc, char **argv) {
  struct experiment_config config;
  int a_page_size;
  int b_page_size;

  if (argc < 6) {
    print_usage(argv[0]);
    return 1;
  }

  config.core = atoi(argv[1]);
  config.varying_bit = atoi(argv[2]);
  config.b_repetitions = atoi(argv[3]);
  a_page_size = atoi(argv[4]);
  b_page_size = atoi(argv[5]);
  config.a_size = page_size_from_code(a_page_size);
  config.b_size = page_size_from_code(b_page_size);

  cpu_set_t cpu_set;
  CPU_ZERO(&cpu_set);
  CPU_SET(config.core, &cpu_set);
  sched_setaffinity(0, sizeof(cpu_set), &cpu_set);

  uintptr_t a_address = A_ADDRESS;
  uintptr_t a_base = a_address & ~(config.a_size - 1);

  // place a and b to different physical page
  uintptr_t b_address = a_address ^ (1UL << REFERENCE_BIT) ^
                        (1UL << config.varying_bit);
  if (b_address == 0 || (b_address >> 47)) {
    fprintf(stderr, "non-canonical\n");
    return 2;
  }

  uintptr_t b_base = b_address & ~(config.b_size - 1);
  if (b_base < a_base + config.a_size && a_base < b_base + config.b_size) {
    fprintf(stderr, "overlaps A\n");
    return 3;
  }
  if (map_page(a_base, config.a_size) == MAP_FAILED) {
    perror("map A");
    return 4;
  }
  if (map_page(b_base, config.b_size) == MAP_FAILED) {
    perror("map B");
    return 5;
  }

  volatile void *a = (volatile void *)a_address;
  volatile void *b = (volatile void *)b_address;

  /* A: one touch. B: b_repeat fenced loads (arbitrary N). */
  load_once(a);
  for (int i = 0; i < config.b_repetitions; i++) load_once(b);
  (void)load_4_times;   /* kept for reference */

  uint64_t latency = timed_load(a);
  printf("%llu\n", (unsigned long long)latency);
  return 0;
}
