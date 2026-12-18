"""
Assets Configuration Module for Thermal AI.
Provides dynamic asset type configuration, reusable standard fields,
and asset-type field mapping schemas, models, services, and routers.
"""

from app.modules.assets_configuration.constants import (
    CANONICAL_STANDARD_FIELDS,
    CANONICAL_STANDARD_FIELD_DEFINITIONS,
    SUPPORTED_FIELD_TYPES,
)
from app.modules.assets_configuration.models import (
    AssetType,
    AssetTypeStandardField,
    AssetTypeFieldMaster,
)
from app.modules.assets_configuration.schemas import (
    AssetTypeCreate,
    AssetTypeUpdate,
    AssetTypeResponse,
    AssetTypeFieldCreate,
    AssetTypeFieldUpdate,
    AssetTypeFieldResponse,
    AssetTypeStandardFieldItem,
    ConsolidatedAssetTypeFieldsResponse,
    ConfigurationActionResponse,
    StandardFieldCreate,
    StandardFieldUpdate,
    StandardFieldResponse,
)
from app.modules.assets_configuration.repository import AssetConfigurationRepository
from app.modules.assets_configuration.service import AssetConfigurationService
from app.modules.assets_configuration.router import (
    asset_types_router,
    standard_fields_router,
)
from app.modules.assets_configuration.validator import (
    parse_field_options,
    validate_asset_field_value,
)

__all__ = [
    "CANONICAL_STANDARD_FIELDS",
    "CANONICAL_STANDARD_FIELD_DEFINITIONS",
    "SUPPORTED_FIELD_TYPES",
    "AssetType",
    "AssetTypeStandardField",
    "AssetTypeFieldMaster",
    "AssetTypeCreate",
    "AssetTypeUpdate",
    "AssetTypeResponse",
    "AssetTypeFieldCreate",
    "AssetTypeFieldUpdate",
    "AssetTypeFieldResponse",
    "AssetTypeStandardFieldItem",
    "ConsolidatedAssetTypeFieldsResponse",
    "ConfigurationActionResponse",
    "StandardFieldCreate",
    "StandardFieldUpdate",
    "StandardFieldResponse",
    "AssetConfigurationRepository",
    "AssetConfigurationService",
    "asset_types_router",
    "standard_fields_router",
    "parse_field_options",
    "validate_asset_field_value",
]
