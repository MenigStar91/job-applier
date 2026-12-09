"""Fetch public ATS feeds and rank postings against local preferences."""
import argparse
import concurrent.futures
import json
import re
import sqlite3
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true",
}
FAMILY = {
    "backend_engineering": re.compile(r"backend|back.end|distributed systems|microservices|server.side|platform engineering", re.I),
    "software_engineering": re.compile(r"software (?:engineer|development|developer)|\bSDE\b|design and (?:build|develop)|software systems", re.I),
    "data_engineering": re.compile(r"data engineer|data pipelines|data warehouse|\bETL\b|\bELT\b", re.I),
}
YEARS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:(?:[-–]|to)\s*\d+(?:\.\d+)?|\+)?\s*years?\b", re.I)
REVIEW_LEVEL = re.compile(r"\b(senior|staff|principal|lead|mts|ltms)\b", re.I)


class PostingText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data.strip())

    def handle_starttag(self, tag, attrs):
        if tag in {"li", "p", "br", "h1", "h2", "h3", "div"}:
            self.parts.append("\n")


def plain(value):
    parser = PostingText()
    parser.feed(value or "")
    return " ".join(parser.parts).strip()


def normalize(source, payload):
    provider = source["provider"]
    rows = payload if provider == "lever" else payload["data" if provider == "freehire" else "jobs"]
    for row in rows:
        if provider == "freehire":
            identifier = row["public_slug"]
            title, url = row["title"], row.get("apply_url") or row.get("url")
            if not url:
                continue
            location = row.get("location")
            description = plain(row.get("description"))
        elif provider == "greenhouse":
            title, url = row["title"], row["absolute_url"]
            location = (row.get("location") or {}).get("name")
            description = plain(row.get("content"))
            identifier = row["id"]
        elif provider == "lever":
            title, url = row["text"], row.get("applyUrl") or row["hostedUrl"]
            location = ", ".join(row["categories"].get("allLocations") or [row["categories"].get("location") or ""])
            description = "\n".join(filter(None, (row.get("descriptionPlain"), *(
                plain(item.get("text")) + "\n" + plain(item.get("content"))
                for item in row.get("lists", [])
            ))))
            identifier = row["id"]
        else:
            if row.get("isListed") is False:
                continue
            title, url = row["title"], row["applyUrl"]
            location = row.get("location")
            description = row.get("descriptionPlain") or plain(row.get("descriptionHtml"))
            identifier = row.get("id") or url
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username:
            continue
        yield {
            "id": f"freehire:{identifier}" if provider == "freehire" else f'{provider}:{source["board"]}:{identifier}',
            "company": row["company"] if provider == "freehire" else source["company"],
            "provider": provider,
            "title": title,
            "location": location or "",
            "workplaceType": row.get("workplaceType"),
            "description": description,
            "posted_at": row.get({
                "freehire": "posted_at",
                "greenhouse": "first_published",
                "lever": "createdAt",
                "ashby": "publishedAt",
            }[provider]),
            "url": url,
        }


def rank(job, preferences):
    description = job["description"]
    title = job["title"]
    evidence = []
    score = 0
    for family in preferences["roleFamilies"]:
        rule = FAMILY[family]
        match = rule.search(description)
        if match:
            evidence.append(f"{family}: {match.group()}")
            score += 3
        elif rule.search(title):
            evidence.append(f"{family}: title only")
            score += 1
    if not score:
        return "skip", 0, ["No matching role family"]

    configured_locations = preferences.get("locations", [])
    location = job["location"]
    source_remote = (job.get("workplaceType") or "").lower() == "remote"
    remote = source_remote or "remote" in location.lower()
    location_match = any(name.lower() in location.lower() for name in configured_locations)
    if location_match:
        score += 2
        evidence.append(f"Location matches: {location}")
    elif remote and preferences.get("allowRemote"):
        evidence.append("Remote eligibility needs verification")
    elif configured_locations and location:
        evidence.append(f"Location needs review: {location}")
    else:
        evidence.append("Location unavailable")

    years = preferences.get("candidateExperienceYears")
    required = []
    preferred = []
    section_is_preferred = False
    for line in re.split(r"[\n;]|\.(?=\s|$)", description):
        if re.match(r"\s*(?:preferred|nice to have|bonus)\b", line, re.I):
            section_is_preferred = True
        elif re.match(r"\s*(?:required|minimum|basic)\b", line, re.I):
            section_is_preferred = False
        for match in YEARS.finditer(line):
            context = line[max(0, match.start() - 55):match.end() + 85]
            if re.search(r"experience|professional|industry", context, re.I):
                is_preferred = section_is_preferred or re.search(r"\b(?:preferred|nice to have|bonus)\b", context, re.I)
                bucket = preferred if is_preferred else required
                bucket.append((float(match.group(1)), " ".join(context.split())))
    if preferred:
        evidence.append(f"Preferred experience evidence: {preferred[0][1]}")
    if required and years is not None:
        minimum, snippet = max(required, key=lambda entry: entry[0])
        evidence.append(f"Experience evidence: {snippet}")
        if minimum <= years:
            score += 2
        else:
            score -= 2
    else:
        evidence.append("Experience requirement needs review")
    if REVIEW_LEVEL.search(title):
        evidence.append("Title level needs company-specific verification")
    compensation = preferences.get("compensation", {})
    if compensation.get("minimumAnnualCtc") or compensation.get("minimumAnnualBase"):
        evidence.append("Verify annual base and total compensation")
    return "review", score, evidence


def fetch(source):
    provider = source["provider"]
    if provider == "freehire":
        filters = source["filters"]
        limit = filters.get("limit", 25)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
            raise ValueError("FreeHire limit must be an integer from 1 to 100")
        query = urlencode({**filters, "limit": limit}, doseq=True)
        url = f"https://freehire.me/api/v1/agent/jobs/search?{query}"
    else:
        url = FEEDS[provider].format(quote(source["board"], safe=""))
    request = Request(url, headers={"User-Agent": "job-applier/0.1", "Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        body = response.read(20_000_001)
    if len(body) > 20_000_000:
        raise ValueError("Feed exceeds size limit")
    return list(normalize(source, json.loads(body)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=ROOT / "data/job-sources.json")
    parser.add_argument("--preferences", type=Path, default=ROOT / ".private/job-preferences.json")
    parser.add_argument("--database", type=Path, default=ROOT / ".private/jobs.sqlite3")
    args = parser.parse_args()
    sources = json.loads(args.sources.read_text())["sources"]
    prefs = json.loads(args.preferences.read_text())
    if not sources:
        parser.error("Configure at least one source")
    args.database.parent.mkdir(parents=True, exist_ok=True)
    failures = 0
    with sqlite3.connect(args.database) as db, concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        db.execute("CREATE TABLE IF NOT EXISTS postings (id TEXT PRIMARY KEY, url TEXT NOT NULL, payload TEXT NOT NULL, seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        pending = {pool.submit(fetch, source): source for source in sources}
        for future in concurrent.futures.as_completed(pending):
            try:
                jobs = future.result()
            except (OSError, ValueError, KeyError, TypeError) as error:
                failures += 1
                print(f'{pending[future].get("company", "?")}: {error}', file=sys.stderr)
                continue
            with db:
                db.executemany(
                    """INSERT INTO postings (id, url, payload) VALUES (?, ?, ?)
                       ON CONFLICT(id) DO UPDATE SET url=excluded.url, payload=excluded.payload,
                       seen_at=CURRENT_TIMESTAMP""",
                    [(job["id"], job["url"], json.dumps(job)) for job in jobs],
                )
            for job in jobs:
                status, score, evidence = rank(job, prefs)
                if status == "review":
                    print(json.dumps({**job, "status": status, "score": score, "evidence": evidence}, ensure_ascii=False))
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
