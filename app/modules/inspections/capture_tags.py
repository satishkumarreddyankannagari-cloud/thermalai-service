from fastapi import HTTPException
from sqlalchemy import select
from app.modules.assets.models import Asset
from app.modules.component_library.models import ComponentType
from app.modules.configuration.models import DropdownOption
from app.modules.site_layouts.models import SiteLayout, SiteLayoutAssetPin as Pin
from app.modules.tickets.models import Ticket


def check_assignment(db, inspection, user):
    from app.core.access import can_view_all
    if not inspection:
        raise HTTPException(404, "Inspection not found.")
    ticket = db.get(Ticket, inspection.ticket_id)
    if not ticket or ticket.is_deleted or (
        ticket.assigned_site_engineer_id != user.id and not can_view_all(db, user, "tickets")
    ):
        raise HTTPException(403, "This ticket is no longer assigned to you.")


def options(db, inspection):
    if not inspection:
        raise HTTPException(404, "Inspection not found.")
    # A missing map pin must never bypass the site and active-asset checks.
    asset = db.execute(
        select(Asset.id).join(Ticket, Ticket.site_id == Asset.site_id)
        .where(Ticket.id == inspection.ticket_id, Ticket.is_deleted.is_(False),
               Asset.id == inspection.asset_id, Asset.is_active.is_(True),
               Asset.is_deleted.is_(False))
    ).scalar_one_or_none()
    if asset is None:
        raise HTTPException(409, "This asset is unavailable for the ticket site.")
    pins = db.execute(
        select(Pin.id, SiteLayout.name, SiteLayout.layout_type, Pin.x_position, Pin.y_position)
        .select_from(Pin).join(SiteLayout, SiteLayout.id == Pin.layout_id)
        .join(Asset, Asset.id == Pin.asset_id).join(Ticket, Ticket.id == inspection.ticket_id)
        .where(Pin.asset_id == inspection.asset_id, Pin.is_deleted.is_(False),
               Asset.site_id == SiteLayout.site_id, Ticket.site_id == Asset.site_id,
               Asset.is_active.is_(True), Asset.is_deleted.is_(False),
               SiteLayout.is_active.is_(True), SiteLayout.is_deleted.is_(False),
               SiteLayout.layout_type.in_(("SLD", "SITE_MAP")))
        .order_by(SiteLayout.name, Pin.id)
    )
    components = db.execute(
        select(ComponentType.id, ComponentType.name, ComponentType.taxonomy_code)
        .join(DropdownOption, DropdownOption.id == ComponentType.application_type_id)
        .where(DropdownOption.dropdown_key == "application_type",
               DropdownOption.value == inspection.application_type,
               DropdownOption.is_active.is_(True), ComponentType.is_active.is_(True))
        .order_by(ComponentType.name)
    )
    return {
        "pins": [{"id": str(uid), "label": f"{kind} · {name} ({x:.2%}, {y:.2%})"}
                 for uid, name, kind, x, y in pins],
        "components": [{"id": str(uid), "label": f"{name} · {code}"}
                       for uid, name, code in components],
    }


def resolve_tags(choices, readings):
    for field, key in (("pin", "pins"), ("component", "components")):
        uid = readings.get(field + "_id")
        if field == "pin" and uid is None:
            continue
        if field == "component" and not uid:
            if readings.get("component_label"):
                raise HTTPException(422, "Select a component type for this label.")
            continue
        label = next((row["label"] for row in choices[key] if row["id"] == uid), None)
        if not label:
            raise HTTPException(409, "Location or component is unavailable. Refresh the inspection.")
        readings[field + "_name"] = label
