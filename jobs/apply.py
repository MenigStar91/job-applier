"""Open and fill one prepared application using a verified employer mapping."""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright

from jobs.employer_form import application_form, assert_origin, fill_application, verify_receipt
from jobs.portal_auth import login
from jobs.screening import resolve_answers
from jobs.review import PRIVATE, load_json, prepare, resume_path


def validate_url(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username:
        raise ValueError("Application and receipt URLs must be HTTPS without credentials")


def send(db, page, job_id, mapping):
    receipt = mapping["receipt"]
    validate_url(receipt["url"])
    assert_origin(page, receipt["url"])
    assert_origin(page, mapping.get("frame_url", mapping["form_url"]))
    if page.url != mapping.get("frame_url", mapping["form_url"]):
        raise ValueError("The application page changed before submission")
    form = application_form(page, mapping["resume_label"], mapping.get("resume_selector"))
    button = form.get_by_role("button", name=mapping["submit_button"], exact=True)
    if button.count() != 1 or not button.is_enabled():
        raise ValueError("Submit button is missing, ambiguous, or disabled")

    # Commit before clicking. A timeout leaves the attempt pending until reconciled.
    with db:
        db.execute("INSERT INTO submissions (job_id) VALUES (?)", (job_id,))
    button.click()
    identifier = verify_receipt(page, receipt["url"], receipt["selector"], mapping["employer_job_id"])
    with db:
        db.execute("UPDATE submissions SET receipt = ? WHERE job_id = ?", (identifier, job_id))
    return identifier


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id")
    parser.add_argument("--mapping", required=True, type=Path)
    parser.add_argument("--private-dir", default=PRIVATE, type=Path)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--refresh", action="store_true", help="Run job discovery before opening the mapped posting")
    parser.add_argument("--sources", type=Path, help="Source registry used with --refresh")
    parser.add_argument("--submit", action="store_true", help="Submit this one posting and verify its receipt")
    parser.add_argument("--allow-ai", action="store_true", help="Draft explicitly mapped screening answers")
    args = parser.parse_args()
    database = args.database or args.private_dir / "jobs.sqlite3"

    try:
        mapping = load_json(args.mapping)
        validate_url(mapping["form_url"])
        if mapping["job_id"] != args.job_id:
            raise ValueError("Mapping belongs to another posting")
        if "frame_url" in mapping:
            validate_url(mapping["frame_url"])
        if args.submit:
            receipt = mapping["receipt"]
            if not receipt["selector"] or not mapping["submit_button"] or not mapping["employer_job_id"]:
                raise ValueError("Submission requires a submit label, receipt selector and employer job ID")
            validate_url(receipt["url"])
        if args.refresh:
            command = [sys.executable, "-m", "jobs.discover", "--database", str(database),
                       "--preferences", str(args.private_dir / "job-preferences.json")]
            if args.sources:
                command.extend(["--sources", str(args.sources)])
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        if not database.is_file():
            raise ValueError("Run job discovery first or use --refresh")
        application = load_json(args.private_dir / "application-profile.json")
        pdf = resume_path(args.private_dir, args.job_id)
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS reviews (job_id TEXT PRIMARY KEY, state TEXT NOT NULL)")
            row = db.execute("""
                SELECT postings.payload, reviews.state
                FROM postings LEFT JOIN reviews ON postings.id = reviews.job_id
                WHERE postings.id = ?
            """, (args.job_id,)).fetchone()
            if not row:
                raise ValueError("Posting was not found in discovery")
            if row[1] == "dismissed":
                raise ValueError("This posting was dismissed")
            if json.loads(row[0])["url"] != mapping["posting_url"]:
                raise ValueError("Stored posting URL differs from the verified mapping")
            db.execute("CREATE TABLE IF NOT EXISTS submissions (job_id TEXT PRIMARY KEY, receipt TEXT)")
            if db.execute("SELECT 1 FROM submissions WHERE job_id = ?", (args.job_id,)).fetchone():
                raise ValueError("A submission was already attempted. Check the employer before retrying.")
            answers, generated = resolve_answers(db, mapping, application, allow_ai=args.allow_ai)
            if args.submit and generated:
                raise ValueError("Review the drafted answers and add approved values to the local mapping before submitting")
            missing = [key for key in (*mapping["fields"], *mapping.get("choices", {}))
                       if answers.get(key) in (None, "")]
            if missing:
                raise ValueError("Manual answers needed for: " + ", ".join(missing))
            if row[1] != "prepared" or not pdf.is_file():
                prepare(db, json.loads(row[0]), args.private_dir)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=False, executable_path=os.getenv("CHROMIUM_PATH")
                )
                try:
                    page = browser.new_page()
                    page.set_default_timeout(15_000)
                    login(page, mapping)
                    page.goto(mapping["form_url"], wait_until="domcontentloaded")
                    if page.url != mapping["form_url"]:
                        input("Complete any sign-in or verification in Chromium, then press Enter here. ")
                    page.wait_for_url(lambda url: url == mapping["form_url"])
                    scope = page
                    form_url = mapping["form_url"]
                    if "frame_url" in mapping:
                        frame_element = page.locator(mapping["frame_selector"]).element_handle()
                        scope = frame_element.content_frame()
                        if scope is None:
                            raise ValueError("Application frame not found")
                        form_url = mapping["frame_url"]
                        scope.wait_for_url(lambda url: url == form_url)
                    attachment = (scope.locator(mapping["resume_selector"]) if "resume_selector" in mapping
                                  else scope.get_by_label(mapping["resume_label"], exact=True))
                    attachment.wait_for(state="attached")
                    if scope.url != form_url:
                        raise ValueError("The mapped application URL changed")
                    fill_application(
                        scope, form_url, mapping["fields"], answers, mapping["resume_label"], pdf,
                        resume_selector=mapping.get("resume_selector"), choices=mapping.get("choices"),
                    )
                    if args.submit:
                        identifier = send(db, scope, args.job_id, mapping)
                        print(json.dumps({"id": args.job_id, "state": "submitted", "receipt": identifier}))
                    else:
                        input("Application filled. Review it in Chromium. Press Enter here to close the browser. ")
                finally:
                    browser.close()
    except sqlite3.IntegrityError:
        parser.error("A submission attempt already exists. Check the employer before retrying.")
    except (EOFError, Error, KeyError, OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
