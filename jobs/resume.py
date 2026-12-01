"""Generate a tailored, text-selectable resume from a stored job and profile."""
import argparse
import json
import re
import sqlite3
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from jobs.discover import ROOT

TOKEN = re.compile(r"[a-z][a-z0-9]*(?:[+#]+)?", re.I)
STOP = set("the and for with our from you your will that this have are using use can work years experience about into build role job team help strong engineer engineering software".split())


def keywords(text):
    return {token.lower() for token in TOKEN.findall(text) if len(token) > 2} - STOP


def select_content(profile, job):
    title_words = keywords(job["title"])
    description_words = keywords(job["description"])

    def relevance(text):
        words = keywords(text)
        return 3 * len(words & title_words) + len(words & description_words)

    skills = list(dict.fromkeys(item for group in profile["skills"].values() for item in group))
    matched_skills = sorted((skill for skill in skills if relevance(skill)), key=relevance, reverse=True)
    projects = sorted(
        profile["projects"],
        key=lambda p: (
            relevance(" ".join([p["title"], *p.get("technologies", []), *p["highlights"]])),
            p["featured"],
        ),
        reverse=True,
    )
    experience = [
        {**role, "highlights": sorted(role["highlights"], key=relevance, reverse=True)[:3]}
        for role in profile["experience"]
    ]
    return matched_skills[:14] or skills[:8], projects[:2], experience


def render(profile, application, job, output):
    identity = profile["identity"]
    skills, projects, experience = select_content(profile, job)
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="ResumeName", parent=styles["Title"], alignment=TA_CENTER))
    styles.add(ParagraphStyle(name="ResumeContact", parent=styles["Normal"], alignment=TA_CENTER, fontSize=8, leading=11))
    story = []

    def paragraph(text, style="Normal"):
        story.append(Paragraph(escape(str(text)), styles[style]))

    contact = application["contact"]
    links = identity["links"]
    paragraph(identity["name"], "ResumeName")
    paragraph(" | ".join(filter(None, (contact.get("email"), contact.get("phone"), links.get("linkedin"), links.get("github")))), "ResumeContact")
    paragraph("Technical Skills", "Heading2")
    paragraph(" · ".join(skills))
    paragraph("Experience", "Heading2")
    for role in experience:
        paragraph(f'{role["company"]} | {role["title"]} | {role["start"]} – {role["end"]}', "Heading3")
        for item in role["highlights"]:
            paragraph("• " + item)
            story.append(Spacer(1, 3))
    paragraph("Selected Projects", "Heading2")
    for project in projects:
        paragraph(project["title"], "Heading3")
        for highlight in project["highlights"][:2]:
            paragraph("• " + highlight)
    paragraph("Education", "Heading2")
    for item in profile["education"]:
        paragraph(f'{item["institution"]} | {item["degree"]} {item["field"]} | {item["startYear"]}–{item["endYear"]}')
    output.parent.mkdir(parents=True, exist_ok=True)
    document = SimpleDocTemplate(str(output), pagesize=A4, rightMargin=42, leftMargin=42, topMargin=32, bottomMargin=32, title=f'{identity["name"]} | Resume', author=identity["name"])
    document.build(story)
    return [project["title"] for project in projects]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id", help="Source ID emitted by jobs.discover")
    parser.add_argument("--database", type=Path, default=ROOT / ".private/jobs.sqlite3")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("Run jobs.discover before generating a resume")
    with sqlite3.connect(args.database) as db:
        row = db.execute("SELECT payload FROM postings WHERE id = ?", (args.job_id,)).fetchone()
    if row is None:
        parser.error("Job ID not found")
    profile = json.loads((ROOT / ".private/profile.json").read_text())
    application = json.loads((ROOT / ".private/application-profile.json").read_text())
    projects = render(profile, application, json.loads(row[0]), args.output)
    print(json.dumps({"job_id": args.job_id, "resume": str(args.output), "projects": projects}))


if __name__ == "__main__":
    main()
