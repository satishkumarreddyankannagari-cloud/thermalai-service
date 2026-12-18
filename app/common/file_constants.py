from enum import StrEnum


class FileParentType(StrEnum):
    TICKETS = "tickets"
    ASSETS = "assets_bulk_upload"
    CONTRACTS = "contracts"
    SLA = "sla"
    SITE_LAYOUTS = "site_layouts"
    INSPECTIONS = "inspections"
    INSPECTION_BULK_UPLOAD_SESSIONS = "inspection_bulk_upload_sessions"
    REPORT_TEMPLATE = "report_templates"

    # ST-056
    USER_COMPETENCIES = "user_competencies"
    # asset-photos
    ASSET_PHOTOS = "asset_photos"


class FilePurpose(StrEnum):
    ATTACHMENT = "attachment"
    BULK_IMPORT = "bulk_import"
    CONTRACT_DOCUMENT = "contract_document"
    SLA_DOCUMENT = "sla_document"
    INSPECTION_IMAGE = "inspection_image"
    SITE_LAYOUT_IMAGE = "site_layout_image"

    # ST-056
    COMPETENCY_CERTIFICATE = "competency_certificate"
    # asset-photo
    ASSET_PHOTO = "asset_photo"
    ASSET_PHOTO_COVER = "asset_photo_cover"
