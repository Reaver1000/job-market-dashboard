"""Accumulate the daily snapshots into a history dataset.

Usage:
  python publish_dataset.py                     # rebuild local history + the gated public files
  python publish_dataset.py --push-hf REPO_ID   # rebuild, then push the gated data to a HF dataset repo
                                                # (requires HF_TOKEN env var)

Each day's sweep is data/jobs_snapshot_YYYY-MM-DD.csv; data/latest.csv is the
most recent PUBLIC snapshot. History is deduped by URL: first_seen and
last_seen record which sweeps a posting appeared in, and field values come from
the latest sweep that contained it. The 2026-11-17 snapshot predates the
exporter fix that carried posting dates, so its posted column is empty and
stays empty.

DATA GATE (7-day delay by default): fresh jobs are for paid subscribers only.
The PUBLIC files (data/latest.csv, data/history.csv and everything pushed to
Hugging Face) contain only snapshots dated on or before
    newest snapshot date - DELAY_DAYS.
The full local history is written to data/history_full.csv (never published).
"""
import argparse
import csv
import glob
import os
import re
import shutil
import sys
from datetime import datetime, timedelta

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FIELDS = ["title", "company", "location", "remote", "posted", "source", "url",
          "first_seen", "last_seen"]
DATE_RE = re.compile(r"jobs_snapshot_(\d{4}-\d{2}-\d{2})\.csv$")
DELAY_DAYS = 7

# public HF extras: local filename pattern -> path inside the dataset repo
EXTRAS = [
    ("pay_transparency_%s.csv", "pay/pay_transparency_%s.csv"),
    ("junior_ads_%s.csv", "junior/junior_ads_%s.csv"),
    ("apply_pool_%s.csv", "funnel/apply_pool_%s.csv"),
]
REMOTE_DATE_RE = re.compile(
    r"^(snapshots/jobs_snapshot_|pay/pay_transparency_|junior/junior_ads_|funnel/apply_pool_)(\d{4}-\d{2}-\d{2})\.csv$"
)


def norm_url(u):
    return re.sub(r"[?#].*$", "", (u or "")).rstrip("/").lower()


def remote_flag(title, location):
    blob = "%s %s" % (title or "", location or "")
    return 1 if re.search(r"remote|home ?office|anywhere", blob, re.I) else 0


def load_snaps(data_dir):
    snaps = []
    for p in sorted(glob.glob(os.path.join(data_dir, "jobs_snapshot_*.csv"))):
        m = DATE_RE.search(p)
        if m:
            snaps.append((m.group(1), p))
    if not snaps:
        raise SystemExit("no dated snapshots found in %s" % data_dir)
    return snaps


def build_history(snaps):
    hist = {}
    for day, path in snaps:
        with open(path, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                url = norm_url(r.get("url", ""))
                if not url or not (r.get("title") or "").strip():
                    continue
                key = url
                if key not in hist:
                    hist[key] = {
                        "title": r.get("title", ""),
                        "company": r.get("company", ""),
                        "location": r.get("location", ""),
                        "remote": r.get("remote") or remote_flag(r.get("title"), r.get("location")),
                        "posted": (r.get("posted") or "").strip()[:10],
                        "source": r.get("source", ""),
                        "url": url,
                        "first_seen": day,
                        "last_seen": day,
                    }
                else:
                    row = hist[key]
                    row["last_seen"] = day
                    row.update({
                        "title": r.get("title") or row["title"],
                        "company": r.get("company") or row["company"],
                        "location": r.get("location") or row["location"],
                        "remote": r.get("remote") or remote_flag(r.get("title"), r.get("location")),
                        "posted": (r.get("posted") or "").strip()[:10] or row["posted"],
                        "source": r.get("source") or row["source"],
                    })
    return sorted(hist.values(), key=lambda x: (x["first_seen"], x["url"]))


def write_history(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def rebuild(data_dir="data", delay_days=DELAY_DAYS):
    snaps = load_snaps(data_dir)

    # full local history (internal only, never published)
    all_rows = build_history(snaps)
    full_out = os.path.join(data_dir, "history_full.csv")
    write_history(full_out, all_rows)

    newest = datetime.strptime(snaps[-1][0], "%Y-%m-%d").date()
    cutoff = (newest - timedelta(days=delay_days)).isoformat()
    eligible = [(d, p) for d, p in snaps if d <= cutoff]
    if not eligible:
        raise SystemExit("no snapshots on or before %s to publish" % cutoff)

    # public gated history + gated latest.csv
    gated_rows = build_history(eligible)
    out = os.path.join(data_dir, "history.csv")
    write_history(out, gated_rows)
    shutil.copyfile(eligible[-1][1], os.path.join(data_dir, "latest.csv"))

    print("snapshots: %d (%s .. %s)" % (len(snaps), snaps[0][0], snaps[-1][0]))
    print("public gate: %d days -> cutoff %s, public snapshots %d (%s .. %s)"
          % (delay_days, cutoff, len(eligible), eligible[0][0], eligible[-1][0]))
    print("full history postings: %d -> %s" % (len(all_rows), full_out))
    print("public history postings: %d -> %s" % (len(gated_rows), out))
    fresh = sum(1 for r in gated_rows if r["last_seen"] == eligible[-1][0])
    print("present in public latest snapshot (%s): %d" % (eligible[-1][0], fresh))
    print("wrote %s and data/latest.csv (%s)" % (out, eligible[-1][0]))
    return out, snaps, eligible, cutoff


def push_hf(repo_id, data_dir, eligible, cutoff):
    from huggingface_hub import HfApi

    token = os.environ.get("HF_TOKEN")
    if not token:
        raise SystemExit("HF_TOKEN not set")
    api = HfApi(token=token)
    api.create_repo(repo_id=repo_id, repo_type="dataset", private=False, exist_ok=True)

    existing = set(api.list_repo_files(repo_id=repo_id, repo_type="dataset"))
    removed = 0
    for f in sorted(existing):
        m = REMOTE_DATE_RE.match(f)
        if m and m.group(2) > cutoff:
            api.delete_file(path_in_repo=f, repo_id=repo_id, repo_type="dataset")
            removed += 1
            print("removed fresh file from HF: %s" % f)
    print("removed %d files newer than %s from HF" % (removed, cutoff))

    uploaded = 0
    for day, path in eligible:
        target = "snapshots/%s" % os.path.basename(path)
        if target in existing:
            continue
        api.upload_file(path_or_fileobj=path, path_in_repo=target,
                        repo_id=repo_id, repo_type="dataset")
        uploaded += 1
        print("uploaded snapshot %s" % day)
    api.upload_file(path_or_fileobj=os.path.join(data_dir, "history.csv"),
                    path_in_repo="history.csv", repo_id=repo_id, repo_type="dataset")
    print("uploaded gated history.csv")

    for day, _ in eligible:
        for srcpat, dstpat in EXTRAS:
            src = os.path.join(data_dir, srcpat % day)
            dst = dstpat % day
            if os.path.exists(src) and dst not in existing:
                api.upload_file(path_or_fileobj=src, path_in_repo=dst,
                                repo_id=repo_id, repo_type="dataset")
                uploaded += 1
                print("uploaded %s" % dst)
    print("uploaded %d new files (plus history.csv)" % uploaded)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--push-hf", metavar="REPO_ID", default=None,
                    help="e.g. Reaver1000/job-market-daily")
    ap.add_argument("--delay-days", type=int, default=DELAY_DAYS,
                    help="public data lags this many days behind the newest snapshot (default 7)")
    args = ap.parse_args()
    out, snaps, eligible, cutoff = rebuild(delay_days=args.delay_days)
    if args.push_hf:
        push_hf(args.push_hf, "data", eligible, cutoff)
