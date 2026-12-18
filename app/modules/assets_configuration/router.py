from uuid import UUID
from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_admin, require_permission
from app.modules.users.models import User
from app.modules.assets_configuration.schemas import (
    AssetTypeCreate,
    AssetTypeUpdate,
    AssetTypeResponse,
    AssetTypeFieldCreate,
    AssetTypeFieldUpdate,
    AssetTypeFieldResponse,
    ConsolidatedAssetTypeFieldsResponse,
    ConfigurationActionResponse,
    StatusUpdate,
    AssetTypePageResponse,
    AssetTypeFieldPageResponse,
)
from app.modules.assets_configuration.service import AssetConfigurationService


# ==============================================================================
# ASSET TYPES ROUTER
# ==============================================================================

asset_types_router = APIRouter(
    prefix="/api/asset-types",
    tags=["Asset Types Configuration"],
)


@asset_types_router.post(
    "",
    response_model=AssetTypeResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_asset_type(
    payload: AssetTypeCreate,
    request: Request,
    current_user: User = Depends(require_permission("ASSET_TYPES_CREATE")),
    db: Session = Depends(get_db),
):
    trace_id = getattr(request.state, "trace_id", None)
    return AssetConfigurationService(db).create_asset_type(
        data=payload,
        current_user=current_user,
        trace_id=trace_id,
    )



@asset_types_router.get(
    "",
    response_model=AssetTypePageResponse,
    summary="List asset types",
    description="List asset types with pagination and optional filtering by active status and equipment category.",
)
def list_asset_types(
    is_active: bool | None = Query(default=None),
    equipment_category: str | None = Query(
        default=None,
        description="Filter by equipment category name",
    ),
    equipment_category_id: UUID | None = Query(
        default=None,
        description="Filter by equipment category option ID",
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    current_user: User = Depends(require_permission("ASSET_TYPES_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetConfigurationService(db).list_asset_types_paginated(
        is_active=is_active,
        equipment_category=equipment_category,
        equipment_category_id=equipment_category_id,
        page=page,
        page_size=page_size,
    )



@asset_types_router.get(
    "/fields",
    response_model=list[ConsolidatedAssetTypeFieldsResponse],
    summary="Get standard fields for all active asset types",
    description="Retrieve consolidated active standard fields grouped by active asset types.",
)
def get_consolidated_asset_type_fields(
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetConfigurationService(db).get_consolidated_standard_fields()


@asset_types_router.get(
    "/{asset_type_id}",
    response_model=AssetTypeResponse,
)
def get_asset_type(
    asset_type_id: UUID,
    current_user: User = Depends(require_permission("ASSET_TYPES_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetConfigurationService(db).get_asset_type_by_id(asset_type_id)


@asset_types_router.put(
    "/{asset_type_id}",
    response_model=AssetTypeResponse,
)
def update_asset_type(
    asset_type_id: UUID,
    payload: AssetTypeUpdate,
    request: Request,
    current_user: User = Depends(require_permission("ASSET_TYPES_UPDATE")),
    db: Session = Depends(get_db),
):
    trace_id = getattr(request.state, "trace_id", None)
    return AssetConfigurationService(db).update_asset_type(
        asset_type_id=asset_type_id,
        data=payload,
        current_user=current_user,
        trace_id=trace_id,
    )


@asset_types_router.patch(
    "/{asset_type_id}/status",
    response_model=AssetTypeResponse,
    summary="Update asset type status",
    description="Update the active/inactive status of an asset type.",
)
def update_asset_type_status(
    asset_type_id: UUID,
    payload: StatusUpdate,
    current_user: User = Depends(require_permission("ASSET_TYPES_STATUS_PATCH")),
    db: Session = Depends(get_db),
):
    return AssetConfigurationService(db).set_asset_type_status(
        asset_type_id=asset_type_id,
        is_active=payload.is_active,
        current_user=current_user,
    )


@asset_types_router.delete(
    "/{asset_type_id}",
    response_model=ConfigurationActionResponse,
    summary="Delete asset type",
    description="Delete an asset type. Rejected if associated assets exist.",
)
def delete_asset_type(
    asset_type_id: UUID,
    request: Request,
    current_user: User = Depends(require_permission("ASSET_TYPES_DELETE")),
    db: Session = Depends(get_db),
):
    trace_id = getattr(request.state, "trace_id", None)
    return AssetConfigurationService(db).delete_asset_type(
        asset_type_id=asset_type_id,
        current_user=current_user,
        trace_id=trace_id,
    )



# ==============================================================================
# ASSET TYPE FIELD CONFIGURATION (NESTED)
# ==============================================================================

@asset_types_router.post(
    "/{asset_type_id}/fields",
    response_model=AssetTypeFieldResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_field_to_asset_type(
    asset_type_id: UUID,
    payload: AssetTypeFieldCreate,
    request: Request,
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_CREATE")),
    db: Session = Depends(get_db),
):
    trace_id = getattr(request.state, "trace_id", None)
    return AssetConfigurationService(db).add_field_to_asset_type(
        asset_type_id=asset_type_id,
        data=payload,
        current_user=current_user,
        trace_id=trace_id,
    )

@asset_types_router.get(
    "/{asset_type_id}/fields",
    response_model=AssetTypeFieldPageResponse,
)
def list_fields_for_asset_type(
    asset_type_id: UUID,
    is_active: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetConfigurationService(db).list_fields_for_asset_type_paginated(
        asset_type_id=asset_type_id,
        is_active=is_active,
        page=page,
        page_size=page_size,
    )



@asset_types_router.get(
    "/{asset_type_id}/fields/active",
    response_model=list[AssetTypeFieldResponse],
)
def get_active_fields_for_asset_type(
    asset_type_id: UUID,
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_ACTIVE_VIEW")),
    db: Session = Depends(get_db),
):
    """
    Returns active field configurations for dynamic asset creation/editing form.
    Ordered by display_order ascending.
    """
    return AssetConfigurationService(db).get_active_fields_for_asset_type(
        asset_type_id=asset_type_id
    )


@asset_types_router.get(
    "/{asset_type_id}/fields/{field_id}",
    response_model=AssetTypeFieldResponse,
    summary="Get field mapping details",
    description="Retrieve details of an asset type field mapping by ID.",
)
def get_field_mapping(
    asset_type_id: UUID,
    field_id: UUID,
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return AssetConfigurationService(db).get_field_mapping_by_id(
        asset_type_id=asset_type_id,
        field_id=field_id,
    )


@asset_types_router.put(
    "/{asset_type_id}/fields/{field_id}",
    response_model=AssetTypeFieldResponse,
)
def update_field_mapping(
    asset_type_id: UUID,
    field_id: UUID,
    payload: AssetTypeFieldUpdate,
    request: Request,
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_UPDATE")),
    db: Session = Depends(get_db),
):
    trace_id = getattr(request.state, "trace_id", None)
    return AssetConfigurationService(db).update_field_mapping(
        asset_type_id=asset_type_id,
        field_id=field_id,
        data=payload,
        current_user=current_user,
        trace_id=trace_id,
    )


@asset_types_router.patch(
    "/{asset_type_id}/fields/{field_id}/status",
    response_model=AssetTypeFieldResponse,
    summary="Update field mapping status",
    description="Update the active/inactive status of an asset type field mapping.",
)
def update_field_mapping_status(
    asset_type_id: UUID,
    field_id: UUID,
    payload: StatusUpdate,
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_STATUS_PATCH")),
    db: Session = Depends(get_db),
):
    return AssetConfigurationService(db).set_field_mapping_status(
        asset_type_id=asset_type_id,
        field_id=field_id,
        is_active=payload.is_active,
        current_user=current_user,
    )


@asset_types_router.delete(
    "/{asset_type_id}/fields/{field_id}",
    response_model=ConfigurationActionResponse,
    summary="Delete field mapping",
    description="Remove a field mapping from a particular asset type.",
)
def delete_field_mapping(
    asset_type_id: UUID,
    field_id: UUID,
    request: Request,
    current_user: User = Depends(require_permission("ASSET_TYPES_FIELDS_DELETE")),
    db: Session = Depends(get_db),
):
    trace_id = getattr(request.state, "trace_id", None)
    return AssetConfigurationService(db).delete_field_mapping(
        asset_type_id=asset_type_id,
        field_id=field_id,
        current_user=current_user,
        trace_id=trace_id,
    )


# ==============================================================================
# OBSOLETE GLOBAL STANDARD FIELDS ROUTER (REMOVED)
# Standard fields now belong directly to individual Asset Types.
# ==============================================================================

standard_fields_router = APIRouter()
