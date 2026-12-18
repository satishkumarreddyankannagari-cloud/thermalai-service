from uuid import UUID
from pydantic import BaseModel, Field

from fastapi import APIRouter, Depends, Response, status, File, UploadFile, Form, Query

from sqlalchemy.orm import Session

from app.core.database import get_db

from app.core.dependencies import get_current_user, require_admin, require_permission


from app.modules.configuration.schemas import (

    AllowedNextStatusesUpdate,
    TicketStatusCategoryCreate,
    TicketStatusCategoryResponse,
    TicketStatusCategoryUpdate,
    TicketStatusCreate,

    TicketStatusResponse,

    TicketStatusTransitionCreate,

    TicketStatusTransitionResponse,

    TicketStatusUpdate,

    TransitionRoleCreate,

    TransitionRoleResponse,

    TransitionRolesUpdate,

    WorkflowStatusResponse,

    DropdownOptionCreate,

    DropdownOptionResponse,

    DropdownOptionUpdate,

    DropdownOptionDeleteResponse,

    SiteManufacturerCreate,

    SiteManufacturerUpdate,

    SiteManufacturerResponse,

    ManufacturerModelCreate,

    ManufacturerModelUpdate,

    ManufacturerModelResponse,

    ThermalCameraProfileCreate,
    ThermalCameraProfileUpdate,
    ThermalCameraProfileStatusUpdate,
    ThermalCameraProfileApprovalUpdate,
    ThermalCameraProfileResponse,
    ThermalCameraProfileDeleteResponse,
    GlobalDefaultCameraResponse,
    CameraMetadataValidationRequest,
    CameraMetadataValidationResponse,
    ConfigMasterResponse,
    ConfigMasterListResponse,
    ConfigValuesResponse,
)

from app.modules.configuration.service import (
    CategoryService,
    DropdownOptionService,

    TicketWorkflowService,

    SiteManufacturerService,

    ManufacturerModelService,
    ThermalCameraProfileService,
    ConfigMasterService,
)




from app.modules.users.models import User
from app.modules.upload_policies.service import validate_and_scan_upload




router = APIRouter(

    prefix="/api/ticket-workflow",

    tags=["Ticket Workflow Configuration"],

)

# =========================================================

# GET COMPLETE WORKFLOW

# =========================================================

@router.get(

    "",

    response_model=list[WorkflowStatusResponse],

)

def get_workflow(

    current_user: User = Depends(

        require_permission("TICKET_WORKFLOW_VIEW")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(

        db

    ).get_workflow()

# =========================================================
# CATEGORIES — GET / POST / PUT / DELETE
# =========================================================

@router.get(
    "/categories",
    response_model=list[TicketStatusCategoryResponse],
)
def get_categories(
    current_user: User = Depends(
        require_permission("TICKET_WORKFLOW_CATEGORIES_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return CategoryService(db).get_all()


@router.post(
    "/categories",
    response_model=TicketStatusCategoryResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_category(
    data: TicketStatusCategoryCreate,
    current_user: User = Depends(
        require_permission("TICKET_WORKFLOW_CREATE")
    ),
    db: Session = Depends(get_db),
):
    
    return CategoryService(db).create(
        data,
        current_user=current_user,
    )



@router.put(
    "/categories/{category_id}",
    response_model=TicketStatusCategoryResponse,
)
def update_category(
    category_id: UUID,
    data: TicketStatusCategoryUpdate,
    current_user: User = Depends(
        require_permission("TICKET_WORKFLOW_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    # Update category
    return CategoryService(db).update(
        category_id,
        data,
        current_user=current_user,
    )


@router.delete(
    "/categories/{category_id}",
    status_code=status.HTTP_200_OK,
)
def delete_category(
    category_id: UUID,
    current_user: User = Depends(
        require_permission("TICKET_WORKFLOW_DELETE")
    ),
    db: Session = Depends(get_db),
):
    CategoryService(db).delete(
        category_id,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Ticket workflow category deleted successfully",
    }


# =========================================================

# CREATE STATUS

# =========================================================

@router.post(

    "/statuses",

    response_model=TicketStatusResponse,

    status_code=status.HTTP_201_CREATED,

)

def create_status(

    data: TicketStatusCreate,

    current_user: User = Depends(

        require_permission("TICKET_STATUSES_CREATE")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(db).create_status(

        data,

        current_user=current_user,

    )

# =========================================================

# GET ALL STATUSES

# =========================================================

@router.get(

    "/statuses",

    response_model=list[TicketStatusResponse],

)

def get_statuses(

    current_user: User = Depends(

        require_permission("TICKET_STATUSES_LIST_VIEW")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(

        db

    ).get_all_statuses()

# =========================================================

# GET STATUS

# =========================================================

@router.get(

    "/statuses/{status_id}",

    response_model=TicketStatusResponse,

)

def get_status(

    status_id: UUID,

    current_user: User = Depends(

        require_permission("TICKET_STATUSES_DETAILS_VIEW")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(

        db

    ).get_status(status_id)

# =========================================================

# UPDATE STATUS

# =========================================================

@router.put(

    "/statuses/{status_id}",

    response_model=TicketStatusResponse,

)

def update_status(

    status_id: UUID,

    data: TicketStatusUpdate,

    current_user: User = Depends(

        require_permission("TICKET_STATUSES_UPDATE")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(db).update_status(

        status_id,

        data,

        current_user=current_user,

    )

# =========================================================

# DELETE STATUS

# =========================================================
@router.delete(
    "/statuses/{status_id}",
    status_code=status.HTTP_200_OK,
)
def delete_status(
    status_id: UUID,
    current_user: User = Depends(
        require_permission("TICKET_STATUSES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    TicketWorkflowService(db).delete_status(
        status_id,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Ticket status deleted successfully",
    }

# =========================================================

# GET ALLOWED NEXT STATUSES

# =========================================================

@router.get(

    "/statuses/{status_id}/transitions",

    response_model=list[

        TicketStatusTransitionResponse

    ],

)

def get_allowed_next_statuses(

    status_id: UUID,

    current_user: User = Depends(

        require_permission("TICKET_TRANSITIONS_LIST_VIEW")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(

        db

    ).get_allowed_next_statuses(status_id)

# =========================================================

# CREATE ONE TRANSITION

# =========================================================

@router.post(

    "/statuses/{status_id}/transitions",

    response_model=TicketStatusTransitionResponse,

    status_code=status.HTTP_201_CREATED,

)

def create_transition(

    status_id: UUID,

    data: TicketStatusTransitionCreate,

    current_user: User = Depends(

        require_permission("TICKET_TRANSITIONS_CREATE")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(db).create_transition(

        status_id,

        data,

        current_user=current_user,

    )

# =========================================================

# UPDATE ALL ALLOWED NEXT STATUSES

# =========================================================

@router.put(
    "/statuses/{status_id}/transitions",
    status_code=status.HTTP_200_OK,
)
def update_allowed_next_statuses(
    status_id: UUID,
    data: AllowedNextStatusesUpdate,
    current_user: User = Depends(
        require_permission("TICKET_TRANSITIONS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    TicketWorkflowService(db).update_allowed_next_statuses(
        status_id,
        data,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Allowed next statuses updated successfully",
    }

# =========================================================

# DELETE ONE TRANSITION

# =========================================================

@router.delete(
    "/transitions/{transition_id}",
    status_code=status.HTTP_200_OK,
)
def delete_transition(
    transition_id: UUID,
    current_user: User = Depends(
        require_permission("TICKET_TRANSITIONS_DELETE")
    ),
    db: Session = Depends(get_db),
):
    TicketWorkflowService(db).delete_transition(
        transition_id,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Ticket status transition deleted successfully",
    }

# =========================================================

# GET TRANSITION ROLES

# =========================================================

@router.get(

    "/transitions/{transition_id}/roles",

    response_model=list[TransitionRoleResponse],

)

def get_transition_roles(

    transition_id: UUID,

    current_user: User = Depends(

        require_permission("TICKET_TRANSITION_ROLES_LIST_VIEW")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(

        db

    ).get_transition_roles(

        transition_id

    )

# =========================================================

# ADD ONE ROLE TO TRANSITION

# =========================================================

@router.post(

    "/transitions/{transition_id}/roles",

    response_model=TransitionRoleResponse,

    status_code=status.HTTP_201_CREATED,

)

def create_transition_role(

    transition_id: UUID,

    data: TransitionRoleCreate,

    current_user: User = Depends(

        require_permission("TICKET_TRANSITION_ROLES_CREATE")

    ),

    db: Session = Depends(get_db),

):

    return TicketWorkflowService(db).create_transition_role(

        transition_id,

        data,

        current_user=current_user,

    )

# =========================================================

# UPDATE ALL TRANSITION ROLES

# =========================================================

@router.put(

    "/transitions/{transition_id}/roles",

    status_code=status.HTTP_204_NO_CONTENT,

)

def update_transition_roles(

    transition_id: UUID,

    data: TransitionRolesUpdate,

    current_user: User = Depends(

        require_permission("TICKET_TRANSITION_ROLES_UPDATE")

    ),

    db: Session = Depends(get_db),

):

    TicketWorkflowService(db).update_transition_roles(

        transition_id,

        data,

        current_user=current_user,

    )

    return Response(

        status_code=status.HTTP_204_NO_CONTENT

    )

# =========================================================

# DELETE ONE ROLE FROM TRANSITION

# =========================================================

@router.delete(
    "/transitions/{transition_id}/roles/{role_id}",
    status_code=status.HTTP_200_OK,
)
def delete_transition_role(
    transition_id: UUID,
    role_id: UUID,
    current_user: User = Depends(
        require_permission("TICKET_TRANSITION_ROLES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    TicketWorkflowService(db).delete_transition_role(
        transition_id,
        role_id,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Role removed from ticket status transition successfully",
    }

# =========================================================

# SERVICE MODEL CONFIGURATION

# =========================================================

service_model_router = APIRouter(

    prefix="/api/config/service-model",

    tags=["Service Model Configuration"],

)

@service_model_router.get(

    "",

    response_model=list[DropdownOptionResponse],

)

def get_service_models(

    search: str | None = None,

    current_user: User = Depends(
        require_permission("SERVICE_MODELS_LIST_VIEW")
    ),

    db: Session = Depends(get_db),

):

    return DropdownOptionService(db).get_options(
        "service_model",
        search=search,
    )

@service_model_router.post(
    "",
    response_model=DropdownOptionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_service_model(
    data: DropdownOptionCreate,
    current_user: User = Depends(
        require_permission("SERVICE_MODELS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).create_option(
        "service_model",
        data,
        current_user=current_user,
    )

@service_model_router.put(
    "/{option_id}",
    response_model=DropdownOptionResponse,
)
def update_service_model(
    option_id: UUID,
    data: DropdownOptionUpdate,
    current_user: User = Depends(
        require_permission("SERVICE_MODELS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).update_option(
        "service_model",
        option_id,
        data,
        current_user=current_user,
    )

@service_model_router.delete(
    "/{option_id}",
    response_model=DropdownOptionDeleteResponse,
)
def delete_service_model(
    option_id: UUID,
    current_user: User = Depends(
        require_permission("SERVICE_MODELS_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).delete_option(
        "service_model",
        option_id,
        current_user=current_user,
    )

# =========================================================

# EQUIPMENT CATEGORY CONFIGURATION

# =========================================================

equipment_category_router = APIRouter(

    prefix="/api/config/equipment-category",

    tags=["Equipment Category Configuration"],

)

@equipment_category_router.get(

    "",

    response_model=list[DropdownOptionResponse],

)

def get_equipment_categories(
    search: str | None = None,
    current_user: User = Depends(
        require_permission("EQUIPMENT_CATEGORIES_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):

    return DropdownOptionService(db).get_options(

        "equipment_category",
        search=search,

    )

@equipment_category_router.post(
    "",
    response_model=DropdownOptionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_equipment_category(
    data: DropdownOptionCreate,
    current_user: User = Depends(
        require_permission("EQUIPMENT_CATEGORIES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).create_option(
        "equipment_category",
        data,
        current_user=current_user,
    )


@equipment_category_router.put(
    "/{option_id}",
    response_model=DropdownOptionResponse,
)
def update_equipment_category(
    option_id: UUID,
    data: DropdownOptionUpdate,
    current_user: User = Depends(
        require_permission("EQUIPMENT_CATEGORIES_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).update_option(
        "equipment_category",
        option_id,
        data,
        current_user=current_user,
    )


@equipment_category_router.delete(
    "/{option_id}",
    response_model=DropdownOptionDeleteResponse,
)

def delete_equipment_category(
    option_id: UUID,
    current_user: User = Depends(
        require_permission("EQUIPMENT_CATEGORIES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).delete_option(
        "equipment_category",
        option_id,
        current_user=current_user,
    )
# =========================================================
# ASSET CONDITION CONFIGURATION
# =========================================================
asset_condition_router = APIRouter(
    prefix="/api/config/asset-condition",
    tags=["Asset Condition Configuration"],
)
@asset_condition_router.get(
    "",
    response_model=list[DropdownOptionResponse],
)
def get_asset_conditions(
    search: str | None = None,
    current_user: User = Depends(
        require_permission("ASSET_CONDITIONS_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):

    return DropdownOptionService(db).get_options(

        "asset_condition",
        search=search,

    )

@asset_condition_router.post(

    "",

    response_model=DropdownOptionResponse,

    status_code=status.HTTP_201_CREATED,

)

def create_asset_condition(

    data: DropdownOptionCreate,

    current_user: User = Depends(
        require_permission("ASSET_CONDITIONS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).create_option(
        "asset_condition",
        data,
        current_user=current_user,
    )
@asset_condition_router.put(
    "/{option_id}",
    response_model=DropdownOptionResponse,
)
def update_asset_condition(
    option_id: UUID,
    data: DropdownOptionUpdate,
    current_user: User = Depends(
        require_permission("ASSET_CONDITIONS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).update_option(
        "asset_condition",
        option_id,
        data,
        current_user=current_user,
    )

@asset_condition_router.delete(

    "/{option_id}",

    response_model=DropdownOptionDeleteResponse,

)

def delete_asset_condition(

    option_id: UUID,
    current_user: User = Depends(
        require_permission("ASSET_CONDITIONS_DELETE")
    ),
    db: Session = Depends(get_db),

):

    return DropdownOptionService(db).delete_option(

        "asset_condition",

        option_id,
        current_user=current_user,

    )

# =========================================================

# INSPECTION FREQUENCY CONFIGURATION

# =========================================================

inspection_frequency_router = APIRouter(

    prefix="/api/config/inspection-frequency",

    tags=["Inspection Frequency Configuration"],

)

@inspection_frequency_router.get(

    "",

    response_model=list[DropdownOptionResponse],

)

def get_inspection_frequencies(
    search: str | None = None,
    current_user: User = Depends(
        require_permission("INSPECTION_FREQUENCIES_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):

    return DropdownOptionService(db).get_options(

        "inspection_frequency",
        search=search,

    ) 

@inspection_frequency_router.post(

    "",

    response_model=DropdownOptionResponse,

    status_code=status.HTTP_201_CREATED,

)

def create_inspection_frequency(

    data: DropdownOptionCreate,

    current_user: User = Depends(
        require_permission("INSPECTION_FREQUENCIES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).create_option(
        "inspection_frequency",
        data,
        current_user=current_user,
    )
@inspection_frequency_router.put(

    "/{option_id}",

    response_model=DropdownOptionResponse,

)

def update_inspection_frequency(

    option_id: UUID,

    data: DropdownOptionUpdate,

    current_user: User = Depends(
        require_permission("INSPECTION_FREQUENCIES_UPDATE")
    ),

    db: Session = Depends(get_db),

):
    return DropdownOptionService(db).update_option(
        "inspection_frequency",
        option_id,
        data,
        current_user=current_user,
    )

@inspection_frequency_router.delete(
    "/{option_id}",
    response_model=DropdownOptionDeleteResponse,
)
def delete_inspection_frequency(
    option_id: UUID,
    current_user: User = Depends(
        require_permission("INSPECTION_FREQUENCIES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).delete_option(

        "inspection_frequency",

        option_id,
        current_user=current_user,

    )
# =========================================================
# PRIORITY CONFIGURATION
# =========================================================
priority_router = APIRouter(
    prefix="/api/config/priority",
    tags=["Priority Configuration"],
)
@priority_router.get(
    "",
    response_model=list[DropdownOptionResponse],
)
def get_priorities(
    search: str | None = None,
    current_user: User = Depends(
        require_permission("PRIORITIES_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).get_options(
        "priority",
        search=search,
    )
@priority_router.post(
    "",
    response_model=DropdownOptionResponse,
    status_code=status.HTTP_201_CREATED,
)

def create_priority(
    data: DropdownOptionCreate,
    current_user: User = Depends(
        require_permission("PRIORITIES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).create_option(
        "priority",
        data,
        current_user=current_user,
    )

@priority_router.put(

    "/{option_id}",

    response_model=DropdownOptionResponse,

)

def update_priority(

    option_id: UUID,

    data: DropdownOptionUpdate,

    current_user: User = Depends(
        require_permission("PRIORITIES_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).update_option(
        "priority",
        option_id,
        data,
        current_user=current_user,
    )
@priority_router.delete(
    "/{option_id}",
    response_model=DropdownOptionDeleteResponse,
)
def delete_priority(
    option_id: UUID,
    current_user: User = Depends(
        require_permission("PRIORITIES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).delete_option(
        "priority",
        option_id,
        current_user=current_user,
    )
# =========================================================
# SITE MANUFACTURER CONFIGURATION
# =========================================================
manufacturer_router = APIRouter(
    prefix="/api/config/manufacturers",
    tags=["Manufacturer Configuration"],
)
@manufacturer_router.get(
    "",
    response_model=list[SiteManufacturerResponse],
)
def get_all_manufacturers(
    search: str | None = None,
    current_user: User = Depends(require_permission("SITE_MANUFACTURERS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return SiteManufacturerService(db).get_all_manufacturers(
        search=search,
        current_user=current_user,
    )

@manufacturer_router.get(
    "/site/{site_id}",
    response_model=list[SiteManufacturerResponse],
)
def get_manufacturers_by_site(
    site_id: UUID,
    search: str | None = None,
    current_user: User = Depends(
        require_permission("SITE_MANUFACTURERS_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return SiteManufacturerService(db).get_manufacturers(
        site_id,
        search=search,
        current_user=current_user,
    )

@manufacturer_router.post(
    "",
    response_model=SiteManufacturerResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_manufacturer(
    data: SiteManufacturerCreate,
    current_user: User = Depends(
        require_permission("SITE_MANUFACTURERS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return SiteManufacturerService(db).create_manufacturer(
        data,
        current_user=current_user,
    )
@manufacturer_router.put(
    "/{manufacturer_id}",
    response_model=SiteManufacturerResponse,
)
def update_manufacturer(
    manufacturer_id: UUID,
    data: SiteManufacturerUpdate,
    current_user: User = Depends(
        require_permission("SITE_MANUFACTURERS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return SiteManufacturerService(db).update_manufacturer(
        manufacturer_id,
        data,
        current_user=current_user,
    )
@manufacturer_router.delete(
    "/{manufacturer_id}",
    status_code=status.HTTP_200_OK,
)
def delete_manufacturer(
    manufacturer_id: UUID,
    current_user: User = Depends(
        require_permission("SITE_MANUFACTURERS_DELETE")
    ),
    db: Session = Depends(get_db),
):
    SiteManufacturerService(db).delete_manufacturer(
        manufacturer_id,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Manufacturer deactivated successfully",
    }

#====================================================
# MANUFACTURER MODEL CONFIGURATION
# =========================================================
model_router = APIRouter(
    prefix="/api/config/models",
    tags=["Manufacturer Model Configuration"],
)
@model_router.get(
    "",
    response_model=list[ManufacturerModelResponse],
)
def get_all_models(
    search: str | None = None,
    current_user: User = Depends(require_permission("MANUFACTURER_MODELS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return ManufacturerModelService(db).get_all_models(
        search=search,
        current_user=current_user,
    )

@model_router.get(
    "/manufacturer/{manufacturer_id}",
    response_model=list[ManufacturerModelResponse],
)
def get_models_by_manufacturer(
    manufacturer_id: UUID,
    search: str | None = None,
    current_user: User = Depends(
        require_permission("MANUFACTURER_MODELS_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return ManufacturerModelService(db).get_models(
        manufacturer_id,
        search=search,
        current_user=current_user,
    )

@model_router.post(
    "",
    response_model=ManufacturerModelResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_model(
    data: ManufacturerModelCreate,
    current_user: User = Depends(
        require_permission("MANUFACTURER_MODELS_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return ManufacturerModelService(db).create_model(
        data,
        current_user=current_user,
    )
@model_router.put(
    "/{model_id}",
    response_model=ManufacturerModelResponse,
)
def update_model(
    model_id: UUID,
    data: ManufacturerModelUpdate,
    current_user: User = Depends(
        require_permission("MANUFACTURER_MODELS_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return ManufacturerModelService(db).update_model(
        model_id,
        data,
        current_user=current_user,
    )
@model_router.delete(
    "/{model_id}",
    status_code=status.HTTP_200_OK,
)
def delete_model(
    model_id: UUID,
    current_user: User = Depends(
        require_permission("MANUFACTURER_MODELS_DELETE")
    ),
    db: Session = Depends(get_db),
):
    ManufacturerModelService(db).delete_model(
        model_id,
        current_user=current_user,
    )

    return {
        "success": True,
        "message": "Manufacturer model deactivated successfully",
    }
# =========================================================
# CONTRACT STATUS CONFIGURATION
# =========================================================
contract_status_router = APIRouter(
    prefix="/api/config/contract-status",
    tags=["Contract Status Configuration"],
)
@contract_status_router.get(
    "",
    response_model=list[DropdownOptionResponse],
)
def get_contract_statuses(
    search: str | None = None,
    current_user: User = Depends(
        require_permission("CONTRACT_STATUSES_LIST_VIEW")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).get_options(
        "contract_status",
        search=search,
    )
@contract_status_router.post(
    "",
    response_model=DropdownOptionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_contract_status(
    data: DropdownOptionCreate,
    current_user: User = Depends(
        require_permission("CONTRACT_STATUSES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).create_option(
        "contract_status",
        data,
        current_user=current_user,

    )
@contract_status_router.put(
    "/{option_id}",
    response_model=DropdownOptionResponse,
)
def update_contract_status(
    option_id: UUID,
    data: DropdownOptionUpdate,
    current_user: User = Depends(
        require_permission("CONTRACT_STATUSES_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).update_option(
        "contract_status",
        option_id,
        data,
        current_user=current_user,
    )
@contract_status_router.delete(
    "/{option_id}",
    response_model=DropdownOptionDeleteResponse,
)
def delete_contract_status(
    option_id: UUID,
    current_user: User = Depends(
        require_permission("CONTRACT_STATUSES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).delete_option(
        "contract_status",
        option_id,
        current_user=current_user,
    )



def require_camera_profile_viewer(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    from app.common.utils import normalize_name
    from app.core.access import has_permission, _is_admin_account
    from app.core.exceptions import UnauthorizedException
    from app.modules.roles.repository import RoleRepository

    if _is_admin_account(db, current_user):
        return current_user

    role = RoleRepository(db).get_by_id(current_user.role_id)
    if role and not role.is_deleted:
        norm_role = normalize_name(role.name)
        if norm_role in ("ADMIN", "SITE_ENGINEER", "FIELD_ENGINEER"):
            return current_user

    if has_permission(db, current_user, "THERMAL_CAMERA_PROFILES_LIST_VIEW"):
        return current_user

    raise UnauthorizedException()


camera_profile_router = APIRouter(
    prefix="/api/config/thermal-camera-profiles",
    tags=["Thermal Camera Profiles"],
)


@camera_profile_router.get("/manufacturers")
def get_camera_manufacturers(
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_MANUFACTURERS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).get_manufacturers()


@camera_profile_router.get("/models")
def get_camera_models(
    manufacturer: str,
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_MODELS_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).get_models(manufacturer)


@camera_profile_router.get(
    "/default",
    response_model=GlobalDefaultCameraResponse,
)
def get_default_camera_profile(
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_DEFAULT_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).get_default_profile()


@camera_profile_router.delete(
    "/default",
    response_model=GlobalDefaultCameraResponse,
)
def clear_default_camera_profile(
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_DEFAULT_DELETE")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).clear_default_profile(current_user=current_user)


@camera_profile_router.post(
    "/validate-metadata",
    response_model=CameraMetadataValidationResponse,
)
def validate_camera_metadata(
    data: CameraMetadataValidationRequest,
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_VALIDATE_METADATA_CREATE")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).validate_camera_metadata(data)


@camera_profile_router.post(
    "/validate-image",
    response_model=CameraMetadataValidationResponse,
)
async def validate_thermal_image_upload(
    file: UploadFile = File(...),
    selected_camera_id: UUID | None = Form(default=None),
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_VALIDATE_IMAGE_CREATE")),
    db: Session = Depends(get_db),
):
    await validate_and_scan_upload(db, file, "INSPECTION_IMAGE")
    content = await file.read()
    return ThermalCameraProfileService(db).extract_image_metadata(
        file_bytes=content,
        filename=file.filename or "uploaded_image",
        selected_camera_id=selected_camera_id,
    )


@camera_profile_router.get(
    "",
    response_model=list[ThermalCameraProfileResponse],
)
def list_camera_profiles(
    manufacturer: str | None = None,
    model: str | None = None,
    is_active: bool | None = True,
    is_approved: bool | None = None,
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_LIST_VIEW")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).list_profiles(
        manufacturer=manufacturer,
        model=model,
        is_active=is_active,
        is_approved=is_approved,
    )


@camera_profile_router.post(
    "/{profile_id}/set-default",
    response_model=ThermalCameraProfileResponse,
)
def set_default_camera_profile(
    profile_id: UUID,
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_SET_DEFAULT_CREATE")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).set_default_profile(
        profile_id, current_user=current_user
    )


@camera_profile_router.patch(
    "/{profile_id}/status",
    response_model=ThermalCameraProfileResponse,
)
def update_camera_profile_status(
    profile_id: UUID,
    data: ThermalCameraProfileStatusUpdate,
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_STATUS_PATCH")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).update_status(
        profile_id, is_active=data.is_active, current_user=current_user
    )


@camera_profile_router.patch(
    "/{profile_id}/approval",
    response_model=ThermalCameraProfileResponse,
)
def update_camera_profile_approval(
    profile_id: UUID,
    data: ThermalCameraProfileApprovalUpdate,
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_APPROVAL_PATCH")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).update_approval(
        profile_id, is_approved=data.is_approved, current_user=current_user
    )


@camera_profile_router.get(
    "/{profile_id}",
    response_model=ThermalCameraProfileResponse,
)
def get_camera_profile(
    profile_id: UUID,
    current_user: User = Depends(require_permission("CONFIG_THERMAL_CAMERA_PROFILES_DETAILS_VIEW")),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).get_profile(profile_id)


@camera_profile_router.post(
    "",
    response_model=ThermalCameraProfileResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_camera_profile(
    data: ThermalCameraProfileCreate,
    current_user: User = Depends(
        require_permission("THERMAL_CAMERA_PROFILES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).create_profile(
        data, current_user=current_user
    )


@camera_profile_router.put(
    "/{profile_id}",
    response_model=ThermalCameraProfileResponse,
)
def update_camera_profile(
    profile_id: UUID,
    data: ThermalCameraProfileUpdate,
    current_user: User = Depends(
        require_permission("THERMAL_CAMERA_PROFILES_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).update_profile(
        profile_id, data, current_user=current_user
    )


@camera_profile_router.delete(
    "/{profile_id}",
    response_model=ThermalCameraProfileDeleteResponse,
)
def delete_camera_profile(
    profile_id: UUID,
    current_user: User = Depends(
        require_permission("THERMAL_CAMERA_PROFILES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return ThermalCameraProfileService(db).delete_profile(
        profile_id, current_user=current_user
    )


# =========================================================
# APPLICATION TYPE CONFIGURATION
# =========================================================

application_type_router = APIRouter(
    prefix="/api/config/application-types",
    tags=["Application Type Configuration"],
)


def _allow_site_engineer_or_permission(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """
    Site engineers may read application types for their own professional
    details; every other role still needs CONFIG_APPLICATION_TYPES_LIST_VIEW.
    """
    from app.core.access import _get_user_role_name, has_permission
    from app.core.exceptions import UnauthorizedException

    if _get_user_role_name(db, current_user) == "SITE_ENGINEER":
        return current_user
    if has_permission(db, current_user, "CONFIG_APPLICATION_TYPES_LIST_VIEW"):
        return current_user
    raise UnauthorizedException()


@application_type_router.get(
    "",
    response_model=list[DropdownOptionResponse],
    summary="List all active application types",
)
def get_application_types(
    search: str | None = None,
    current_user: User = Depends(_allow_site_engineer_or_permission),
    db: Session = Depends(get_db),
):
    """
    Public-ish endpoint — any authenticated user can read
    application types (used by ticket creation and field workspace).
    """
    return DropdownOptionService(db).get_options(
        "application_type",
        search=search,
    )


@application_type_router.post(
    "",
    response_model=DropdownOptionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an application type",
)
def create_application_type(
    data: DropdownOptionCreate,
    current_user: User = Depends(
        require_permission("APPLICATION_TYPES_CREATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).create_option(
        "application_type",
        data,
        current_user=current_user,
    )


@application_type_router.put(
    "/{option_id}",
    response_model=DropdownOptionResponse,
    summary="Update an application type",
)
def update_application_type(
    option_id: UUID,
    data: DropdownOptionUpdate,
    current_user: User = Depends(
        require_permission("APPLICATION_TYPES_UPDATE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).update_option(
        "application_type",
        option_id,
        data,
        current_user=current_user,
    )


@application_type_router.delete(
    "/{option_id}",
    response_model=DropdownOptionDeleteResponse,
    summary="Deactivate an application type",
)
def delete_application_type(
    option_id: UUID,
    current_user: User = Depends(
        require_permission("APPLICATION_TYPES_DELETE")
    ),
    db: Session = Depends(get_db),
):
    return DropdownOptionService(db).delete_option(
        "application_type",
        option_id,
        current_user=current_user,
    )


# =========================================================
# CONFIG MASTER REGISTRY
# =========================================================

config_master_router = APIRouter(
    prefix="/api/config-master",
    tags=["Config Master"],
)


@config_master_router.get(
    "",
    response_model=list[ConfigMasterResponse],
    summary="List all registered configuration entities",
)
def get_config_master(
    is_active: bool | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("CONFIG_MASTER_LIST_VIEW")),
):
    """
    Retrieve all registered configuration entities from the central registry.
    Supports optional active-only filtering (is_active) and sorts by display_order.
    """
    return ConfigMasterService(db).get_all(is_active=is_active)


@config_master_router.get(
    "/{item_key}/values",
    response_model=ConfigValuesResponse,
    summary="Retrieve configuration values by item_key",
)
def get_config_values(
    item_key: str,
    site_id: UUID | None = Query(default=None, description="Required for manufacturer lookup"),
    manufacturer_id: UUID | None = Query(default=None, description="Required for manufacturer_model lookup"),
    is_active: bool | None = Query(default=True, description="Filter by active status (default true)"),
    search: str | None = Query(default=None, description="Optional case-insensitive search"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("CONFIG_MASTER_VALUES_VIEW")),
):
    """
    Retrieve configuration values based on the central Config Master registry.
    Supports common options, site manufacturers, and manufacturer models with safe allowlisting.
    """
    return ConfigMasterService(db).get_values(
        item_key=item_key,
        site_id=site_id,
        manufacturer_id=manufacturer_id,
        is_active=is_active,
        search=search,
        current_user=current_user,
    )
