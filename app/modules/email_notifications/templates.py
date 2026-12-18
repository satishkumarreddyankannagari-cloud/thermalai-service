from app.core.config import settings
from app.modules.email_notifications.renderer import render_email, validate_email_url
from app.modules.recommendation_library.ai_content import RECOMMENDATION_SAFETY_NOTE


def _application_url() -> str:
    return validate_email_url(settings.FRONTEND_BASE_URL)

def ticket_assigned_template(
    engineer_name: str,
    ticket_number: str,
    title: str,
    priority: str,
    client_name: str | None,
    site_name: str | None,
    location: str | None,
    scope_note: str | None,
    due_date: str | None,
    application_types: str | None,
) -> tuple[str, str]:
    subject = f"Thermal AI - New Ticket Assigned ({ticket_number})"

    body = render_email(
        "ticket_assigned",
        heading="New ticket assigned",
        engineer_name=engineer_name,
        ticket_number=ticket_number,
        title=title,
        priority=priority,
        client_name=client_name,
        site_name=site_name,
        location=location,
        scope_note=scope_note,
        due_date=due_date,
        application_types=application_types,
        application_url=_application_url(),
    )
    return subject, body

def ticket_reassigned_away_template(
    engineer_name: str,
    ticket_number: str,
    title: str,
    new_engineer_name: str,
    reason: str,
) -> tuple[str, str]:
    subject = f"Thermal AI - Ticket Reassigned ({ticket_number})"

    body = render_email(
        "ticket_reassigned_away",
        heading="Ticket reassigned",
        engineer_name=engineer_name,
        ticket_number=ticket_number,
        title=title,
        new_engineer_name=new_engineer_name,
        reason=reason,
        application_url=_application_url(),
    )

    return subject, body

def site_visit_scheduled_template(
    client_name: str,
    ticket_number: str,
    title: str,
    site_name: str | None,
    location: str | None,
    scheduled_at: str,
    engineer_name: str,
    description: str | None,
    previous_scheduled_at: str | None = None,
) -> tuple[str, str]:
    action = "rescheduled" if previous_scheduled_at else "scheduled"
    subject = f"Thermal AI - Site Visit {action.title()} ({ticket_number})"

    body = render_email(
        "site_visit_scheduled",
        heading=f"Site visit {action}",
        action=action,
        previous_scheduled_at=previous_scheduled_at or "—",
        client_name=client_name,
        ticket_number=ticket_number,
        title=title,
        site_name=site_name,
        location=location,
        scheduled_at=scheduled_at,
        engineer_name=engineer_name,
        description=description,
        application_url=_application_url(),
    )
    return subject, body


def preliminary_alert_template(
    recipient_name: str,
    site_name: str | None,
    asset_name: str | None,
    asset_code: str | None,
    ticket_number: str | None,
    inspection_number: str,
    finding_title: str,
    finding_location: str | None,
    measurements: list[dict],
    hazard_description: str,
    immediate_action: str,
    sent_by: str | None,
    sent_at: str,
) -> tuple[str, str]:
    subject = (
        "Thermal AI - PRELIMINARY URGENT ALERT: Critical finding "
        f"({ticket_number or inspection_number})"
    )

    asset = asset_name or "N/A"
    if asset_code:
        asset = f"{asset} ({asset_code})"

    measurement_lines = "\n".join(
        f"{item['label']}: {item['value']} {item.get('unit') or ''}".rstrip()
        for item in measurements
    ) or "Not available"

    body = render_email(
        "preliminary_alert",
        heading="Preliminary critical-finding alert",
        recipient_name=recipient_name,
        site_name=site_name,
        asset=asset,
        ticket_number=ticket_number,
        inspection_number=inspection_number,
        finding_title=finding_title,
        finding_location=finding_location,
        measurement_lines=measurement_lines,
        hazard_description=hazard_description,
        immediate_action=immediate_action,
        safety_note=RECOMMENDATION_SAFETY_NOTE,
        sent_by=sent_by or "Thermal AI team",
        sent_at=sent_at,
        application_url=_application_url(),
    )
    return subject, body


def ticket_exception_request_template(
    engineer_name: str,
    ticket_number: str,
    title: str,
    action: str,
    reason: str,
) -> tuple[str, str]:
    action_label = action.strip().upper()
    subject = (
        f"Thermal AI - Action Required: {action_label} Request "
        f"for Ticket {ticket_number}"
    )

    body = render_email(
        "ticket_exception_request",
        heading=f"Action required: {action_label} request",
        engineer_name=engineer_name,
        ticket_number=ticket_number,
        title=title,
        action_label=action_label,
        action_text=action_label.lower(),
        reason=reason,
        application_url=_application_url(),
    )
    return subject, body


def ticket_exception_decision_template(
    engineer_name: str,
    ticket_number: str,
    title: str,
    action: str,
    decision: str,
    admin_reason: str,
    engineer_situation: str | None = None,
    engineer_explanation: str | None = None,
) -> tuple[str, str]:
    action_label = action.strip().upper()

    decision_label = (
        f"Proceed with {action_label}"
        if decision.strip().upper() == "PROCEED"
        else "Withdraw the request"
    )

    subject = (
        f"Thermal AI - {action_label} Request Decision "
        f"for Ticket {ticket_number}"
    )

    body = render_email(
        "ticket_exception_decision",
        heading=f"{action_label} request decision",
        engineer_name=engineer_name,
        ticket_number=ticket_number,
        title=title,
        action_text=action_label.lower(),
        decision_label=decision_label,
        admin_reason=admin_reason,
        engineer_situation=(
            (engineer_situation or "").replace("_", " ").strip()
            or "Not provided"
        ),
        engineer_explanation=(
            (engineer_explanation or "").strip() or "Not provided"
        ),
        application_url=_application_url(),
    )
    return subject, body

def user_invitation_template(
    first_name: str,
    last_name: str,
    invitation_link: str,
) -> tuple[str, str]:
    subject = "Thermal AI - Complete Your Account Setup"

    body = render_email(
        "user_invitation",
        heading="Complete your account setup",
        name=f"{first_name} {last_name}".strip(),
        invitation_link=validate_email_url(invitation_link),
    )
    return subject, body

def password_reset_otp_template(
    first_name: str,
    last_name: str,
    otp: str,
) -> tuple[str, str]:
    subject = "Thermal AI - Password Reset Verification Code"

    body = render_email(
        "password_reset_otp",
        heading="Password reset verification",
        name=f"{first_name} {last_name}".strip(),
        otp=otp,
    )
    return subject, body

def report_released_template(
    *,
    recipient_name: str,
    ticket_number: str,
    ticket_title: str,
    site_name: str | None,
    report_count: int,
) -> tuple[str, str]:
    subject = (
        f"Thermal AI - Reports Released ({ticket_number})"
    )

    body = render_email(
        "report_released",
        heading="Your inspection reports are available",
        recipient_name=recipient_name,
        ticket_number=ticket_number,
        ticket_title=ticket_title,
        site_name=site_name,
        report_count=report_count,
        application_url=_application_url(),
    )

    return subject, body

def competency_expiry_template(
    engineer_name: str,
    certificate_name: str,
    expiry_date: str,
    days: int,
    is_owner: bool,
) -> tuple[str, str]:
    heading = f"Competency certificate expires in {days} days"

    body = render_email(
        "competency_expiry_reminder",
        heading=heading,
        greeting=engineer_name if is_owner else "Administrator",
        engineer_name=engineer_name,
        certificate_name=certificate_name,
        expiry_date=expiry_date,
        action=(
            "Please renew your certificate and submit your updated profile "
            "for verification."
            if is_owner else "Please review the engineer's renewal status."
        ),
        application_url=_application_url(),
    )

    return f"Thermal AI - {heading}", body
