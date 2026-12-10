# kaslr-break — KASLR-break harness
CC     = gcc
CFLAGS = -O2 -Wall
all: harness
harness: harness.c
	$(CC) $(CFLAGS) -o $@ $<
clean:
	rm -f harness
.PHONY: all clean
