from app.common.utils import utc_now

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.modules.users.models import User

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_permission
from app.modules.configuration.models import DropdownOption
from app.modules.severity_configuration.schemas import (
    APIMessageResponse,
    ClassificationSchemeCreate,
    ClassificationSchemeResponse,
    SeverityConfigurationCreate,
    SeverityConfigurationListResponse,
    SeverityConfigurationResponse,
    SeverityConfigurationStatusUpdate,
    SeverityConfigurationSummaryResponse,
    SeverityConfigurationUpdate,
    SeverityConfigurationWriteResponse,
)
from app.modules.severity_configuration.service import (
    SeverityConfigurationService,
)
from app.modules.severity_configuration.models import DefectClass


# ---------------------------------------------------------
# ROUTERS
# ---------------------------------------------------------

router = APIRouter(
    prefix="/api/config/severity-configurations",
    tags=["Severity Configuration"],
    dependencies=[Depends(get_current_user)],
)

classification_scheme_router = APIRouter(
    prefix="/api/config/classification-schemes",
    tags=["Classification Schemes"],
    dependencies=[Depends(get_current_user)],
)

severity_options_router = APIRouter(
    prefix="/api/config/severities",
    tags=["Severity Options"],
    dependencies=[Depends(get_current_user)],
)


# ---------------------------------------------------------
# SHARED DROPDOWN HELPERS
# ---------------------------------------------------------

def _create_dropdown_option(
    db: Session,
    *,
    dropdown_key: str,
    value: str,
    description: str | None,
):
    value = value.strip().upper()

    # description is NOT NULL in the DB — coerce None / blank to ""
    description = (description or "").strip()

    if not value:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Dropdown value cannot be empty.",
        )

    existing = db.scalar(
        select(DropdownOption).where(
            DropdownOption.dropdown_key == dropdown_key,
            func.lower(DropdownOption.value) == value.lower(),
            DropdownOption.is_active.is_(True),
        )
    )

    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dropdown option already exists.",
        )

    now = utc_now()

    option = DropdownOption(
        dropdown_key=dropdown_key,
        value=value,
        description=description,
        sort_order=0,
        is_active=True,
        created_at=now,
        updated_at=now,
    )

    try:
        db.add(option)
        db.commit()
        db.refresh(option)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dropdown option already exists.",
        ) from exc
    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "message": "Dropdown option created successfully.",
        "data": {
            "id": str(option.id),
            "value": option.value,
            "label": (
                option.description
                or option.value.replace("_", " ").title()
            ),
            "description": option.description,
            "is_active": option.is_active,
        },
    }


def _get_dropdown_option(
    db: Session,
    *,
    option_id: UUID,
    dropdown_key: str,
) -> DropdownOption:
    option = db.scalar(
        select(DropdownOption).where(
            DropdownOption.id == option_id,
            DropdownOption.dropdown_key == dropdown_key,
        )
    )

    if option is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dropdown option not found.",
        )

    return option


def _update_dropdown_option(
    db: Session,
    *,
    option_id: UUID,
    dropdown_key: str,
    data: ClassificationSchemeCreate,
):
    option = _get_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key=dropdown_key,
    )

    value = data.value.strip()

    if not value:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Dropdown value cannot be empty.",
        )

    duplicate = db.scalar(
        select(DropdownOption).where(
            DropdownOption.dropdown_key == dropdown_key,
            func.lower(DropdownOption.value) == value.lower(),
            DropdownOption.id != option_id,
        )
    )

    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dropdown option already exists.",
        )

    option.value = value
    option.description = data.description
    option.updated_at = utc_now()

    try:
        db.commit()
        db.refresh(option)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Dropdown option already exists.",
        ) from exc
    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "message": "Dropdown option updated successfully.",
        "data": {
            "id": str(option.id),
            "value": option.value,
            "label": (
                option.description
                or option.value.replace("_", " ").title()
            ),
            "description": option.description,
            "is_active": option.is_active,
        },
    }


def _deactivate_dropdown_option(
    db: Session,
    *,
    option_id: UUID,
    dropdown_key: str,
):
    option = _get_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key=dropdown_key,
    )

    option.is_active = False
    option.updated_at = utc_now()

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "success": True,
        "message": "Dropdown option deleted successfully.",
    }


# ---------------------------------------------------------
# CLASSIFICATION SCHEMES CRUD + SEARCH
# ---------------------------------------------------------

@classification_scheme_router.get("", dependencies=[Depends(require_permission("CONFIG_CLASSIFICATION_SCHEMES_LIST_VIEW"))])
def list_classification_schemes(
    search: str | None = Query(default=None, max_length=100),
    db: Session = Depends(get_db),
):
    statement = select(DropdownOption).where(
        DropdownOption.dropdown_key == "classification_scheme",
        DropdownOption.is_active.is_(True),
    )

    if search and search.strip():
        term = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                DropdownOption.value.ilike(term),
                DropdownOption.description.ilike(term),
            )
        )

    schemes = db.scalars(
        statement.order_by(DropdownOption.value)
    ).all()

    return [
        {
            "id": str(scheme.id),
            "value": scheme.value,
            "label": scheme.description or scheme.value,
            "description": scheme.description,
            "is_active": scheme.is_active,
        }
        for scheme in schemes
    ]


@classification_scheme_router.post(
    "",
    response_model=ClassificationSchemeResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("CONFIG_CLASSIFICATION_SCHEMES_CREATE"))],
)
def create_classification_scheme(
    data: ClassificationSchemeCreate,
    db: Session = Depends(get_db),
):
    value = data.value.strip()

    if not value:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Classification scheme cannot be empty.",
        )

    # description is NOT NULL in the DB — coerce None / blank to ""
    description = (data.description or "").strip()

    existing = db.scalar(
        select(DropdownOption).where(
            DropdownOption.dropdown_key == "classification_scheme",
            func.lower(DropdownOption.value) == value.lower(),
            DropdownOption.is_active.is_(True),
        )
    )

    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Classification scheme already exists.",
        )

    now = utc_now()

    scheme = DropdownOption(
        dropdown_key="classification_scheme",
        value=value,
        description=description,
        sort_order=0,
        is_active=True,
        created_at=now,
        updated_at=now,
    )

    try:
        db.add(scheme)
        db.commit()
        db.refresh(scheme)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Classification scheme already exists.",
        ) from exc
    except Exception:
        db.rollback()
        raise

    return scheme


@classification_scheme_router.put("/{option_id}", dependencies=[Depends(require_permission("CONFIG_CLASSIFICATION_SCHEMES_UPDATE"))])
def update_classification_scheme(
    option_id: UUID,
    data: ClassificationSchemeCreate,
    db: Session = Depends(get_db),
):
    return _update_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key="classification_scheme",
        data=data,
    )


@classification_scheme_router.delete("/{option_id}", dependencies=[Depends(require_permission("CONFIG_CLASSIFICATION_SCHEMES_DELETE"))])
def delete_classification_scheme(
    option_id: UUID,
    db: Session = Depends(get_db),
):
    return _deactivate_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key="classification_scheme",
    )


# ---------------------------------------------------------
# SEVERITY OPTIONS CRUD + SEARCH
# ---------------------------------------------------------

@severity_options_router.get("", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_LIST_VIEW"))])
def list_severity_options(
    search: str | None = Query(default=None, max_length=100),
    db: Session = Depends(get_db),
):
    statement = select(DropdownOption).where(
        DropdownOption.dropdown_key == "severity",
        DropdownOption.is_active.is_(True),
    )

    if search and search.strip():
        term = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                DropdownOption.value.ilike(term),
                DropdownOption.description.ilike(term),
            )
        )

    options = db.scalars(
        statement.order_by(DropdownOption.value)
    ).all()

    return [
        {
            "id": str(option.id),
            "value": option.value,
            "label": (
                option.description
                or option.value.replace("_", " ").title()
            ),
            "description": option.description,
            "is_active": option.is_active,
        }
        for option in options
    ]


@severity_options_router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("CONFIG_SEVERITIES_CREATE"))],
)
def create_severity_option(
    data: ClassificationSchemeCreate,
    db: Session = Depends(get_db),
):
    return _create_dropdown_option(
        db,
        dropdown_key="severity",
        value=data.value,
        description=data.description,
    )


@severity_options_router.put("/{option_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_UPDATE"))])
def update_severity_option(
    option_id: UUID,
    data: ClassificationSchemeCreate,
    db: Session = Depends(get_db),
):
    return _update_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key="severity",
        data=data,
    )


@severity_options_router.delete("/{option_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_DELETE"))])
def delete_severity_option(
    option_id: UUID,
    db: Session = Depends(get_db),
):
    return _deactivate_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key="severity",
    )


# ---------------------------------------------------------
# DEFECT CLASSES  — dedicated  `defect_classes`  table
#
# ai_key          — exact string the AI model returns, e.g. "broken_cracked"
# display_label   — human-readable UI label, e.g. "Broken / Cracked"
# default_severity — severity assigned on detection, e.g. "Critical"
# ---------------------------------------------------------


class _DefectClassPayload(BaseModel):
    ai_key: str = Field(..., min_length=1, max_length=100)
    display_label: str = Field(..., min_length=1, max_length=200)
    default_severity: str = Field(..., min_length=1, max_length=100)


def _dc_to_dict(dc: DefectClass) -> dict:
    return {
        "id":               str(dc.id),
        "value":            dc.ai_key,          # keep "value" for frontend compat
        "label":            dc.display_label,
        "default_severity": dc.default_severity,
        "sort_order":       dc.sort_order,
        "is_active":        dc.is_active,
    }


@severity_options_router.get("/defect-classes", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_DEFECT_CLASSES_LIST_VIEW"))])
def list_defect_classes(
    db: Session = Depends(get_db),
):
    """Return all active defect classes from the dedicated defect_classes table."""
    rows = db.scalars(
        select(DefectClass)
        .where(DefectClass.is_active.is_(True))
        .order_by(DefectClass.sort_order, DefectClass.ai_key)
    ).all()
    return [_dc_to_dict(r) for r in rows]


@severity_options_router.post(
    "/defect-classes",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("CONFIG_SEVERITIES_DEFECT_CLASSES_CREATE"))],
)
def create_defect_class(
    data: _DefectClassPayload,
    db: Session = Depends(get_db),
):
    """Add a new defect class to the defect_classes table."""
    ai_key = data.ai_key.strip().lower()

    if not ai_key:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="ai_key cannot be empty.",
        )

    existing = db.scalar(
        select(DefectClass).where(
            func.lower(DefectClass.ai_key) == ai_key,
        )
    )
    if existing is not None:
        if existing.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A defect class with this AI key already exists.",
            )
        # Reactivate if previously soft-deleted
        existing.is_active = True
        existing.display_label = data.display_label.strip()
        existing.default_severity = data.default_severity.strip()
        existing.updated_at = utc_now()
        db.commit()
        db.refresh(existing)
        return _dc_to_dict(existing)

    # Count active rows for sort_order
    count = db.scalar(
        select(func.count()).select_from(DefectClass).where(DefectClass.is_active.is_(True))
    ) or 0

    now = utc_now()
    dc = DefectClass(
        ai_key=ai_key,
        display_label=data.display_label.strip(),
        default_severity=data.default_severity.strip(),
        sort_order=count + 1,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(dc)
        db.commit()
        db.refresh(dc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A defect class with this AI key already exists.",
        )
    return _dc_to_dict(dc)


@severity_options_router.put("/defect-classes/{defect_class_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_DEFECT_CLASSES_UPDATE"))])
def update_defect_class(
    defect_class_id: UUID,
    data: _DefectClassPayload,
    db: Session = Depends(get_db),
):
    """Update display label and/or default severity of a defect class."""
    dc = db.scalar(
        select(DefectClass).where(DefectClass.id == defect_class_id)
    )
    if dc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Defect class not found.",
        )

    dc.display_label = data.display_label.strip()
    dc.default_severity = data.default_severity.strip()
    dc.updated_at = utc_now()

    db.commit()
    db.refresh(dc)
    return _dc_to_dict(dc)


@severity_options_router.delete("/defect-classes/{defect_class_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_DEFECT_CLASSES_DELETE"))])
def delete_defect_class(
    defect_class_id: UUID,
    db: Session = Depends(get_db),
):
    """Soft-delete a defect class (sets is_active = False)."""
    dc = db.scalar(
        select(DefectClass).where(DefectClass.id == defect_class_id)
    )
    if dc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Defect class not found.",
        )

    dc.is_active = False
    dc.updated_at = utc_now()
    db.commit()
    return {"success": True, "message": "Defect class deactivated."}


# ---------------------------------------------------------
# STATIC MEASUREMENT UNITS
# ---------------------------------------------------------

@severity_options_router.get("/units", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_UNITS_LIST_VIEW"))])
def list_measurement_units():
    return [
        {
            "value": "CELSIUS",
            "label": "Celsius (°C)",
        },
        {
            "value": "FAHRENHEIT",
            "label": "Fahrenheit (°F)",
        },
    ]


# ---------------------------------------------------------
# MEASUREMENT TYPES CRUD + SEARCH
# ---------------------------------------------------------

@severity_options_router.get("/measurement-types", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_MEASUREMENT_TYPES_LIST_VIEW"))])
def list_measurement_types(
    search: str | None = Query(default=None, max_length=100),
    db: Session = Depends(get_db),
):
    statement = select(DropdownOption).where(
        DropdownOption.dropdown_key == "measurement_type",
        DropdownOption.is_active.is_(True),
    )

    if search and search.strip():
        term = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                DropdownOption.value.ilike(term),
                DropdownOption.description.ilike(term),
            )
        )

    options = db.scalars(
        statement.order_by(DropdownOption.value)
    ).all()

    return [
        {
            "id": str(option.id),
            "value": option.value,
            "label": (
                option.description
                or option.value.replace("_", " ").title()
            ),
            "description": option.description,
            "is_active": option.is_active,
        }
        for option in options
    ]


@severity_options_router.post(
    "/measurement-types",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("CONFIG_SEVERITIES_MEASUREMENT_TYPES_CREATE"))],
)
def create_measurement_type(
    data: ClassificationSchemeCreate,
    db: Session = Depends(get_db),
):
    return _create_dropdown_option(
        db,
        dropdown_key="measurement_type",
        value=data.value,
        description=data.description,
    )


@severity_options_router.put("/measurement-types/{option_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_MEASUREMENT_TYPES_UPDATE"))])
def update_measurement_type(
    option_id: UUID,
    data: ClassificationSchemeCreate,
    db: Session = Depends(get_db),
):
    return _update_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key="measurement_type",
        data=data,
    )


@severity_options_router.delete("/measurement-types/{option_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_MEASUREMENT_TYPES_DELETE"))])
def delete_measurement_type(
    option_id: UUID,
    db: Session = Depends(get_db),
):
    return _deactivate_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key="measurement_type",
    )


# ---------------------------------------------------------
# COMPARISON METHODS CRUD + SEARCH
# ---------------------------------------------------------

@severity_options_router.get("/comparison-methods", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_COMPARISON_METHODS_LIST_VIEW"))])
def list_comparison_methods(
    measurement_type: str = Query(..., min_length=1),
    search: str | None = Query(default=None, max_length=100),
    db: Session = Depends(get_db),
):
    measurement_type = measurement_type.strip().upper()

    statement = select(DropdownOption).where(
        DropdownOption.dropdown_key
        == f"comparison_method:{measurement_type}",
        DropdownOption.is_active.is_(True),
    )

    if search and search.strip():
        term = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                DropdownOption.value.ilike(term),
                DropdownOption.description.ilike(term),
            )
        )

    options = db.scalars(
        statement.order_by(DropdownOption.value)
    ).all()

    return [
        {
            "id": str(option.id),
            "value": option.value,
            "label": (
                option.description
                or option.value.replace("_", " ").title()
            ),
            "description": option.description,
            "is_active": option.is_active,
        }
        for option in options
    ]


@severity_options_router.post(
    "/comparison-methods",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("CONFIG_SEVERITIES_COMPARISON_METHODS_CREATE"))],
)
def create_comparison_method(
    data: ClassificationSchemeCreate,
    measurement_type: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    measurement_type = measurement_type.strip().upper()

    return _create_dropdown_option(
        db,
        dropdown_key=f"comparison_method:{measurement_type}",
        value=data.value,
        description=data.description,
    )


@severity_options_router.put("/comparison-methods/{option_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_COMPARISON_METHODS_UPDATE"))])
def update_comparison_method(
    option_id: UUID,
    data: ClassificationSchemeCreate,
    measurement_type: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    measurement_type = measurement_type.strip().upper()

    return _update_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key=f"comparison_method:{measurement_type}",
        data=data,
    )


@severity_options_router.delete("/comparison-methods/{option_id}", dependencies=[Depends(require_permission("CONFIG_SEVERITIES_COMPARISON_METHODS_DELETE"))])
def delete_comparison_method(
    option_id: UUID,
    measurement_type: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    measurement_type = measurement_type.strip().upper()

    return _deactivate_dropdown_option(
        db,
        option_id=option_id,
        dropdown_key=f"comparison_method:{measurement_type}",
    )


# ---------------------------------------------------------
# SEVERITY CONFIGURATION SUMMARY
# ---------------------------------------------------------

@router.get(
    "/summary",
    response_model=SeverityConfigurationSummaryResponse,
    dependencies=[Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_SUMMARY_LIST_VIEW"))],
)
def get_severity_configuration_summary(
    db: Session = Depends(get_db),
):
    return SeverityConfigurationService(db).get_summary()


# ---------------------------------------------------------
# LIST, SEARCH, FILTER AND PAGINATION
# ---------------------------------------------------------

@router.get(
    "",
    response_model=SeverityConfigurationListResponse,
    dependencies=[Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_LIST_VIEW"))],
)
def get_severity_configurations(
    search: str | None = Query(default=None, max_length=150),
    classification_scheme: str | None = Query(default=None),
    equipment_category: str | None = Query(default=None),
    configuration_status: str | None = Query(
        default=None,
        alias="status",
        pattern="^(INACTIVE|ACTIVE)$",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
):
    items, total = SeverityConfigurationService(db).list_all(
        search=search,
        classification_scheme=classification_scheme,
        equipment_category=equipment_category,
        status_filter=configuration_status,
        page=page,
        page_size=page_size,
    )

    return {
        "data": items,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
        },
    }


# ---------------------------------------------------------
# DEDICATED CONFIGURATION SEARCH
# ---------------------------------------------------------

@router.get(
    "/search",
    response_model=SeverityConfigurationListResponse,
    dependencies=[Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_SEARCH_LIST_VIEW"))],
)
def search_severity_configurations(
    search: str = Query(..., min_length=1, max_length=150),
    classification_scheme: str | None = Query(default=None),
    equipment_category: str | None = Query(default=None),
    configuration_status: str | None = Query(
        default=None,
        alias="status",
        pattern="^(INACTIVE|ACTIVE)$",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
):
    items, total = SeverityConfigurationService(db).list_all(
        search=search,
        classification_scheme=classification_scheme,
        equipment_category=equipment_category,
        status_filter=configuration_status,
        page=page,
        page_size=page_size,
    )

    return {
        "data": items,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
        },
    }


# ---------------------------------------------------------
# CREATE SEVERITY CONFIGURATION
# ---------------------------------------------------------

@router.post(
    "",
    response_model=SeverityConfigurationWriteResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_severity_configuration(
    data: SeverityConfigurationCreate,
    current_user: User = Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_CREATE")),
    db: Session = Depends(get_db),
):
    configuration = SeverityConfigurationService(db).create(
        data,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Severity configuration created successfully.",
        "data": configuration,
    }
# ---------------------------------------------------------
# UPDATE CONFIGURATION STATUS
# ---------------------------------------------------------

@router.patch(
    "/{configuration_id}/status",
    response_model=APIMessageResponse,
)
def update_severity_configuration_status(
    configuration_id: UUID,
    payload: SeverityConfigurationStatusUpdate,
    current_user: User = Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_STATUS_PATCH")),
    db: Session = Depends(get_db),
):
    result = SeverityConfigurationService(db).update_status(
        configuration_id=configuration_id,
        new_status=payload.status,
        current_user=current_user,
    )

    return {
        "success": result["success"],
        "message": result["message"],
    }

# ---------------------------------------------------------
# GET ONE SEVERITY CONFIGURATION
# ---------------------------------------------------------

@router.get(
    "/{configuration_id}",
    response_model=SeverityConfigurationResponse,
    dependencies=[Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_DETAILS_VIEW"))],
)
def get_severity_configuration(
    configuration_id: UUID,
    db: Session = Depends(get_db),
):
    return SeverityConfigurationService(db).get_one(
        configuration_id
    )


# ---------------------------------------------------------
# UPDATE SEVERITY CONFIGURATION
# ---------------------------------------------------------

@router.put(
    "/{configuration_id}",
    response_model=SeverityConfigurationWriteResponse,
)
def update_severity_configuration(
    configuration_id: UUID,
    data: SeverityConfigurationUpdate,
    current_user: User = Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_UPDATE")),
    db: Session = Depends(get_db),
):
    configuration = SeverityConfigurationService(db).update(
        configuration_id,
        data,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Severity configuration updated successfully.",
        "data": configuration,
    }

# ---------------------------------------------------------
# SOFT DELETE SEVERITY CONFIGURATION
# ---------------------------------------------------------

@router.delete(
    "/{configuration_id}",
    response_model=APIMessageResponse,
)
def delete_severity_configuration(
    configuration_id: UUID,
    current_user: User = Depends(require_permission("CONFIG_SEVERITY_CONFIGURATIONS_DELETE")),
    db: Session = Depends(get_db),
):
    SeverityConfigurationService(db).delete(
        configuration_id,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Severity configuration deleted successfully.",
    }