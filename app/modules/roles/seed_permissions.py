"""
Seed permissions catalog and role-permission mappings.

Includes the 8 Manufacturer & Manufacturer Model management permissions:
- SITE_MANUFACTURERS_LIST_VIEW
- SITE_MANUFACTURERS_CREATE
- SITE_MANUFACTURERS_UPDATE
- SITE_MANUFACTURERS_DELETE
- MANUFACTURER_MODELS_LIST_VIEW
- MANUFACTURER_MODELS_CREATE
- MANUFACTURER_MODELS_UPDATE
- MANUFACTURER_MODELS_DELETE

Safe and idempotent to run multiple times.
"""

import sys
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.common.utils import generate_uuid, normalize_name, utc_now
from app.modules.permissions.models import Permission
from app.modules.role_permissions.models import RolePermission
from app.modules.roles.models import Role

# ---------------------------------------------------------------------------
# Dedicated Manufacturer & Manufacturer Model permissions
# ---------------------------------------------------------------------------
MANUFACTURER_PERMISSIONS: list[tuple[str, str]] = [
    ("SITE_MANUFACTURERS_LIST_VIEW", "View site manufacturers"),
    ("SITE_MANUFACTURERS_CREATE", "Create site manufacturer"),
    ("SITE_MANUFACTURERS_UPDATE", "Update site manufacturer"),
    ("SITE_MANUFACTURERS_DELETE", "Deactivate site manufacturer"),
    ("MANUFACTURER_MODELS_LIST_VIEW", "View manufacturer models"),
    ("MANUFACTURER_MODELS_CREATE", "Create manufacturer model"),
    ("MANUFACTURER_MODELS_UPDATE", "Update manufacturer model"),
    ("MANUFACTURER_MODELS_DELETE", "Deactivate manufacturer model"),
]

# ---------------------------------------------------------------------------
# Complete permission catalog used across Thermal AI
# ---------------------------------------------------------------------------
ALL_PERMISSIONS: list[tuple[str, str]] = [
    ("TICKETS_CREATE", "Create a new ticket"),
    ("TICKETS_VIEW", "View a single ticket"),
    ("TICKETS_VIEW_ALL", "View all tickets"),
    ("TICKETS_SEARCH", "Search tickets"),
    ("TICKETS_SUMMARY_VIEW", "View ticket summary statistics"),
    ("TICKETS_UPDATE", "Edit ticket details"),
    ("TICKETS_DELETE", "Delete a ticket"),
    ("TICKETS_STATUS", "Change ticket status / apply workflow transitions"),
    ("TICKETS_ASSIGN", "Assign a ticket to a site engineer"),
    ("TICKETS_UNASSIGN", "Unassign / release a ticket"),
    ("TICKETS_ACCEPT", "Accept a ticket assignment"),
    ("TICKETS_REJECT", "Reject a ticket assignment"),
    ("TICKETS_VIEW_HISTORY", "View ticket lifecycle history"),
    ("TICKETS_SCHEDULE_CREATE", "Schedule a site visit"),
    ("TICKETS_SCHEDULE_UPDATE", "Reschedule a site visit"),
    ("TICKETS_SCHEDULE_VIEW", "View ticket schedule"),
    ("TICKETS_SCHEDULE_VIEW_ALL", "View all ticket schedules"),
    ("TICKETS_ATTACHMENT_UPLOAD", "Upload ticket attachments"),
    ("TICKETS_ATTACHMENT_VIEW", "View ticket attachments"),
    ("TICKETS_ATTACHMENT_DOWNLOAD", "Download ticket attachments"),
    ("TICKETS_ATTACHMENT_DELETE", "Delete ticket attachments"),
    ("MY_TICKETS_VIEW", "View tickets assigned to the current user"),
    ("INSPECTIONS_ADMIN_REVIEW", "Admin review of inspections"),
    ("INSPECTIONS_CUSTOMER_REPORTS_VIEW", "Customer: view inspection reports"),
    ("INSPECTIONS_CUSTOMER_REPORTS_EXPORT_VIEW", "Customer: export shared inspection findings"),
    # Standards Profiles
    ("CONFIG_STANDARDS_PROFILES_LIST_VIEW", "List standards profiles"),
    ("CONFIG_STANDARDS_PROFILES_DETAILS_VIEW", "View standards profile details"),
    (
        "CONFIG_STANDARDS_PROFILES_HISTORY_VIEW",
        "View and compare standards profile versions",
    ),
    ("CONFIG_STANDARDS_PROFILES_CREATE", "Create or restore a standards profile draft"),
    (
        "CONFIG_STANDARDS_PROFILES_UPDATE",
        "Edit, discard, or restore into a standards profile draft",
    ),
    ("CONFIG_STANDARDS_PROFILES_APPROVE", "Approve a standards profile version"),
    # Report configuration
    ("REPORT_CONFIGURATION_VIEW", "View report templates"),
    ("REPORT_CONFIGURATION_CREATE", "Create report templates"),
    ("REPORT_CONFIGURATION_UPDATE", "Update / delete report templates"),
    # ST-030 Recommendation Library
    ("RECOMMENDATION_LIBRARY_LIST_VIEW", "List recommendation library entries"),
    ("RECOMMENDATION_LIBRARY_DETAILS_VIEW", "View a recommendation library entry"),
    (
        "RECOMMENDATION_LIBRARY_PLACEHOLDERS_VIEW",
        "View supported recommendation placeholders",
    ),
    (
        "RECOMMENDATION_LIBRARY_OPTIONS_VIEW",
        "View application-specific failure modes and matching recommendations",
    ),
    ("RECOMMENDATION_LIBRARY_CREATE", "Create approved recommendation entries"),
    ("RECOMMENDATION_LIBRARY_UPDATE", "Update approved recommendation entries"),
    (
        "RECOMMENDATION_LIBRARY_STATUS_PATCH",
        "Activate or deactivate recommendation entries",
    ),
    ("RECOMMENDATION_LIBRARY_DELETE", "Soft-delete recommendation library entries"),
    # Manufacturer configuration
    ("SITE_MANUFACTURERS_LIST_VIEW", "View site manufacturers"),
    ("SITE_MANUFACTURERS_CREATE", "Create site manufacturer"),
    ("SITE_MANUFACTURERS_UPDATE", "Update site manufacturer"),
    ("SITE_MANUFACTURERS_DELETE", "Deactivate site manufacturer"),
    # Manufacturer model configuration
    ("MANUFACTURER_MODELS_LIST_VIEW", "View manufacturer models"),
    ("MANUFACTURER_MODELS_CREATE", "Create manufacturer model"),
    ("MANUFACTURER_MODELS_UPDATE", "Update manufacturer model"),
    ("MANUFACTURER_MODELS_DELETE", "Deactivate manufacturer model"),
    #components
    # ST-027 Component Library
    ("COMPONENT_LIBRARY_LIST_VIEW","View component libraries and AI mappings"),
    ("COMPONENT_LIBRARY_CREATE","Create component types and initial AI mappings"),
    ("COMPONENT_LIBRARY_UPDATE","Update component types, mappings and active status"),
    ("COMPONENT_LIBRARY_DELETE","Delete inactive component types"),
    # Asset photos and per-asset inspection reports
    ("ASSETS_PHOTOS_CREATE", "Upload asset photos"),
    ("ASSETS_PHOTOS_LIST_VIEW", "View the list of asset photos"),
    ("ASSETS_PHOTOS_CONTENT_VIEW", "Open/preview an asset photo"),
    ("ASSETS_PHOTOS_DELETE", "Delete an asset photo"),
    ("ASSETS_INSPECTION_REPORTS_VIEW", "View inspection reports of an asset"),
]


def _id_bytes(value: Any) -> bytes:
    """Normalize UUID or binary bytes for reliable set-membership checks."""
    if isinstance(value, bytes):
        return value
    if hasattr(value, "bytes"):
        return value.bytes
    return bytes(value)


def seed_permissions_catalog(db: Session) -> dict[str, int]:
    """
    Ensures every permission in ALL_PERMISSIONS exists in the database.
    Idempotent: skips already existing active permissions, un-deletes soft-deleted ones.
    """
    now = utc_now()
    existing_perms: dict[str, Permission] = {
        p.name.upper(): p
        for p in db.query(Permission).all()
    }

    created_count = 0
    reactivated_count = 0

    for perm_name, perm_desc in ALL_PERMISSIONS:
        key = perm_name.upper()
        if key not in existing_perms:
            new_perm = Permission(
                id=generate_uuid(),
                name=perm_name,
                description=perm_desc,
                created_at=now,
                updated_at=now,
                is_deleted=False,
                deleted_at=None,
            )
            db.add(new_perm)
            existing_perms[key] = new_perm
            created_count += 1
        else:
            existing = existing_perms[key]
            if existing.is_deleted:
                existing.is_deleted = False
                existing.deleted_at = None
                existing.description = perm_desc
                existing.updated_at = now
                reactivated_count += 1

    db.flush()
    return {
        "created": created_count,
        "reactivated": reactivated_count,
        "total_catalog": len(existing_perms),
    }


def assign_manufacturer_permissions_to_site_engineer(db: Session) -> dict[str, int]:
    """
    Assigns the 8 Manufacturer and Model permissions to all active SITE_ENGINEER roles.
    Idempotent: preserves all existing permissions and only adds missing mappings.
    Does NOT affect other roles or unrelated permissions.
    """
    # 1. Ensure the 8 permissions exist
    seed_permissions_catalog(db)

    perm_map: dict[str, Permission] = {
        p.name.upper(): p
        for p in db.query(Permission)
        .filter(Permission.is_deleted.is_(False))
        .all()
    }

    target_perm_ids: list[UUID] = [
        perm_map[name.upper()].id
        for name, _ in MANUFACTURER_PERMISSIONS
        if name.upper() in perm_map
    ]

    # 2. Find SITE_ENGINEER role(s)
    all_roles = db.query(Role).filter(Role.is_deleted.is_(False)).all()
    site_eng_roles = [
        r for r in all_roles
        if normalize_name(r.name) in ("SITE_ENGINEER", "FIELD_ENGINEER")
    ]

    assigned_count = 0
    skipped_count = 0

    for role in site_eng_roles:
        existing_perm_ids: set[bytes] = {
            _id_bytes(rp.permission_id)
            for rp in db.query(RolePermission)
            .filter(RolePermission.role_id == role.id)
            .all()
        }

        for pid in target_perm_ids:
            if _id_bytes(pid) in existing_perm_ids:
                skipped_count += 1
                continue

            db.add(
                RolePermission(
                    id=generate_uuid(),
                    role_id=role.id,
                    permission_id=pid,
                )
            )
            existing_perm_ids.add(_id_bytes(pid))
            assigned_count += 1

    db.flush()
    return {
        "roles_matched": len(site_eng_roles),
        "assigned": assigned_count,
        "already_present": skipped_count,
    }


def sync_endpoint_permissions(db: Session) -> dict[str, int]:
    """Insert any catalog permission that is missing from the database.

    Existing rows are left unchanged, so roles keep the grants an admin already
    saved. New permissions appear in Roles & Permissions with nothing selected
    until an administrator assigns them. Idempotent.
    """
    from app.core.permissions_catalog import ALL_ENDPOINT_PERMISSIONS

    now = utc_now()
    existing: dict[str, Permission] = {
        p.name.upper(): p for p in db.query(Permission).all()
    }
    created = 0
    reactivated = 0
    for perm_name, perm_desc in ALL_ENDPOINT_PERMISSIONS:
        key = perm_name.upper()
        description = (perm_desc or perm_name)[:255]
        if key not in existing:
            perm = Permission(
                id=generate_uuid(),
                name=perm_name,
                description=description,
                created_at=now,
                updated_at=now,
                is_deleted=False,
                deleted_at=None,
            )
            db.add(perm)
            existing[key] = perm
            created += 1
        elif existing[key].is_deleted:
            existing[key].is_deleted = False
            existing[key].deleted_at = None
            existing[key].updated_at = now
            if not existing[key].description:
                existing[key].description = description
            reactivated += 1
    db.commit()
    return {"created": created, "reactivated": reactivated, "catalog": len(ALL_ENDPOINT_PERMISSIONS)}


def grant_customer_portal_permissions(db: Session) -> dict[str, int]:
    """Give Customer roles and existing report-view roles the customer portal permissions."""
    from sqlalchemy import select

    names = (
        "INSPECTIONS_CUSTOMER_REPORTS_VIEW",
        "INSPECTIONS_CUSTOMER_DOWNLOAD_VIEW",
        "CUSTOMER_DASHBOARD_VIEW",
        "CUSTOMER_HISTORY_VIEW",
        "CUSTOMER_SCHEDULE_VIEW",
        "CUSTOMER_ASSET_FINDINGS_VIEW",
        "CUSTOMER_SERVICE_REQUEST_CREATE",
    )
    perms = {
        perm.name.upper(): perm
        for perm in db.query(Permission).filter(
            Permission.name.in_(names),
            Permission.is_deleted.is_(False),
        )
    }
    if len(perms) != len(names):
        return {"granted": 0}

    role_ids = set(db.scalars(
        select(Role.id).where(
            Role.is_deleted.is_(False),
            func.upper(Role.name) == "CUSTOMER",
        )
    ).all())

    base = perms["INSPECTIONS_CUSTOMER_REPORTS_VIEW"]
    role_ids.update(db.scalars(
        select(RolePermission.role_id).where(RolePermission.permission_id == base.id)
    ).all())

    granted = 0
    for role_id in role_ids:
        for perm in perms.values():
            exists = db.scalar(
                select(RolePermission.id).where(
                    RolePermission.role_id == role_id,
                    RolePermission.permission_id == perm.id,
                )
            )
            if exists:
                continue
            db.add(RolePermission(
                id=generate_uuid(),
                role_id=role_id,
                permission_id=perm.id,
            ))
            granted += 1
    db.commit()
    return {"granted": granted}


def seed_all(db: Session) -> dict[str, Any]:
    """
    Complete idempotent seeding process:
    1. Registers all catalog permissions.
    2. Assigns manufacturer permissions to Site Engineer role.
    """
    catalog_res = seed_permissions_catalog(db)
    mfg_res = assign_manufacturer_permissions_to_site_engineer(db)
    return {
        "catalog": catalog_res,
        "site_engineer_manufacturer_mappings": mfg_res,
    }


if __name__ == "__main__":
    from app.core.database import SessionLocal

    session = SessionLocal()
    try:
        print("=== Seeding Thermal AI Permissions ===")
        res = seed_all(session)
        session.commit()
        print(f"Catalog: {res['catalog']}")
        print(f"Site Engineer Mappings: {res['site_engineer_manufacturer_mappings']}")
        print("=== Done ===")
    except Exception as exc:
        session.rollback()
        print(f"[ERROR] Seeding failed: {exc}")
        import traceback

        traceback.print_exc()
        sys.exit(1)
    finally:
        session.close()
