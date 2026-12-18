"""Stores radiometric extraction results on an inspection."""

from __future__ import annotations

import base64
import io
import logging
import os
import tempfile
from uuid import UUID

import numpy as np
from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.common.file_constants import FileParentType
from app.common.utils import generate_uuid, utc_now
from app.core.minio_client import download_file as minio_download
from app.core.minio_client import upload_file as minio_upload
from app.modules.files.file_metadata_service import FileMetadataService
from app.modules.inspections.repository import InspectionRepository
from app.modules.radiometric.base import UnsupportedRadiometricImageError
from app.modules.radiometric.registry import extract_radiometric

_MATRIX_ENCODING = "base64-float32-le"

logger = logging.getLogger(__name__)


def _encode_matrix(matrix: np.ndarray) -> str:
    return base64.b64encode(matrix.astype("<f4").tobytes()).decode("ascii")


class RadiometricService:
    def __init__(self, db: Session):
        self.db = db
        self.repository = InspectionRepository(db)

    def _load_inspection(self, inspection_id: UUID):
        inspection = self.repository.get_by_id(inspection_id)
        if not inspection:
            raise HTTPException(status_code=404, detail="Inspection not found.")
        return inspection

    def extract_for_inspection(
        self,
        inspection_id: UUID,
        file_name: str,
        file_bytes: bytes,
        current_user,
    ) -> dict:
        inspection = self._load_inspection(inspection_id)
        if inspection.status == "APPROVED":
            raise HTTPException(status_code=409, detail="Report is approved — radiometric data cannot be changed.")

        suffix = os.path.splitext(file_name or "")[1].lower() or ".jpg"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
            handle.write(file_bytes)
            temp_path = handle.name
        try:
            result = extract_radiometric(temp_path)
        except UnsupportedRadiometricImageError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        finally:
            os.remove(temp_path)

        matrix = result.matrix_c
        raw = matrix.astype("<f4").tobytes()
        file_id = generate_uuid()
        object_name = f"inspections/{inspection_id}/radiometric/{file_id}.f32"
        minio_upload(
            file_object=io.BytesIO(raw),
            object_name=object_name,
            content_type="application/octet-stream",
            file_size=len(raw),
        )
        FileMetadataService.record_upload(
            db=self.db,
            parent_type=FileParentType.INSPECTIONS,
            parent_id=inspection_id,
            purpose="radiometric_matrix_float32",
            file_name=f"{file_id}.f32",
            mime_type="application/octet-stream",
            file_size=len(raw),
            storage_path=object_name,
            uploaded_by=current_user.id,
            file_id=file_id,
        )

        summary = {
            "adapter": result.adapter,
            "source_file_name": file_name,
            "unit": "degC",
            "dtype": "float32",
            "shape": [int(matrix.shape[0]), int(matrix.shape[1])],
            "statistics": {
                "min_c": round(float(matrix.min()), 2),
                "max_c": round(float(matrix.max()), 2),
                "mean_c": round(float(matrix.mean()), 2),
            },
            "metadata": result.metadata,
            "matrix_storage_path": object_name,
            "extracted_at": utc_now().isoformat(),
            "extracted_by": str(current_user.id),
        }

        rd = dict(inspection.report_details or {})
        rd["radiometric"] = summary
        inspection.report_details = rd
        flag_modified(inspection, "report_details")
        inspection.updated_at = utc_now()
        self.repository.update(inspection)
        self.db.commit()

        return {**summary, "matrix": {"encoding": _MATRIX_ENCODING, "data": _encode_matrix(matrix)}}

    def extract_from_stored_image(self, inspection_id: UUID, image_id: UUID, current_user) -> dict:
        """Run extraction on an original image already stored for the inspection."""
        self._load_inspection(inspection_id)
        image = next(
            (f for f in self.repository.get_images_for_inspection(inspection_id) if f.id == image_id),
            None,
        )
        if image is None:
            raise HTTPException(status_code=404, detail="Image not found for this inspection.")
        try:
            file_bytes = minio_download(image.storage_path)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Failed to read the image from storage: {exc}") from exc
        return self.extract_for_inspection(inspection_id, image.file_name, file_bytes, current_user)

    def extract_stored_best_effort(self, inspection_id: UUID, image_id: UUID, current_user) -> None:
        """Read temperatures from a stored image after upload. Never blocks the upload."""
        try:
            self.extract_from_stored_image(inspection_id, image_id, current_user)
        except HTTPException as exc:
            # Non-radiometric images are expected here (422); log and move on.
            logger.info("Radiometric read skipped | inspection_id=%s image_id=%s detail=%s", inspection_id, image_id, exc.detail)
            self.db.rollback()
        except Exception:
            logger.exception("Radiometric read failed | inspection_id=%s image_id=%s", inspection_id, image_id)
            self.db.rollback()

    def extract_best_effort(self, inspection_id: UUID, file_name: str, file_bytes: bytes, current_user) -> None:
        """Read temperatures from freshly uploaded bytes. Never blocks the upload."""
        try:
            self.extract_for_inspection(inspection_id, file_name, file_bytes, current_user)
        except HTTPException as exc:
            logger.info("Radiometric read skipped | inspection_id=%s file=%s detail=%s", inspection_id, file_name, exc.detail)
            self.db.rollback()
        except Exception:
            logger.exception("Radiometric read failed | inspection_id=%s file=%s", inspection_id, file_name)
            self.db.rollback()

    def get_radiometric(self, inspection_id: UUID) -> dict | None:
        inspection = self._load_inspection(inspection_id)
        summary = (inspection.report_details or {}).get("radiometric")
        if not summary:
            return None
        raw = minio_download(summary["matrix_storage_path"])
        rows, cols = summary["shape"]
        matrix = np.frombuffer(raw, dtype="<f4").reshape(rows, cols)
        return {**summary, "matrix": {"encoding": _MATRIX_ENCODING, "data": _encode_matrix(matrix)}}
