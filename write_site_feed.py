"""Write data/site_feed.json for the portfolio site.

Usage: python write_site_feed.py [YYYY-MM-DD]

Reads the day's snapshot, history, newsletter outputs and report CSVs, picks up
to five roles from the day's free shortlist, and checks each role URL over HTTP
before publishing it in the feed. Roles that answer cleanly are marked verified;
the site only shows role links while the feed is recent and hides them when the
sweep is stale.

Run after newsletter_report.py; it is part of the daily publishing flow.
"""
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SHORTLIST_URL = "https://github.com/Reaver1000/remote-jobs-outside-the-us"
NEWSLETTER_URL = "https://remotenotamerica.substack.com/archive"
MAX_ROLES = 5
DISPLAY_COMPANY = {
    "dyson": "Dyson", "gehc": "GE HealthCare", "alcon": "Alcon",
    "sailpoint": "SailPoint", "wfscorp": "WFScorp", "evercommerce": "EverCommerce",
}
# The portfolio hero is aimed at recruiters and tech leads, so keep shop-floor
# retail and store roles out of the five featured cards even when they are the
# first verified picks in the free shortlist. Prefer analytical and technical
# titles, then fall back to the rest of the shortlist.
SKIP_TITLE_WORDS = (
    "retail", "store leader", "store manager", "store supervisor", "warehouse operative",
    "driver", "cleaner", "barista", "cashier", "merchandiser",
)
PREFER_TITLE_WORDS = (
    ("analyst", 6), ("engineer", 6), ("developer", 6), ("data", 5), ("machine learning", 5),
    ("software", 5), ("ai ", 4), ("grC", 4), ("compliance", 3), ("security", 3),
    ("technical", 3), ("solution", 3), ("platform", 3), ("consultant", 3), ("product", 2),
    ("operations", 2), ("success", 2), ("marketing", 1), ("manager", 1),
)


def role_score(role):
    blob = (role.get("title", "") + " " + role.get("company", "")).lower()
    return sum(points for word, points in PREFER_TITLE_WORDS if word in blob)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}


def latest_day():
    snaps = sorted(p.stem.split("jobs_snapshot_")[-1] for p in DATA.glob("jobs_snapshot_*.csv"))
    if not snaps:
        raise SystemExit("no snapshots in %s" % DATA)
    return snaps[-1]


def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def parse_roles(md_text, lookup=None):
    """Parse free-role bullets from either the generated or editorial free markdown.

    The editorial pass rewrites bullets as prose ("**Title** @ Company. Remote
    Canada, posted 1 January. ... - URL"), so use the verified full CSV row for
    title/company/region/posted when a lookup is supplied.
    """
    roles = []
    for line in md_text.splitlines():
        if not line.startswith("- **"):
            continue
        m = re.match(r"^- \*\*(.+?)\*\* @ (.+)$", line)
        if not m:
            continue
        title, rest = m.group(1).strip(), m.group(2).strip()
        url_match = re.search(r" - (https?://\S+)\s*$", rest)
        if not url_match:
            continue
        url = url_match.group(1).strip()
        if lookup and url in lookup:
            row = lookup[url]
            roles.append({
                "title": (row.get("title") or title).strip(),
                "company": (row.get("company") or "").strip(),
                "region": (row.get("region") or "").strip(),
                "posted": (row.get("posted") or "").strip(),
                "url": url,
            })
            continue
        m2 = re.match(r"^(.*?)(?: \[pay shown\])? \((.+), posted (\d{4}-\d{2}-\d{2})\) - (https?://\S+)$", rest)
        if not m2:
            continue
        roles.append({
            "title": title,
            "company": m2.group(1).strip(),
            "region": m2.group(2).strip(),
            "posted": m2.group(3),
            "url": m2.group(4).strip(),
        })
    return roles


_ASHBY_BOARDS = {}


def http_get(url, timeout=25):
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(5000000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception:
        return 0, ""


def verify_url(url, title):
    """Check that the posting still exists, using the provider API where there is one.

    Returns (verified, status). 429/403 from Workday is rate limiting, not a dead
    link, so it is retried once after a pause and then left unverified.
    """
    if "jobs.ashbyhq.com/" in url:
        m = re.match(r"https?://jobs\.ashbyhq\.com/([^/]+)/([a-zA-Z0-9-]+)", url)
        if m:
            org, job_id = m.group(1), m.group(2)
            if org not in _ASHBY_BOARDS:
                status, raw = http_get("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=true" % org)
                ids = set()
                if status == 200:
                    try:
                        ids = {str(j.get("id")) for j in json.loads(raw).get("jobs", [])}
                    except Exception:
                        ids = set()
                _ASHBY_BOARDS[org] = (status, ids)
            status, ids = _ASHBY_BOARDS[org]
            if status == 200:
                return (job_id in ids), 200
            return False, status
    if "greenhouse.io/" in url:
        m = re.search(r"greenhouse\.io/([^/]+)/jobs/(\d+)", url)
        if m:
            board, job_id = m.group(1), m.group(2)
            status, _raw = http_get("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % (board, job_id), timeout=20)
            return status == 200, status
    if "jobs.lever.co/" in url:
        m = re.match(r"https?://jobs\.lever\.co/([^/]+)/([a-zA-Z0-9-]+)", url)
        if m:
            status, raw = http_get("https://api.lever.co/v0/postings/%s/%s" % (m.group(1), m.group(2)), timeout=20)
            return status == 200 and len(raw) > 50, status

    status, raw = http_get(url)
    if status == 429:
        time.sleep(3.5)
        status, raw = http_get(url)
    if status != 200:
        return False, status
    low = raw.lower()
    if any(bad in low for bad in ("job not found", "no longer available", "position has been filled")):
        return False, status
    tokens = [t for t in re.findall(r"[a-z0-9]{4,}", title.lower()) if t not in {
        "remote", "senior", "junior", "lead", "with", "from", "manager", "engineer",
        "associate", "specialist", "consultant", "analyst", "representative", "director",
        "part", "time", "hours", "and", "the", "for",
    }]
    if not tokens:
        return True, status
    hits = sum(1 for t in tokens if t in low)
    needed = max(1, min(2, len(tokens)))
    return hits >= needed, status


def build_feed(day):
    d = date.fromisoformat(day)
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    snap = DATA / ("jobs_snapshot_%s.csv" % day)
    if not snap.exists():
        raise SystemExit("missing snapshot %s" % snap)
    rows = list(csv.DictReader(open(snap, encoding="utf-8")))
    companies = {r["company"].strip().lower() for r in rows if (r.get("company") or "").strip()}
    lanes = Counter(r["source"] for r in rows)
    remote = sum(1 for r in rows if r["remote"] == "1")
    dated = []
    for r in rows:
        try:
            dated.append(date.fromisoformat((r.get("posted") or "")[:10]))
        except ValueError:
            pass
    age60 = sum(1 for x in dated if (d - x).days >= 60)
    age90 = sum(1 for x in dated if (d - x).days >= 90)
    ats_roles = sum(v for k, v in lanes.items() if k.startswith("ats_"))

    hist = list(csv.DictReader(open(DATA / "history.csv", encoding="utf-8")))
    snapshots = len(list(DATA.glob("jobs_snapshot_*.csv")))
    tracked = len(hist)
    gone = sum(1 for r in hist if r.get("last_seen") != day)

    free_md_path = DATA / ("newsletter_free_%s.md" % day)
    full_csv = DATA / ("newsletter_full_%s.csv" % day)
    full_lookup = {}
    if full_csv.exists():
        for row in csv.DictReader(open(full_csv, encoding="utf-8")):
            full_lookup[(row.get("url") or "").strip()] = row
    free_roles = parse_roles(free_md_path.read_text(encoding="utf-8"), full_lookup) if free_md_path.exists() else []
    active_non_us = len(full_lookup)
    ledger_path = DATA / "newsletter_sent.json"
    new_today = 0
    if ledger_path.exists():
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        new_today = sum(1 for v in ledger.values() if isinstance(v, dict) and v.get("first_sent") == day)

    pay_path = DATA / ("pay_transparency_%s.csv" % day)
    ads_scanned, pay_pct = 0, 0.0
    if pay_path.exists():
        pay_rows = list(csv.DictReader(open(pay_path, encoding="utf-8")))
        ads_scanned = len(pay_rows)
        pay_pct = pct(sum(1 for r in pay_rows if r.get("bucket") == "pay disclosed"), ads_scanned)

    jun_path = DATA / ("junior_ads_%s.csv" % day)
    junior_ads, junior_pct = 0, 0.0
    if jun_path.exists():
        jun_rows = list(csv.DictReader(open(jun_path, encoding="utf-8")))
        junior_ads = len(jun_rows)
        junior_pct = pct(sum(1 for r in jun_rows if r.get("bucket") == "no stated bar"), junior_ads)

    stats = {
        "live_postings": len(rows),
        "companies": len(companies),
        "sources": len(lanes),
        "remote_share": pct(remote, len(rows)),
        "active_non_us": active_non_us,
        "new_today": new_today,
        "free_roles": len(free_roles),
        "tracked_urls": tracked,
        "gone_urls": gone,
        "snapshots": snapshots,
        "pct_pay_disclosed": pay_pct,
        "ads_scanned": ads_scanned,
        "pct_junior_no_bar": junior_pct,
        "junior_ads": junior_ads,
        "pct_60_plus": pct(age60, len(rows)),
        "count_60_plus": age60,
        "pct_90_plus": pct(age90, len(rows)),
        "count_90_plus": age90,
        "remote_count": remote,
        "ats_roles": ats_roles,
        "boards": 1372,
    }

    # Pick up to five roles, one per company, preferring relevant titles and URLs
    # that answer 200 now. Retail and store roles stay in the newsletter but are
    # not featured on the portfolio.
    candidates, seen_company = [], set()
    for role in free_roles:
        low = role["title"].lower()
        if any(word in low for word in SKIP_TITLE_WORDS):
            continue
        key = role["company"].strip().lower()
        if key in seen_company:
            continue
        seen_company.add(key)
        candidates.append(role)
    candidates.sort(key=lambda r: -role_score(r))
    verified, unverified = [], []
    for role in candidates:
        ok, status = verify_url(role["url"], role["title"])
        item = {
            "title": role["title"],
            "company": DISPLAY_COMPANY.get(role["company"].strip().lower(), role["company"]),
            "region": role["region"],
            "url": role["url"],
            "posted": role["posted"],
            "check_status": status,
            "verified_at": now_iso if ok else None,
        }
        (verified if ok else unverified).append(item)
        print("  %s %-30s %s" % ("ok  " if ok else "skip", role["company"][:30], status))
    chosen = (verified + unverified)[:MAX_ROLES]

    return {
        "snapshot_date": day,
        "generated_at": now_iso,
        "stats": stats,
        "roles": chosen,
        "links": {
            "shortlist": SHORTLIST_URL,
            "newsletter": NEWSLETTER_URL,
        },
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    day = sys.argv[1] if len(sys.argv) > 1 else latest_day()
    feed = build_feed(day)
    out = DATA / "site_feed.json"
    out.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    st = feed["stats"]
    v = sum(1 for r in feed["roles"] if r["verified_at"])
    print("wrote %s: snapshot %s, %d live, %d active non-US, %d roles (%d verified)"
          % (out.name, day, st["live_postings"], st["active_non_us"], len(feed["roles"]), v))


if __name__ == "__main__":
    main()
