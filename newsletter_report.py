"""Generate the daily two-tier 'remote jobs outside the US' digest.

Free tier: the top 10 NEW postings from today's sweep, chosen for region spread and
pay-marked first. A sent-roles ledger removes anything that appeared in an earlier
issue. Paid tier: every new role plus every still-active remote role. The paid list
stays inside the paywalled post.

Outputs:
  data/newsletter_YYYY-MM-DD.md        combined post with a PAYWALL marker
  data/newsletter_free_YYYY-MM-DD.md    free section only (GitHub README)
"""
import csv
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
FREE_CAP = 10

REGION_RULES = [
    ("United States", r"united states|\busa\b|u\.s\.|\bus\b|\bamerica\b|new york|san francisco|los angeles|chicago|boston|austin|seattle|denver|atlanta|dallas|miami|philadelphia|phoenix|houston|washington"),
    ("Canada", r"canada|toronto|vancouver|montreal|ottawa|calgary|british columbia|victoria(?=,?\s*b\.?c\b)|ontario(?!\s*,?\s*(?:ca|california)\b)|quebec|alberta|manitoba|saskatchewan|nova scotia|new brunswick|newfoundland|yukon|northwest territories|nunavut"),
    ("United Kingdom", r"united kingdom|\buk\b|\bengland\b|scotland|wales|london|manchester|birmingham|\bleeds\b|bristol|edinburgh|glasgow|\bgbr\b"),
    ("Germany", r"germany|deutschland|berlin|munich|m\u00fcnchen|hamburg|frankfurt|cologne|k\u00f6ln|leipzig|stuttgart|d\u00fcsseldorf|dusseldorf|dresden|nuremberg|heidelberg|niedersachsen|bayern|hessen|th\u00fcringen|thuringen|brandenburg|schleswig-holstein|rheinland-pfalz|nordrhein-westfalen|baden-w\u00fcrttemberg|baden-wurttemberg|mecklenburg|saarland|sachsen-anhalt|\b(?:oldenburg|osnabr\u00fcck|osnabruck|dortmund|hanau|n\u00fcrnberg|nurnberg|mannheim|chemnitz|kassel|dessau|wiesbaden|augsburg|m\u00f6nchengladbach|monchengladbach|darmstadt|krefeld|mainz|bremen|bonn|braunschweig|bielefeld|bochum|duisburg|wuppertal|gelsenkirchen|m\u00fcnster|munster|karlsruhe|freiburg|kiel|l\u00fcbeck|lubeck|erfurt|magdeburg|rostock|potsdam|saarbr\u00fccken|saarbrucken|jena|trier|ulm|regensburg|ingolstadt|wolfsburg|g\u00f6ttingen|gottingen|aachen|kaiserslautern|pforzheim|hagen|giebelstadt)\b"),
    ("Europe", r"france|paris|netherlands|amsterdam|spain|madrid|barcelona|italy|milan|rome|poland|warsaw|ireland|dublin|austria|vienna|switzerland|zurich|belgium|brussels|sweden|stockholm|denmark|copenhagen|finland|helsinki|norway|oslo|portugal|lisbon|czech|prague|\bita\b|\bpol\b|\beu\b"),
    ("EMEA", r"emea"),
    ("APAC", r"apac|asia|singapore|japan|tokyo|india|australia|sydney|china|hong kong|korea|taiwan|new zealand|vietnam|thailand|indonesia|philippines|malaysia"),
    ("LATAM", r"latam|brazil|mexico|argentina|colombia|chile|peru|costa rica"),
    ("Africa", r"africa|nigeria|kenya|egypt|ghana"),
]
REGION_ORDER = ["United Kingdom", "Germany", "Europe", "EMEA", "Canada", "APAC", "LATAM", "Africa", "Remote, worldwide"]

MONEY = re.compile(
    r"[$€£]\s?\d{2,3}[,.]\s?\d{3}(?:\s?[-–—to]+\s?[$€£]?\s?\d{2,3}[,.]\s?\d{3})?"
    r"|\d{2,3}[,.]\d{3}\s?(?:€|eur|euros?|£|gbp|usd|dollars?)"
    r"|[$€£]\s?\d{2,3}k(?:\s?[-–—to]+\s?[$€£]?\s?\d{2,3}k)?"
    r"|\d{2}\.000(?:\s?[-–—bis]+\s?\d{2}\.000)?\s?(?:€|eur|euro)",
    re.I,
)


US_POSTAL = set("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())
# Country codes that collide with US state codes when a lane writes "Remote - DE".
US_POSTAL_AMBIGUOUS = {"DE", "IN", "CA", "IL", "GA", "AR", "CO", "PA", "VA", "MD", "MT", "WA", "ID"}


def us_postal_signal(text):
    """Workday-style locations such as Remote-MO or Remote, TX are US-only even
    though the word Remote alone reads as worldwide."""
    s = text or ""
    for m in re.finditer(r"remote[\s_-]*-\s*([A-Za-z]{2})\b", s, re.I):
        code = m.group(1).upper()
        if code in US_POSTAL and code not in US_POSTAL_AMBIGUOUS and not re.search(r"-\s", m.group(0)):
            return True
    for m in re.finditer(r",\s*([A-Z]{2})\b", s):
        if m.group(1) in US_POSTAL and m.group(1) not in US_POSTAL_AMBIGUOUS:
            return True
    return False


US_SIGNAL = re.compile(
    r"united states|\busa\b|u\.s\.|\bus only\b|alabama|alaska|arizona|arkansas|california|colorado|connecticut|"
    r"delaware|florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|"
    r"massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|"
    r"new mexico|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
    r"south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|"
    r"nyc|new york|san francisco|los angeles|chicago|boston|austin|seattle|denver|atlanta|dallas|miami|"
    r"philadelphia|phoenix|houston|washington d\.?c\.?|west coast", re.I,
)

# Postings the sweep labelled "Remote, worldwide" but whose own advert says US-only.
# Keep this list for the day the guard below cannot read the page.
US_ONLY_URLS = {
    "https://careers.airbnb.com/positions/7662244",
    "https://careers.airbnb.com/positions/7107054",
    # EQT tax roles apply through a US form (OMB burden statement) and the
    # advert works on US international tax filings; location just says Remote.
    "https://job-boards.greenhouse.io/eqtcorporation/jobs/5486035008",
    "https://job-boards.greenhouse.io/verkada/jobs/5313949007",
    "https://job-boards.greenhouse.io/discord/jobs/8649856002",
    "https://jobs.ashbyhq.com/posthog/a1639467-d34d-4817-835a-b4b5be320129",
    "https://www.asana.com/jobs/apply/8447897",
    "https://www.adzuna.co.uk/jobs/details/5990354155",
    "https://www.adzuna.co.uk/jobs/details/5990354198",
    "https://www.adzuna.co.uk/jobs/details/5991245977",
    "https://www.adzuna.co.uk/jobs/details/5991245980",
    "https://jobs.ashbyhq.com/clera/b801d846-77c6-490d-b095-099584c704f3",
    "https://jobs.ashbyhq.com/clera/7017bdbc-73ce-473d-bf0a-7e71a6570aa3",
    # "This position may be performed remotely from anywhere in the United States."
    "https://job-boards.greenhouse.io/eclinicalsolutions/jobs/5319168007",
    # US healthcare company; application form asks "Are you legally authorized
    # to work in the United States of America?" and the role needs 50% US travel.
    "https://job-boards.greenhouse.io/garnerhealth/jobs/6283917004",
}

# Whole Workday tenants that only hire in the United States. CareSource is a US
# Medicaid insurer and every one of its boards names a US city or state.
US_ONLY_HOSTS = {
    "caresource.wd1.myworkdayjobs.com",
}

# Employers whose board is entirely US and whose postings still carry a bare
# "Remote" location, which region_of() reads as "Remote, worldwide".
# 2027-01-01: Horace Mann (NYSE: HMN) is a US insurer; its Greenhouse board
# lists 16 jobs, 13 of them "Remote", the rest named US states (MA/ME/CT/NH,
# Cherry Hill NJ, Plano TX, "Regional Agent - IL, OH, OK"). The two roles that
# took free slots (AVP Marketing Strategy & Analytics, Compliance Examiner -
# Broker Dealer) had USD pay bands, a California privacy notice, FINRA/SEC and
# US state regulation duties and "4,100 school districts nationwide" copy. No
# non-US place anywhere in the adverts. Lowercased company name.
US_ONLY_COMPANIES = {
    "horace mann",
}

# Same role, different ad copy. Keep the newer posting.
SUPPRESS_URLS = {
    "https://www.adzuna.co.uk/jobs/details/5985620464",
    "https://www.adzuna.co.uk/jobs/land/ad/5990991008",
    "https://www.adzuna.co.uk/jobs/land/ad/5991284631",
    # 2026-12-12: the advert page says only "Remote", but the Greenhouse board
    # API names the office "United States - Remote". It took a free slot before
    # the office check existed, and it does not belong in the paid list either.
    "https://job-boards.greenhouse.io/defenseunicorns/jobs/5265009007",
    # 2026-12-25: Restricted to US citizens / US security clearance holders.
    # Capital Technology Group says "applicants MUST BE US Citizens"; Axle's
    # application asks about eligibility for a US Government Security
    # Clearance and offers 401(k) and FSA benefits. All three took free slots
    # because page_verdict did not match their wording.
    "https://boards.greenhouse.io/capitaltg/jobs/5336720007",
    "https://job-boards.greenhouse.io/axle/jobs/5336665007",
    "https://job-boards.greenhouse.io/axle/jobs/5326314007",
    # 2026-12-25: AllTrails says "looking for a U.S.-based Outdoor Data
    # Operations Contractor"; Guild Garage Group is a US LLC with USD pay,
    # US Central/Mountain time zones and ADA/AA/EOE wording, no non-US mention.
    "https://jobs.lever.co/alltrails/d7389e57-253f-4e10-9fd7-cc4eac13e6d1",
    "https://job-boards.greenhouse.io/guildgaragegroup/jobs/4568778009",
    # 2027-01-01: the two Horace Mann roles that took free slots today on a bare
    # "Remote" location (seen US_ONLY_COMPANIES). Listed here as well so the
    # ledger of past-published links shows why they went.
    "https://job-boards.greenhouse.io/horacemannservicecorporation/jobs/6188872004",
    "https://job-boards.greenhouse.io/horacemannservicecorporation/jobs/6115922004",
    # 2027-01-01: Alpaca "Account Executive - US" (Greenhouse office "Remote -
    # North America", closes business "across the United States", FINRA Series 7,
    # travel across the US, candidates in Austin, Chicago or New York) and
    # Definitive Healthcare "Account Executive, Agency Partnerships" (Greenhouse
    # office Framingham MA, US 401(k), California/Colorado/NYC/Washington pay
    # notices) both reached paid under "Other"/"Remote, worldwide".
    "https://job-boards.greenhouse.io/alpaca/jobs/6294566004",
    "https://job-boards.greenhouse.io/definitivehc/jobs/6211248004",
    # 2027-01-01: Adzuna UK lists jobs from other countries. adzuna_says_us()
    # no longer finds the location on these pages (the job dict / ui-location
    # markup it reads is gone), so the sweep's "UK" label let them through to
    # the paid list. Each detail page header names the country, read in Brave:
    # "REMOTE <company> United States". These 11 say United States.
    "https://www.adzuna.co.uk/jobs/details/6023109467",  # Deluxe
    "https://www.adzuna.co.uk/jobs/details/6025721977",  # All State
    "https://www.adzuna.co.uk/jobs/details/6022389642",  # CannonDesign
    "https://www.adzuna.co.uk/jobs/details/6024997413",  # AlphaX
    "https://www.adzuna.co.uk/jobs/details/6027095726",  # 3Cloud
    "https://www.adzuna.co.uk/jobs/details/6021380516",  # CDW
    "https://www.adzuna.co.uk/jobs/details/6020324755",  # ATEC Spine
    "https://www.adzuna.co.uk/jobs/details/6024997480",  # Walmart
    "https://www.adzuna.co.uk/jobs/details/6024997491",  # Data Systems Analysts Inc
    "https://www.adzuna.co.uk/jobs/details/6025721562",  # Guidehouse
    "https://www.adzuna.co.uk/jobs/details/6020325367",  # Optiv
    # 2027-01-01: the page says "this job is no longer available".
    "https://www.adzuna.co.uk/jobs/details/6020324808",  # CARTO
    # 2027-01-01, second pass: the remaining Adzuna UK rows whose detail page
    # header reads "REMOTE <company> United States" (read in Brave once the
    # rate limit cleared). All from the freehire_adzuna lane labelled "UK".
    "https://www.adzuna.co.uk/jobs/details/6025721877",  # Palo Alto Networks
    "https://www.adzuna.co.uk/jobs/details/6021380352",  # Cigna
    "https://www.adzuna.co.uk/jobs/details/6027095794",  # SHI (VMware)
    "https://www.adzuna.co.uk/jobs/details/6021380534",  # SHI (Network)
    "https://www.adzuna.co.uk/jobs/details/6026596519",  # T Mobile
    "https://www.adzuna.co.uk/jobs/details/6021380520",  # RELX
    "https://www.adzuna.co.uk/jobs/details/6020324932",  # NCR Atleos
    "https://www.adzuna.co.uk/jobs/details/6024568555",  # Cigna
    "https://www.adzuna.co.uk/jobs/details/6021380521",  # CrowdStrike
    "https://www.adzuna.co.uk/jobs/details/6021940061",  # Constellation Software
    "https://www.adzuna.co.uk/jobs/details/6024997171",  # Guidehouse
    "https://www.adzuna.co.uk/jobs/details/6021380403",  # Walmart
    # 2027-01-01: "this job is no longer available".
    "https://www.adzuna.co.uk/jobs/details/6023432335",  # Lucanet Group
    # 2027-01-01, third pass: same Adzuna UK lane, detail page header says
    # United States (read in Brave; GE Vernova UK, NVIDIA Australia, Broadcom
    # UK, Pfizer China, LHH / VIQU / Tempting London or Hampshire are kept).
    "https://www.adzuna.co.uk/jobs/details/6021380404",  # Walmart
    "https://www.adzuna.co.uk/jobs/details/6020324517",  # Bentley Systems
    "https://www.adzuna.co.uk/jobs/details/6025721973",  # ModMed
    "https://www.adzuna.co.uk/jobs/details/6026595961",  # Postpartum Support International
    "https://www.adzuna.co.uk/jobs/details/6025721700",  # Unisys
    "https://www.adzuna.co.uk/jobs/details/6021380465",  # SS&C Technologies
    "https://www.adzuna.co.uk/jobs/details/6020325365",  # SS&C Technologies
    "https://www.adzuna.co.uk/jobs/details/6021380464",  # SS&C Technologies
    "https://www.adzuna.co.uk/jobs/details/6020324834",  # Ciena
    # 2027-01-01, fourth pass: same Adzuna UK lane, header says United States.
    "https://www.adzuna.co.uk/jobs/details/6026036352",  # 24 Mag
    "https://www.adzuna.co.uk/jobs/details/6026596654",  # Corro Health
    "https://www.adzuna.co.uk/jobs/details/6020325142",  # Key Bank
    # 2027-01-01, fifth pass: PTC and Everway arrived in the 18:15 run and the
    # detail page header says United States for both. Removed from the 18:15
    # list by hand before publishing (paid 240 -> 238, new 14 -> 12).
    "https://www.adzuna.co.uk/jobs/details/6025722010",  # PTC
    "https://www.adzuna.co.uk/jobs/details/6026595939",  # Everway
    # 2027-01-02: Zayo's Long Haul Technician III postings for Paris, TN and
    # Brazil, IN. US-only Workday roles whose place names collided with Paris
    # (France) and Brazil (country), so they reached paid under Europe/LATAM.
    "https://zayo.wd1.myworkdayjobs.com/en-us/zayo_careers/job/remote---tn/long-haul-technician-iii---paris--tn_r0017960",
    "https://zayo.wd1.myworkdayjobs.com/en-us/zayo_careers/job/remote---in/long-haul-technician-iii---brazil--in_r0017959",
}

# Free slots need positive proof of non-US; a worldwide row from a provider with
# no country field that the page check can only fail to refute is not proof
# enough to stand behind in the free ten. These keep their paid slot but never
# take a free one. 2026-12-23: Databento VP of Design (Greenhouse location
# "Remote", ad says "Based in or able to work in North American time zones",
# USD pay, 401(k) matching) was picked on page_verdict's not-US answer. It is
# not US-only, so it stays in paid under Remote, worldwide.
FREE_SKIP_URLS = {
    "https://job-boards.greenhouse.io/databento/jobs/8501070",
}

_PAGE_US_CACHE = {}
_ASHBY_CACHE = {}
_ADZUNA_CACHE = {}
_ADZUNA_LOCATION = {}
ADZUNA_LOCATIONS_FILE = os.path.join(DATA, "adzuna_locations.json")


def _load_adzuna_locations():
    try:
        with open(ADZUNA_LOCATIONS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


# Browser-verified Adzuna detail locations (CloudFront 403s urllib; see
# adzuna_cache.py). Cached entries are authoritative: ok = detail location,
# dead/error/no_location = cannot prove non-US, suppress from public lists.
_ADZUNA_SAVED = _load_adzuna_locations()
_GH_CACHE = {}
_WD_CACHE = {}
_PAGE_BLOCK_CACHE = {}
PAGE_CACHE_FILE = os.path.join(DATA, "page_verdicts.json")
_PAGE_DISK = {}
_PAGE_DISK_LOADED = {"done": False}

US_PAGE_SIGNAL = re.compile(
    r"remotely (?:from|within) (?:anywhere in )?the (?:united states|u\.s\.)|"
    r"remote within the (?:united states|u\.s\.)|"
    r"must (?:be |live |reside ){0,2}(?:located |based )?in the (?:united states|u\.s\.)|"
    r"this (?:position|role|job) (?:is|will be) (?:based|located) in the (?:united states|u\.s\.)|"
    r"open (?:only )?to (?:candidates|applicants) (?:located|residing) in the (?:us|united states)|"
    r"authorized to work in the (?:united states|us)(?!\w)|"
    r"must be (?:a |an )?(?:us|u\.s\.|united states) citizens?\b|"
    r"us citizens? only\b|"
    r"(?:us|u\.s\.) government security clearance\b|"
    r"\bu\.?s\.?[- ]based\b|"
    r"us[- ]only\b",
    re.I,
)


def adzuna_says_us(url):
    """Adzuna UK lists jobs from other countries. The detail page names the country."""
    if url in _ADZUNA_CACHE:
        return _ADZUNA_CACHE[url]
    saved = _ADZUNA_SAVED.get(url)
    if isinstance(saved, dict):
        status = saved.get("status")
        location = (saved.get("location") or "").strip()
        if status == "ok" and location:
            _ADZUNA_LOCATION[url] = location
            result = bool(re.search(r"\bUnited States\b|\bUSA\b|\bUS\b", location, re.I)) or region_of(location) == "United States"
            _ADZUNA_CACHE[url] = result
            return result
        if status in ("dead", "error", "no_location"):
            # Unproven or dead Adzuna pages never enter the public lists.
            _ADZUNA_LOCATION[url] = ""
            _ADZUNA_CACHE[url] = True
            return True
    result = False
    raw = ""
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-GB,en;q=0.9",
                    "Referer": "https://www.adzuna.co.uk/",
                },
            )
            raw = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 410:
                result = True
                break
            if attempt < 2:
                time.sleep(5 + attempt * 5)
        except Exception:
            if attempt < 2:
                time.sleep(5 + attempt * 5)
    if raw:
        if "Cannot find page" in raw:
            result = True
        block = re.search(r"job_desc_modal_details\s*=\s*\{(.*?)\}", raw, re.S)
        location = ""
        if block:
            found = re.search(r'location\s*:\s*"([^"]*)"', block.group(1))
            if found:
                location = found.group(1)
        if not location:
            found = re.search(r"ui-location[^>]*>\s*<span>(.*?)</span>", raw, re.S)
            if found:
                location = re.sub(r"<[^>]+>", " ", found.group(1))
        if re.search(r"\bUnited States\b|\bUS\b", location, re.I):
            result = True
        _ADZUNA_LOCATION[url] = location
    _ADZUNA_CACHE[url] = result
    return result


def adzuna_country_proven(url):
    """True only when the Adzuna detail page named a location that resolves to
    a real non-US region. A 403 leaves no location, "Remote" alone is the weak
    claim the free rule exists to reject, and on 2026-12-11 a Pearson Carter
    row reached a free slot on exactly that: the lane said "UK", the advert
    page said "Remote", and the failed gate fetch was read as clean."""
    if url not in _ADZUNA_CACHE:
        adzuna_says_us(url)
    location = (_ADZUNA_LOCATION.get(url) or "").strip()
    if not location:
        return False
    reg = region_of(location)
    return reg not in (None, "United States", "Remote, worldwide")


def greenhouse_region(url):
    """Resolve a Greenhouse posting from the board API's office names.

    The advert page can say only "Remote" while offices[].name says "United
    States - Remote". On 2026-12-12 a Defense Unicorns role took a free slot
    that way. A mixed list with at least one real non-US region is "other";
    all-US offices are "us"; anything else is "unknown" and cannot fill a
    free slot without the page check."""
    match = re.match(
        r"https?://(?:job-boards|boards)\.(?:eu\.)?greenhouse\.io/([^/]+)/jobs/(\d+)",
        url or "",
        re.I,
    )
    if not match:
        return "unknown"
    board, job_id = match.group(1), match.group(2)
    key = (board, job_id)
    if key not in _GH_CACHE:
        data = None
        try:
            req = urllib.request.Request(
                "https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % (board, job_id),
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0", "Accept": "application/json"},
            )
            data = json.loads(urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace"))
        except Exception:
            data = None
        _GH_CACHE[key] = data
    data = _GH_CACHE[key]
    if not data:
        return "unknown"
    places = [((data.get("location") or {}).get("name") or "")]
    for office in data.get("offices") or []:
        if office.get("name"):
            places.append(office["name"])
    regions = [region_of(p) for p in places if str(p).strip()]
    if "United States" in regions:
        real = [r for r in regions if r not in (None, "United States", "Remote, worldwide", "Other")]
        return "other" if real else "us"
    real = [r for r in regions if r not in (None, "Remote, worldwide", "Other")]
    return "other" if real else "unknown"


def ashby_region_proof(url):
    """Resolve an Ashby posting to "us", "other" or "unknown" from the board
    API. The address is often blank even when the job names its region, so the
    location and secondaryLocations are read too. A bare "Remote" resolves to
    Remote, worldwide, which proves nothing about the US: on 2026-12-11 the
    Camunda EMEA role was dropped because only the blank country was read."""
    match = re.match(r"https?://jobs\.ashbyhq\.com/([^/]+)/([^/?#]+)", url or "", re.I)
    if not match:
        return "unknown"
    board, job_id = match.group(1), match.group(2)
    ashby_says_us(url)
    job = _ASHBY_CACHE.get(board, {}).get(job_id)
    if not job:
        return "unknown"
    places = []
    code = ((job.get("address") or {}).get("postalAddress") or {}).get("addressCountry", "")
    if code:
        places.append(str(code))
    if job.get("location"):
        places.append(str(job["location"]))
    for sec in job.get("secondaryLocations") or []:
        if sec.get("location"):
            places.append(str(sec["location"]))
        sec_code = ((sec.get("address") or {}).get("postalAddress") or {}).get("addressCountry", "")
        if sec_code:
            places.append(str(sec_code))
    regions = [region_of(p) for p in places if p.strip()]
    if "United States" in regions:
        return "us"
    real = [r for r in regions if r and r not in ("United States", "Remote, worldwide", "Other")]
    if real:
        return "other"
    return "us" if ashby_says_us(url) else "unknown"


def ashby_says_us(url):
    """Ashby publishes the job's address country and description in its board API."""
    match = re.match(r"https?://jobs\.ashbyhq\.com/([^/]+)/([^/?#]+)", url or "", re.I)
    if not match:
        return False
    board, job_id = match.group(1), match.group(2)
    if board not in _ASHBY_CACHE:
        jobs = {}
        try:
            req = urllib.request.Request(
                "https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=false" % board,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0", "Accept": "application/json"},
            )
            data = json.loads(urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace"))
            jobs = {j.get("id"): j for j in (data.get("jobs") or [])}
        except Exception:
            jobs = {}
        _ASHBY_CACHE[board] = jobs
    job = _ASHBY_CACHE[board].get(job_id)
    if not job:
        return False
    country = ((job.get("address") or {}).get("postalAddress") or {}).get("addressCountry", "")
    # Ashby returns either the code (US) or the full name (United States),
    # depending on the board. Both mean the same thing, and Talkiatry and Kin
    # slipped into the 2026-12-08 free list because only the code was handled.
    if re.sub(r"[^a-z]", "", str(country).lower()) in (
        "us", "usa", "unitedstates", "unitedstatesofamerica",
    ):
        return True
    description = "%s %s" % (job.get("descriptionPlain") or "", job.get("descriptionHtml") or "")
    return bool(re.search(
        r"remote within the (?:united states|u\.s\.)|eligible central u\.s\.|"
        r"must be based in the (?:us|united states)|authorized to work in the (?:us|united states)|"
        r"remote within the us\b",
        description,
        re.I,
    ))


def page_says_us(url):
    """Airbnb posts generic 'Remote' in the sweep but names the country in the ad."""
    if url in _PAGE_US_CACHE:
        return _PAGE_US_CACHE[url]
    result = False
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0"},
        )
        raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace")
        text = re.sub(r"<script.*?</script>", " ", raw, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text)
        result = bool(re.search(r"this position is us\b|us\s*-\s*remote eligible", text, re.I))
    except Exception:
        result = False
    _PAGE_US_CACHE[url] = result
    return result


def workday_country(url):
    """Workday job pages carry JSON-LD with the job's country. The sweep only
    sees location "Remote" for most Workday rows, which is how CareSource, a
    US Medicaid insurer hiring in Dayton, reached the 2026-12-08 free list.

    Returns "us", "other" or "unknown". Workday rate-limits hard, so a failed
    fetch is unknown, never US: the caller keeps the role in the paid list but
    strips its worldwide label, which keeps it out of the free ten without
    pretending a Swiss or German role is American.
    """
    if url in _WD_CACHE:
        return _WD_CACHE[url]
    _WD_CACHE[url] = _fetch_workday_country(url)
    return _WD_CACHE[url]


def _fetch_workday_country(url):
    for attempt in range(4):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0",
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            raw = urllib.request.urlopen(req, timeout=10).read().decode("utf-8", "replace")
            found = re.search(r'"addressCountry"\s*:\s*"([^"]+)"', raw)
            if not found:
                found = re.search(
                    r'"applicantLocationRequirements"\s*:\s*\{[^{}]*"name"\s*:\s*"([^"]+)"', raw
                )
            if not found:
                return "unknown"
            country = re.sub(r"[^a-z]", "", found.group(1).lower())
            if country in ("us", "usa", "unitedstates", "unitedstatesofamerica"):
                return "us"
            return "other" if country else "unknown"
        except urllib.error.HTTPError:
            # 429 and friends will not improve on an immediate retry.
            return "unknown"
        except Exception:
            if attempt < 3:
                time.sleep(min(2 + attempt * 2, 6))
    return "unknown"


def _wd_candidate(r):
    """Cheap pre-filter for the Workday country check, kept in sync with the
    guards in eligible()."""
    if str(r.get("remote")) != "1":
        return False
    url = (r.get("url") or "").strip()
    if "myworkdayjobs.com" not in url:
        return False
    if us_only_title(r.get("title")) or us_only_title(r.get("location")):
        return False
    if us_postal_signal(r.get("location")):
        return False
    return region_of(r.get("location"), r.get("title")) in ("Remote, worldwide", "Other")


def prefetch_workday(rows):
    """One HTTP request per ambiguous Workday row, hundreds a day, so run them
    concurrently. Four workers keeps Workday's rate limiter from answering 429
    to everything. Verdicts are cached on disk because a posting's country does
    not change once published."""
    load_wd_cache()
    urls = [r["url"].strip() for r in rows if _wd_candidate(r) and r["url"].strip() not in _WD_CACHE]
    if not urls:
        return
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_fetch_workday_country, urls))
    for url, result in zip(urls, results):
        _WD_CACHE[url] = result
    save_wd_cache()


WD_CACHE_FILE = os.path.join(DATA, "workday_country.json")


def load_wd_cache():
    if _WD_CACHE or not os.path.exists(WD_CACHE_FILE):
        return
    try:
        _WD_CACHE.update(json.loads(open(WD_CACHE_FILE, encoding="utf-8").read()))
    except Exception:
        pass


def save_wd_cache():
    # "unknown" is a rate-limit answer, not a fact about the posting, so it is
    # kept out of the cache and retried on the next run.
    try:
        stable = {k: v for k, v in _WD_CACHE.items() if v != "unknown"}
        with open(WD_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(stable, f, ensure_ascii=False, indent=0)
    except Exception:
        pass


def load_page_cache():
    if _PAGE_DISK_LOADED["done"]:
        return
    _PAGE_DISK_LOADED["done"] = True
    if not os.path.exists(PAGE_CACHE_FILE):
        return
    try:
        loaded = json.loads(open(PAGE_CACHE_FILE, encoding="utf-8").read())
        if isinstance(loaded, dict):
            _PAGE_DISK.update(loaded)
    except Exception:
        pass


def save_page_cache():
    # Same rule as the Workday cache: "unknown" is a failed fetch, not a fact
    # about the posting, so only answered verdicts are written to disk.
    try:
        stable = {k: v for k, v in _PAGE_DISK.items() if v in ("us", "other")}
        with open(PAGE_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(stable, f, ensure_ascii=False, indent=0)
    except Exception:
        pass


def _page_candidate(r):
    """Rows that would be labelled "Remote, worldwide" or "Other" and whose
    provider has no structured country field, so the advert page is the only
    evidence."""
    if str(r.get("remote")) != "1":
        return False
    url = (r.get("url") or "").strip()
    if not url or any(h in url for h in ("jobs.ashbyhq.com", "adzuna.", "myworkdayjobs.com", "careers.airbnb.com")):
        return False
    if us_only_title(r.get("title")) or us_only_title(r.get("location")):
        return False
    if us_postal_signal(r.get("location")):
        return False
    return region_of(r.get("location"), r.get("title")) in ("Remote, worldwide", "Other")


def prefetch_pages(rows):
    """Same idea as the Workday prefetch: read the world-wide-labelled adverts
    concurrently once, then the filter loop reads the cache. Thresholded
    verdicts persist in page_verdicts.json so a flaky afternoon does not
    re-open pages that were already answered."""
    load_page_cache()
    urls = [r["url"].strip() for r in rows if _page_candidate(r) and r["url"].strip() not in _PAGE_BLOCK_CACHE]
    if not urls:
        return
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda u: page_verdict(u, retry_unknown=True), urls))
    for url, result in zip(urls, results):
        _PAGE_BLOCK_CACHE[url] = result
    retry_urls = [u for u, r in zip(urls, results) if r == "unknown"]
    if retry_urls:
        # A burst of failed fetches (connection resets, soft rate limits) reads
        # as "unknown", which keeps a worldwide row that is really US-only.
        # Pause for the limiter to cool down, then retry the stragglers one at
        # a time so they do not collide again.
        time.sleep(8)
        for u in retry_urls:
            _PAGE_BLOCK_CACHE.pop(u, None)
            _PAGE_BLOCK_CACHE[u] = page_verdict(u, retry_unknown=True)
            time.sleep(0.4)
    save_page_cache()


def page_verdict(url, retry_unknown=False):
    """The advert itself can name a US-only restriction that the sweep's
    location field misses. Only strong location phrases count: "United States"
    on its own appears in equal-opportunity boilerplate on almost every US
    company page, including genuinely global roles.

    Returns "us", "other" or "unknown". The three-way answer matters because
    a failed fetch must not read as "not US": on 2026-12-09 Garner Health
    (a US-only role) took a free slot after its page returned nothing during
    the concurrent prefetch. A free slot needs positive proof, and so does a
    paid "Other" row; a worldwide row keeps its place without one."""
    cached = _PAGE_BLOCK_CACHE.get(url)
    if cached is not None and not (retry_unknown and cached == "unknown"):
        return cached
    if cached is None:
        load_page_cache()
        disk = _PAGE_DISK.get(url)
        if disk in ("us", "other"):
            _PAGE_BLOCK_CACHE[url] = disk
            return disk
    result = "unknown"
    attempts = 4 if retry_unknown else 1
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0",
                    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            raw = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "replace")
            text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S | re.I)
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text)
            result = "us" if US_PAGE_SIGNAL.search(text) else "other"
            break
        except Exception:
            result = "unknown"
            if attempt < attempts - 1:
                time.sleep(min(1.5 + attempt * 1.5, 5))
    _PAGE_BLOCK_CACHE[url] = result
    if result in ("us", "other"):
        load_page_cache()
        _PAGE_DISK[url] = result
    return result


def page_us_only(url):
    return page_verdict(url) == "us"


def region_of(loc, title=""):
    s = " %s " % str(loc or "").lower()
    # "New South Wales" contains "wales", which the UK rule caught, so an
    # Alcon job in remote New South Wales was published as United Kingdom on
    # 2026-12-09. Australian states are settled before the country rules run.
    if re.search(
        r"new south wales|queensland|tasmania|western australia|south australia"
        r"|\bvictoria\b(?!\s*,?\s*(?:bc\b|b\.c\.|british columbia|canada))",
        s,
    ):
        return "APAC"
    for label, pattern in REGION_RULES:
        if re.search(pattern, s):
            return label
    # A place named in the title settles it when the location field is vague:
    # "B2B Marketing - India" arrived with location "Remote" and was labelled
    # worldwide. US titles are already dropped by us_only_title, so the US
    # rule is not reused here (it would match the word "us").
    t = " %s " % str(title or "").lower()
    for label, pattern in REGION_RULES:
        if label != "United States" and re.search(pattern, t):
            return label
    # Only a bare remote/anywhere/worldwide value earns the worldwide label.
    # "Remote - Islamabad" or "Pakistan - Remote" names a country we do not
    # map, and calling that worldwide is how Pakistan-only roles crept into
    # the free shortlist on 2026-12-08.
    if re.fullmatch(
        r"\s*(?:remote|anywhere|worldwide|global)"
        r"(?:\s*[-/|,]\s*(?:remote|anywhere|worldwide|global))?\s*",
        str(loc or "").strip().lower(),
    ):
        return "Remote, worldwide"
    if re.search(r"remote|anywhere|worldwide|global", s):
        return "Other"
    return None


def us_only_title(title):
    """A title naming a US state or city is a strong US-only signal even when
    the location text just says Remote. Err toward excluding: the list's
    promise is eligibility, not completeness."""
    return bool(US_SIGNAL.search(title or ""))


def has_pay(r):
    blob = "%s %s %s %s" % (r.get("title") or "", r.get("location") or "",
                            r.get("source") or "", r.get("url") or "")
    return bool(MONEY.search(blob))


def eligible(csv_path, as_of):
    """Fresh (<=7d), remote, non-US rows with region, from one snapshot."""
    out = []
    with open(csv_path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    prefetch_workday(rows)
    prefetch_pages(rows)
    for r in rows:
        if str(r.get("remote")) != "1":
            continue
        if us_only_title(r.get("title")) or us_only_title(r.get("location")):
            continue
        if us_postal_signal(r.get("location")):
            continue
        url = (r.get("url") or "").strip()
        if url in US_ONLY_URLS:
            continue
        if url in SUPPRESS_URLS:
            continue
        if re.sub(r"^https?://", "", url).split("/")[0].lower() in US_ONLY_HOSTS:
            continue
        if (r.get("company") or "").strip().lower() in US_ONLY_COMPANIES:
            continue
        if "careers.airbnb.com" in url and page_says_us(url):
            continue
        if "jobs.ashbyhq.com" in url and ashby_says_us(url):
            continue
        if "adzuna." in url and adzuna_says_us(url):
            continue
        # never publish corrupted text: some sweep lanes bake in mojibake
        if "\ufffd" in ((r.get("title") or "") + (r.get("location") or "") + (r.get("company") or "")):
            continue
        reg = region_of(r.get("location"), r.get("title"))
        if "adzuna." in url and (_ADZUNA_LOCATION.get(url) or "").strip():
            # Adzuna's UK lane can carry Canadian, Australian or US adverts;
            # the detail-page location is the proof. Use it for the section.
            reg = region_of(_ADZUNA_LOCATION[url])
        if reg is None or reg == "United States":
            continue
        # "Remote" with no country is the weakest claim in the list, so read
        # the advert before standing behind it. Structured providers were
        # already checked above.
        if reg == "Remote, worldwide" and not any(
            h in url for h in ("jobs.ashbyhq.com", "adzuna.", "myworkdayjobs.com", "careers.airbnb.com")
        ):
            if page_us_only(url):
                continue
        # Workday's JSON-LD names the country when the location field does not.
        if "myworkdayjobs.com" in url and reg in ("Remote, worldwide", "Other"):
            verdict = workday_country(url)
            if verdict == "us":
                continue
            if verdict != "other":
                reg = "Other"
        # "Other" is a role whose country the sweep could not read. It keeps a
        # paid slot only with positive proof that it is not US: a Workday
        # JSON-LD country or an advert page with no US-only phrase. Unknown is
        # not proof, so the row is dropped, exactly as for the free ten. On
        # 2026-12-09 the section was added without this rule and carried US
        # adverts whose location field never mapped (US Bank "Remote, CA").
        if reg == "Other":
            verdict = (workday_country(url) if "myworkdayjobs.com" in url
                       else page_verdict(url, retry_unknown=True))
            if verdict != "other":
                continue
        p = (r.get("posted") or "").strip()
        if not re.match(r"\d{4}-\d{2}-\d{2}$", p):
            continue
        age = (as_of - datetime.strptime(p, "%Y-%m-%d").date()).days
        if 0 <= age <= 7:
            out.append((r, p, age, reg, has_pay(r)))
    return out


def snapshot_dates():
    dates = []
    for p in glob.glob(os.path.join(DATA, "jobs_snapshot_*.csv")):
        m = re.search(r"(\d{4}-\d{2}-\d{2})", p)
        if m:
            dates.append((m.group(1), p))
    return sorted(dates)


SENT_FILE = os.path.join(DATA, "newsletter_sent.json")


def role_key(row):
    return (
        re.sub(r"[^a-z0-9]+", " ", (row.get("title") or "").lower()).strip(),
        re.sub(r"[^a-z0-9]+", " ", (row.get("company") or "").lower()).strip(),
    )


def url_key(u):
    """A posting keeps its URL when the title is reworded, so the ledger also
    matches on URL. Query strings and trailing slashes are ignored."""
    u = re.sub(r"[?#].*$", "", str(u or "").strip()).rstrip("/").lower()
    return u


def load_sent():
    if not os.path.exists(SENT_FILE):
        return {}
    try:
        data = json.loads(open(SENT_FILE, encoding="utf-8").read())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_sent(sent):
    with open(SENT_FILE, "w", encoding="utf-8") as f:
        json.dump(sent, f, ensure_ascii=False, indent=1)


def pick_order(rows):
    """Round-robin across regions (biggest regions first), pay-marked and
    freshest first within each region, as one flat list."""
    rows = dedupe_rows(rows)
    by_reg = defaultdict(list)
    for entry in rows:
        by_reg[entry[3]].append(entry)
    for reg in by_reg:
        by_reg[reg].sort(key=lambda e: (not e[4], e[2]))
    order = sorted(by_reg, key=lambda r: -len(by_reg[r]))
    picked = []
    i = 0
    while True:
        added = False
        for reg in order:
            if i < len(by_reg[reg]):
                picked.append(by_reg[reg][i])
                added = True
        if not added:
            break
        i += 1
    return picked


def pick_free(rows, cap=FREE_CAP):
    return pick_order(rows)[:cap]


def dedupe_rows(rows):
    """Drop the same role arriving through different boards or locations.

    The snapshot dedupes by URL, so one advert can still appear once per
    aggregator or once per location. Key on the normalised title and company,
    keep the first occurrence, and drop the repeats. A role that is genuinely
    open in three countries is still one job for the reader.
    """
    seen = set()
    out = []
    for entry in rows:
        row, _, _, region, _ = entry
        title = re.sub(r"[^a-z0-9]+", " ", (row.get("title") or "").lower()).strip()
        company = re.sub(r"[^a-z0-9]+", " ", (row.get("company") or "").lower()).strip()
        key = (title, company)
        if key in seen:
            continue
        seen.add(key)
        out.append(entry)
    return out


def render(entries, with_headers=True):
    lines = []
    if with_headers:
        by_reg = defaultdict(list)
        for e in entries:
            by_reg[e[3]].append(e)
        # Every region must appear or the count in the heading lies. "Other"
        # (country-locked or unmapped) used to be dropped silently: on
        # 2026-12-09 the paid post promised 665 roles and listed 490.
        order = list(REGION_ORDER) + sorted(
            (r for r in by_reg if r not in REGION_ORDER), key=lambda r: -len(by_reg[r])
        )
        for reg in order:
            if reg not in by_reg:
                continue
            label = "Other (country-locked or unmapped)" if reg == "Other" else reg
            lines.append("## %s (%d)" % (label, len(by_reg[reg])))
            lines.append("")
            for r, p, age, _, pay in by_reg[reg]:
                lines.append(entry_lines(r, p, pay))
            lines.append("")
    else:
        for r, p, age, reg, pay in entries:
            lines.append("- **%s** @ %s%s (%s, posted %s) - %s" % (
                (r.get("title") or "").strip(), (r.get("company") or "").strip(),
                " [pay shown]" if pay else "", reg, p, (r.get("url") or "").strip()))
        lines.append("")
    return "\n".join(lines)


def entry_lines(r, p, pay):
    title = (r.get("title") or "").strip()
    company = (r.get("company") or "").strip()
    loc = (r.get("location") or "").strip()[:60]
    url = (r.get("url") or "").strip()
    tag = " [pay shown]" if pay else ""
    return "- **%s** @ %s%s\n  %s | posted %s - %s" % (title, company, tag, loc, p, url)


def main():
    today = date.today().isoformat()
    snaps = snapshot_dates()
    today_path = next((p for d, p in snaps if d == today), None)
    if not today_path:
        raise SystemExit("need today's snapshot")

    full_rows = dedupe_rows(eligible(today_path, date.today()))
    sent = load_sent()
    sent_urls = {url_key(v.get("url")) for v in sent.values() if v.get("url")}
    new_rows = [
        entry for entry in full_rows
        if "|".join(role_key(entry[0])) not in sent
        and url_key(entry[0].get("url")) not in sent_urls
    ]
    # Country-locked roles stay in the paid list with an Other label but do not
    # take a free slot that a genuinely open role could use.
    free_rows = []
    picked_companies = Counter()
    for entry in pick_order([e for e in new_rows if e[3] != "Other"]):
        url = (entry[0].get("url") or "").strip()
        if url in FREE_SKIP_URLS:
            print("  dropped from free (weak proof): %s @ %s"
                  % ((entry[0].get("title") or "")[:50], entry[0].get("company")))
            continue
        company_key = (entry[0].get("company") or "").strip().lower()
        # Six Dyson roles took free slots on 2026-12-13 because the pool was
        # thin and every one of them proved out. A shortlist that repeats one
        # employer is padding, so a company gets at most two free slots a day.
        if picked_companies[company_key] >= 2:
            continue
        # A free slot has to be provable, not merely unrefuted. Structured
        # providers answer from their own country field when they answer at
        # all; a failure is unknown and cannot fill a slot. On 2026-12-11 an
        # Adzuna 403 and a Workday 429 both read as "not US" before this.
        if "myworkdayjobs.com" in url:
            verdict = workday_country(url)
        elif "greenhouse.io" in url and "/jobs/" in url:
            verdict = greenhouse_region(url)
            if verdict == "unknown":
                verdict = page_verdict(url, retry_unknown=True)
        elif "adzuna." in url:
            verdict = "other" if adzuna_country_proven(url) else "unknown"
        elif "jobs.ashbyhq.com" in url:
            verdict = ashby_region_proof(url)
        elif "careers.airbnb.com" in url:
            verdict = page_verdict(url, retry_unknown=True)
        else:
            verdict = page_verdict(url, retry_unknown=True)
        if verdict != "other":
            print("  dropped from free (%s): %s @ %s"
                  % (verdict, (entry[0].get("title") or "")[:50], entry[0].get("company")))
            continue
        free_rows.append(entry)
        picked_companies[company_key] += 1
        if len(free_rows) >= FREE_CAP:
            break
    # Proofs fetched during the pick are as good as the prefetch ones, but the
    # prefetch saves before this loop runs, so without this call a proved
    # Workday country was lost and the next day's audit called it unknown.
    save_wd_cache()
    save_page_cache()
    paid_rows = full_rows

    full_path = os.path.join(DATA, "newsletter_full_%s.csv" % today)
    with open(full_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=["title", "company", "location", "posted", "url", "region", "pay_shown"]
        )
        writer.writeheader()
        for row, posted, _age, region, pay in full_rows:
            writer.writerow({
                "title": row.get("title", ""),
                "company": row.get("company", ""),
                "location": row.get("location", ""),
                "posted": posted,
                "url": row.get("url", ""),
                "region": region,
                "pay_shown": "yes" if pay else "",
            })

    head = "# Remote jobs outside the US, %s" % date.today().strftime("%B %d, %Y")
    method_note = ""
    season_note = ""
    if "2026-12-22" <= today <= "2027-01-03":
        season_note = (
            "Festive note: updates will be sporadic over Christmas and New Year. "
            "I will be back to daily issues in the new year."
        )
    if today == "2026-11-27":
        method_note = (
            "Note: the sweep query pack narrowed today to mid-level and junior operations, "
            "implementation, solutions, support and data roles. The lower count is methodology, "
            "not the market."
        )
    n_pay_shown = sum(1 for e in paid_rows if e[4])
    intro_free = (
        "The shortlist below is today's free %d. Subscribers get every still-active remote role "
        "outside the US: that is **%d roles today, including %d new**, every posting linking to the "
        "original advert, pay shown where the ad shows it. "
        % (len(free_rows), len(paid_rows), len(new_rows))
    )

    free_body = render(free_rows, with_headers=False)
    combined = [
        head, "", intro_free, "",
        *([season_note, ""] if season_note else []),
        *([method_note, ""] if method_note else []),
        "## Today's free shortlist (%d new)" % len(free_rows), "",
        free_body.rstrip(),
        "",
        "=== PAYWALL: everything below goes in the paid section ===",
        "",
        "## All still-active roles (%d postings, %d new today)" % (len(paid_rows), len(new_rows)), "",
        render(paid_rows, with_headers=True).rstrip(),
        "",
        "---",
        "Method: [remote-job-engine](https://github.com/Reaver1000/remote-job-engine) sweeps 80+ public sources. "
        "The digest keeps remote postings whose recognised region is not the United States, posted within 7 days. "
        "No aggregator spam, no ghost-padding: everything here was live on an employer board this week. "
        "Subscribe for the daily issue: https://remotenotamerica.substack.com. "
        "Open archive of the free shortlists: https://github.com/Reaver1000/remote-jobs-outside-the-us",
        "",
    ]
    with open(os.path.join(DATA, "newsletter_%s.md" % today), "w", encoding="utf-8") as f:
        f.write("\n".join(combined))

    free_only = [
        head, "",
        "The daily free shortlist: %d new remote postings outside the US. "
        "Subscribers to the newsletter get every still-active remote role, %d today including %d new. "
        % (len(free_rows), len(paid_rows), len(new_rows)),
        *([season_note, ""] if season_note else []),
        *([method_note, ""] if method_note else []),
        "", "## Free shortlist (%s)" % today, "",
        free_body.rstrip(),
        "",
        "---",
        "Method: [remote-job-engine](https://github.com/Reaver1000/remote-job-engine) sweeps 80+ public sources. "
        "live dashboard: https://reaver1000-job-market-dashboard.static.hf.space; "
        "subscribe: https://remotenotamerica.substack.com",
        "",
    ]
    with open(os.path.join(DATA, "newsletter_free_%s.md" % today), "w", encoding="utf-8") as f:
        f.write("\n".join(free_only))

    for entry in new_rows:
        row = entry[0]
        key = "|".join(role_key(row))
        sent.setdefault(key, {
            "title": (row.get("title") or "").strip(),
            "company": (row.get("company") or "").strip(),
            "url": (row.get("url") or "").strip(),
            "first_sent": today,
        })
    save_sent(sent)

    print("new roles: %d | all still active: %d | free: %d" % (len(new_rows), len(paid_rows), len(free_rows)))
    print("pay-marked across both: %d" % n_pay_shown)
    print("wrote newsletter_%s.md, newsletter_free_%s.md, newsletter_full_%s.csv" % (today, today, today))


if __name__ == "__main__":
    main()
