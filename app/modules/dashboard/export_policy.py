"""Export authorization is additive; the renderer never reads business records."""

from .export_schemas import DashboardExportSnapshot

ADMIN_KEYS = frozenset(
    {
        "admin-kpis",
        "ticket-status",
        "ticket-intake",
        "action-centre",
        "operations-health",
        "conditions",
        "heatmap",
        "readiness",
    }
)
DETAIL_KEYS = frozenset({"customers", "tickets", "approvals", "assets", "findings"})
ENGINEER_KEYS = frozenset({"engineer-kpis", "calendar", "agenda", "my-tickets"})
FINDING_PERMISSIONS = frozenset(
    {
        "INSPECTIONS_FINDINGS_VIEW",
        "WORKBENCH_INSPECTIONS_LIST_VIEW",
        "TICKETS_VIEW_ALL",
    }
)
TICKET_PERMISSIONS = frozenset({"TICKETS_VIEW_ALL"})
ASSET_PERMISSIONS = frozenset({"ASSETS_LIST_VIEW"})
APPROVAL_PERMISSIONS = frozenset({"WORKBENCH_INSPECTIONS_LIST_VIEW"})
MY_TICKET_PERMISSIONS = frozenset({"MY_TICKETS_VIEW"})
MIXED_ROWS = {
    "admin-kpis": {
        "Total customers": {"CLIENTS_VIEW"},
        "Active tickets": TICKET_PERMISSIONS,
        "Closed tickets": TICKET_PERMISSIONS,
        "Pending approvals": APPROVAL_PERMISSIONS,
        "Overdue tickets": TICKET_PERMISSIONS,
        "Critical findings": FINDING_PERMISSIONS,
    },
    "action-centre": {
        "Reports awaiting approval": APPROVAL_PERMISSIONS,
        "Past due tickets": TICKET_PERMISSIONS,
        "Other terminal tickets": TICKET_PERMISSIONS,
    },
    "operations-health": {
        "Ticket closure share": TICKET_PERMISSIONS,
        "Overdue exposure": TICKET_PERMISSIONS,
        "Equipment condition coverage": ASSET_PERMISSIONS,
    },
    "engineer-kpis": {
        "Awaiting acceptance": MY_TICKET_PERMISSIONS,
        "Accepted tickets": MY_TICKET_PERMISSIONS,
        "Closed tickets": MY_TICKET_PERMISSIONS,
        "Pending uploads": MY_TICKET_PERMISSIONS,
        "Reports awaiting rework": MY_TICKET_PERMISSIONS,
        "First-pass approval rate (%)": MY_TICKET_PERMISSIONS,
        "Visits today": {"TICKETS_SCHEDULE_VIEW"},
        "Visits this week": {"TICKETS_SCHEDULE_VIEW"},
        # Kept so exports from a browser still on the old page
        # don't fail during rollout.
        "Upcoming visits": {"TICKETS_SCHEDULE_VIEW"},
    },
}

REQUIRED = {
    "ticket-status": {"TICKETS_VIEW_ALL"},
    "ticket-intake": {"TICKETS_VIEW_ALL"},
    "conditions": {"ASSETS_LIST_VIEW"},
    "heatmap": {"ASSETS_LIST_VIEW"},
    "customers": {"CLIENTS_VIEW"},
    "tickets": {"TICKETS_VIEW_ALL"},
    "approvals": {"WORKBENCH_INSPECTIONS_LIST_VIEW"},
    "assets": {"ASSETS_LIST_VIEW"},
    "findings": FINDING_PERMISSIONS,
    "finding": FINDING_PERMISSIONS,
    "calendar": {"TICKETS_SCHEDULE_VIEW"},
    "agenda": {"TICKETS_SCHEDULE_VIEW"},
    "my-tickets": {"MY_TICKETS_VIEW"},
}


def can_export(
    snapshot: DashboardExportSnapshot,
    *,
    owner_id,
    root: bool,
    admin_family: bool,
    permissions: set[str],
) -> bool:
    if snapshot.owner_id != owner_id:
        return False
    keys = {section.key for section in snapshot.sections}
    if snapshot.view == "engineer":
        engineer_permissions = {"MY_TICKETS_VIEW", "TICKETS_SCHEDULE_VIEW"}
        if not root and not permissions.intersection(engineer_permissions):
            return False
        if not keys <= ENGINEER_KEYS:
            return False
    else:
        if not admin_family or (not root and "DASHBOARD_VIEW" not in permissions):
            return False
        allowed = {
            "administrator": ADMIN_KEYS,
            "admin-details": DETAIL_KEYS,
            "finding": {"finding"},
        }[snapshot.view]
        if not keys <= allowed:
            return False
        if snapshot.view == "admin-details" and len(keys) != 1:
            return False
    if root:
        return True
    for section in snapshot.sections:
        if not REQUIRED.get(section.key, set()) <= permissions:
            return False
        # Recheck the live authorization of the actual displayed mixed metrics.
        # This is not an attestation of client-supplied values.
        row_permissions = MIXED_ROWS.get(section.key)
        if row_permissions is not None:
            for row in section.rows:
                label = row[0]
                if (
                    not isinstance(label, str)
                    or label not in row_permissions
                    or not row_permissions[label] <= permissions
                ):
                    return False
    return True
