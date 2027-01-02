"""Browser-verified Adzuna detail locations for newsletter_report.py.

Usage:
    python fetch_adzuna_locations.py [YYYY-MM-DD]

Adzuna detail pages sit behind CloudFront, which returns 403 to plain HTTP
clients from this machine. The statement's embedded html does name the real
job location (job_desc_modal_details.location and .ui-location span), so this
script reads the recent Adzuna rows in the day's snapshot with a real browser
and writes data/adzuna_locations.json. newsletter_report.py treats an "ok"
location as authoritative (US if it resolves to the United States) and any
dead/error/no_location row as unproven, so it stays out of both public lists.

Requires patchright and Chrome (already used for the other Playwright lanes).
"""
import csv
import datetime
import json
import re
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from patchright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parent
DATA = REPO / "data"
CACHE = DATA / "adzuna_locations.json"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def main():
    day = sys.argv[1] if len(sys.argv) > 1 else datetime.date.today().isoformat()
    today = datetime.date.fromisoformat(day)
    snapshot = DATA / ("jobs_snapshot_%s.csv" % day)
    if not snapshot.exists():
        raise SystemExit("snapshot not found: %s" % snapshot)
    rows = list(csv.DictReader(open(snapshot, encoding="utf-8")))
    urls = []
    for row in rows:
        url = row.get("url") or ""
        if "adzuna." not in url:
            continue
        try:
            age = (today - datetime.date.fromisoformat((row.get("posted") or "")[:10])).days
        except ValueError:
            age = 999
        if age <= 7 and url not in urls:
            urls.append(url)
    cache = {}
    if CACHE.exists():
        try:
            cache = json.loads(CACHE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    todo = [u for u in urls if cache.get(u, {}).get("status") != "ok"]
    print("adzuna urls within 7 days: %d; already ok: %d; to check: %d" % (len(urls), len(urls) - len(todo), len(todo)), flush=True)
    if not todo:
        return
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(user_agent=UA, locale="en-GB")
        page = ctx.new_page()
        for index, url in enumerate(todo, 1):
            entry = {"status": "error", "location": "", "title": ""}
            for _attempt in (1, 2):
                try:
                    response = page.goto(url, wait_until="networkidle", timeout=45000)
                    time.sleep(0.6)
                    html = page.content()
                    status = response.status if response else 0
                    title = page.title()
                    match = re.search(r"job_desc_modal_details\s*=\s*\{(.*?)\}", html, re.S)
                    location = ""
                    if match:
                        found = re.search(r'location\s*:\s*"([^"]*)"', match.group(1))
                        if found:
                            location = found.group(1)
                    if not location:
                        try:
                            span = page.locator(".ui-location span").first
                            if span.count():
                                location = span.inner_text().strip()
                        except Exception:
                            pass
                    if status in (404, 410) or "Page not found" in title or "Cannot find page" in html:
                        entry = {"status": "dead", "location": "", "title": title[:120]}
                        break
                    if location:
                        entry = {"status": "ok", "location": location, "title": title[:120]}
                        break
                    entry = {"status": "no_location", "location": "", "title": title[:120], "http": status}
                except Exception as exc:
                    entry = {"status": "error", "location": "", "title": str(exc)[:160]}
                time.sleep(2.0)
            cache[url] = entry
            if index % 5 == 0 or index == len(todo):
                CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
                print("%d/%d last=%s %r" % (index, len(todo), entry["status"], entry["location"]), flush=True)
        browser.close()
    bad = [u for u in urls if cache.get(u, {}).get("status") != "ok"]
    print("done; non-ok: %d" % len(bad), flush=True)
    for url in bad:
        print("  %s %s" % (cache.get(url), url), flush=True)


if __name__ == "__main__":
    main()
