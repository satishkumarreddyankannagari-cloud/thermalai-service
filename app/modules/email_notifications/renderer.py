from html import escape
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

HTML_BODY_MARKER = "<!-- thermalai-email-html:v1 -->"

TEMPLATE_DIRECTORY = (
    Path(__file__).resolve().parent / "html_templates"
)

ALLOWED_TEMPLATES = frozenset(
    {
        "ticket_assigned",
        "ticket_reassigned_away",
        "site_visit_scheduled",
        "preliminary_alert",
        "ticket_exception_request",
        "ticket_exception_decision",
        "user_invitation",
        "password_reset_otp",
        "report_released",
        "competency_expiry_reminder",
    }
)


def validate_email_url(value: str) -> str:
    """
    Allow absolute HTTP(S) application URLs.

    HTTP is supported for local development. Production configuration
    should use HTTPS.
    """
    if not isinstance(value, str):
        raise ValueError("Email link must be a string.")

    value = value.strip()

    if not value or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127
        for char in value
    ):
        raise ValueError("Invalid email link.")

    parts = urlsplit(value)

    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError("Email links must be absolute HTTP(S) URLs.")

    # Accessing port also validates malformed port specifications.
    _ = parts.port

    return value


def _escaped_value(value: object) -> str:
    if value is None or value == "":
        return "N/A"

    # All dynamic values are text, never trusted HTML.
    return (
        escape(str(value), quote=True)
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "<br>")
    )


def render_email(
    template_name: str,
    *,
    heading: str,
    **values: object,
) -> str:
    if template_name not in ALLOWED_TEMPLATES:
        raise ValueError("Unknown email template.")

    event_source = (
        TEMPLATE_DIRECTORY / f"{template_name}.html"
    ).read_text(encoding="utf-8")

    base_source = (
        TEMPLATE_DIRECTORY / "base.html"
    ).read_text(encoding="utf-8")

    escaped_values = {
        key: _escaped_value(value)
        for key, value in values.items()
    }

    # substitute() deliberately raises when a required value is missing.
    # Values containing '$' are not recursively interpreted.
    content = Template(event_source).substitute(escaped_values)

    document = Template(base_source).substitute(
        heading=_escaped_value(heading),
        content=content,
    )

    return f"{HTML_BODY_MARKER}\n{document}"