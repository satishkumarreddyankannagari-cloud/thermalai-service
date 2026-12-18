"""Read-only lookup of a confirmed inspection thermal/optical pair (ST-107)."""
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import select

MATCHED = {"AUTO_MATCHED", "MANUAL_MATCHED"}
RASTER_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def resolve_optical_member(rows, inspection_id, thermal_file_id):
    """Reject ambiguous, deleted, cross-inspection or unconfirmed pairs."""
    if len(rows) != 2:
        return None
    by_type = {image.image_type: (image, record) for image, record in rows}
    if set(by_type) != {"flir", "optical"}:
        return None
    thermal, _ = by_type["flir"]
    optical, optical_file = by_type["optical"]
    if (
        thermal.file_id != thermal_file_id
        or not thermal.image_group_id
        or thermal.image_group_id != optical.image_group_id
        or thermal.upload_session_id != optical.upload_session_id
        or thermal.pairing_status not in MATCHED
        or optical.pairing_status != thermal.pairing_status
    ):
        return None
    for image, record in rows:
        if (
            image.is_deleted or record is None or record.is_deleted
            or image.inspection_id != inspection_id
            or record.id != image.file_id
            or record.parent_type != "inspections"
            or record.parent_id != inspection_id
            or record.scan_status != "CLEAN"
        ):
            return None
    return optical_file


def find_optical_file(db, inspection_id, thermal_file_id):
    from app.modules.inspection_bulk_upload.models import InspectionBulkUploadImage as Image
    from app.modules.files.models import FileMaster

    source = db.scalar(select(Image).where(
        Image.file_id == thermal_file_id,
        Image.inspection_id == inspection_id,
        Image.image_type == "flir",
        Image.is_deleted.is_(False),
    ))
    if source is None or not source.image_group_id:
        return None
    # Include all active group members, even those with invalid ownership;
    # do not hide ambiguity by filtering out extra members before validation.
    rows = db.execute(select(Image, FileMaster).outerjoin(
        FileMaster, FileMaster.id == Image.file_id,
    ).where(
        Image.upload_session_id == source.upload_session_id,
        Image.image_group_id == source.image_group_id,
        Image.is_deleted.is_(False),
    )).all()
    return resolve_optical_member(rows, inspection_id, thermal_file_id)


def stream_paired_optical(db, inspection_id, thermal_file_id):
    record = find_optical_file(db, inspection_id, thermal_file_id)
    if record is None or not record.storage_path:
        raise HTTPException(404, "Matching optical image not found.")
    media = (record.mime_type or "").split(";", 1)[0].strip().lower()
    if media not in RASTER_TYPES:
        raise HTTPException(415, "Optical image format is not supported for preview.")
    from app.core.minio_client import get_file

    try:
        obj = get_file(record.storage_path)
    except Exception as exc:
        raise HTTPException(502, "Optical image storage unavailable.") from exc

    def chunks():
        try:
            while True:
                chunk = obj.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                obj.close()
            finally:
                obj.release_conn()

    return StreamingResponse(chunks(), media_type=media, headers={
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    })
