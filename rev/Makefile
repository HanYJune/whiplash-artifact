# rev — TLB way-predictor reverse-engineering (bit-flip sweep)
CC     = gcc
CFLAGS = -O2 -Wall

SRCS = $(wildcard *.c)
BINS = $(SRCS:.c=)

all: $(BINS)

%: %.c
	$(CC) $(CFLAGS) -o $@ $<

clean:
	rm -f $(BINS)

.PHONY: all clean
