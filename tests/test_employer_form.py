"""Browser integration test using a loopback form and an Oracle requisition."""
import os
import sqlite3
from unittest.mock import patch
import tempfile
import threading
import unittest
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from jobs.apply import send
from jobs.employer_form import fill_application, verify_receipt
from jobs.resume import render

JOB_ID = "349043"
FIELDS = {"first_name": "First name", "last_name": "Last name", "email": "Email"}
ANSWERS = {"first_name": "Test", "last_name": "Candidate", "email": "candidate@example.invalid"}


class ApplicationMock(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def html(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path == "/host":
            self.html(200, '<iframe name="application" src="/"></iframe>')
            return
        if self.path == "/receipt":
            self.html(200, f'<output id="confirmation" data-job-id="{JOB_ID}">mock-{JOB_ID}-001</output>')
            return
        self.html(200, f"""
            <h1>Oracle Software Developer 4 · Test fixture</h1>
            <form action="/apply" method="post" enctype="multipart/form-data">
                <input type="hidden" name="job_id" value="{JOB_ID}">
                <label>First name<input name="first_name" required></label>
                <label>Last name<input name="last_name" required></label>
                <label>Email<input name="email" type="email" required></label>
                <label>Previously employed<select name="previously_employed">
                    <option value="">Select</option><option>No</option><option>Yes</option>
                </select></label>
                <label>Resume<input id="resume" name="resume" type="file" accept=".pdf" required hidden></label>
                <button type="submit">Submit test application</button>
            </form>
        """)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        header = f'Content-Type: {self.headers["Content-Type"]}\r\n\r\n'.encode()
        parts = BytesParser(policy=policy.default).parsebytes(header + body)
        values = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                  for part in parts.iter_parts()}
        valid = all(values.get(k) == v.encode() for k, v in {**ANSWERS, "job_id": JOB_ID, "previously_employed": "No"}.items())
        if not valid or not values.get("resume", b"").startswith(b"%PDF-"):
            self.html(400, "Expected mapped fields and PDF")
            return
        self.send_response(303)
        self.send_header("Location", "/receipt")
        self.end_headers()


class EmployerFormTest(unittest.TestCase):
    def test_oracle_mock_submission(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), ApplicationMock) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                with tempfile.TemporaryDirectory() as folder, sync_playwright() as playwright:
                    pdf = Path(folder) / "resume.pdf"
                    profile = {
                        "identity": {"name": "Test Candidate", "links": {}},
                        "skills": {"Languages": ["Java", "Python"]},
                        "projects": [{"title": "Database project", "featured": True,
                                      "highlights": ["Built a database tool."]}],
                        "experience": [],
                        "education": [],
                    }
                    selected = render(
                        profile, {"contact": {"email": ANSWERS["email"]}},
                        {"title": "Software Developer 4", "description": "Database software in Java"},
                        pdf,
                    )
                    self.assertEqual(selected, ["Database project"])
                    browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
                    try:
                        host = browser.new_page()
                        host.goto(base + "/host")
                        page = host.frame(name="application")
                        self.assertIsNotNone(page)
                        with self.assertRaisesRegex(ValueError, "origin changed"):
                            fill_application(page, "https://example.invalid", FIELDS, ANSWERS, "Resume", pdf)
                        with self.assertRaisesRegex(ValueError, "Missing application answers"):
                            fill_application(page, base, FIELDS, {"first_name": "Test"}, "Resume", pdf)
                        fill_application(
                            page, base, FIELDS, {**ANSWERS, "previously_employed": False},
                            "Resume", pdf, resume_selector="#resume",
                            choices={"previously_employed": "Previously employed"},
                        )
                        mapping = {
                            "form_url": base + "/",
                            "resume_label": "Resume",
                            "resume_selector": "#resume",
                            "submit_button": "Submit test application",
                            "employer_job_id": JOB_ID,
                            "receipt": {"url": base + "/receipt", "selector": "#confirmation"},
                        }
                        with sqlite3.connect(":memory:") as db, patch("jobs.apply.validate_url"):
                            db.execute("CREATE TABLE submissions (job_id TEXT PRIMARY KEY, receipt TEXT)")
                            self.assertEqual(send(db, page, JOB_ID, mapping), f"mock-{JOB_ID}-001")
                            self.assertEqual(db.execute("SELECT receipt FROM submissions").fetchone(),
                                             (f"mock-{JOB_ID}-001",))
                            page.goto(base)
                            with self.assertRaises(sqlite3.IntegrityError):
                                send(db, page, JOB_ID, mapping)
                            page.goto(base + "/receipt")
                        with self.assertRaisesRegex(ValueError, "another posting"):
                            verify_receipt(page, base + "/receipt", "#confirmation", "different")
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                worker.join()
