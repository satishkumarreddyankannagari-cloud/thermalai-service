"""Group permission catalog rows into application modules."""

from __future__ import annotations

from app.modules.permissions.models import Permission

# Longest prefix wins.
MODULE_RULES: list[tuple[str, str, str]] = [
    ("TICKETS_SCHEDULE", "schedule", "Schedule"),
    ("TICKETS_ATTACHMENT", "tickets", "Tickets"),
    ("MY_TICKETS", "tickets", "Tickets"),
    ("TICKETS", "tickets", "Tickets"),
    ("INSPECTIONS_CUSTOMER_REPORTS", "reports", "Reports"),
    ("INSPECTIONS_ADMIN_REPORTS", "reports", "Reports"),
    ("REPORTS", "reports", "Reports"),
    ("REPORT_CONFIGURATION", "configuration", "Configuration"),
    ("RECOMMENDATION_LIBRARY", "configuration", "Configuration"),
    ("SITE_MANUFACTURERS", "configuration", "Configuration"),
    ("MANUFACTURER_MODELS", "configuration", "Configuration"),
    ("TICKET_WORKFLOW", "configuration", "Configuration"),
    ("TICKET_STATUSES", "configuration", "Configuration"),
    ("COMPONENT_LIBRARY", "configuration", "Configuration"),
    ("CONFIG_MASTER", "configuration", "Configuration"),
    ("CONFIG_STANDARDS_PROFILES", "configuration", "Configuration"),
    ("EQUIPMENT_CATEGORIES", "configuration", "Configuration"),
    ("SERVICE_MODELS", "configuration", "Configuration"),
    ("PRIORITIES", "configuration", "Configuration"),
    ("INSPECTION_FREQUENCIES", "configuration", "Configuration"),
    ("APPROVAL_WORKFLOW", "configuration", "Configuration"),
    ("CONTRACT", "configuration", "Configuration"),
    ("SLA", "configuration", "Configuration"),
    ("INSPECTIONS_FINDINGS", "findings", "Findings"),
    ("INSPECTIONS_AI", "ai-models", "AI Models"),
    ("WORKBENCH", "workbench", "Review Workbench"),
    ("INSPECTIONS", "inspections", "Inspections"),
    ("CLIENT", "clients", "Clients"),
    ("SITE_LAYOUT", "sites", "Sites"),
    ("SITES", "sites", "Sites"),
    ("SITE_", "sites", "Sites"),
    ("ASSETS", "assets", "Assets"),
    ("USERS", "users", "Users"),
    ("COMPETENC", "users", "Users"),
    ("ROLES", "roles", "Roles & Permissions"),
    ("PERMISSIONS", "roles", "Roles & Permissions"),
    ("DASHBOARD", "dashboard", "Dashboard"),
    ("VIEW_AUDIT", "audit-logs", "Audit Logs"),
    ("AUDIT", "audit-logs", "Audit Logs"),
    ("PARTNERS", "partners", "Partners"),
    ("PREDICTIVE", "predictive-maintenance", "Predictive Maintenance"),
    ("NOTIFICATIONS", "notifications", "Notifications"),
]

MODULE_RULES.sort(key=lambda rule: len(rule[0]), reverse=True)

MODULE_ORDER = [
    "dashboard",
    "clients",
    "sites",
    "assets",
    "tickets",
    "schedule",
    "inspections",
    "workbench",
    "findings",
    "reports",
    "partners",
    "predictive-maintenance",
    "ai-models",
    "users",
    "roles",
    "configuration",
    "audit-logs",
    "notifications",
    "other",
]


def classify_module(name: str) -> tuple[str, str]:
    upper = name.strip().upper()
    for prefix, key, label in MODULE_RULES:
        if upper.startswith(prefix):
            return key, label
    head = upper.split("_", 1)[0] or "OTHER"
    return "other", head.title() if head != "OTHER" else "Other"


def infer_method(name: str) -> str:
    upper = name.strip().upper()
    if upper.endswith("_DELETE") or "_DELETE_" in upper:
        return "DELETE"
    if any(token in upper for token in ("_UNASSIGN", "_UPDATE", "_PATCH", "_STATUS")):
        return "PUT"
    if any(
        token in upper
        for token in (
            "_CREATE",
            "_UPLOAD",
            "_ASSIGN",
            "_ACCEPT",
            "_START",
            "_REJECT",
        )
    ):
        return "POST"
    return "GET"


def infer_action(name: str) -> str:
    return name.strip().upper()


def humanize_name(name: str) -> str:
    return " ".join(part.capitalize() for part in name.strip().split("_") if part)


def permission_endpoint(module_key: str) -> str:
    return f"/api/{module_key}"


def catalog_item(permission: Permission) -> dict:
    module_key, module_label = classify_module(permission.name)
    return {
        "id": permission.id,
        "name": permission.name,
        "label": permission.description or humanize_name(permission.name),
        "description": permission.description,
        "module_key": module_key,
        "module_label": module_label,
        "method": infer_method(permission.name),
        "action": infer_action(permission.name),
        "endpoint": permission_endpoint(module_key),
    }


def group_permissions(permissions: list[Permission]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for permission in permissions:
        item = catalog_item(permission)
        key = item["module_key"]
        if key not in grouped:
            grouped[key] = {
                "key": key,
                "label": item["module_label"],
                "permissions": [],
            }
        grouped[key]["permissions"].append(item)

    def sort_key(module: dict) -> tuple[int, str]:
        try:
            index = MODULE_ORDER.index(module["key"])
        except ValueError:
            index = len(MODULE_ORDER)
        return index, module["label"].lower()

    modules = sorted(grouped.values(), key=sort_key)
    for module in modules:
        module["permissions"].sort(key=lambda row: row["name"])
    return modules
