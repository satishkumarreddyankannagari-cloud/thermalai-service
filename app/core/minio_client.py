import os

import certifi
import urllib3

from minio import Minio


# =========================================================
# MINIO CONFIGURATION
# =========================================================

MINIO_ENDPOINT = os.getenv(
    "MINIO_ENDPOINT",
    "localhost:9000",
)

MINIO_ACCESS_KEY = os.getenv(
    "MINIO_ACCESS_KEY",
)

MINIO_SECRET_KEY = os.getenv(
    "MINIO_SECRET_KEY",
)

MINIO_BUCKET = os.getenv(
    "MINIO_BUCKET_NAME",
    "thermalai",
)

MINIO_DOCUMENT_FOLDER = os.getenv(
    "MINIO_DOCUMENT_FOLDER",
    "tickets",
)

MINIO_SECURE = (
    os.getenv(
        "MINIO_SECURE",
        "false",
    ).lower()
    == "true"
)


# =========================================================
# MINIO CLIENT
# Require a valid TLS certificate and hostname for HTTPS endpoints.
# =========================================================

_http_client = urllib3.PoolManager(
    cert_reqs="CERT_REQUIRED",
    ca_certs=certifi.where(),
    retries=urllib3.Retry(
        total=5,
        backoff_factor=0.2,
        status_forcelist=[500, 502, 503, 504],
    ),
)

minio_client = Minio(
    MINIO_ENDPOINT,
    access_key=MINIO_ACCESS_KEY,
    secret_key=MINIO_SECRET_KEY,
    secure=MINIO_SECURE,
    http_client=_http_client,
)


# =========================================================
# ENSURE BUCKET
# =========================================================

def ensure_bucket() -> None:
    """
    Create the MinIO bucket if it does not already exist.
    """

    if not minio_client.bucket_exists(MINIO_BUCKET):
        minio_client.make_bucket(MINIO_BUCKET)


# =========================================================
# UPLOAD FILE
# =========================================================

def upload_file(
    file_object,
    object_name: str,
    content_type: str | None,
    file_size: int,
) -> None:
    """
    Upload a file to MinIO.
    """

    file_object.seek(0)

    minio_client.put_object(
        bucket_name=MINIO_BUCKET,
        object_name=object_name,
        data=file_object,
        length=file_size,
        content_type=(
            content_type
            or "application/octet-stream"
        ),
    )


# =========================================================
# GET FILE
# =========================================================

def get_file(object_name: str):
    """
    Retrieve a file from MinIO.

    Raises:
        S3Error: If the object does not exist or MinIO returns an error.
    """

    print("========== MINIO GET FILE ==========")
    print("Bucket:", MINIO_BUCKET)
    print("Object:", object_name)
    print("Endpoint:", MINIO_ENDPOINT)
    print("Secure:", MINIO_SECURE)
    print("====================================")

    return minio_client.get_object(
        bucket_name=MINIO_BUCKET,
        object_name=object_name,
    )


# =========================================================
# CHECK FILE EXISTS
# =========================================================

def check_file_exists(
    object_name: str,
) -> bool:
    """
    Check whether an object exists in MinIO.
    """

    try:
        minio_client.stat_object(
            bucket_name=MINIO_BUCKET,
            object_name=object_name,
        )

        return True

    except Exception as e:
        print(
            f"MinIO object check failed: {repr(e)}"
        )

        return False


# =========================================================
# DELETE FILE
# =========================================================

def delete_file(
    object_name: str,
) -> None:
    """
    Delete a file from MinIO.
    """

    minio_client.remove_object(
        bucket_name=MINIO_BUCKET,
        object_name=object_name,
    )


# =========================================================
# DOWNLOAD FILE (returns bytes)
# =========================================================

def download_file(object_name: str) -> bytes:
    """
    Download an object from MinIO and return its content as bytes.
    Used by the analyze proxy to fetch images before forwarding to AI service.
    """
    response = minio_client.get_object(
        bucket_name=MINIO_BUCKET,
        object_name=object_name,
    )
    try:
        return response.read()
    finally:
        response.close()
        response.release_conn()
