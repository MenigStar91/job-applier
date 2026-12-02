"""Open and fill one prepared application using a verified employer mapping."""
import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright

from jobs.employer_form import assert_origin, fill_application, verify_receipt
from jobs.review import PRIVATE, load_json, resume_path


def validate_url(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username:
        raise ValueError("Application and receipt URLs must be HTTPS without credentials")


def send(db, page, job_id, mapping):
    receipt = mapping["receipt"]
    validate_url(receipt["url"])
    assert_origin(page, receipt["url"])
    assert_origin(page, mapping["form_url"])
    if page.url != mapping["form_url"]:
        raise ValueError("The application page changed before submission")
    form = page.locator("form").filter(has=page.get_by_label(mapping["resume_label"], exact=True))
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
    parser.add_argument("--submit", action="store_true", help="Submit this one posting and verify its receipt")
    args = parser.parse_args()
    database = args.database or args.private_dir / "jobs.sqlite3"
    if not database.is_file():
        parser.error("Run jobs.discover and jobs.review prepare first")

    try:
        mapping = load_json(args.mapping)
        validate_url(mapping["form_url"])
        if mapping["job_id"] != args.job_id:
            raise ValueError("Mapping belongs to another posting")
        if args.submit:
            receipt = mapping["receipt"]
            if not receipt["selector"] or not mapping["submit_button"] or not mapping["employer_job_id"]:
                raise ValueError("Submission requires a submit label, receipt selector and employer job ID")
            validate_url(receipt["url"])
        application = load_json(args.private_dir / "application-profile.json")
        answers = {**application["contact"], **application.get("answers", {}), **mapping.get("answers", {})}
        pdf = resume_path(args.private_dir, args.job_id)
        with closing(sqlite3.connect(database)) as db:
            row = db.execute("""
                SELECT postings.payload, reviews.state
                FROM postings JOIN reviews ON postings.id = reviews.job_id
                WHERE postings.id = ?
            """, (args.job_id,)).fetchone()
            if not row or row[1] != "prepared" or not pdf.is_file():
                raise ValueError("Prepare this posting before opening the employer form")
            if json.loads(row[0])["url"] != mapping["posting_url"]:
                raise ValueError("Stored posting URL differs from the verified mapping")
            db.execute("CREATE TABLE IF NOT EXISTS submissions (job_id TEXT PRIMARY KEY, receipt TEXT)")
            if db.execute("SELECT 1 FROM submissions WHERE job_id = ?", (args.job_id,)).fetchone():
                raise ValueError("A submission was already attempted. Check the employer before retrying.")
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=False, executable_path=os.getenv("CHROMIUM_PATH")
                )
                try:
                    page = browser.new_page()
                    page.set_default_timeout(15_000)
                    page.goto(mapping["form_url"], wait_until="domcontentloaded")
                    page.wait_for_url(lambda url: url == mapping["form_url"])
                    page.get_by_label(mapping["resume_label"], exact=True).wait_for(state="attached")
                    fill_application(page, mapping["form_url"], mapping["fields"], answers, mapping["resume_label"], pdf)
                    if args.submit:
                        identifier = send(db, page, args.job_id, mapping)
                        print(json.dumps({"id": args.job_id, "state": "submitted", "receipt": identifier}))
                    else:
                        input("Application filled. Review it in Chromium. Press Enter here to close the browser. ")
                finally:
                    browser.close()
    except sqlite3.IntegrityError:
        parser.error("A submission attempt already exists. Check the employer before retrying.")
    except (Error, KeyError, OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
