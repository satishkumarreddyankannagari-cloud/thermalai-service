from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

BulkUploadHistoryStatus = Literal[
    "UPLOADING",
    "PROCESSING",
    "READY_FOR_REVIEW",
    "CONFIRMED",
    "CANCELLED",
]


# =========================================================
# REQUEST SCHEMAS
# =========================================================


class BulkUploadImageClassificationRequest(BaseModel):
    image_type: str


class ManualImagePairRequest(BaseModel):
    thermal_image_id: UUID
    optical_image_id: UUID


class BulkUploadImageInspectionTagRequest(BaseModel):
    inspection_id: UUID | None = None


class BulkUploadImagesBulkTagRequest(BaseModel):
    image_ids: list[UUID] = Field(min_length=1)
    inspection_id: UUID | None = None


# =========================================================
# LEAN & OPTIMIZED RESPONSE SCHEMAS
# Stripped of redundant/internal fields to maximize payload speed
# =========================================================


class BulkUploadSessionResponse(BaseModel):
    id: UUID
    ticket_id: UUID
    status: str
    created_at: datetime
    confirmed_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class BulkUploadImageFileResponse(BaseModel):
    """
    Optimized image response schema.
    Transfers essential display and pairing properties without
    unused EXIF sequence tokens or internal classification markers.
    """

    id: UUID
    file_id: UUID
    inspection_id: UUID | None = None
    file_name: str
    storage_url: str
    image_type: str
    captured_at: datetime | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    width: int | None = None
    height: int | None = None
    image_group_id: UUID | None = None
    pairing_method: str | None = None
    pairing_status: str

    model_config = ConfigDict(from_attributes=True)


class BulkUploadFileResponse(BaseModel):
    session_id: UUID
    image: BulkUploadImageFileResponse


class BulkUploadSessionDetailResponse(BaseModel):
    session: BulkUploadSessionResponse
    files: list[BulkUploadImageFileResponse] = []


class PairingPreviewSummary(BaseModel):
    total_files: int
    matched_pairs: int
    matched_files: int
    unmatched_files: int
    ambiguous_groups: int
    ambiguous_files: int


class PairingPreviewPairResponse(BaseModel):
    image_group_id: UUID
    thermal: BulkUploadImageFileResponse
    optical: BulkUploadImageFileResponse
    matched_by: str
    confidence: str


class PairingPreviewUnmatchedResponse(BaseModel):
    image: BulkUploadImageFileResponse
    reason: str


class PairingPreviewAmbiguousResponse(BaseModel):
    files: list[BulkUploadImageFileResponse]
    reason: str
    matching_by: str


class PairingPreviewResponse(BaseModel):
    session_id: UUID
    status: str
    summary: PairingPreviewSummary
    pairs: list[PairingPreviewPairResponse] = []
    unmatched_files: list[PairingPreviewUnmatchedResponse] = []
    ambiguous_matches: list[PairingPreviewAmbiguousResponse] = []


class BulkUploadPairMutationResponse(BaseModel):
    image_group_id: UUID
    pairing_status: str
    images: list[BulkUploadImageFileResponse]


class BulkUploadConfirmationResponse(BaseModel):
    session: BulkUploadSessionResponse
    ticket_id: UUID
    confirmed_file_count: int
    updated_inspection_ids: list[UUID]


class BulkUploadReviewValidationResponse(BaseModel):
    session_id: UUID
    can_confirm: bool
    total_files: int
    included_files: int
    errors: list[str] = Field(default_factory=list)

    # Internal tracking collections excluded from JSON wire payload
    unresolved_files: list[UUID] = Field(default_factory=list, exclude=True)
    unknown_type_files: list[UUID] = Field(default_factory=list, exclude=True)
    untagged_files: list[UUID] = Field(default_factory=list, exclude=True)
    invalid_groups: list[UUID] = Field(default_factory=list, exclude=True)
    invalid_inspection_assignments: list[UUID] = Field(
        default_factory=list, exclude=True
    )
    invalid_file_records: list[UUID] = Field(default_factory=list, exclude=True)

    model_config = ConfigDict(from_attributes=True)


class BulkUploadImageRemovalResponse(BaseModel):
    session_id: UUID
    image_id: UUID
    removed_from_active_session: bool = True
    message: str
    affected_image_id: UUID | None = None
    affected_image_status: str | None = None

    # Internal persistence flags excluded from JSON wire payload
    database_records_soft_deleted: bool = Field(default=True, exclude=True)
    minio_object_retained: bool = Field(default=False, exclude=True)
    minio_object_deleted: bool = Field(default=True, exclude=True)

    model_config = ConfigDict(from_attributes=True)


class BulkUploadHistoryActor(BaseModel):
    id: UUID
    display_name: str


class BulkUploadHistorySummary(BaseModel):
    total_sessions: int
    active_sessions: int
    confirmed_sessions: int
    cancelled_sessions: int


class BulkUploadHistoryItem(BaseModel):
    id: UUID
    ticket_id: UUID
    status: str
    created_at: datetime
    updated_at: datetime
    uploaded_by: BulkUploadHistoryActor
    confirmed_at: datetime | None = None
    confirmed_by: BulkUploadHistoryActor | None = None

    # Includes subsequently removed/cancelled image metadata.
    uploaded_file_count: int


class BulkUploadHistoryListResponse(BaseModel):
    items: list[BulkUploadHistoryItem]
    total: int
    page: int
    page_size: int
    visibility_scope: Literal["ticket", "own_sessions"]
    summary: BulkUploadHistorySummary


class BulkUploadHistoryImage(BaseModel):
    id: UUID
    file_id: UUID
    file_name: str | None = None
    image_type: str
    inspection_id: UUID | None = None
    image_group_id: UUID | None = None
    pairing_status: str
    pairing_method: str | None = None
    captured_at: datetime | None = None
    # Historical metadata may survive deletion of the physical object.
    removed: bool
    preview_url: str | None = None


class BulkUploadHistoryDetailResponse(BaseModel):
    session: BulkUploadHistoryItem
    files: list[BulkUploadHistoryImage]
