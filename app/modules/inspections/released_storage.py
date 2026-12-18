"""Write released report PDFs into an Object Lock bucket.

Each object is stored once, under a key that includes the file hash, with a
compliance retention period. Downloads read those bytes back. They are not
rendered again.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from io import BytesIO
from uuid import UUID

from minio.commonconfig import COMPLIANCE, GOVERNANCE
from minio.objectlockconfig import DAYS, ObjectLockConfig
from minio.retention import Retention

from app.core.config import settings


class ReleasedReportStorageError(Exception):
    """The locked report object could not be written or read."""


def storage_url(bucket: str, object_name: str) -> str:
    return f"minio://{bucket}/{object_name}"


def parse_storage_url(url: str) -> tuple[str, str]:
    prefix = "minio://"
    if not url or not url.startswith(prefix) or "/" not in url[len(prefix):]:
        raise ReleasedReportStorageError(
            "Released report is missing its Object Lock location."
        )
    bucket, _, object_name = url[len(prefix):].partition("/")
    if not bucket or not object_name:
        raise ReleasedReportStorageError(
            "Released report is missing its Object Lock location."
        )
    return bucket, object_name


def _retention_mode() -> str:
    mode = (settings.MINIO_REPORT_RETENTION_MODE or COMPLIANCE).upper()
    if mode not in (COMPLIANCE, GOVERNANCE):
        raise ReleasedReportStorageError(
            "MINIO_REPORT_RETENTION_MODE must be COMPLIANCE or GOVERNANCE."
        )
    return mode


def _client():
    from app.core.minio_client import minio_client

    return minio_client


def ensure_object_lock_bucket(client, bucket: str) -> None:
    """Create the released-report bucket with Object Lock, then set retention."""
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket, object_lock=True)
    days = int(settings.MINIO_REPORT_RETENTION_DAYS)
    if days < 1:
        raise ReleasedReportStorageError(
            "MINIO_REPORT_RETENTION_DAYS must be at least 1."
        )
    mode = _retention_mode()
    try:
        client.set_object_lock_config(
            bucket,
            ObjectLockConfig(mode, days, DAYS),
        )
    except ReleasedReportStorageError:
        raise
    except Exception as exc:
        raise ReleasedReportStorageError(
            "Released-report bucket is not Object Lock storage. "
            f"Create '{bucket}' with object lock enabled."
        ) from exc


def store_released_pdf(
    pdf: bytes,
    inspection_id: UUID,
    version_number: int,
    *,
    client=None,
) -> str:
    """Upload one immutable PDF. Returns the minio:// location."""
    client = client or _client()
    bucket = settings.MINIO_REPORT_BUCKET_NAME
    ensure_object_lock_bucket(client, bucket)

    file_sha256 = hashlib.sha256(pdf).hexdigest()
    object_name = (
        f"inspections/{inspection_id}/v{version_number}/{file_sha256}.pdf"
    )
    url = storage_url(bucket, object_name)
    if _object_exists(client, bucket, object_name):
        return url

    retain_until = datetime.now(timezone.utc) + timedelta(
        days=int(settings.MINIO_REPORT_RETENTION_DAYS)
    )
    try:
        client.put_object(
            bucket_name=bucket,
            object_name=object_name,
            data=BytesIO(pdf),
            length=len(pdf),
            content_type="application/pdf",
            retention=Retention(_retention_mode(), retain_until),
        )
    except Exception as exc:
        raise ReleasedReportStorageError(
            "Could not store the released PDF in Object Lock storage."
        ) from exc
    return url


def read_released_pdf(url: str, *, client=None) -> bytes:
    """Return the exact bytes stored for a released version."""
    client = client or _client()
    bucket, object_name = parse_storage_url(url)
    try:
        response = client.get_object(bucket, object_name)
    except Exception as exc:
        raise ReleasedReportStorageError(
            "The locked released PDF could not be read."
        ) from exc
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()


def _object_exists(client, bucket: str, object_name: str) -> bool:
    try:
        client.stat_object(bucket, object_name)
        return True
    except Exception:
        return False
