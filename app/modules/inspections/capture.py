"""ST-063. Use the inspection's asset, never a client-provided asset ID."""
import hashlib
import io
import logging
from uuid import uuid4

from fastapi import HTTPException


def select_capture(images, wanted):
    latest = max(images, key=lambda f: f.created_at, default=None)
    context = getattr(latest, "capture_context", None)
    if not context:
        return None
    for image in images:
        ctx = image.capture_context or {}
        if ctx.get("pair_id") == context["pair_id"] and ctx.get("role") == wanted:
            return image
    raise HTTPException(409, "Requested image missing from this pair.")


def save_pair(service, inspection_id, user, originals, readings, replace, *, upload,
              remove, record, parent_type, now):
    readings = readings.copy()
    db = service.db
    inspection = service.repository.get_by_id(inspection_id, for_update=True)
    if not inspection:
        raise HTTPException(404, "Inspection not found.")
    from .capture_tags import check_assignment, options, resolve_tags
    check_assignment(db, inspection, user)
    if str(user.id) != readings.pop("owner_id") or str(inspection.asset_id) != readings.pop("asset_id"):
        raise HTTPException(409, "Account or asset changed. Reopen the inspection.")
    previous = service.repository.get_images_for_inspection(inspection_id, for_update=True)
    pair_id = readings.pop("request_id")
    expected = readings.pop("previous_ids")
    for role, _, _, data in originals:
        if hashlib.sha256(data).hexdigest() != readings.pop(role + "_sha256"):
            raise HTTPException(422, "Image checksum mismatch.")
    confirmed = readings.pop("asset_confirmed", False)
    reviewed = readings.pop("warning_acknowledged", False)
    if len(previous) == 2 and all(
        (item.capture_context or {}).get("pair_id") == pair_id and item.uploaded_by == user.id
        for item in previous
    ):
        hashes = {role: hashlib.sha256(data).hexdigest() for role, _, _, data in originals}
        if any(hashes.get(row.capture_context["role"]) != row.scan_sha256 for row in previous):
            raise HTTPException(409, "A different pair already uses this request ID.")
        if any(row.capture_context.get(key) != value
               for row in previous for key, value in readings.items()):
            raise HTTPException(409, "This request ID was already used with different tags or readings.")
        return service._to_response(inspection, include_images=True, lock_images=True)
    if sorted(str(row.id) for row in previous) != sorted(expected):
        raise HTTPException(409, "Stored images changed. Review the inspection before replacing.")
    service._assert_no_pending_revisit(inspection)
    service._assert_image_change_allowed(inspection)
    service._assert_analysis_writable(inspection)
    details = inspection.report_details or {}
    if inspection.status not in ("PENDING", "IN_PROGRESS", "IMAGE_UPLOADED") or (
        details and details.get("rejection_type") != "recapture"
    ):
        raise HTTPException(409, "Image pairs can only be saved before analysis.")
    resolve_tags(options(db, inspection), readings)
    if bool(previous) != replace:
        raise HTTPException(409, "Images changed. Refresh the inspection and try again.")
    from .pair_review import review_pair
    readings.update(review_pair(originals, confirmed, reviewed))
    paths = []
    committing = False
    try:
        for old in previous:
            old.is_deleted = True
            old.deleted_at = now
        for role, file, ext, data in originals:
            uid = uuid4()
            path = f"inspections/{inspection_id}/{uid}{ext}"
            upload(file_object=io.BytesIO(data), object_name=path,
                   content_type=file.content_type, file_size=len(data))
            paths.append(path)
            item = record(db=db, parent_type=parent_type, parent_id=inspection_id,
                          purpose="inspection_image", file_name=file.filename,
                          mime_type=file.content_type, file_size=len(data), storage_path=path,
                          uploaded_by=user.id, file_id=uid,
                          scan_sha256=hashlib.sha256(data).hexdigest())
            item.capture_context = dict(readings, pair_id=pair_id, role=role)
        inspection.report_details = None
        inspection.status = "IMAGE_UPLOADED"
        inspection.updated_at = now
        service.repository.update(inspection)
        service._sync_ticket_from_inspections(inspection.ticket_id)
        result = service._to_response(inspection, include_images=True, lock_images=True)
        committing = True
        db.commit()
        return result
    except Exception:
        db.rollback()
        # A lost commit acknowledgement can mean the rows already exist.
        # Never delete the referenced originals in that ambiguous case.
        if committing:
            logging.exception("Verify commit outcome for pair %s before cleaning up %s", pair_id, paths)
            raise
        for path in paths:
            try:
                remove(path)
            except Exception:
                logging.exception("Could not clean up %s", path)
        raise
