"""Load the dashboard in a headless browser and check what the README asks to be checked by eye.

    uv run --group check python scripts/check_page.py [URL or path] [--screenshots DIR]

At desktop and phone width, in the light and the dark theme, it checks that no chart card says
"This chart could not be drawn", that nothing is logged as an error, and that the page does not
scroll sideways. It also clicks every button of every switch and checks the card it redraws.
It exits non-zero if anything fails. It does not judge how the page looks: pass --screenshots and
look at them.

The URL defaults to `uberwatch serve`'s (http://localhost:8765/); a path to an index.html works too.
Playwright needs a browser: `uv run --group check playwright install chromium` once, or pass
--chromium with the path to a Chromium or Chrome binary already on the machine.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

VIEWS = [(1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")]
FAILED_CARDS = """[...document.querySelectorAll("[data-chart]")]
  .filter((card) => card.textContent.includes("could not be drawn"))
  .map((card) => card.dataset.chart)"""


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("page", nargs="?", default="http://localhost:8765/")
    parser.add_argument("--screenshots", type=Path, help="save a full-page screenshot of each view here")
    parser.add_argument("--chromium", help="path to a Chromium or Chrome binary")
    args = parser.parse_args()
    url = args.page if "://" in args.page else Path(args.page).resolve().as_uri()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)

    problems: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        for width, scheme in VIEWS:
            view = f"{width}px {scheme}"
            page = browser.new_page(viewport={"width": width, "height": 900}, color_scheme=scheme)
            errors: list[str] = []
            # A browser asks for /favicon.ico by itself; a 404 for that is not the page's fault.
            page.on(
                "console",
                lambda m, errors=errors: (
                    m.type == "error"
                    and not m.location.get("url", "").endswith("favicon.ico")
                    and errors.append(m.text)
                ),
            )
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.goto(url, wait_until="networkidle")
            page.wait_for_timeout(500)
            problems += [f"{view}: {card} could not be drawn" for card in page.evaluate(FAILED_CARDS)]
            if args.screenshots:
                page.screenshot(path=args.screenshots / f"{width}-{scheme}.png", full_page=True)
            problems += [f"{view}: {card} after clicking {label!r}" for card, label in click_switches(page)]
            scroll = page.evaluate("document.documentElement.scrollWidth")
            if scroll > width:
                problems.append(f"{view}: the page is {scroll}px wide, so it scrolls sideways")
            problems += [f"{view}: console: {error}" for error in errors]
            page.close()
        browser.close()

    for problem in problems:
        print(problem)
    print(f"{len(problems)} problems in {len(VIEWS)} views of {url}")
    return 1 if problems else 0


def click_switches(page: Page) -> list[tuple[str, str]]:
    """Click each switch button in turn; return (card, button) for each click that broke its card."""
    broken = []
    cards = page.evaluate("""[...document.querySelectorAll("[data-chart]")]
      .filter((card) => card.querySelector(".switch")).map((card) => card.dataset.chart)""")
    for card in cards:
        buttons = page.locator(f'[data-chart="{card}"] .switch button')
        # The card is redrawn on every click, so each button is found again by position.
        for index in range(buttons.count()):
            button = page.locator(f'[data-chart="{card}"] .switch button').nth(index)
            label = button.inner_text()
            button.click()
            if card in page.evaluate(FAILED_CARDS):
                broken.append((card, label))
    return broken


if __name__ == "__main__":
    sys.exit(main())
