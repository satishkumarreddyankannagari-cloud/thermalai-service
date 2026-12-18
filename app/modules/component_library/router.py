from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import require_permission, require_admin_family
from app.modules.users.models import User
from app.modules.component_library.schemas import (
    ApplicationResponse, ComponentCreate, ComponentUpdate, ComponentResponse,
    ComponentStatus, ResolutionResponse, ComponentPage, ComponentParentOption,
)
from app.modules.component_library.service import ComponentLibraryService

router = APIRouter(prefix="/api/config/component-library", tags=["Component Library"],
                   dependencies=[Depends(require_admin_family)])
VIEW = require_permission("COMPONENT_LIBRARY_LIST_VIEW")
CREATE = require_permission("COMPONENT_LIBRARY_CREATE")
UPDATE = require_permission("COMPONENT_LIBRARY_UPDATE")
DELETE = require_permission("COMPONENT_LIBRARY_DELETE")
BASE = "/applications/{application_id}/components"


@router.get("/applications", response_model=list[ApplicationResponse])
def applications(user: User = Depends(VIEW), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).applications()


@router.get("/components", response_model=ComponentPage)
def list_all_components(application_id: UUID | None = None,
                        search: str | None = Query(None, max_length=150),
                        is_active: bool | None = None,
                        page: int = Query(1, ge=1, le=21474836),
                        page_size: int = Query(10, ge=1, le=100),
                        user: User = Depends(VIEW), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).list_paginated(application_id, search, is_active, page, page_size)


@router.get(BASE, response_model=ComponentPage)
def list_components(application_id: UUID, search: str | None = Query(None, max_length=150),
                    is_active: bool | None = None,
                    page: int = Query(1, ge=1, le=21474836),
                    page_size: int = Query(10, ge=1, le=100),
                    user: User = Depends(VIEW), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).list_paginated(application_id, search, is_active, page, page_size)


@router.get(BASE + "/parent-options", response_model=list[ComponentParentOption])
def parent_options(application_id: UUID, user: User = Depends(VIEW), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).parent_options(application_id)


@router.get(BASE + "/resolve", response_model=ResolutionResponse)
def resolve_component(application_id: UUID, label: str | None = Query(None, max_length=150),
                      user: User = Depends(VIEW), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).resolve(application_id, label)


@router.get(BASE + "/{component_id}", response_model=ComponentResponse)
def get_component(application_id: UUID, component_id: UUID, user: User = Depends(VIEW), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).get(application_id, component_id)


@router.post(BASE, response_model=ComponentResponse, status_code=201)
def create_component(application_id: UUID, data: ComponentCreate, user: User = Depends(CREATE), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).create(application_id, data, user)


@router.put(BASE + "/{component_id}", response_model=ComponentResponse)
def update_component(application_id: UUID, component_id: UUID, data: ComponentUpdate,
                     user: User = Depends(UPDATE), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).update(application_id, component_id, data, user)


@router.patch(BASE + "/{component_id}/status", response_model=ComponentResponse)
def update_status(application_id: UUID, component_id: UUID, data: ComponentStatus,
                  user: User = Depends(UPDATE), db: Session = Depends(get_db)):
    return ComponentLibraryService(db).set_status(application_id, component_id, data.is_active, user)


@router.delete(BASE + "/{component_id}",status_code=204,response_class=Response,responses={
        404: {
            "description": "Application or component not found"
        },
        409: {
            "description": (
                "Component is active, application is inactive, "
                "or component has dependencies"
            )}})
def delete_component(application_id: UUID,component_id: UUID,user: User = Depends(DELETE),db: Session = Depends(get_db)):
    ComponentLibraryService(db).delete(
        application_id,
        component_id,
        user
    )
    return Response(status_code=204)
