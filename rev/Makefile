# rev — TLB way-predictor reverse-engineering (bit-flip sweep)
CC     = gcc
CFLAGS = -O2 -Wall
all: bitflip3
bitflip3: bitflip3.c
	$(CC) $(CFLAGS) -o $@ $<
clean:
	rm -f bitflip3
.PHONY: all clean
