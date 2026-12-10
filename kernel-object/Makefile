# kernel-object — msg_msg kernel-object full-address leak PoC
CC     = gcc
CFLAGS = -O2 -Wall
all: leak_fulladdr gt
leak_fulladdr: leak_fulladdr.c
	$(CC) $(CFLAGS) -o $@ $<
gt:            # GT scoring-oracle module (kernel build)
	$(MAKE) -C gt
clean:
	rm -f leak_fulladdr
	$(MAKE) -C gt clean
.PHONY: all gt clean
