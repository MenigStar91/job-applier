"""Prepare a browser application using selectors verified for one form."""
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Frame, Page


def assert_origin(page: Page | Frame, expected_url: str) -> None:
    actual = urlsplit(page.url)
    expected = urlsplit(expected_url)
    if (actual.scheme, actual.netloc) != (expected.scheme, expected.netloc):
        raise ValueError("Employer origin changed. Review the destination before filling.")



def application_form(page: Page | Frame, resume_label: str, resume_selector: str | None):
    attachment = page.locator(resume_selector) if resume_selector else page.get_by_label(resume_label, exact=True)
    return page.locator("form").filter(has=attachment)


def answer_text(value):
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def fill_application(
    page: Page | Frame,
    expected_url: str,
    fields: Mapping[str, str],
    answers: Mapping[str, object],
    resume_label: str,
    resume: Path,
    *,
    resume_selector: str | None = None,
    choices: Mapping[str, str] | None = None,
) -> None:
    """Fill only the mapped inputs. Leave submission to the caller."""
    assert_origin(page, expected_url)
    with resume.open("rb") as file:
        if file.read(5) != b"%PDF-":
            raise ValueError("The attachment must be a PDF")

    form = application_form(page, resume_label, resume_selector)
    if form.count() != 1:
        raise ValueError("Expected exactly one application form")

    choices = choices or {}
    missing = [key for key in (*fields, *choices) if answers.get(key) in (None, "")]
    if missing:
        raise ValueError("Missing application answers: " + ", ".join(missing))

    inputs = [
        (form.get_by_label(label, exact=True), answer_text(answers[key]))
        for key, label in fields.items()
    ]
    attachment = form.locator(resume_selector) if resume_selector else form.get_by_label(resume_label, exact=True)
    if any(control.count() != 1 or not control.is_editable() for control, _ in inputs):
        raise ValueError("A mapped field is missing, ambiguous, or read-only")
    if attachment.count() != 1 or attachment.get_attribute("type") != "file":
        raise ValueError("Expected one résumé file input")

    for control, value in inputs:
        assert_origin(page, expected_url)
        control.fill(value)
        if control.input_value() != value:
            raise ValueError("A mapped field did not retain its value")

    for key, label in choices.items():
        assert_origin(page, expected_url)
        control = form.get_by_role("combobox", name=label, exact=True)
        value = answer_text(answers[key])
        if control.evaluate("(element) => element.tagName") == "SELECT":
            control.select_option(label=value)
        else:
            control.click()
            page.get_by_role("option", name=value, exact=True).click()

    assert_origin(page, expected_url)
    attachment.set_input_files(resume)
    if attachment.evaluate("(input) => input.files[0]?.name") != resume.name:
        raise ValueError("The résumé attachment did not appear on the form")


def verify_receipt(page: Page | Frame, expected_url: str, receipt_selector: str, expected_job_id: str) -> str:
    """Read an explicit confirmation identifier on a verified receipt page."""
    page.wait_for_url(lambda url: url == expected_url)
    assert_origin(page, expected_url)
    receipt = page.locator(receipt_selector)
    receipt.wait_for()
    if receipt.get_attribute("data-job-id") != expected_job_id:
        raise ValueError("Receipt refers to another posting")
    identifier = receipt.inner_text().strip()
    if not identifier:
        raise ValueError("No application receipt identifier")
    return identifier
