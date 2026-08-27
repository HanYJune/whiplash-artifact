# rev

TLB way-predictor reverse-engineering: flips one VA bit of B while touching A,
then measures A's reload latency to find which bit affects TLB/cache placement.

## Paper

Whiplash, §3 "Virtual-Address Aliasing and the Page-Size-Prediction Hypothesis"
(§3.1 "Observing Virtual-Address Aliasing with 4KB Pages", §3.3 "Aliasing
Across Page-Size Configurations").

## Requirements

- Root — needed for `prep_env.sh` (hugepages, C-states, CPU frequency).


## Build

```bash
make
```

## Run

```bash
sudo bash prep_env.sh          # disable C-states, fix freq, allocate hugepages
./run_sweep_cstate.sh [R]      # sweep bits 12-46 across all 9 page-size combos
python3 plot_min.py cstate     # plot the logs
sudo bash prep_env.sh revert   # restore environment
```
