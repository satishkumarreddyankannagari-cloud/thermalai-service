"""Evidence about a capture, never proof of equipment identity."""
from dataclasses import replace
from io import BytesIO

from fastapi import HTTPException
from PIL import Image

from app.modules.inspection_bulk_upload.pairing_service import (
    ImagePairingService, ImageType, extract_image_metadata,
)


def _serial(data):
    # EXIF BodySerialNumber. Do not store raw camera identifiers.
    with Image.open(BytesIO(data)) as image:
        exif = image.getexif()
        value = exif.get(42033) or exif.get_ifd(34665).get(42033)
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    value = str(value or "").strip(" \x00").casefold()
    return "" if value in ("unknown", "none", "n/a") or not value.strip("0") else value


def _evaluate(originals):
    images, serials = [], []
    for role, file, _, data in originals:
        meta = extract_image_metadata(data, file_name=file.filename, file_id=role)
        # Roles were validated from the actual bytes by read_pair.
        images.append(replace(meta, image_type=ImageType(role)))
        serials.append(_serial(data))
    a, b = images
    result = ImagePairingService().pair_images(images)
    method = result.pairs[0].matched_by if result.pairs else "none"
    serial = ("same" if serials[0] == serials[1] else "different") if all(serials) else "unknown"
    reasons = []
    if serial == "different":
        reasons.append("Camera serial numbers differ.")
    for key in ("camera_make", "camera_model"):
        left, right = [(getattr(m, key) or "").strip().casefold() for m in images]
        if left and right and left != right:
            reasons.append("Camera makes or models differ.")
            break
    if a.captured_at and b.captured_at and a.captured_at != b.captured_at:
        reasons.append("Capture times differ.")
    if method == "filename_sequence":
        reasons.append("Consecutive filenames suggest a pair but cannot verify it.")
    elif method == "none":
        reasons.append("No matching capture time or filename sequence. Separate photos may be valid.")
    return method, serial, " ".join(reasons)


def review_pair(originals, confirmed, reviewed):
    try:
        method, serial, reason = _evaluate(originals)
    except Exception:
        # A malformed or vendor-specific EXIF block must never grant an automatic match.
        method, serial, reason = "unknown", "unknown", "Capture metadata could not be read."
    if not confirmed or (reason and not reviewed):
        raise HTTPException(409, "Pair review required: " + (reason or "Confirm the selected asset and component."))
    return dict(asset_confirmed=True, pairing_method=method, serial_comparison=serial,
                pairing_warning=reason or None, warning_acknowledged=bool(reason and reviewed))
