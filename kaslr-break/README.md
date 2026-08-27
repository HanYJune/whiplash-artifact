# kaslr-break

Timing side-channel harness that guesses the KASLR slide and checks it
against the real `jiffies` address read from `/proc/kallsyms`.

## Paper

Whiplash, §5.2 "Full KASLR Break".

## Requirements

- Root (or `kernel.kptr_restrict=0`) — needed to read the real address from `/proc/kallsyms`.
  ```bash
  sudo sysctl -w kernel.kptr_restrict=0
  ```
- `offset_hex`: low 21-bit offset of `jiffies` in its 2MB page, get it with:
  ```bash
  sudo grep ' jiffies$' /proc/kallsyms   # low offset = addr & 0x1FFFFF
  ```
  (`jiffies` is used here as the target kernel data symbol.)

## Threshold

`DIFF_THRESHOLD` and `OUTLIER` in `harness.c` are hardcoded and CPU-specific
(current values are tuned for an **Intel Core Ultra 7 265K**). On a different
CPU, re-tune both before trusting the results.

## Build

```bash
make
```

## Run

```bash
sudo ./harness <offset_hex> [N_trials]
# e.g. sudo ./harness 0x8a00 100
```

