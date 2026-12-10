#!/usr/bin/env python3
"""
Load one page in Chromium and record its start and end times.
Writes a marker file:  two lines "START <mono>" / "END <mono>" (CLOCK_MONOTONIC s).
Usage: python3 python/one_load.py --url https://www.bbc.com --core 3 \
            --wait networkidle --mark out/stim_mark_net.txt
"""
import argparse, asyncio, os, sys, time

CLK = time.CLOCK_MONOTONIC
def mono(): return time.clock_gettime(CLK)

async def run(args):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=[
            "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
        ctx = await browser.new_context(ignore_https_errors=True)
        page = await ctx.new_page()
        t0 = mono()
        print(f"[one_load] START {t0:.9f}  url={args.url} wait={args.wait}", file=sys.stderr)
        try:
            await page.goto(args.url, wait_until=args.wait, timeout=args.timeout_ms)
        except Exception as e:
            print(f"[one_load] nav ended: {e}", file=sys.stderr)
        t1 = mono()
        print(f"[one_load] END   {t1:.9f}  ({t1-t0:.2f}s)", file=sys.stderr)
        try: await ctx.close()
        except Exception: pass
        try: await browser.close()
        except Exception: pass
    if args.mark:
        with open(args.mark, "w") as f:
            f.write(f"# url={args.url} wait={args.wait}\nSTART {t0:.9f}\nEND {t1:.9f}\n")
        print(f"[one_load] marker -> {args.mark}", file=sys.stderr)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--core", type=int, default=3, help="pin browser OFF the probe core")
    ap.add_argument("--wait", choices=["load", "domcontentloaded", "networkidle"],
                    default="networkidle")
    ap.add_argument("--timeout-ms", type=int, default=20000)
    ap.add_argument("--mark", default="")
    args = ap.parse_args()
    try:
        os.sched_setaffinity(0, {args.core})  # browser children inherit this mask
    except Exception as e:
        print(f"[one_load] WARN: pin to core {args.core} failed: {e}", file=sys.stderr)
    asyncio.run(run(args))

if __name__ == "__main__":
    main()
