from app.common.utils import utc_now
from dotenv import load_dotenv
load_dotenv()
from contextlib import asynccontextmanager

from anyio import create_task_group
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware

from app.common.malware.router import router as security_router
from app.common.reference_data.router import (
    router as common_reference_router,
)
from app.common.reference_data.router import (
    router as reference_data_router,
)
from app.core.database import Base, engine

# Exception handlers
from app.core.exceptions import (
    AppException,
    app_exception_handler,
    general_exception_handler,
    validation_exception_handler,
)

# Logging and middleware
from app.core.logging_config import setup_logging
from app.core.middleware import TraceIDMiddleware

# Approval workflow rules (ST-035 / CONF-06)
from app.modules.approval_workflow.router import (
    router as approval_workflow_router,
)
from app.modules.assets.router import (
    global_router as global_assets_router,
)
from app.modules.assets.router import (
    router as assets_router,
)
from app.modules.assets_configuration.router import (
    asset_types_router,
)
from app.modules.audit_logs.router import router as audit_logs_router

# Auth models (must be imported before Base.metadata.create_all)

# Existing routers
from app.modules.auth.router import router as auth_router
from app.modules.clients.router import router as clients_router
from app.modules.competencies.reminders import schedule_reminders
from app.modules.competencies.router import (
    admin_router as competencies_admin_router,
)
from app.modules.competencies.router import (
    router as competencies_router,
)
from app.modules.component_library.router import router as component_library_router
from app.modules.configuration.router import (
    application_type_router,
    asset_condition_router,
    camera_profile_router,
    config_master_router,
    contract_status_router,
    equipment_category_router,
    inspection_frequency_router,
    manufacturer_router,
    model_router,
    priority_router,
    service_model_router,
)
from app.modules.configuration.router import (
    router as configuration_router,
)
from app.modules.configuration_versioning.router import (
    router as configuration_versioning_router,
)
from app.modules.contract_sla.router import (
    router as contract_sla_router,
)
from app.modules.crypto.router import router as crypto_router
from app.modules.customer_portal.router import router as customer_portal_router
from app.modules.dashboard.export_router import router as dashboard_export_router
from app.modules.dashboard.engineer_router import router as dashboard_engineer_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.inspection_bulk_upload.router import router as bulk_upload_router
from app.modules.inspections.router import reports_router, workbench_router
from app.modules.inspections.router import router as inspections_router
from app.modules.menu.router import router as menu_router
from app.modules.notifications.router import router as notifications_router
from app.modules.permissions.router import router as permissions_router
from app.modules.recommendation_library.router import (
    router as recommendation_library_router,
)

# Replacement camera model
from app.modules.replacement_cameras.router import (
    admin_router as replacement_camera_admin_router,
)

# Replacement camera routers
from app.modules.replacement_cameras.router import (
    ticket_router as replacement_camera_ticket_router,
)
from app.modules.report_access_logs.router import (
    router as report_access_logs_router,
)
from app.modules.report_configuration.router import (
    router as report_configuration_router,
)
from app.modules.role_permissions.router import (
    router as role_permissions_router,
)
from app.modules.roles.router import router as roles_router

# Severity configuration models
from app.modules.severity_configuration.router import (
    classification_scheme_router,
    severity_options_router,
)
from app.modules.severity_configuration.router import (
    router as severity_configuration_router,
)
from app.modules.search.listeners import register_search_listeners
from app.modules.search.models import SearchOutbox  # noqa: F401  (ST-176 table)
from app.modules.search.router import router as search_router
from app.modules.site_layouts.router import router as site_layouts_router
from app.modules.sites.router import (
    global_router as global_sites_router,
)
from app.modules.sites.router import (
    router as sites_router,
)
from app.modules.standards_profiles.router import router as standards_profiles_router

# from app.modules.tickets.models import Ticket, ReplacementCameraRequest  # noqa: F401
# from app.modules.tickets.replacement_camera_router import (
#     ticket_router as replacement_camera_ticket_router,
#     admin_router as replacement_camera_admin_router,
# )
# Existing ticket model
from app.modules.tickets.router import router as tickets_router
from app.modules.tickets.suggestion_router import router as ticket_suggestion_router
from app.modules.upload_policies.router import router as upload_policies_router
from app.modules.upload_policies.service import seed_default_upload_policies

# Existing application models
from app.modules.users.router import router as users_router

logger = setup_logging()

def _ensure_global_manufacturer_column() -> None:
    """Allow Manufacturer records to be global as well as site-linked."""
    from sqlalchemy import inspect, text

    try:
        inspector = inspect(engine)
        if "site_manufacturers" not in inspector.get_table_names():
            return
        columns = {
            column["name"]: column
            for column in inspector.get_columns("site_manufacturers")
        }
        if "site_id" not in columns:
            return
        if columns["site_id"].get("nullable"):
            return
        if engine.dialect.name == "mysql":
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE site_manufacturers MODIFY COLUMN site_id BINARY(16) NULL"))
        else:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE site_manufacturers ALTER COLUMN site_id DROP NOT NULL"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Global manufacturer column check failed (non-fatal): %s", exc)


def _ensure_manufacturer_nameplate_columns() -> None:
    """Add Asset linkage and panel specifications to Manufacturer records."""
    from sqlalchemy import inspect, text

    try:
        inspector = inspect(engine)
        if "site_manufacturers" not in inspector.get_table_names():
            return
        columns = {
            column["name"]
            for column in inspector.get_columns("site_manufacturers")
        }
        with engine.begin() as connection:
            if "asset_id" not in columns:
                asset_ddl = (
                    "ALTER TABLE site_manufacturers ADD COLUMN asset_id BINARY(16) NULL"
                    if engine.dialect.name == "mysql"
                    else "ALTER TABLE site_manufacturers ADD COLUMN asset_id BLOB NULL"
                )
                connection.execute(text(asset_ddl))
            if "specifications" not in columns:
                specifications_ddl = (
                    "ALTER TABLE site_manufacturers ADD COLUMN specifications JSON NULL"
                    if engine.dialect.name == "mysql"
                    else "ALTER TABLE site_manufacturers ADD COLUMN specifications TEXT NULL"
                )
                connection.execute(text(specifications_ddl))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Manufacturer nameplate column check failed (non-fatal): %s", exc)


def _backfill_asset_manufacturer_models() -> None:
    """Create global catalog records and links for existing asset nameplate values."""
    from datetime import datetime

    from sqlalchemy import func, select

    from app.common.utils import generate_uuid
    from app.core.database import SessionLocal
    from app.modules.assets.models import Asset
    from app.modules.configuration.models import SiteManufacturer

    try:
        with SessionLocal() as db:
            assets = db.scalars(
                select(Asset).where(
                    Asset.is_deleted.is_(False),
                    Asset.is_active.is_(True),
                )
            ).all()
            logger.info("Asset manufacturer backfill: loaded %d active assets", len(assets))

            manufacturer_names = {
                (asset.manufacturer or "").strip().lower()
                for asset in assets
                if (asset.manufacturer or "").strip()
            }
            manufacturers = (
                db.scalars(
                    select(SiteManufacturer)
                    .where(func.lower(SiteManufacturer.name).in_(manufacturer_names))
                    .order_by(SiteManufacturer.site_id.asc())
                ).all()
                if manufacturer_names
                else []
            )
            logger.info(
                "Asset manufacturer backfill: loaded %d catalog records for %d names",
                len(manufacturers),
                len(manufacturer_names),
            )
            manufacturers_by_name = {}
            global_manufacturers_by_name = {}
            for manufacturer in manufacturers:
                name_key = manufacturer.name.lower()
                manufacturers_by_name.setdefault(name_key, manufacturer)
                if manufacturer.site_id is None:
                    global_manufacturers_by_name.setdefault(name_key, manufacturer)

            logger.info("Asset manufacturer backfill: linking assets")
            for asset in assets:
                manufacturer_name = (asset.manufacturer or "").strip()
                model_name = (asset.model or "").strip()
                if not manufacturer_name:
                    continue

                name_key = manufacturer_name.lower()
                manufacturer = global_manufacturers_by_name.get(name_key)
                if manufacturer is None:
                    manufacturer = manufacturers_by_name.get(name_key)

                now = utc_now()
                if manufacturer is not None and manufacturer.site_id is not None:
                    manufacturer.site_id = None
                    global_manufacturers_by_name[name_key] = manufacturer

                if manufacturer is None:
                    manufacturer = SiteManufacturer(
                        id=generate_uuid(),
                        site_id=None,
                        name=manufacturer_name,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(manufacturer)
                    manufacturers_by_name[name_key] = manufacturer
                    global_manufacturers_by_name[name_key] = manufacturer

                if asset.manufacturer_id != manufacturer.id:
                    asset.manufacturer_id = manufacturer.id
                if manufacturer.name != manufacturer_name:
                    asset.manufacturer = manufacturer.name


            logger.info("Asset manufacturer backfill: committing changes")
            db.commit()
            logger.info("Asset manufacturer backfill: committed changes")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Asset manufacturer/model backfill failed (non-fatal): %s", exc)


def _ensure_ticket_camera_column() -> None:
    """Add the ticket camera column on databases created before this field."""
    from sqlalchemy import inspect, text

    try:
        inspector = inspect(engine)
        if "tickets" not in inspector.get_table_names():
            return
        columns = {column["name"] for column in inspector.get_columns("tickets")}
        if "camera_profile_id" in columns:
            return
        ddl = (
            "ALTER TABLE tickets ADD COLUMN camera_profile_id BINARY(16) NULL"
            if engine.dialect.name == "mysql"
            else "ALTER TABLE tickets ADD COLUMN camera_profile_id BLOB"
        )
        with engine.begin() as connection:
            connection.execute(text(ddl))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ticket camera column check failed (non-fatal): %s", exc)


# ST-176: queue search index updates for every customer/site/asset/ticket save.
register_search_listeners()


# ── Application lifespan ──────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Create any tables that don't exist yet (safe for existing tables).
    logger.info("Startup: creating database tables")
    Base.metadata.create_all(bind=engine, checkfirst=True)
    logger.info("Startup: database tables ready")
    logger.info("Startup: checking global manufacturer column")
    _ensure_global_manufacturer_column()
    logger.info("Startup: global manufacturer column ready")
    logger.info("Startup: checking manufacturer nameplate columns")
    _ensure_manufacturer_nameplate_columns()
    logger.info("Startup: manufacturer nameplate columns ready")
    logger.info("Startup: checking ticket camera column")
    _ensure_ticket_camera_column()
    logger.info("Startup: ticket camera column ready")
    from app.modules.sites.coordinates import ensure_site_coordinates
    logger.info("Startup: ensuring site coordinates")
    ensure_site_coordinates(engine)
    logger.info("Startup: site coordinates ready")
    logger.info("Startup: backfilling asset manufacturer records")
    _backfill_asset_manufacturer_models()
    logger.info("Startup: asset manufacturer backfill complete")

    from app.core.database import SessionLocal
    logger.info("Startup: seeding default upload policies")
    with SessionLocal() as upload_policy_db:
        seed_default_upload_policies(upload_policy_db)
    logger.info("Startup: default upload policies ready")

    # Seed default approval-workflow rules (idempotent — skips existing rows).
    try:
        logger.info("Startup: seeding approval workflow rules")
        from app.core.database import SessionLocal
        from app.modules.approval_workflow.seed import seed_approval_workflow_rules
        with SessionLocal() as _seed_db:
            result = seed_approval_workflow_rules(_seed_db)
            logger.info("Approval workflow seed: %s", result)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Approval workflow seed failed (non-fatal): %s", exc)

    try:
        logger.info("Startup: seeding joint severity defaults")
        from app.core.database import SessionLocal
        from app.modules.inspections.joint_severity_seed import (
            seed_joint_severity_defaults,
        )
        with SessionLocal() as _seed_db:
            result = seed_joint_severity_defaults(_seed_db)
            logger.info("Joint severity seed: %s", result)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Joint severity seed failed (non-fatal): %s", exc)

    try:
        logger.info("Startup: synchronizing endpoint permissions")
        from app.core.database import SessionLocal
        from app.modules.roles.seed_permissions import (
            grant_customer_portal_permissions,
            sync_endpoint_permissions,
        )
        with SessionLocal() as _seed_db:
            result = sync_endpoint_permissions(_seed_db)
            logger.info("Endpoint permission sync: %s", result)
            granted = grant_customer_portal_permissions(_seed_db)
            logger.info("Customer portal permission grant: %s", granted)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Endpoint permission sync failed (non-fatal): %s", exc)

    async with create_task_group() as tasks:
        tasks.start_soon(schedule_reminders, SessionLocal)
        try:
            yield
        finally:
            tasks.cancel_scope.cancel()


app = FastAPI(
    title="ThermalAI User Service",
    swagger_ui_parameters={"persistAuthorization": True},
    lifespan=lifespan,
)

# Middleware
app.add_middleware(TraceIDMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:5175",
        "http://127.0.0.1:5175",
        "https://thermalai-gui.netlify.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Exception handlers
app.add_exception_handler(
    AppException,
    app_exception_handler,
)

app.add_exception_handler(
    Exception,
    general_exception_handler,
)

app.add_exception_handler(
    RequestValidationError,
    validation_exception_handler,
)


# Register existing application routers
app.include_router(crypto_router)
app.include_router(auth_router)
app.include_router(permissions_router)
app.include_router(roles_router)
app.include_router(users_router)
app.include_router(competencies_router)
app.include_router(competencies_admin_router)
app.include_router(clients_router)
app.include_router(dashboard_router)
app.include_router(dashboard_engineer_router)
app.include_router(dashboard_export_router)
app.include_router(sites_router)
app.include_router(global_sites_router)
app.include_router(assets_router)
app.include_router(global_assets_router)
app.include_router(contract_sla_router)
app.include_router(tickets_router)
app.include_router(replacement_camera_ticket_router)
app.include_router(replacement_camera_admin_router)
app.include_router(notifications_router)
app.include_router(role_permissions_router)
app.include_router(menu_router)
app.include_router(component_library_router)
app.include_router(configuration_router)
app.include_router(service_model_router)
app.include_router(equipment_category_router)
app.include_router(asset_condition_router)
app.include_router(inspection_frequency_router)
app.include_router(priority_router)
app.include_router(contract_status_router)
app.include_router(manufacturer_router)
app.include_router(model_router)
app.include_router(camera_profile_router)
app.include_router(configuration_versioning_router)
app.include_router(audit_logs_router)
app.include_router(inspections_router)
app.include_router(customer_portal_router)
app.include_router(bulk_upload_router)
app.include_router(workbench_router)
app.include_router(reports_router)
app.include_router(application_type_router)
app.include_router(config_master_router)
app.include_router(report_configuration_router)
app.include_router(recommendation_library_router)
app.include_router(site_layouts_router)
app.include_router(search_router)
app.include_router(reference_data_router)
# Register severity configuration endpoints
# app.include_router(severity_configuration_router)
# Register severity configuration endpoints
app.include_router(severity_configuration_router)
app.include_router(standards_profiles_router)
app.include_router(classification_scheme_router)
app.include_router(severity_options_router)
app.include_router(security_router)
app.include_router(asset_types_router)
app.include_router(report_access_logs_router)
app.include_router(ticket_suggestion_router)
app.include_router(common_reference_router)
app.include_router(approval_workflow_router)
app.include_router(upload_policies_router)

@app.get("/health")
def health_check():
    logger.info("Health check called")

    return {
        "success": True,
        "message": "ThermalAI User Service is running",
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=8001, reload=True)
