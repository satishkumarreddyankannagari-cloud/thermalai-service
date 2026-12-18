from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.modules.menu.schemas import MenuResponse
from app.modules.menu.service import MenuService
from app.modules.users.models import User


router = APIRouter(
    prefix="/api/menu",
    tags=["Menu"],
)


@router.get(
    "",
    response_model=MenuResponse,
)
def get_menu(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return {
        "items": MenuService.get_menu(
            db=db,
            current_user=current_user,
        )
    }