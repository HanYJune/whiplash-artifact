#!/usr/bin/env python3
"""
wf_collect.py -- unattended WF data collector. For each URL x repeat it captures ONE
per-load net_probe trace (the predictor channel) into

    OUTDIR/<domain>/<domain>__<rep>.csv

which is exactly the layout ml/csv_to_dataset.py consumes (subdir = class label,
each CSV = one labeled trace). NO ftrace, NO ground truth: this is the attacker
signal alone, so the whole run is UNPRIVILEGED -- nothing here can block on a sudo
prompt during the long (~tens of hours) collection. The one-time privileged setup
(IRQ steering, KASLR resolve, and hugepages for tlb_probe only) is done up front and
checked by the run_wf_collect.sh wrapper before this is ever launched.

Per load (one net_probe per CSV is REQUIRED -- net_probe's event buffer caps a single
run at ~7 min @20kHz, far under the total run, and per-load files give clean per-trace
labels for free):
  1. launch a fresh cold-cache Chromium (off the probe core),
  2. start net_probe (writes CSV -> .part), let it warm,
  3. goto(url) and hold the page open for the full --window (late ads/lazy traffic),
  4. close browser, wait for net_probe to exit on its own --duration,
  5. validate the CSV, then atomically rename .part -> final.

RESUMABLE: a complete final CSV is skipped, so a crashed run continues where it left
off. Sites are round-robined (A,B,C,A,B,C,...) so any slow drift in link/background
traffic is shared across classes instead of biasing one.

Usage (normally invoked by run_wf_collect.sh):
  python3 python/wf_collect.py --urls wf_urls.txt --targets out/targets_collect.txt \
      --probe ./net_probe --core 5 --bcore 3 --repeats 100 --window 15 --gap 0.05 \
      --metric lat --outdir captures
"""
import argparse, asyncio, os, subprocess, sys, time
from urllib.parse import urlparse

CLK = time.CLOCK_MONOTONIC
def mono(): return time.clock_gettime(CLK)

PROBE_WARM = 1.0   # s to let net_probe calibrate TSC + start its round loop before goto


def label_of(url):
    """class label = registrable host without leading www. (matches csv_to_dataset dirs)."""
    h = (urlparse(url).hostname or url).strip().lower()
    return h[4:] if h.startswith("www.") else h


def read_urls(path):
    urls = []
    with open(path) as f:
        for line in f:
            s = line.strip()
            if s and not s.startswith("#"):
                urls.append(s)
    return urls


def csv_complete(path):
    """True if `path` looks like a finished net_probe dump: has the 't,' header and
    at least one data row (data rows start with a digit; comments start with '#')."""
    try:
        if os.path.getsize(path) < 16:
            return False
        hdr, rows = False, 0
        with open(path, errors="replace") as f:
            for line in f:
                if line.startswith("t,"):
                    hdr = True
                elif line[:1].isdigit():
                    rows += 1
                    if hdr and rows >= 1:
                        return True
        return hdr and rows >= 1
    except OSError:
        return False


def probe_cmd(probe, core, gap, targets, dur):
    # net_probe: core threshold nic_irq gap targets duration  (threshold=1, irq=-1 unused)
    return [probe, str(core), "1", "-1", f"{gap:g}", targets, f"{dur:.3f}"]


async def capture_one(p, url, csv_path, args):
    """Capture one cold-cache load into csv_path (atomic via .part). Returns True on a
    validated CSV. net_probe runs concurrently, aligned to roughly the goto instant."""
    part = csv_path + ".part"
    errf = csv_path + ".stderr"
    dur = args.window + args.margin
    browser = ctx = None
    proc = None
    try:
        browser = await p.chromium.launch(headless=True, args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
        ctx = await browser.new_context(ignore_https_errors=True)
        page = await ctx.new_page()
        # start the probe just before navigation so its window brackets the page load
        env = dict(os.environ, METRIC=args.metric)
        with open(part, "wb") as out, open(errf, "wb") as err:
            proc = subprocess.Popen(
                probe_cmd(args.probe, args.core, args.gap, args.targets, dur),
                stdout=out, stderr=err, env=env)
            await asyncio.sleep(PROBE_WARM)        # let it calibrate + reach the round loop
            t0 = mono()
            try:
                await page.goto(url, wait_until=args.wait, timeout=args.timeout_ms)
            except Exception as e:
                print(f"    nav ended: {e}", file=sys.stderr)
            rem = args.window - (mono() - t0)
            if rem > 0:
                await asyncio.sleep(rem)            # hold open for the full window
    finally:
        for closer in (getattr(ctx, "close", None), getattr(browser, "close", None)):
            if closer:
                try: await closer()
                except Exception: pass
        if proc is not None:
            try:
                proc.wait(timeout=args.margin + 15)  # exits on its own --duration
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
    if csv_complete(part):
        os.replace(part, csv_path)
        return True
    # keep the failed artifact for inspection, but out of the dataset path
    try: os.replace(part, csv_path + ".bad")
    except OSError: pass
    return False


def fmt_eta(sec):
    sec = int(max(0, sec))
    h, rem = divmod(sec, 3600); m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s"


async def run(args, urls):
    from playwright.async_api import async_playwright
    pairs = [(label_of(u), u) for u in urls]
    for lab, _ in pairs:
        os.makedirs(os.path.join(args.outdir, lab), exist_ok=True)
    total = len(pairs) * args.repeats
    done = ok = skipped = failed = 0
    t_start = mono()
    print(f"[collect] {len(pairs)} classes x {args.repeats} reps = {total} traces "
          f"-> {args.outdir}/  (window={args.window}s gap={args.gap}ms metric={args.metric})",
          file=sys.stderr)
    async with async_playwright() as p:
        for rep in range(args.repeats):
            for lab, url in pairs:
                done += 1
                csv_path = os.path.join(args.outdir, lab, f"{lab}__{rep:03d}.csv")
                if args.resume and os.path.exists(csv_path) and csv_complete(csv_path):
                    skipped += 1
                    continue
                tag = f"[{done}/{total}] {lab} rep{rep}"
                for attempt in range(args.retries + 1):
                    good = await capture_one(p, url, csv_path, args)
                    if good:
                        ok += 1
                        break
                    print(f"  {tag}: capture invalid (attempt {attempt+1}/"
                          f"{args.retries+1}) -- see {csv_path}.stderr", file=sys.stderr)
                else:
                    failed += 1
                # progress + ETA from real throughput so far
                processed = ok + failed                      # exclude resumed skips
                if processed:
                    rate = (mono() - t_start) / processed
                    eta = rate * (total - done)
                    print(f"  {tag}: ok={ok} fail={failed} skip={skipped}  "
                          f"~{rate:.1f}s/trace  ETA {fmt_eta(eta)}", file=sys.stderr)
                await asyncio.sleep(args.gap_loads)
    print(f"\n[collect] DONE  ok={ok} skipped={skipped} failed={failed}  "
          f"elapsed {fmt_eta(mono()-t_start)}", file=sys.stderr)
    # per-class tally of finished traces on disk
    print("[collect] traces/class:", file=sys.stderr)
    for lab, _ in pairs:
        d = os.path.join(args.outdir, lab)
        n = sum(1 for fn in os.listdir(d)
                if fn.endswith(".csv") and csv_complete(os.path.join(d, fn)))
        print(f"    {lab:28s} {n}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--urls", required=True, help="file of URLs, one per line")
    ap.add_argument("--targets", required=True, help="net_probe targets file (clean triple)")
    ap.add_argument("--probe", default="./net_probe")
    ap.add_argument("--core", type=int, default=5, help="probe core (RX-steered)")
    ap.add_argument("--bcore", type=int, default=3, help="pin browser OFF the probe core")
    ap.add_argument("--repeats", type=int, default=100, help="traces per class")
    ap.add_argument("--window", type=float, default=15.0, help="page-open capture window (s)")
    ap.add_argument("--margin", type=float, default=3.0, help="extra probe seconds past window")
    ap.add_argument("--gap", type=float, default=0.05, help="net_probe round period (ms)")
    ap.add_argument("--gap-loads", type=float, default=1.0, help="idle s between loads")
    ap.add_argument("--metric", choices=["lat", "miss"], default="lat")
    ap.add_argument("--wait", choices=["load", "domcontentloaded", "networkidle"],
                    default="networkidle")
    ap.add_argument("--timeout-ms", type=int, default=20000)
    ap.add_argument("--retries", type=int, default=1)
    ap.add_argument("--outdir", default="captures")
    ap.add_argument("--no-resume", dest="resume", action="store_false")
    args = ap.parse_args()

    urls = read_urls(args.urls)
    if not urls:
        sys.exit(f"[collect] no URLs in {args.urls}")
    if args.bcore == args.core:
        sys.exit("[collect] --bcore must differ from --core")
    try:
        os.sched_setaffinity(0, {args.bcore})   # keep the orchestrator off the probe core
    except OSError as e:
        print(f"[collect] WARN: pin to core {args.bcore} failed: {e}", file=sys.stderr)
    asyncio.run(run(args, urls))


if __name__ == "__main__":
    main()
