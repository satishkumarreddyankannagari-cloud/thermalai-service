"""Idempotent seed for the joint ΔT severity profile and recommendations.

Bands mirror the Team1 pipeline thresholds (ΔT in °C):
  Critical  ΔT >= 40
  Major     22 <= ΔT < 40
  Minor     10 <= ΔT < 22
  Advisory   1 <= ΔT < 10

Skips with a log warning when the joint application type is not configured.
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.common.utils import utc_now
from app.core.config import settings
from app.modules.configuration.models import DropdownOption
from app.modules.configuration_versioning.service import ConfigVersionService
from app.modules.recommendation_library.models import (
    ApplicationDefectClassMapping,
    RecommendationLibraryEntry,
)
from app.modules.severity_configuration.models import (
    DefectClass,
    SeverityBand,
    SeverityConfiguration,
)
from app.modules.recommendation_library.service import ENTITY_TYPE

logger = logging.getLogger(__name__)

JOINT_DEFECT_AI_KEY = "joint_thermal_anomaly"
JOINT_PROFILE_NAME = "Joint ΔT Severity (Team1)"
JOINT_EQUIPMENT_CATEGORY = "Cable Joint / Termination"
JOINT_CLASSIFICATION_SCHEME = "INTERNAL"

SEVERITY_OPTIONS = (
    ("Critical", 1),
    ("Major", 2),
    ("Minor", 3),
    ("Advisory", 4),
)

# (priority, severity, min_value, max_value, action)
BANDS = (
    (
        1,
        "Critical",
        40.0,
        None,
        "There is a significant imbalance that must be addressed once and for all.",
    ),
    (
        2,
        "Major",
        22.0,
        40.0,
        "Continuously monitor until a solution can be found.",
    ),
    (
        3,
        "Minor",
        10.0,
        22.0,
        "Indicates a potential flaw that has to be fixed as soon as feasible.",
    ),
    (
        4,
        "Advisory",
        1.0,
        10.0,
        "A potential shortage needs further examination.",
    ),
)

RECOMMENDATIONS = {
    "Critical": (
        "Joint overheating: Critical",
        "Isolate the circuit if safe to do so and escalate immediately. "
        "Inspect and re-terminate or replace the joint before re-energising.",
    ),
    "Major": (
        "Joint overheating: Major",
        "Schedule corrective work soon. Re-torque connections, clean contact "
        "surfaces and re-inspect at the next monitoring interval.",
    ),
    "Minor": (
        "Joint overheating: Minor",
        "Plan a fix at the next maintenance window. Check connection tightness "
        "and look for early signs of contact wear.",
    ),
    "Advisory": (
        "Joint overheating: Advisory",
        "Keep under routine monitoring. Recheck the joint on the next thermal "
        "survey to confirm the temperature difference is not rising.",
    ),
}


def _joint_application_type(db: Session) -> DropdownOption | None:
    return db.scalar(
        select(DropdownOption).where(
            DropdownOption.dropdown_key == "application_type",
            DropdownOption.is_active.is_(True),
            DropdownOption.ai_service_key == "joints",
        ).limit(1)
    )


def _ensure_dropdown(db: Session, key: str, value: str, description: str, sort_order: int) -> None:
    exists = db.scalar(
        select(DropdownOption.id).where(
            DropdownOption.dropdown_key == key,
            func.upper(func.trim(DropdownOption.value)) == value.upper(),
        ).limit(1)
    )
    if exists is None:
        now = utc_now()
        db.add(
            DropdownOption(
                dropdown_key=key,
                value=value,
                description=description,
                sort_order=sort_order,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )


def _ensure_defect_class(db: Session) -> DefectClass:
    defect = db.scalar(select(DefectClass).where(DefectClass.ai_key == JOINT_DEFECT_AI_KEY))
    if defect is None:
        defect = DefectClass(
            ai_key=JOINT_DEFECT_AI_KEY,
            display_label="Joint thermal anomaly",
            default_severity="Advisory",
            sort_order=900,
            is_active=True,
        )
        db.add(defect)
        db.flush()
    return defect


def _ensure_profile(db: Session) -> None:
    exists = db.scalar(
        select(SeverityConfiguration.id).where(
            SeverityConfiguration.name == JOINT_PROFILE_NAME,
            SeverityConfiguration.client_id.is_(None),
            SeverityConfiguration.is_deleted.is_(False),
        ).limit(1)
    )
    if exists is not None:
        return
    profile = SeverityConfiguration(
        name=JOINT_PROFILE_NAME,
        classification_scheme=JOINT_CLASSIFICATION_SCHEME,
        edition=None,
        equipment_category=JOINT_EQUIPMENT_CATEGORY,
        measurement_type=settings.SEVERITY_DELTA_MEASUREMENT_TYPE.strip().upper(),
        comparison_method=settings.SEVERITY_JOINT_COMPARISON_METHOD.strip().upper(),
        unit="CELSIUS",
        client_id=None,
        status="ACTIVE",
        is_deleted=False,
    )
    db.add(profile)
    db.flush()
    for priority, severity, low, high, action in BANDS:
        db.add(
            SeverityBand(
                configuration_id=profile.id,
                priority=priority,
                severity=severity,
                min_value=low,
                max_value=high,
                action=action,
            )
        )


def _ensure_recommendations(db: Session, application_type: DropdownOption, defect: DefectClass) -> int:
    versioning = ConfigVersionService(db)
    created = 0
    for severity, (title, text) in RECOMMENDATIONS.items():
        exists = db.scalar(
            select(RecommendationLibraryEntry.id).where(
                RecommendationLibraryEntry.application_type_id == application_type.id,
                RecommendationLibraryEntry.defect_class_id == defect.id,
                func.lower(RecommendationLibraryEntry.severity) == severity.lower(),
                RecommendationLibraryEntry.customer_id.is_(None),
                RecommendationLibraryEntry.is_default.is_(True),
                RecommendationLibraryEntry.is_deleted.is_(False),
            ).limit(1)
        )
        if exists is not None:
            continue
        now = utc_now()
        entry = RecommendationLibraryEntry(
            application_type_id=application_type.id,
            defect_class_id=defect.id,
            severity=severity,
            customer_id=None,
            title=title,
            recommendation_text=text,
            is_default=True,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        db.add(entry)
        db.flush()
        versioning.record_initial_version(ENTITY_TYPE, entry, current_user=None)
        created += 1
    return created


def seed_joint_severity_defaults(db: Session) -> dict:
    """Create joint severity defaults. Safe to run on every startup."""
    application_type = _joint_application_type(db)
    if application_type is None:
        logger.warning(
            "Joint severity seed skipped: no active application_type with ai_service_key='joints'."
        )
        return {"skipped": True}

    _ensure_dropdown(
        db,
        "measurement_type",
        settings.SEVERITY_DELTA_MEASUREMENT_TYPE.strip().upper(),
        "Temperature difference",
        1,
    )
    _ensure_dropdown(
        db,
        f"comparison_method:{settings.SEVERITY_DELTA_MEASUREMENT_TYPE.strip().upper()}",
        settings.SEVERITY_JOINT_COMPARISON_METHOD.strip().upper(),
        "Joint max minus legacy reference",
        1,
    )
    for value, order in SEVERITY_OPTIONS:
        _ensure_dropdown(db, "severity", value, value, order)

    defect = _ensure_defect_class(db)
    if db.scalar(
        select(ApplicationDefectClassMapping.id).where(
            ApplicationDefectClassMapping.application_type_id == application_type.id,
            ApplicationDefectClassMapping.defect_class_id == defect.id,
        ).limit(1)
    ) is None:
        now = utc_now()
        db.add(
            ApplicationDefectClassMapping(
                application_type_id=application_type.id,
                defect_class_id=defect.id,
                is_recommendable=True,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
        )

    _ensure_profile(db)
    created = _ensure_recommendations(db, application_type, defect)
    db.commit()
    return {"skipped": False, "recommendations_created": created}
