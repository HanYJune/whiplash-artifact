# Builds both probes from src/ into the repo root, so the runner scripts'
# ./net_probe and ./tlb_probe paths need no adjustment.
CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -g
LDLIBS  ?= -lrt

all: net_probe tlb_probe

net_probe: src/net_probe.c
	$(CC) $(CFLAGS) -o $@ $< $(LDLIBS)

tlb_probe: src/tlb_probe.c
	$(CC) $(CFLAGS) -o $@ $< $(LDLIBS)

# pgsize.ko is built on demand by lib/resolve_syms.sh (needs root to insmod).
pgsize:
	$(MAKE) -C src/pgsize

clean:
	rm -f net_probe tlb_probe
	$(MAKE) -C src/pgsize clean

.PHONY: all clean pgsize
