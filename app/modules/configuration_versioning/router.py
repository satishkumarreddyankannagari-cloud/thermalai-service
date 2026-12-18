from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_admin, require_permission
from app.modules.configuration_versioning.schemas import (
    ConfigVersionDiffResponse,
    ConfigVersionHistoryItem,
    ConfigVersionRestoreResponse,
)
from app.modules.configuration_versioning.service import ConfigVersionService
from app.modules.users.models import User


router = APIRouter(
    prefix="/api/configuration-versioning",
    tags=["Configuration Versioning"],
)


@router.get(
    "/{entity_type}/{entity_id}/history",
    response_model=list[ConfigVersionHistoryItem],
)
def get_configuration_version_history(
    entity_type: str,
    entity_id: UUID,
    current_user: User = Depends(require_permission("CONFIGURATION_VERSIONING_HISTORY_VIEW")),
    db: Session = Depends(get_db),
):
    return ConfigVersionService(db).get_history(
        entity_type,
        entity_id,
    )


@router.get(
    "/{entity_type}/{entity_id}/diff",
    response_model=ConfigVersionDiffResponse,
)
def compare_configuration_versions(
    entity_type: str,
    entity_id: UUID,
    from_version: int = Query(..., ge=1),
    to_version: int = Query(..., ge=1),
    current_user: User = Depends(require_permission("CONFIGURATION_VERSIONING_DIFF_VIEW")),
    db: Session = Depends(get_db),
):
    return ConfigVersionService(db).compare_versions(
        entity_type,
        entity_id,
        from_version,
        to_version,
    )


@router.post(
    "/{entity_type}/{entity_id}/restore/{version_number}",
    response_model=ConfigVersionRestoreResponse,
    status_code=status.HTTP_200_OK,
)
def restore_configuration_version(
    entity_type: str,
    entity_id: UUID,
    version_number: int = Path(..., ge=1),
    current_user: User = Depends(require_permission("CONFIGURATION_VERSIONING_RESTORE_CREATE")),
    db: Session = Depends(get_db),
):
    try:
        result = ConfigVersionService(db).restore_version(
            entity_type,
            entity_id,
            version_number,
            current_user=current_user,
        )
        db.commit()
        return result
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The selected historical configuration conflicts with "
                "the current configuration state"
            ),
        ) from exc
    except Exception:
        db.rollback()
        raise
