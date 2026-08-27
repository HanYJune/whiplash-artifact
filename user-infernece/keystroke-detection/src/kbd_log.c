/*
 * kbd_log -- log keyboard events from /dev/input/eventX with CLOCK_MONOTONIC
 * timestamps so they align with the probe CSV (both stamp CLOCK_MONOTONIC;
 * the probe records its origin as mono_start_abs in the CSV header).
 *
 * Output (CSV on stdout):
 *     mono_t,keycode,value
 *     <sec>,<keycode>,<0=release|1=press|2=autorepeat>
 *
 * Usage:
 *     # find your keyboard:
 *     grep -E 'Name|Handlers' /proc/bus/input/devices | grep -B1 -i kbd
 *     sudo ./kbd_log /dev/input/eventN  3 > kbd.csv   # 3 second window
 *     sudo ./kbd_log /dev/input/eventN     > kbd.csv  # until SIGINT
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <unistd.h>
#include <fcntl.h>
#include <time.h>
#include <errno.h>
#include <signal.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <linux/input.h>

static volatile sig_atomic_t stop = 0;
static void on_sig(int s) { (void)s; stop = 1; }

int main(int argc, char *argv[])
{
    if (argc < 2) {
        fprintf(stderr, "usage: %s /dev/input/eventX [duration_sec]\n", argv[0]);
        fprintf(stderr, "hint:  grep -E 'Name|Handlers' /proc/bus/input/devices"
                        " | grep -B1 -i kbd\n");
        return 1;
    }
    const char *dev   = argv[1];
    double duration   = argc >= 3 ? atof(argv[2]) : 0.0;     /* 0 => SIGINT */

    int fd = open(dev, O_RDONLY);
    if (fd < 0) { perror("open"); return 1; }

    int clk = CLOCK_MONOTONIC;
    if (ioctl(fd, EVIOCSCLOCKID, &clk) < 0)
        perror("EVIOCSCLOCKID (falling back to REALTIME, alignment will drift)");

    char name[256] = "?";
    ioctl(fd, EVIOCGNAME(sizeof name), name);

    signal(SIGINT,  on_sig);
    signal(SIGTERM, on_sig);

    struct timespec t0;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    double start_sec = (double)t0.tv_sec + (double)t0.tv_nsec / 1e9;

    fprintf(stderr, "[kbd_log]  device=%s  name=\"%s\"\n", dev, name);
    fprintf(stderr, "[kbd_log]  mono_now=%.9f  duration=%s\n",
            start_sec, duration > 0 ? "set" : "until SIGINT");

    printf("mono_t,keycode,value\n");
    fflush(stdout);

    struct input_event ev;
    uint64_t n_press = 0;
    struct pollfd pfd = { .fd = fd, .events = POLLIN };

    while (!stop) {
        if (duration > 0) {
            struct timespec now;
            clock_gettime(CLOCK_MONOTONIC, &now);
            double cur = (double)now.tv_sec + (double)now.tv_nsec / 1e9;
            if (cur - start_sec >= duration) break;
        }

        int pr = poll(&pfd, 1, 100);
        if (pr < 0) {
            if (errno == EINTR) continue;
            perror("poll"); break;
        }
        if (pr == 0) continue;

        ssize_t n = read(fd, &ev, sizeof ev);
        if (n != (ssize_t)sizeof ev) {
            if (errno == EINTR || errno == EAGAIN) continue;
            perror("read"); break;
        }
        if (ev.type != EV_KEY) continue;

        double t = (double)ev.time.tv_sec + (double)ev.time.tv_usec / 1e6;
        printf("%.6f,%u,%d\n", t, ev.code, ev.value);
        fflush(stdout);
        if (ev.value == 1) n_press++;
    }

    fprintf(stderr, "[kbd_log]  presses logged: %lu\n", n_press);
    close(fd);
    return 0;
}
