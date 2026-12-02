"""Review stored postings and prepare a tailored application locally."""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from jobs.discover import ROOT, rank

PRIVATE = ROOT / ".private"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def shortlist(db, preferences, limit):
    candidates = []
    rows = db.execute("""
        SELECT postings.payload, postings.seen_at
        FROM postings
        LEFT JOIN reviews ON reviews.job_id = postings.id
        WHERE reviews.job_id IS NULL
    """)
    for payload, seen_at in rows:
        job = json.loads(payload)
        status, score, evidence = rank(job, preferences)
        if status == "review":
            candidates.append({
                **{key: job[key] for key in ("id", "company", "title", "location", "url")},
                "score": score,
                "evidence": evidence,
                "last_seen_at": seen_at,
            })
    return sorted(candidates, key=lambda item: (-item["score"], item["company"], item["title"], item["id"]))[:limit]


def resume_path(private, job_id):
    return private / "applications" / hashlib.sha256(job_id.encode()).hexdigest() / "resume.pdf"


def prepare(db, job, private):
    from jobs.resume import render

    pdf = resume_path(private, job["id"])
    draft = pdf.with_name("resume.pending.pdf")
    projects = render(load_json(private / "profile.json"), load_json(private / "application-profile.json"), job, draft)
    draft.replace(pdf)
    with db:
        db.execute("""
            INSERT INTO reviews (job_id, state) VALUES (?, 'prepared')
            ON CONFLICT(job_id) DO UPDATE SET state = 'prepared'
        """, (job["id"],))
    return {"id": job["id"], "state": "prepared", "url": job["url"], "resume": str(pdf), "projects": projects}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-dir", type=Path, default=PRIVATE)
    parser.add_argument("--database", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list").add_argument("--limit", type=int, default=20)
    commands.add_parser("prepare").add_argument("job_id")
    commands.add_parser("dismiss").add_argument("job_id")
    args = parser.parse_args()
    database = args.database or args.private_dir / "jobs.sqlite3"
    if not database.is_file():
        parser.error("Run jobs.discover first or select an existing discovery database")
    if args.command == "list" and args.limit < 1:
        parser.error("--limit must be positive")

    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS reviews (job_id TEXT PRIMARY KEY, state TEXT NOT NULL)")
        if args.command == "list":
            result = shortlist(db, load_json(args.private_dir / "job-preferences.json"), args.limit)
        else:
            row = db.execute("SELECT payload FROM postings WHERE id = ?", (args.job_id,)).fetchone()
            if row is None:
                parser.error("Job ID not found")
            if args.command == "prepare":
                result = prepare(db, json.loads(row[0]), args.private_dir)
            else:
                with db:
                    db.execute("""
                        INSERT INTO reviews (job_id, state) VALUES (?, 'dismissed')
                        ON CONFLICT(job_id) DO UPDATE SET state = 'dismissed'
                    """, (args.job_id,))
                result = {"id": args.job_id, "state": "dismissed"}
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
