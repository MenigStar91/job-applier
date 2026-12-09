"""Discover recent postings and optionally prepare one verified application."""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobs.discover import ROOT
from jobs.review import PRIVATE


def workflow_environment(path):
    environment = os.environ.copy()
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if not separator or not key.strip().isidentifier():
                raise ValueError("Expected KEY=value assignments in .env")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            environment.setdefault(key.strip(), value)
    return environment


def posting_time(value):
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value / 1000, timezone.utc)
        if isinstance(value, str) and "T" in value:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if timestamp.tzinfo is not None:
                return timestamp.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def fresh_postings(lines, now, hours):
    cutoff = now - timedelta(hours=hours)
    fresh = {}
    for line in lines:
        job = json.loads(line)
        posted = posting_time(job.get("posted_at"))
        if posted is not None and cutoff <= posted <= now:
            fresh[job["id"]] = {
                **{key: job[key] for key in ("id", "company", "title", "url", "score")},
                "posted_at": posted.isoformat(),
            }
    return sorted(fresh.values(), key=lambda job: (-job["score"], job["id"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=int, default=48)
    parser.add_argument("--job-id")
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--private-dir", type=Path, default=PRIVATE)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--no-ai", action="store_true")
    args = parser.parse_args()
    if args.hours < 1:
        parser.error("--hours must be positive")
    if args.submit and not args.job_id:
        parser.error("--submit requires --job-id")
    database = args.database or args.private_dir / "jobs.sqlite3"
    try:
        environment = workflow_environment(ROOT / ".env")
        discovery = [
            sys.executable, "-m", "jobs.discover", "--database", str(database),
            "--preferences", str(args.private_dir / "job-preferences.json"),
        ]
        if args.sources:
            discovery.extend(["--sources", str(args.sources)])
        result = subprocess.run(discovery, stdout=subprocess.PIPE, text=True, env=environment)
        jobs = fresh_postings(result.stdout.splitlines(), datetime.now(timezone.utc), args.hours)
        if result.returncode:
            print("Discovery reported a failure. Results may be incomplete.", file=sys.stderr)
        if not args.job_id:
            print(json.dumps(jobs, ensure_ascii=False, indent=2))
            return result.returncode
        if not any(job["id"] == args.job_id for job in jobs):
            parser.error("Selected posting was not verified in the current discovery window")
        mapping = args.mapping or args.private_dir / "employer-form.json"
        command = [
            sys.executable, "-m", "jobs.apply", args.job_id, "--mapping", str(mapping),
            "--private-dir", str(args.private_dir), "--database", str(database),
        ]
        if args.submit:
            command.append("--submit")
        if not args.no_ai:
            command.append("--allow-ai")
        return subprocess.run(command, env=environment).returncode
    except (OSError, ValueError, OverflowError, KeyError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
