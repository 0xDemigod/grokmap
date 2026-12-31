"""Open an HTML report in headless Chromium and fail on console errors or a broken layout.

python scripts/smoke_report.py grokmap-report.html     (needs: pip install playwright; playwright install chromium)
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright


def check_critical_filter(page: Page, theme: str, errors: list[str]) -> None:
    critical = page.locator("#crit-only")
    all_files = page.locator("#all")
    search = page.locator("#q")
    rows = page.locator("#files tbody tr")
    paths = page.locator("#files tbody .path")
    original_rows = rows.all_text_contents()
    files = page.evaluate("DATA.files")
    critical_paths = {"★ " + f["p"] for f in files if f["c"]}
    if not critical_paths:
        if critical.is_visible() or critical.is_checked():
            errors.append(f"{theme}: critical filter was not hidden when no files are critical")
        return
    if not critical.is_visible() or critical.is_checked():
        errors.append(f"{theme}: critical filter not visible and unchecked by default")
        return

    critical.focus()
    page.keyboard.press("Space")
    debt_paths = {"★ " + f["p"] for f in files if f["c"] and f["d"] > 0}
    shown = paths.all_text_contents()
    if not critical.is_checked() or len(shown) != min(15, len(debt_paths)) or not set(shown) <= debt_paths:
        errors.append(f"{theme}: critical-only view did not filter the default debt list")
    if not debt_paths and "No comprehension debt on critical paths." not in rows.all_text_contents():
        errors.append(f"{theme}: empty critical-only debt list has misleading text")

    all_files.check()
    if set(paths.all_text_contents()) != critical_paths:
        errors.append(f"{theme}: show all files did not include every critical path")
    search.fill("___grokmap_critical_filter_smoke___/")
    if "No matching files" not in rows.all_text_contents():
        errors.append(f"{theme}: search did not combine with critical-only filtering")
    page.keyboard.press("Escape")
    if search.input_value() or not all_files.is_checked() or not critical.is_checked():
        errors.append(f"{theme}: Escape changed a checkbox or did not clear the search")
    if set(paths.all_text_contents()) != critical_paths:
        errors.append(f"{theme}: Escape did not restore the critical-only list")

    critical.uncheck()
    all_paths = {("★ " if f["c"] else "") + f["p"] for f in files}
    if set(paths.all_text_contents()) != all_paths or not all_files.is_checked():
        errors.append(f"{theme}: disabling critical-only did not restore all files")
    all_files.uncheck()
    if rows.all_text_contents() != original_rows:
        errors.append(f"{theme}: disabling both filters did not restore the default list")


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
        check_critical_filter(page, theme, errors)
        if page.evaluate("document.documentElement.scrollWidth") > page.viewport_size["width"] + 1:
            errors.append(f"{theme}: file controls overflow the viewport")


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
