from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, require_admin
from app.modules.upload_policies.schemas import UploadPolicyResponse, UploadPolicyUpdate
from app.modules.upload_policies.service import (
    list_upload_policies,
    update_upload_policy,
)
from app.modules.users.models import User

router = APIRouter(
    prefix="/api/upload-policies",
    tags=["Upload Policies"],
)


@router.get("", response_model=list[UploadPolicyResponse])
def get_upload_policies(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return list_upload_policies(db)


@router.put("/{category_key}", response_model=UploadPolicyResponse)
def put_upload_policy(
    category_key: str,
    data: UploadPolicyUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    return update_upload_policy(db, category_key, data, current_user)
