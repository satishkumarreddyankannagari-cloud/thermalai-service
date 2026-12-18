"""
Canonical standard field mapping and configuration constants.
Strictly enforced: No unapproved aliases. Unmapped standard fields are rejected.
"""

from typing import Any

CANONICAL_STANDARD_FIELD_DEFINITIONS: dict[str, dict[str, Any]] = {
    "manufacturer": {
        "column": "manufacturer",
        "type": "string",
        "label": "Manufacturer",
        "description": "Equipment manufacturer name",
    },
    "model": {
        "column": "model",
        "type": "string",
        "label": "Model",
        "description": "Equipment model name or number",
    },
    "commissioned_date": {
        "column": "commissioned_date",
        "type": "date",
        "label": "Commissioned Date",
        "description": "Date asset was put into active service",
    },
    "voltage": {
        "column": "voltage",
        "type": "string",
        "label": "Voltage",
        "description": "Operating voltage specification (e.g. 11kV, 480 V AC, 1000 V DC)",
    },
    "current": {
        "column": "current",
        "type": "string",
        "label": "Current",
        "description": "Operating current specification (e.g. 1000A, 25 A)",
    },
    "rating": {
        "column": "rating",
        "type": "string",
        "label": "Rating",
        "description": "Power or operational capacity rating (e.g. 1500 kVA, 60 kW)",
    },
    "criticality": {
        "column": "criticality",
        "type": "select",
        "label": "Criticality",
        "description": "Asset operational criticality level",
        "options": ["Low", "Medium", "High", "Critical"],
    },
    "condition": {
        "column": "condition",
        "type": "select",
        "label": "Condition",
        "description": "Physical condition assessment",
        "options": {
            "active": ["Normal", "Advisory", "Minor", "Major", "Critical"],
            "historical": ["Good", "Fair", "Poor"],
        },
    },
    "load": {
        "column": "load",
        "type": "integer",
        "label": "Load",
        "description": "Operational load percentage (0 - 100%)",
    },
    "health_score": {
        "column": "health_score",
        "type": "integer",
        "label": "Health Score",
        "description": "Computed or inspected health score (0 - 100)",
    },
    "last_inspection": {
        "column": "last_inspection",
        "type": "date",
        "label": "Last Inspection",
        "description": "Date of the most recent inspection",
    },
    "area": {
        "column": "area",
        "type": "string",
        "label": "Area",
        "description": "Physical area or zone within site",
    },
    "description": {
        "column": "description",
        "type": "string",
        "label": "Description",
        "description": "Detailed asset description or notes",
    },
}

CANONICAL_STANDARD_FIELDS: dict[str, str] = {
    k: v["column"] for k, v in CANONICAL_STANDARD_FIELD_DEFINITIONS.items()
}

SUPPORTED_FIELD_TYPES: set[str] = {
    "string",
    "integer",
    "number",
    "boolean",
    "date",
    "select",
    "multiselect",
}

# Reserved keys that cannot be configured as type-specific dynamic fields
RESERVED_FIELD_KEYS: set[str] = {
    "manufacturer",
    "model",
    "manufacturer_id",
    "model_id",
    "id",
    "asset_id",
    "asset_code",
    "site_id",
    "asset_type_id",
    "name",
    "code",
    "asset_type",
    "equipment_category",
    "equipment_category_id",
    "additional_fields",
    "standard_fields",
    "created_at",
    "updated_at",
    "is_deleted",
    "deleted_at",
    "file_id",
    "upload_status",
}
