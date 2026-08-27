# Builds both binaries from src/ into the repo root, so run_keystroke.sh's
# ./key_stroke_probe and ./kbd_log paths need no adjustment.
CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -g

all: key_stroke_probe kbd_log tlb_probe

key_stroke_probe: src/key_stroke_probe.c
	$(CC) $(CFLAGS) -o $@ $<

kbd_log: src/kbd_log.c
	$(CC) $(CFLAGS) -o $@ $<

# TLBleed-style 2MB eviction-set baseline. Same flags, so the comparison is not
# a compiler artefact.
tlb_probe: src/tlb_probe.c
	$(CC) $(CFLAGS) -o $@ $<

# pgsize.ko is built on demand by lib/resolve_syms.sh (needs root to insmod).
pgsize:
	$(MAKE) -C src/pgsize

clean:
	rm -f key_stroke_probe kbd_log tlb_probe
	$(MAKE) -C src/pgsize clean

.PHONY: all clean pgsize
