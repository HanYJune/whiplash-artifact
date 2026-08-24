# kernel-object — msg_msg 커널 객체 완전주소 leak PoC
CC     = gcc
CFLAGS = -O2 -Wall
all: leak_fulladdr gt
leak_fulladdr: leak_fulladdr.c
	$(CC) $(CFLAGS) -o $@ $<
gt:            # GT 채점 오라클 모듈 (kernel build)
	$(MAKE) -C gt
clean:
	rm -f leak_fulladdr
	$(MAKE) -C gt clean
.PHONY: all gt clean
