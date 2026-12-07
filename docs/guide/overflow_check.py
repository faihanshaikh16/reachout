"""List elements of guide.html that are wider than the printable A4 width (they make Chromium shrink every page)."""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

page_file = Path(sys.argv[1])
with sync_playwright() as pw:
    browser = pw.chromium.launch()
    page = browser.new_page(viewport={"width": 680, "height": 1000})  # 180 mm printable width at 96 dpi
    page.emulate_media(media="print")
    page.goto(page_file.as_uri())
    page.wait_for_timeout(500)
    rows = page.evaluate("""() => {
        const limit = document.documentElement.clientWidth + 1;
        const out = [];
        for (const el of document.querySelectorAll('body *')) {
            const r = el.getBoundingClientRect();
            if (r.width > 0 && r.right > limit) {
                const parentOver = el.parentElement && el.parentElement.getBoundingClientRect().right > limit;
                if (!parentOver) out.push(`${el.tagName.toLowerCase()}.${el.className} right=${Math.round(r.right)}: ${(el.textContent || '').trim().slice(0, 90)}`);
            }
        }
        return {scrollWidth: document.documentElement.scrollWidth, items: out.slice(0, 40), total: out.length};
    }""")
    print("scrollWidth:", rows["scrollWidth"], "| overflowing elements:", rows["total"])
    for item in rows["items"]:
        print(" ", item)
    browser.close()
