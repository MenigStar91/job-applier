"""Use an explicitly mapped login page and leave sign-in challenges to the user."""
import os
import re
from urllib.parse import urlsplit


def get_login_credentials(portal):
    prefix = f"JOB_PORTAL_{re.sub(r'[^A-Z0-9]+', '_', portal.upper()).strip('_')}"
    username, password = os.getenv(f"{prefix}_USER"), os.getenv(f"{prefix}_PASS")
    if username and password:
        return username, password
    try:
        import keyring
        from keyring.errors import KeyringError
    except ImportError:
        pass
    else:
        try:
            service = f"job-applier:{portal}"
            username = keyring.get_password(service, "username")
            password = keyring.get_password(service, "password")
            if username and password:
                return username, password
        except KeyringError:
            pass
    return os.getenv("JOB_PORTAL_DEFAULT_USER"), os.getenv("JOB_PORTAL_DEFAULT_PASS")


def login(page, mapping):
    auth = mapping.get("auth")
    if not auth:
        return
    url = auth["url"]
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        raise ValueError("Login URL must be HTTPS without credentials")
    page.goto(url, wait_until="domcontentloaded")
    if page.url == url:
        username, password = get_login_credentials(auth["portal"])
        if username and password:
            user_control = page.get_by_label(auth["username_label"], exact=True)
            pass_control = page.get_by_label(auth["password_label"], exact=True)
            if (user_control.count() == pass_control.count() == 1
                    and user_control.is_editable() and pass_control.is_editable()
                    and pass_control.get_attribute("type") == "password"):
                user_control.fill(username)
                if page.url != url:
                    raise ValueError("Login page changed before password entry")
                pass_control.fill(password)
    input("Complete sign-in and any verification in Chromium, then press Enter here. ")
