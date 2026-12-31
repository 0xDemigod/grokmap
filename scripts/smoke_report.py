"""Open an HTML report in headless Chromium and fail on console errors or a broken layout.

python scripts/smoke_report.py grokmap-report.html     (needs: pip install playwright; playwright install chromium)
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright


def check_search_shortcuts(page: Page, errors: list[str]) -> None:
    search = page.locator("#q")
    rows = page.locator("#files tbody tr")
    original_rows = rows.all_text_contents()
    for theme in ("light", "dark"):
        page.locator("#theme").click()
        page.locator("#all").focus()
        page.keyboard.press("/")
        if not search.evaluate("el => el === document.activeElement") or search.input_value():
            errors.append(f"{theme}: / did not focus the empty file filter")
        query = "___grokmap_shortcut_smoke___/"
        page.keyboard.type(query)
        if search.input_value() != query or "No matching files" not in rows.all_text_contents():
            errors.append(f"{theme}: typing (including /) did not filter the file list")
        page.keyboard.press("Escape")
        if search.input_value() or rows.all_text_contents() != original_rows:
            errors.append(f"{theme}: Escape did not clear the filter and restore the file list")


def main(path: str) -> int:
    url = Path(path).resolve().as_uri()
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in (1280, 390):
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url)
            page.wait_for_timeout(500)
            if page.evaluate("document.documentElement.scrollWidth") > width + 1:
                errors.append(f"page is wider than a {width}px screen")
            if page.locator("#files tbody tr").count() == 0:
                errors.append("the file list is empty")
            if page.locator("#treemap .cell[tabindex='0']").count() == 0:
                errors.append("the treemap has no focusable boxes")
            check_search_shortcuts(page, errors)
        browser.close()
    for e in errors:
        print(f"report smoke test: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
