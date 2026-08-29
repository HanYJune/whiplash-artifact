# whiplash-poc

Proof-of-concept code for **Whiplash**, a TLB side channel built on an
undocumented page-size-dependent dTLB aliasing behavior on modern Intel
processors. Whiplash detects accesses to individual 4KB regions within
2MB-mapped kernel memory, overcoming the page-size resolution limit and
eviction-set noise that bound prior TLB attacks.

Evaluated on an **Intel Core Ultra 7 265K** (Arrow Lake, Lion Cove P-core) Linux 7.0.9.
Several **timing thresholds in this code are hardcoded for that CPU**  — see each
subdirectory's README for what to re-tune on a different machine.

## Layout

| Directory | Paper section | What it is |
|---|---|---|
| [`rev/`](rev/README.md) | §3 — Virtual-Address Aliasing and the Page-Size-Prediction Hypothesis | Bit-flip sweep that discovers and characterizes the dTLB VA-aliasing signal |
| [`kaslr-break/`](kaslr-break/README.md) | §5.2 — Full KASLR Break | Differential timing harness that recovers the kernel KASLR slide |
| [`kernel-object/`](kernel-object/README.md) | §5.3 — Security-Critical Kernel Object Address Leak | Leaks a `msg_msg` kernel object's full address from 2MB-mapped memory |
| [`user-infernece/`](user-infernece/README.md) | §5.4 — Extending TLB Side Channels to User-Activity Inference | User-activity inference (keystrokes, network events) via the same side channel |

Each subdirectory has its own README with build/run instructions and
CPU-specific tuning notes.
