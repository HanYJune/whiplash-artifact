# Build into the experiment directory.
CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -g

all: key_stroke_probe kbd_log tlb_probe

key_stroke_probe: src/key_stroke_probe.c
	$(CC) $(CFLAGS) -o $@ $<

kbd_log: src/kbd_log.c
	$(CC) $(CFLAGS) -o $@ $<

# TLB eviction-set baseline.
tlb_probe: src/tlb_probe.c
	$(CC) $(CFLAGS) -o $@ $<

# pgsize.ko is built on demand by lib/resolve_syms.sh (needs root to insmod).
pgsize:
	$(MAKE) -C src/pgsize

clean:
	rm -f key_stroke_probe kbd_log tlb_probe
	$(MAKE) -C src/pgsize clean

.PHONY: all clean pgsize
