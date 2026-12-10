"""Screenshot an ASTRA review page (HTML) for a paper figure, headless.

Uses Playwright's Chromium. Writes one PNG of the first screen and, with --full, one of the whole page.

Usage:
    python paper/scripts/screenshot_review.py <review.html> <out.png> [--width 1600 --height 1000 --scale 2 --full]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("html", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--width", type=int, default=1600)
    parser.add_argument("--height", type=int, default=1000)
    parser.add_argument("--scale", type=float, default=2.0)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--wait-ms", type=int, default=1500)
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": args.width, "height": args.height}, device_scale_factor=args.scale
        )
        page.goto(args.html.resolve().as_uri())
        page.wait_for_timeout(args.wait_ms)
        page.screenshot(path=str(args.out), full_page=args.full)
        browser.close()
    print(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
