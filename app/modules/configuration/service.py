import json
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.common.utils import now_in_timezone, utc_now
from app.core.access import assert_client_visible
from app.core.exceptions import UnauthorizedException
from app.modules.assets.models import Asset
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import (
    calculate_changes,
    model_to_audit_dict,
)
from app.modules.configuration.models import (
    ConfigMaster,
    DropdownOption,
    ManufacturerModel,
    SiteManufacturer,
    ThermalCameraProfile,
    TicketStatus,
    TicketStatusCategory,
    TicketStatusTransition,
    TicketTransitionRole,
)
from app.modules.configuration.repository import (
    ThermalCameraProfileRepository,
    TicketWorkflowRepository,
)
from app.modules.configuration.schemas import (
    AllowedNextStatusesUpdate,
    AllowedNextStatusResponse,
    CameraMetadataValidationRequest,
    CameraMetadataValidationResponse,
    ConfigMasterResponse,
    ConfigValueItem,
    ConfigValuesResponse,
    DropdownOptionCreate,
    DropdownOptionDeleteResponse,
    DropdownOptionResponse,
    DropdownOptionUpdate,
    GlobalDefaultCameraResponse,
    ManufacturerModelCreate,
    ManufacturerModelResponse,
    ManufacturerModelUpdate,
    SiteManufacturerCreate,
    SiteManufacturerResponse,
    SiteManufacturerUpdate,
    ThermalCameraProfileCreate,
    ThermalCameraProfileDeleteResponse,
    ThermalCameraProfileResponse,
    ThermalCameraProfileUpdate,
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
)
from app.modules.configuration_versioning.service import ConfigVersionService
from app.modules.sites.models import Site
from app.modules.users.models import User

# =========================================================
# HELPERS
# =========================================================

def _status_response(s: TicketStatus) -> TicketStatusResponse:
    """Build TicketStatusResponse from a TicketStatus ORM object."""
    return TicketStatusResponse(
        id=s.id,
        name=s.name,
        category_id=s.category_id,
        category=s.category_rel.name,
        is_initial=s.is_initial,
        is_terminal=s.is_terminal,
        sort_order=s.sort_order,
        version=s.version,
        is_active=s.is_active,
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


class CategoryService:
    def __init__(self, db: Session):
        self.db = db
        self.audit_service = ApplicationLogService(db)

    def get_all(self) -> list[TicketStatusCategoryResponse]:
        categories = (
            self.db.query(TicketStatusCategory)
            .filter(TicketStatusCategory.is_active.is_(True))
            .order_by(TicketStatusCategory.name)
            .all()
        )
        return [
            TicketStatusCategoryResponse.model_validate(
                category, from_attributes=True
            )
            for category in categories
        ]

    def get_one(self, category_id: UUID) -> TicketStatusCategoryResponse:
        category = TicketWorkflowRepository.get_category(self.db, category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )
        return TicketStatusCategoryResponse.model_validate(
            category, from_attributes=True
        )

    def create(
        self, data: TicketStatusCategoryCreate,
        current_user: User,
    ) -> TicketStatusCategoryResponse:
        version_service = ConfigVersionService(self.db)
        normalised = data.name.strip().upper().replace(" ", "_")
        existing = TicketWorkflowRepository.get_category_by_name(
            self.db, normalised
        )
        if existing:
            if existing.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A category with this name already exists",
                )
            return self.update(
                existing.id,
                TicketStatusCategoryUpdate(is_active=True),
                current_user,
            )

        if data.sort_order is not None:
            sort_order = data.sort_order
        else:
            sort_order = TicketWorkflowRepository.get_next_category_sort_order(
                self.db
            )

        try:
            now = utc_now()
            category = TicketStatusCategory(
                name=normalised,
                description=data.description,
                sort_order=sort_order,
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            category = TicketWorkflowRepository.create_category(self.db, category)

            version_service.record_initial_version(
                "TICKET_STATUS_CATEGORY",
                category,
                current_user,
            )

            latest_value = json.dumps(
                model_to_audit_dict(category),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Ticket status category '{category.name}' created successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS_CATEGORY",
                entity_id=category.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(category)

            return TicketStatusCategoryResponse.model_validate(
                category, from_attributes=True
            )
        except Exception:
            self.db.rollback()
            raise

    def update(
        self,
        category_id: UUID,
        data: TicketStatusCategoryUpdate,
        current_user: User,
    ) -> TicketStatusCategoryResponse:
        version_service = ConfigVersionService(self.db)
        category = TicketWorkflowRepository.get_category(self.db, category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

        category = version_service.lock_entity_for_update(
            "TICKET_STATUS_CATEGORY",
            category_id,
        )

        normalised = None
        if data.name is not None:
            normalised = data.name.strip().upper().replace(" ", "_")
            existing = TicketWorkflowRepository.get_category_by_name(
                self.db, normalised
            )
            if existing and existing.id != category_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A category with this name already exists",
                )

        try:
            history = version_service.ensure_baseline_for_existing(
                "TICKET_STATUS_CATEGORY",
                category,
            )

            previous_value = json.dumps(
                model_to_audit_dict(category),
                default=str,
            )
            previous_snapshot = version_service.create_snapshot(
                "TICKET_STATUS_CATEGORY",
                category,
            )

            reactivating = (
                not category.is_active
                and data.is_active is True
            )

            if not category.is_active and not reactivating:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot update an inactive category. Reactivate it first.",
                )

            if reactivating:
                snapshot = history.snapshot

                if (
                    not isinstance(snapshot, dict)
                    or snapshot.get("id") != str(category.id)
                    or not all(
                        field in snapshot
                        for field in ("name", "description", "sort_order")
                    )
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Category snapshot is inconsistent",
                    )

                requested_name = (
                    normalised if data.name is not None else snapshot["name"]
                )
                requested_description = (
                    data.description
                    if data.description is not None
                    else snapshot["description"]
                )

                if (
                    requested_name != snapshot["name"]
                    or requested_description != snapshot["description"]
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Reactivate the saved category first, then update "
                            "its configuration values separately"
                        ),
                    )

                category.name = snapshot["name"]
                category.description = snapshot["description"]
                category.sort_order = snapshot["sort_order"]
                category.version = history.version_number
                category.is_active = True
            else:
                if normalised is not None:
                    category.name = normalised
                if data.description is not None:
                    category.description = data.description
                if data.is_active is not None:
                    category.is_active = data.is_active

            category.updated_at = utc_now()
            category = TicketWorkflowRepository.update_category(
                self.db,
                category,
            )

            if not reactivating:
                version_service.record_updated_version(
                    "TICKET_STATUS_CATEGORY",
                    category,
                    previous_snapshot,
                    current_user,
                )

            latest_value = json.dumps(
                model_to_audit_dict(category),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Ticket status category '{category.name}' updated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS_CATEGORY",
                entity_id=category.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(category)

            return TicketStatusCategoryResponse.model_validate(
                category,
                from_attributes=True,
            )
        except Exception:
            self.db.rollback()
            raise

    def delete(self, category_id: UUID, current_user: User) -> None:
        version_service = ConfigVersionService(self.db)
        category = TicketWorkflowRepository.get_category(self.db, category_id)
        if not category:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

        category = version_service.lock_entity_for_update(
            "TICKET_STATUS_CATEGORY",
            category_id,
        )

        if not category.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

        active_statuses = [s for s in (category.statuses or []) if s.is_active]
        if active_statuses:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Cannot delete a category that is assigned to one or "
                    "more active ticket statuses. Reassign or delete those statuses first."
                ),
            )

        try:
            version_service.ensure_baseline_for_existing(
                "TICKET_STATUS_CATEGORY",
                category,
            )
            previous_value = json.dumps(
                model_to_audit_dict(category),
                default=str,
            )

            category.is_active = False
            category.updated_at = utc_now()
            TicketWorkflowRepository.update_category(self.db, category)

            self.audit_service.save_log(
                message=f"Ticket status category '{category.name}' deleted successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.DELETE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS_CATEGORY",
                entity_id=category.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise




# TICKET WORKFLOW SERVICE

# =========================================================

class TicketWorkflowService:

    def __init__(self, db: Session):

        self.db = db
        self.audit_service = ApplicationLogService(db)

    def _reactivate_status(
        self,
        status_id: UUID,
        current_user: User,
    ) -> TicketStatusResponse:
        version_service = ConfigVersionService(self.db)
        try:
            ticket_status = version_service.lock_entity_for_update("TICKET_STATUS",status_id,)
            if ticket_status.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ticket status already exists",
                )
            history = version_service.ensure_baseline_for_existing("TICKET_STATUS",ticket_status,)
            snapshot = history.snapshot

            if (
                not isinstance(snapshot, dict)
                or snapshot.get("id") != str(ticket_status.id)
                or snapshot.get("name") != ticket_status.name
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ticket status snapshot is inconsistent",
                )

            category_id = UUID(snapshot["category_id"])
            category = TicketWorkflowRepository.get_category(
                self.db,
                category_id,
            )

            if category is None or not category.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The saved ticket status category no longer exists or is inactive",
                )

            if snapshot["is_initial"]:
                existing_initial = [
                    item
                    for item in TicketWorkflowRepository.get_all_statuses(self.db)
                    if item.is_initial and item.id != status_id
                ]

                if existing_initial:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="An initial ticket status already exists",
                    )

            previous_value = json.dumps(
                model_to_audit_dict(ticket_status),
                default=str,
            )

            now = now_in_timezone(current_user.timezone if current_user else None)

            ticket_status.name = snapshot["name"]
            ticket_status.category_id = category_id
            ticket_status.is_initial = snapshot["is_initial"]
            ticket_status.is_terminal = snapshot["is_terminal"]
            ticket_status.version = history.version_number
            ticket_status.is_active = True
            ticket_status.updated_at = now

            ticket_status = TicketWorkflowRepository.update_status(
                self.db,
                ticket_status,
            )

            latest_value = json.dumps(
                model_to_audit_dict(ticket_status),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Ticket status '{ticket_status.name}' reactivated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS",
                entity_id=ticket_status.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=calculate_changes(previous_value, latest_value),
            )

            self.db.commit()
            self.db.refresh(ticket_status)

            return _status_response(ticket_status)

        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # CREATE STATUS

    # =========================================================

    def create_status(

        self,

        data: TicketStatusCreate,
        current_user: User,

    ) -> TicketStatusResponse:
        version_service= ConfigVersionService(self.db)
        # Validate category exists

        category = TicketWorkflowRepository.get_category(
            self.db, data.category_id
        )

        if category is None or not category.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )

        existing = TicketWorkflowRepository.get_status_by_name(

            self.db, data.name.upper()

        )

        if existing:
            if existing.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ticket status already exists",
                )
            return self._reactivate_status(existing.id, current_user)

        if data.is_initial:

            existing_initial = next(

                (

                    item

                    for item in TicketWorkflowRepository.get_all_statuses(self.db)

                    if item.is_initial

                ),

                None,

            )

            if existing_initial:

                raise HTTPException(

                    status_code=status.HTTP_400_BAD_REQUEST,

                    detail="An initial ticket status already exists",

                )

        sort_order = (
            data.sort_order
            if data.sort_order is not None
            else TicketWorkflowRepository.get_next_status_sort_order(self.db)
        )

        try:
            now = utc_now()

            ticket_status = TicketStatus(

                name=data.name.upper(),

                category_id=data.category_id,

                is_initial=data.is_initial,

                is_terminal=data.is_terminal,

                sort_order=sort_order,

                is_active= True,

                created_at=now,

                updated_at=None,

            )

            ticket_status = TicketWorkflowRepository.create_status(

                self.db, ticket_status

            )

            version_service.record_initial_version(
                "TICKET_STATUS",
                ticket_status,
                current_user,
            )

            latest_value = json.dumps(
                model_to_audit_dict(ticket_status),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Ticket status '{ticket_status.name}' created successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS",
                entity_id=ticket_status.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(ticket_status)

            return _status_response(ticket_status)
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # GET ALL STATUSES

    # =========================================================

    def get_all_statuses(self) -> list[TicketStatusResponse]:

        return [

            _status_response(s)

            for s in TicketWorkflowRepository.get_all_statuses(self.db)

        ]

    # =========================================================

    # GET STATUS

    # =========================================================

    def get_status(self, status_id: UUID) -> TicketStatusResponse:

        ticket_status = TicketWorkflowRepository.get_status(self.db, status_id)

        if not ticket_status:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Ticket status not found",

            )

        return _status_response(ticket_status)

    # =========================================================

    # UPDATE STATUS

    # =========================================================

    def update_status(
        self,
        status_id: UUID,
        data: TicketStatusUpdate,
        current_user: User,
    ) -> TicketStatusResponse:
        version_service = ConfigVersionService(self.db)

        ticket_status = TicketWorkflowRepository.get_status(self.db, status_id)

        if not ticket_status:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Ticket status not found",
            )

        ticket_status = version_service.lock_entity_for_update("TICKET_STATUS", status_id)

        if not ticket_status.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Ticket status not found",
            )

        if data.name is not None:
            existing = TicketWorkflowRepository.get_status_by_name(
                self.db, data.name.upper()
            )
            if existing and existing.id != status_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ticket status already exists",
                )

        if data.category_id is not None:
            category = TicketWorkflowRepository.get_category(
                self.db, data.category_id
            )
            if category is None or not category.is_active:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Category not found",
                )

        if data.is_initial is not None:
            if data.is_initial:
                existing_initial = [
                    item
                    for item in TicketWorkflowRepository.get_all_statuses(self.db)
                    if item.is_initial and item.id != status_id
                ]
                if existing_initial:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="An initial ticket status already exists",
                    )

        try:
            version_service.ensure_baseline_for_existing("TICKET_STATUS", ticket_status)
            previous_value = json.dumps(
                model_to_audit_dict(ticket_status),
                default=str,
            )

            previous_snapshot = version_service.create_snapshot("TICKET_STATUS", ticket_status)

            if data.name is not None:
                ticket_status.name = data.name.upper()

            if data.category_id is not None:
                ticket_status.category_id = data.category_id

            if data.is_initial is not None:
                ticket_status.is_initial = data.is_initial

            if data.is_terminal is not None:
                ticket_status.is_terminal = data.is_terminal

            if data.sort_order is not None:
                ticket_status.sort_order = data.sort_order

            ticket_status.updated_at = utc_now()

            ticket_status = TicketWorkflowRepository.update_status(
                self.db, ticket_status
            )

            version_service.record_updated_version(
                "TICKET_STATUS",
                ticket_status,
                previous_snapshot,
                current_user,
            )

            latest_value = json.dumps(
                model_to_audit_dict(ticket_status),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Ticket status '{ticket_status.name}' updated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS",
                entity_id=ticket_status.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(ticket_status)

            return _status_response(ticket_status)
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # DELETE STATUS

    # =========================================================

    def delete_status(self, status_id: UUID, current_user: User) -> None:

        version_service = ConfigVersionService(self.db)

        ticket_status = TicketWorkflowRepository.get_status(self.db, status_id)

        if not ticket_status:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Ticket status not found",

            )

        ticket_status = version_service.lock_entity_for_update("TICKET_STATUS",status_id,)

        if not ticket_status.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Ticket status not found",
            )

        transitions = TicketWorkflowRepository.get_transitions_from_status(

            self.db, status_id

        )

        if transitions:

            raise HTTPException(

                status_code=status.HTTP_400_BAD_REQUEST,

                detail=(

                    "Cannot delete status because transitions are configured for it"

                ),

            )

        try:
            version_service.ensure_baseline_for_existing("TICKET_STATUS",ticket_status,)

            previous_value = json.dumps(
                model_to_audit_dict(ticket_status),
                default=str,
            )

            ticket_status.is_active = False

            TicketWorkflowRepository.update_status(self.db,ticket_status,)

            self.audit_service.save_log(
                message=f"Ticket status '{ticket_status.name}' deleted successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.DELETE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS",
                entity_id=ticket_status.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # GET ALLOWED NEXT STATUSES

    # =========================================================

    def get_allowed_next_statuses(

        self, status_id: UUID

    ) -> list[TicketStatusTransitionResponse]:

        source_status = TicketWorkflowRepository.get_status(self.db, status_id)

        if not source_status:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Ticket status not found",

            )

        transitions = TicketWorkflowRepository.get_transitions_from_status(

            self.db, status_id

        )

        response = []

        for transition in transitions:

            target_status = TicketWorkflowRepository.get_status(

                self.db, transition.to_status_id

            )

            if target_status:

                response.append(

                    TicketStatusTransitionResponse(

                        transition_id=transition.id,

                        from_status_id=source_status.id,

                        from_status=source_status.name,

                        to_status_id=target_status.id,

                        to_status=target_status.name,

                    )

                )

        return response

    # =========================================================

    # CREATE ONE TRANSITION

    # =========================================================

    def create_transition(

        self,

        status_id: UUID,

        data: TicketStatusTransitionCreate,
        current_user: User,

    ) -> TicketStatusTransitionResponse:

        source_status = TicketWorkflowRepository.get_status(self.db, status_id)

        if not source_status:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Source status not found",

            )

        if status_id == data.to_status_id:

            raise HTTPException(

                status_code=status.HTTP_400_BAD_REQUEST,

                detail="A status cannot transition to itself",

            )

        target_status = TicketWorkflowRepository.get_status(

            self.db, data.to_status_id

        )

        if not target_status:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Target status not found",

            )

        existing = TicketWorkflowRepository.get_transition(

            self.db,

            from_status_id=status_id,

            to_status_id=data.to_status_id,

        )

        if existing:

            raise HTTPException(

                status_code=status.HTTP_409_CONFLICT,

                detail="This status transition already exists",

            )

        try:
            transition = TicketStatusTransition(

                from_status_id=status_id,

                to_status_id=data.to_status_id,

                created_at=utc_now(),

                updated_at=None,

            )

            transition = TicketWorkflowRepository.create_transition(

                self.db, transition

            )

            latest_value = json.dumps(
                model_to_audit_dict(transition),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Transition from '{source_status.name}' to '{target_status.name}' created successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS_TRANSITION",
                entity_id=transition.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(transition)

            return TicketStatusTransitionResponse(

                transition_id=transition.id,

                from_status_id=source_status.id,

                from_status=source_status.name,

                to_status_id=target_status.id,

                to_status=target_status.name,

            )
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # DELETE ONE TRANSITION

    # =========================================================

    def delete_transition(self, transition_id: UUID, current_user: User) -> None:

        transition = TicketWorkflowRepository.get_transition_by_id(

            self.db, transition_id

        )
        if not transition:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Transition not found",
            )

        try:
            previous_value = json.dumps(
                model_to_audit_dict(transition),
                default=str,
            )

            TicketWorkflowRepository.delete_transition_roles(self.db, transition_id)

            TicketWorkflowRepository.delete_transition(self.db, transition)

            self.audit_service.save_log(
                message=f"Transition '{transition_id}' deleted successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.DELETE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS_TRANSITION",
                entity_id=transition.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # UPDATE ALL ALLOWED NEXT STATUSES

    # =========================================================

    def update_allowed_next_statuses(

        self,

        status_id: UUID,

        data: AllowedNextStatusesUpdate,
        current_user: User,

    ) -> None:

        source_status = TicketWorkflowRepository.get_status(self.db, status_id)

        if not source_status:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Ticket status not found",

            )

        # Validate requested configuration upfront before any destructive changes
        for target_status_id in data.allowed_next_status_ids:

            if target_status_id == status_id:

                raise HTTPException(

                    status_code=status.HTTP_400_BAD_REQUEST,

                    detail="A status cannot transition to itself",

                )

            target_status = TicketWorkflowRepository.get_status(

                self.db, target_status_id

            )

            if not target_status:

                raise HTTPException(

                    status_code=status.HTTP_404_NOT_FOUND,

                    detail=f"Target status {target_status_id} not found",

                )

        try:
            existing_transitions = TicketWorkflowRepository.get_transitions_from_status(

                self.db, status_id

            )

            previous_value = json.dumps(
                {
                    "from_status_id": str(status_id),
                    "from_status_name": source_status.name,
                    "allowed_next_status_ids": [
                        str(t.to_status_id) for t in existing_transitions
                    ],
                },
                default=str,
            )

            for t in existing_transitions:

                TicketWorkflowRepository.delete_transition_roles(self.db, t.id)

            TicketWorkflowRepository.delete_transitions_from_status(

                self.db, status_id

            )

            created_ids = []
            seen = set()
            for target_status_id in data.allowed_next_status_ids:

                if target_status_id in seen:
                    continue
                seen.add(target_status_id)

                TicketWorkflowRepository.create_transition(

                    self.db,

                    TicketStatusTransition(

                        from_status_id=status_id,

                        to_status_id=target_status_id,

                        created_at=utc_now(),

                        updated_at=None,

                    ),

                )
                created_ids.append(str(target_status_id))

            latest_value = json.dumps(
                {
                    "from_status_id": str(status_id),
                    "from_status_name": source_status.name,
                    "allowed_next_status_ids": created_ids,
                },
                default=str,
            )

            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Allowed next statuses updated for status '{source_status.name}' | count={len(created_ids)}",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="TICKET_STATUS_TRANSITION",
                entity_id=status_id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # GET TRANSITION ROLES

    # =========================================================

    def get_transition_roles(

        self, transition_id: UUID

    ) -> list[TransitionRoleResponse]:

        transition = TicketWorkflowRepository.get_transition_by_id(

            self.db, transition_id

        )

        if not transition:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Transition not found",

            )

        roles = TicketWorkflowRepository.get_transition_roles(

            self.db, transition_id

        )

        return [

            TransitionRoleResponse(

                id=item.id,

                transition_id=item.transition_id,

                role_id=item.role_id,

                created_at=item.created_at,

            )

            for item in roles

        ]

    # =========================================================

    # CREATE / ASSIGN ONE ROLE TO TRANSITION

    # =========================================================

    def create_transition_role(

        self,

        transition_id: UUID,

        data: TransitionRoleCreate,
        current_user: User,

    ) -> TransitionRoleResponse:

        transition = TicketWorkflowRepository.get_transition_by_id(

            self.db, transition_id

        )

        if not transition:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Transition not found",

            )

        existing = TicketWorkflowRepository.get_transition_role(

            self.db,

            transition_id=transition_id,

            role_id=data.role_id,

        )

        if existing:

            raise HTTPException(

                status_code=status.HTTP_409_CONFLICT,

                detail="Role is already assigned to this transition",

            )

        try:
            transition_role = TicketTransitionRole(

                transition_id=transition_id,

                role_id=data.role_id,

                created_at=utc_now(),

            )

            transition_role = TicketWorkflowRepository.create_transition_role(

                self.db, transition_role

            )

            latest_value = json.dumps(
                model_to_audit_dict(transition_role),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Role '{data.role_id}' assigned to transition '{transition_id}' successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="CONFIGURATION",
                entity_type="TICKET_TRANSITION_ROLE",
                entity_id=transition_role.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(transition_role)

            return TransitionRoleResponse(

                id=transition_role.id,

                transition_id=transition_role.transition_id,

                role_id=transition_role.role_id,

                created_at=transition_role.created_at,

            )
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # UPDATE ALL ROLES FOR A TRANSITION

    # =========================================================

    def update_transition_roles(

        self,

        transition_id: UUID,

        data: TransitionRolesUpdate,
        current_user: User,

    ) -> None:

        transition = TicketWorkflowRepository.get_transition_by_id(

            self.db, transition_id

        )

        if not transition:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Transition not found",

            )

        try:
            existing_roles = TicketWorkflowRepository.get_transition_roles(
                self.db, transition_id
            )

            previous_value = json.dumps(
                {
                    "transition_id": str(transition_id),
                    "role_ids": [str(r.role_id) for r in existing_roles],
                },
                default=str,
            )

            TicketWorkflowRepository.delete_transition_roles(self.db, transition_id)

            created_role_ids = []
            seen = set()
            for role_id in data.role_ids:

                if role_id in seen:
                    continue
                seen.add(role_id)

                TicketWorkflowRepository.create_transition_role(

                    self.db,

                    TicketTransitionRole(

                        transition_id=transition_id,

                        role_id=role_id,

                        created_at=utc_now(),

                    ),

                )
                created_role_ids.append(str(role_id))

            latest_value = json.dumps(
                {
                    "transition_id": str(transition_id),
                    "role_ids": created_role_ids,
                },
                default=str,
            )

            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Roles updated for transition '{transition_id}' | count={len(created_role_ids)}",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="TICKET_TRANSITION_ROLE",
                entity_id=transition_id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # DELETE ONE ROLE FROM TRANSITION

    # =========================================================

    def delete_transition_role(

        self,

        transition_id: UUID,

        role_id: UUID,
        current_user: User,


    ) -> None:

        transition = TicketWorkflowRepository.get_transition_by_id(

            self.db, transition_id

        )

        if not transition:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Transition not found",

            )

        transition_role = TicketWorkflowRepository.get_transition_role(

            self.db,

            transition_id=transition_id,

            role_id=role_id,

        )

        if not transition_role:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Role is not assigned to this transition",

            )

        try:
            previous_value = json.dumps(
                model_to_audit_dict(transition_role),
                default=str,
            )

            TicketWorkflowRepository.delete_transition_role(

                self.db, transition_role

            )

            self.audit_service.save_log(
                message=f"Role '{role_id}' removed from transition '{transition_id}' successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.DELETE,
                module="CONFIGURATION",
                entity_type="TICKET_TRANSITION_ROLE",
                entity_id=transition_role.id,
                previous_value=previous_value,
                latest_value=None,
                changes=None,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    # =========================================================

    # GET COMPLETE WORKFLOW

    # =========================================================

    def get_workflow(self) -> list[WorkflowStatusResponse]:

        statuses = TicketWorkflowRepository.get_all_statuses(self.db)

        response = []

        for ticket_status in statuses:

            transitions = TicketWorkflowRepository.get_transitions_from_status(

                self.db, ticket_status.id

            )

            next_statuses = []

            for transition in transitions:

                next_status = TicketWorkflowRepository.get_status(

                    self.db, transition.to_status_id

                )

                if next_status:

                    next_statuses.append(

                        AllowedNextStatusResponse(

                            id=next_status.id,

                            name=next_status.name,

                            category=next_status.category_rel.name,

                        )

                    )

            response.append(

                WorkflowStatusResponse(

                    id=ticket_status.id,

                    name=ticket_status.name,

                    category_id=ticket_status.category_id,

                    category=ticket_status.category_rel.name,

                    is_initial=ticket_status.is_initial,

                    is_terminal=ticket_status.is_terminal,

                    allowed_next_statuses=next_statuses,

                )

            )

        return response

# =========================================================

# DROPDOWN OPTION SERVICE

# =========================================================

class DropdownOptionService:

    SUPPORTED_DROPDOWN_KEYS = {

        "service_model",

        "inspection_frequency",

        "priority",

        "equipment_category",

        "asset_condition",
        "contract_status",
        "application_type",
    }

    def __init__(self, db: Session):

        self.db = db
        self.audit_service = ApplicationLogService(db)

    def _validate_dropdown_key(self, dropdown_key: str) -> None:

        if dropdown_key not in self.SUPPORTED_DROPDOWN_KEYS:

            raise HTTPException(

                status_code=status.HTTP_400_BAD_REQUEST,

                detail=(

                    f"Unsupported dropdown key: {dropdown_key}. "

                    "Supported keys are: "

                    "service_model, inspection_frequency, priority, "

                    "equipment_category, asset_condition, contract_status"

                ),

            )

    
    def get_options(
        self,
        dropdown_key: str,
        search: str | None = None,
    ) -> list[DropdownOptionResponse]:
        self._validate_dropdown_key(dropdown_key)

        options = TicketWorkflowRepository.get_dropdown_options(
            self.db,
            dropdown_key,
            search=search,
        )

        return [
            DropdownOptionResponse.model_validate(
                option,
                from_attributes=True,
            )
            for option in options
        ]


    
    def create_option(
        self,
        dropdown_key: str,
        data: DropdownOptionCreate,
        current_user: User,
    ) -> DropdownOptionResponse:
        self._validate_dropdown_key(dropdown_key)

        version_service = ConfigVersionService(self.db)

        try:
            existing = TicketWorkflowRepository.get_dropdown_option_by_value(
                self.db,
                dropdown_key,
                data.value,
            )

            # -----------------------------------------------------
            # EXISTING INACTIVE OPTION: REACTIVATE SAVED VERSION
            # -----------------------------------------------------
            if existing is not None:
                if existing.is_active:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Dropdown option already exists",
                    )

                # Re-read and lock before restoring or modifying it.
                existing = version_service.lock_entity_for_update(
                    "DROPDOWN_OPTION",
                    existing.id,
                )

                if existing.dropdown_key != dropdown_key:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Dropdown option not found",
                    )

                # State may have changed while this request was waiting
                # for the lock.
                if existing.is_active:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Dropdown option already exists",
                    )

                history = version_service.ensure_baseline_for_existing(
                    "DROPDOWN_OPTION",
                    existing,
                )

                snapshot = history.snapshot

                if (
                    not isinstance(snapshot, dict)
                    or snapshot.get("id") != str(existing.id)
                    or snapshot.get("dropdown_key") != dropdown_key
                    or snapshot.get("value") != data.value
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "The saved configuration snapshot is inconsistent "
                            "with the requested dropdown option"
                        ),
                    )

                restored_sort_order = int(snapshot["sort_order"])

                # A saved version may conflict with another active option.
                # Never bypass the existing sort-order validation.
                occupied = (
                    TicketWorkflowRepository
                    .get_dropdown_option_by_sort_order(
                        self.db,
                        dropdown_key,
                        restored_sort_order,
                    )
                )

                if occupied is not None and occupied.id != existing.id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Cannot reactivate this dropdown option because "
                            "its saved sort order is already in use"
                        ),
                    )

                previous_value = json.dumps(
                    model_to_audit_dict(existing),
                    default=str,
                )

                # Restore saved configuration content. The entity identity
                # and dropdown key are preserved.
                existing.value = snapshot["value"]
                existing.description = snapshot["description"]
                existing.sort_order = restored_sort_order
                existing.ai_service_key = (
                    data.ai_service_key
                    if "ai_service_key" in data.model_fields_set
                    and dropdown_key == "application_type"
                    else snapshot.get("ai_service_key")
                )
                existing.allowed_image_types = (
                    data.allowed_image_types
                    if "allowed_image_types" in data.model_fields_set
                    and dropdown_key == "application_type"
                    else snapshot.get("allowed_image_types")
                )
                existing.version = history.version_number
                existing.is_active = True
                existing.updated_at = utc_now()

                existing = TicketWorkflowRepository.update_dropdown_option(
                    self.db,
                    existing,
                )

                latest_value = json.dumps(
                    model_to_audit_dict(existing),
                    default=str,
                )

                changes = calculate_changes(
                    previous_value,
                    latest_value,
                )

                # Reactivation is a lifecycle operation, not a new revision.
                # Keep the selected history version current.
                self.audit_service.save_log(
                    message=(
                        f"Dropdown option '{existing.value}' reactivated "
                        f"for '{dropdown_key}' successfully"
                    ),
                    user_name=current_user.email if current_user else None,
                    operation=OperationType.UPDATE,
                    module="CONFIGURATION",
                    entity_type="DROPDOWN_OPTION",
                    entity_id=existing.id,
                    previous_value=previous_value,
                    latest_value=latest_value,
                    changes=changes,
                )

                self.db.commit()
                self.db.refresh(existing)

                return DropdownOptionResponse.model_validate(
                    existing,
                    from_attributes=True,
                )

            # -----------------------------------------------------
            # NEW OPTION: VALIDATE SORT ORDER
            # -----------------------------------------------------
            existing_sort_order = (
                TicketWorkflowRepository.get_dropdown_option_by_sort_order(
                    self.db,
                    dropdown_key,
                    data.sort_order,
                )
            )

            if existing_sort_order is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Dropdown sort order already exists",
                )

            # -----------------------------------------------------
            # NEW OPTION: CREATE VERSION 1
            # -----------------------------------------------------
            now = utc_now()

            option = DropdownOption(
                dropdown_key=dropdown_key,
                value=data.value,
                description=data.description,
                sort_order=data.sort_order,
                ai_service_key=(
                    data.ai_service_key
                    if dropdown_key == "application_type"
                    else None
                ),
                allowed_image_types=(
                    data.allowed_image_types
                    if dropdown_key == "application_type"
                    else None
                ),
                is_active=True,
                created_at=now,
                updated_at=now,
            )

            option = TicketWorkflowRepository.create_dropdown_option(
                self.db,
                option,
            )

            # Explicit initial history record. Do not rely on fallback.
            version_service.record_initial_version(
                "DROPDOWN_OPTION",
                option,
                current_user,
            )

            latest_value = json.dumps(
                model_to_audit_dict(option),
                default=str,
            )

            self.audit_service.save_log(
                message=(
                    f"Dropdown option '{option.value}' created "
                    f"for '{dropdown_key}' successfully"
                ),
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="CONFIGURATION",
                entity_type="DROPDOWN_OPTION",
                entity_id=option.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            # Configuration row, history and audit log share one commit.
            self.db.commit()
            self.db.refresh(option)

            return DropdownOptionResponse.model_validate(
                option,
                from_attributes=True,
            )

        except Exception:
            self.db.rollback()
            raise

    
    def update_option(
        self,
        dropdown_key: str,
        option_id: UUID,
        data: DropdownOptionUpdate,
        current_user: User,
    ) -> DropdownOptionResponse:
        self._validate_dropdown_key(dropdown_key)

        version_service = ConfigVersionService(self.db)

        try:
            # Lock before reading the state used for version comparison.
            option = version_service.lock_entity_for_update(
                "DROPDOWN_OPTION",
                option_id,
            )

            if option.dropdown_key != dropdown_key:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Dropdown option not found",
                )

            # Lifecycle changes must use the delete/reactivation paths.
            # Allow an unchanged is_active value for compatibility with
            # clients that submit the full form state.
            if (
                data.is_active is not None
                and data.is_active != option.is_active
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Use the dedicated deactivate or reactivation "
                        "operation to change is_active"
                    ),
                )

            # Preserve the existing uniqueness validation.
            if data.value is not None:
                existing = (
                    TicketWorkflowRepository.get_dropdown_option_by_value(
                        self.db,
                        dropdown_key,
                        data.value,
                    )
                )

                if existing is not None and existing.id != option_id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Dropdown option already exists",
                    )

            if data.sort_order is not None:
                existing_sort_order = (
                    TicketWorkflowRepository.get_dropdown_option_by_sort_order(
                        self.db,
                        dropdown_key,
                        data.sort_order,
                    )
                )

                if (
                    existing_sort_order is not None
                    and existing_sort_order.id != option_id
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Dropdown sort order already exists",
                    )

            # Preserve the existing audit log's full previous state.
            previous_value = json.dumps(
                model_to_audit_dict(option),
                default=str,
            )

            # The versioning snapshot excludes lifecycle and technical fields.
            previous_snapshot = version_service.create_snapshot(
                "DROPDOWN_OPTION",
                option,
            )

            if data.value is not None:
                option.value = data.value

            if data.description is not None:
                option.description = data.description

            if data.sort_order is not None:
                option.sort_order = data.sort_order
            fields_set = getattr(data, "model_fields_set", set())
            if "ai_service_key" in fields_set:
                option.ai_service_key = (
                    data.ai_service_key
                    if dropdown_key == "application_type"
                    else None
                )
            if "allowed_image_types" in fields_set:
                option.allowed_image_types = (
                    data.allowed_image_types
                    if dropdown_key == "application_type"
                    else None
                )

            option.updated_at = utc_now()

            option = TicketWorkflowRepository.update_dropdown_option(
                self.db,
                option,
            )

            # No-op snapshot comparison produces no new history revision.
            # Meaningful changes create the next unused version.
            version_service.record_updated_version(
                "DROPDOWN_OPTION",
                option,
                previous_snapshot,
                current_user,
            )

            latest_value = json.dumps(
                model_to_audit_dict(option),
                default=str,
            )

            changes = calculate_changes(
                previous_value,
                latest_value,
            )

            # Preserve existing audit logging, even when only technical
            # fields such as updated_at changed.
            self.audit_service.save_log(
                message=(
                    f"Dropdown option '{option.value}' updated "
                    f"for '{dropdown_key}' successfully"
                ),
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="DROPDOWN_OPTION",
                entity_id=option.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(option)

            return DropdownOptionResponse.model_validate(
                option,
                from_attributes=True,
            )

        except Exception:
            self.db.rollback()
            raise


    
    def delete_option(
        self,
        dropdown_key: str,
        option_id: UUID,
        current_user: User,
    ) -> DropdownOptionDeleteResponse:
        self._validate_dropdown_key(dropdown_key)

        version_service = ConfigVersionService(self.db)

        try:
            option = version_service.lock_entity_for_update(
                "DROPDOWN_OPTION",
                option_id,
            )

            if option.dropdown_key != dropdown_key:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Dropdown option not found",
                )

            # Ensure the existing entity has a valid current revision.
            # This does not create a new configuration revision when
            # valid history already exists.
            version_service.ensure_baseline_for_existing(
                "DROPDOWN_OPTION",
                option,
            )

            # Make repeated deletion idempotent.
            if not option.is_active:
                self.db.commit()
                return DropdownOptionDeleteResponse(
                    message="Dropdown option is already deactivated"
                )

            previous_value = json.dumps(
                model_to_audit_dict(option),
                default=str,
            )

            option.is_active = False
            option.updated_at = utc_now()

            option = TicketWorkflowRepository.update_dropdown_option(
                self.db,
                option,
            )

            latest_value = json.dumps(
                model_to_audit_dict(option),
                default=str,
            )

            changes = calculate_changes(
                previous_value,
                latest_value,
            )

            # Deactivation is recorded in the application audit log,
            # not as a new configuration version.
            self.audit_service.save_log(
                message=(
                    f"Dropdown option '{option.value}' deactivated "
                    f"for '{dropdown_key}' successfully"
                ),
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="DROPDOWN_OPTION",
                entity_id=option.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()

            return DropdownOptionDeleteResponse(
                message="Dropdown option deactivated successfully"
            )

        except Exception:
            self.db.rollback()
            raise


# =========================================================

# SITE MANUFACTURER SERVICE

# =========================================================

def assert_site_ownership(db: Session, site: Site, user: User | None) -> None:
    """
    Validates that user has access to the given site's tenant and scope.
    Admin accounts bypass all isolation checks.
    Site Engineers and other roles are validated against their client_id and site_id.
    Raises UnauthorizedException (HTTP 403) on violation.
    """
    if user is None:
        return
    from app.core.access import assert_site_visible
    from app.core.exceptions import SiteNotFoundException
    try:
        assert_site_visible(db, user, site.client_id, site.id)
    except SiteNotFoundException as exc:
        raise UnauthorizedException() from exc


class SiteManufacturerService:

    def __init__(self, db: Session):
        self.db = db
        self.audit_service = ApplicationLogService(db)

    def get_all_manufacturers(
        self,
        search: str | None = None,
        current_user: User | None = None,
    ) -> list[SiteManufacturerResponse]:
        manufacturers = (
            self.db.query(SiteManufacturer)
            .filter(SiteManufacturer.is_active.is_(True))
            .order_by(SiteManufacturer.name.asc())
            .all()
        )
        return [
            SiteManufacturerResponse(
                id=manufacturer.id,
                site_id=manufacturer.site_id,
                site_name=(
                    self.db.get(Site, manufacturer.site_id).name
                    if self.db.get(Site, manufacturer.site_id) is not None
                    else ""
                ),
                name=manufacturer.name,
                asset_id=manufacturer.asset_id,
                asset_name=(
                    self.db.get(Asset, manufacturer.asset_id).name
                    if manufacturer.asset_id and self.db.get(Asset, manufacturer.asset_id) is not None
                    else None
                ),
                specifications=manufacturer.specifications,
                is_active=manufacturer.is_active,
                version=manufacturer.version,
                created_at=manufacturer.created_at,
                updated_at=manufacturer.updated_at,
            )
            for manufacturer in manufacturers
            if search is None or search.lower() in manufacturer.name.lower()
        ]

    # =====================================================

    # GET MANUFACTURERS BY SITE

    # =====================================================

    def get_manufacturers(

        self,

        site_id: UUID,

        search: str | None = None,
        current_user: User | None = None,

    ) -> list[SiteManufacturerResponse]:

        site = (

            self.db.query(Site)

            .filter(Site.id == site_id, Site.is_deleted.is_(False))

            .first()

        )

        if site is None:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Site not found",

            )

        if current_user is not None:
            assert_site_ownership(self.db, site, current_user)

        manufacturers = (

            TicketWorkflowRepository

            .get_manufacturers_by_site(

                self.db,

                site_id,

                search=search,

            )

        )

        return [

            SiteManufacturerResponse(

                id=manufacturer.id,

                site_id=manufacturer.site_id,

                site_name=site.name,

                name=manufacturer.name,

                is_active=manufacturer.is_active,

                version= manufacturer.version,

                created_at=manufacturer.created_at,

                updated_at=manufacturer.updated_at,

            )

            for manufacturer in manufacturers

        ]

    # =====================================================

    # CREATE MANUFACTURER

    # =====================================================

    def create_manufacturer(

        self,

        data: SiteManufacturerCreate,
        current_user: User,

    ) -> SiteManufacturerResponse:

        if data.site_id is not None:
            site = (
                self.db.query(Site)
                .filter(Site.id == data.site_id, Site.is_deleted.is_(False))
                .first()
            )
            if site is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Site not found",
                )
            assert_site_ownership(self.db, site, current_user)

            existing = TicketWorkflowRepository.get_manufacturer_by_name(
                self.db,
                data.site_id,
                data.name,
            )
        else:
            existing = self.db.query(SiteManufacturer).filter(
                func.lower(SiteManufacturer.name) == data.name.strip().lower(),
                SiteManufacturer.site_id.is_(None),
            ).first()


        if existing:
            if existing.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Manufacturer already exists",
                )
            return self.update_manufacturer(
                existing.id,
                SiteManufacturerUpdate(is_active=True),
                current_user,
            )

        try:
            now = utc_now()

            manufacturer = SiteManufacturer(

                site_id=data.site_id,

                asset_id=data.asset_id,

                specifications=data.specifications,

                name=data.name,

                is_active=True,

                created_at=now,

                updated_at=now,

            )

            manufacturer = (

                TicketWorkflowRepository

                .create_manufacturer(

                    self.db,

                    manufacturer,

                )

            )

            ConfigVersionService(self.db).record_initial_version(
                "SITE_MANUFACTURER",
                manufacturer,
                current_user,
            )

            latest_value = json.dumps(
                model_to_audit_dict(manufacturer),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Manufacturer '{manufacturer.name}' created successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="CONFIGURATION",
                entity_type="SITE_MANUFACTURER",
                entity_id=manufacturer.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(manufacturer)

            site = self.db.get(

                Site,

                manufacturer.site_id,

            )

            return SiteManufacturerResponse(

                id=manufacturer.id,

                site_id=manufacturer.site_id,

                site_name=site.name if site else "",

                name=manufacturer.name,

                is_active=manufacturer.is_active,

                version= manufacturer.version,

                created_at=manufacturer.created_at,

                updated_at=manufacturer.updated_at,

            )
        except Exception:
            self.db.rollback()
            raise

    # =====================================================

    # UPDATE MANUFACTURER

    # =====================================================

    def update_manufacturer(

        self,

        manufacturer_id: UUID,

        data: SiteManufacturerUpdate,
        current_user: User,

    ) -> SiteManufacturerResponse:
        version_service = ConfigVersionService(self.db)

        manufacturer = (

            TicketWorkflowRepository

            .get_manufacturer(

                self.db,

                manufacturer_id,

            )

        )

        if manufacturer is None:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Manufacturer not found",

            )

        site = (
            self.db.query(Site)
            .filter(Site.id == manufacturer.site_id, Site.is_deleted.is_(False))
            .first()
        )
        if site is not None:
            assert_site_ownership(self.db, site, current_user)

        manufacturer = version_service.lock_entity_for_update("SITE_MANUFACTURER",manufacturer_id,)

        if data.name is not None:

            existing = (

                TicketWorkflowRepository

                .get_manufacturer_by_name(

                    self.db,

                    manufacturer.site_id,

                    data.name,

                )

            )

            if (

                existing

                and existing.id != manufacturer_id

            ):

                raise HTTPException(

                    status_code=status.HTTP_409_CONFLICT,

                    detail=(

                        "Manufacturer already exists "

                        "for this site"

                    ),

                )

        try:
            history = version_service.ensure_baseline_for_existing("SITE_MANUFACTURER",manufacturer,)
            previous_snapshot = version_service.create_snapshot("SITE_MANUFACTURER",manufacturer,)
            previous_value = json.dumps(
                model_to_audit_dict(manufacturer),
                default=str,
            )

            reactivating = (not manufacturer.is_active and data.is_active is True)
            if not manufacturer.is_active and not reactivating:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot update an inactive manufacturer. Reactivate it first.",
                )
            if reactivating:
                snapshot = history.snapshot
                if (
                    not isinstance(snapshot, dict)
                    or snapshot.get("id") != str(manufacturer.id)
                    or snapshot.get("site_id") != str(manufacturer.site_id)
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Manufacturer snapshot is inconsistent",
                    )

                if data.name is not None and data.name != snapshot["name"]:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Reactivate the saved manufacturer first, then update "
                            "its name separately"
                        ),
                    )

                manufacturer.name = snapshot["name"]
                manufacturer.version = history.version_number
                manufacturer.is_active = True
            else:
                if data.name is not None:
                    manufacturer.name = data.name
                if data.asset_id is not None:
                    manufacturer.asset_id = data.asset_id
                if data.specifications is not None:
                    manufacturer.specifications = data.specifications
                if data.is_active is not None:
                    manufacturer.is_active = data.is_active

            manufacturer.updated_at = utc_now()

            manufacturer = (
                TicketWorkflowRepository
                .update_manufacturer(
                    self.db,
                    manufacturer,
                )
            )

            if not reactivating:
                version_service.record_updated_version(
                    "SITE_MANUFACTURER",
                    manufacturer,
                    previous_snapshot,
                    current_user,
                )

            latest_value = json.dumps(
                model_to_audit_dict(manufacturer),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Site manufacturer '{manufacturer.name}' updated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="SITE_MANUFACTURER",
                entity_id=manufacturer.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(manufacturer)

            site = self.db.get(

                Site,

                manufacturer.site_id,

            )

            return SiteManufacturerResponse(

                id=manufacturer.id,

                site_id=manufacturer.site_id,

                site_name=site.name if site else "",

                name=manufacturer.name,

                is_active=manufacturer.is_active,

                version= manufacturer.version,

                created_at=manufacturer.created_at,

                updated_at=manufacturer.updated_at,

            )
        except Exception:
            self.db.rollback()
            raise

    # =====================================================

    # DELETE / DEACTIVATE MANUFACTURER

    # =====================================================

    def delete_manufacturer(

        self,

        manufacturer_id: UUID,
        current_user: User,

    ) -> None:
        version_service = ConfigVersionService(self.db)

        manufacturer = version_service.lock_entity_for_update("SITE_MANUFACTURER", manufacturer_id)

        if not manufacturer.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Manufacturer not found",
            )

        site = (
            self.db.query(Site)
            .filter(Site.id == manufacturer.site_id, Site.is_deleted.is_(False))
            .first()
        )
        if site is not None:
            assert_site_ownership(self.db, site, current_user)

        active_models = TicketWorkflowRepository.get_models_by_manufacturer(
            self.db, manufacturer_id
        )
        if active_models:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot delete manufacturer with active models. Delete or reassign models first.",
            )

        try:
            version_service.ensure_baseline_for_existing("SITE_MANUFACTURER", manufacturer)
            previous_value = json.dumps(
                model_to_audit_dict(manufacturer),
                default=str,
            )

            manufacturer.is_active = False
            manufacturer.updated_at = utc_now()
            TicketWorkflowRepository.deactivate_manufacturer(
                self.db,
                manufacturer,
            )

            latest_value = json.dumps(
                model_to_audit_dict(manufacturer),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Site manufacturer '{manufacturer.name}' deactivated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="SITE_MANUFACTURER",
                entity_id=manufacturer.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

# =========================================================

# MANUFACTURER MODEL SERVICE

# =========================================================

class ManufacturerModelService:

    def __init__(self, db: Session):

        self.db = db
        self.audit_service = ApplicationLogService(db)

    def get_all_models(
        self,
        search: str | None = None,
        current_user: User | None = None,
    ) -> list[ManufacturerModelResponse]:
        models = (
            self.db.query(ManufacturerModel)
            .filter(ManufacturerModel.is_active.is_(True))
            .order_by(ManufacturerModel.name.asc())
            .all()
        )
        return [
            ManufacturerModelResponse(
                id=model.id,
                manufacturer_id=model.manufacturer_id,
                manufacturer_name=(
                    self.db.get(SiteManufacturer, model.manufacturer_id).name
                    if self.db.get(SiteManufacturer, model.manufacturer_id) is not None
                    else ""
                ),
                name=model.name,
                specifications=model.specifications,
                version=model.version,
                is_active=model.is_active,
                created_at=model.created_at,
                updated_at=model.updated_at,
            )
            for model in models
            if search is None or search.lower() in model.name.lower()
        ]

    # =====================================================

    # GET MODELS BY MANUFACTURER

    # =====================================================

    def get_models(

        self,

        manufacturer_id: UUID,

        search: str | None = None,
        current_user: User | None = None,

    ) -> list[ManufacturerModelResponse]:

        manufacturer = (

            TicketWorkflowRepository

            .get_manufacturer(

                self.db,

                manufacturer_id,

            )

        )

        if manufacturer is None:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Manufacturer not found",

            )

        site = (
            self.db.query(Site)
            .filter(Site.id == manufacturer.site_id, Site.is_deleted.is_(False))
            .first()
        )
        if site is not None and current_user is not None:
            assert_site_ownership(self.db, site, current_user)

        models = (

            TicketWorkflowRepository

            .get_models_by_manufacturer(

                self.db,

                manufacturer_id,

                search=search,

            )

        )

        return [

            ManufacturerModelResponse(

                id=model.id,

                manufacturer_id=model.manufacturer_id,

                manufacturer_name=manufacturer.name,

                name=model.name,

                specifications=model.specifications,

                version= model.version,

                is_active=model.is_active,

                created_at=model.created_at,

                updated_at=model.updated_at,

            )

            for model in models

        ]

    # =====================================================

    # CREATE MODEL

    # =====================================================

    def create_model(

        self,

        data: ManufacturerModelCreate,
        current_user: User,

    ) -> ManufacturerModelResponse:

        manufacturer = (

            TicketWorkflowRepository

            .get_manufacturer(

                self.db,

                data.manufacturer_id,

            )

        )

        if manufacturer is None:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Manufacturer not found",

            )

        site = (
            self.db.query(Site)
            .filter(Site.id == manufacturer.site_id, Site.is_deleted.is_(False))
            .first()
        )
        if site is not None:
            assert_site_ownership(self.db, site, current_user)

        if not manufacturer.is_active:

            raise HTTPException(

                status_code=status.HTTP_400_BAD_REQUEST,

                detail="Manufacturer is inactive",

            )

        existing = (

            TicketWorkflowRepository

            .get_model_by_name(

                self.db,

                data.manufacturer_id,

                data.name,

            )

        )

        if existing:
            if existing.is_active:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Model already exists for this manufacturer",
                )
            return self.update_model(
                existing.id,
                ManufacturerModelUpdate(is_active=True),
                current_user,
            )

        try:
            now = utc_now()

            model = ManufacturerModel(

                manufacturer_id=data.manufacturer_id,

                name=data.name,

                specifications=data.specifications,

                is_active=True,

                created_at=now,

                updated_at=now,

            )

            model = (

                TicketWorkflowRepository

                .create_model(

                    self.db,

                    model,

                )

            )

            ConfigVersionService(self.db).record_initial_version(
                "MANUFACTURER_MODEL",
                model,
                current_user,
            )

            latest_value = json.dumps(
                model_to_audit_dict(model),
                default=str,
            )

            self.audit_service.save_log(
                message=f"Manufacturer model '{model.name}' created successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.CREATE,
                module="CONFIGURATION",
                entity_type="MANUFACTURER_MODEL",
                entity_id=model.id,
                previous_value=None,
                latest_value=latest_value,
                changes=None,
            )

            self.db.commit()
            self.db.refresh(model)

            return ManufacturerModelResponse(

                id=model.id,

                manufacturer_id=model.manufacturer_id,

                manufacturer_name=manufacturer.name,

                name=model.name,

                specifications=model.specifications,

                version= model.version,

                is_active=model.is_active,

                created_at=model.created_at,

                updated_at=model.updated_at,

            )
        except Exception:
            self.db.rollback()
            raise

    # =====================================================

    # UPDATE MODEL

    # =====================================================

    def update_model(

        self,

        model_id: UUID,

        data: ManufacturerModelUpdate,
        current_user: User,

    ) -> ManufacturerModelResponse:
        version_service = ConfigVersionService(self.db)

        model = (

            TicketWorkflowRepository

            .get_model(

                self.db,

                model_id,

            )

        )

        if model is None:

            raise HTTPException(

                status_code=status.HTTP_404_NOT_FOUND,

                detail="Model not found",

            )

        manufacturer = TicketWorkflowRepository.get_manufacturer(
            self.db,
            model.manufacturer_id,
        )
        if manufacturer is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Manufacturer not found",
            )

        site = (
            self.db.query(Site)
            .filter(Site.id == manufacturer.site_id, Site.is_deleted.is_(False))
            .first()
        )
        if site is not None:
            assert_site_ownership(self.db, site, current_user)

        model= version_service.lock_entity_for_update("MANUFACTURER_MODEL",model_id,)

        if data.name is not None:

            existing = (

                TicketWorkflowRepository

                .get_model_by_name(

                    self.db,

                    model.manufacturer_id,

                    data.name,

                )

            )

            if (

                existing

                and existing.id != model_id

            ):

                raise HTTPException(

                    status_code=status.HTTP_409_CONFLICT,

                    detail=(

                        "Model already exists "

                        "for this manufacturer"

                    ),

                )

        try:
            history = version_service.ensure_baseline_for_existing("MANUFACTURER_MODEL",model,)
            previous_snapshot = version_service.create_snapshot("MANUFACTURER_MODEL",model,)
            previous_value = json.dumps(
                model_to_audit_dict(model),
                default=str,
            )

            reactivating = not model.is_active and data.is_active is True
            if not model.is_active and not reactivating:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot update an inactive model. Reactivate it first.",
                )
            if reactivating:
                snapshot = history.snapshot
                if (
                    not isinstance(snapshot, dict)
                    or snapshot.get("id") != str(model.id)
                    or snapshot.get("manufacturer_id") != str(model.manufacturer_id)
                ):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Manufacturer model snapshot is inconsistent",
                    )
                if data.name is not None and data.name != snapshot["name"]:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Reactivate the saved model first, then update "
                            "its name separately"
                        ),
                    )
                manufacturer = TicketWorkflowRepository.get_manufacturer(
                    self.db,
                    model.manufacturer_id,
                )
                if manufacturer is None or not manufacturer.is_active:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Cannot reactivate a model for an inactive manufacturer",
                    )
                model.name = snapshot["name"]
                model.version = history.version_number
                model.is_active = True
            else:
                if data.name is not None:
                    model.name = data.name
                if data.specifications is not None:
                    model.specifications = data.specifications
                if data.is_active is not None:
                    model.is_active = data.is_active

            model.updated_at = utc_now()

            model = (
                TicketWorkflowRepository
                .update_model(
                    self.db,
                    model,
                )
            )

            if not reactivating:
                version_service.record_updated_version(
                    "MANUFACTURER_MODEL",
                    model,
                    previous_snapshot,
                    current_user,
                )

            latest_value = json.dumps(
                model_to_audit_dict(model),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Manufacturer model '{model.name}' updated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="MANUFACTURER_MODEL",
                entity_id=model.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
            self.db.refresh(model)

            return ManufacturerModelResponse(
                id=model.id,
                manufacturer_id=model.manufacturer_id,
                manufacturer_name=manufacturer.name,
                name=model.name,
                specifications=model.specifications,
                version=model.version,
                is_active=model.is_active,
                created_at=model.created_at,
                updated_at=model.updated_at,
            )
        except Exception:
            self.db.rollback()
            raise

    # =====================================================

    # DELETE / DEACTIVATE MODEL

    # =====================================================

    def delete_model(

        self,

        model_id: UUID,
        current_user: User,

    ) -> None:

        version_service= ConfigVersionService(self.db)

        model = (

            TicketWorkflowRepository

            .get_model(

                self.db,

                model_id,

            )

        )

        model = version_service.lock_entity_for_update("MANUFACTURER_MODEL", model_id)

        if not model.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Model not found",
            )

        manufacturer = TicketWorkflowRepository.get_manufacturer(
            self.db,
            model.manufacturer_id,
        )
        if manufacturer is not None:
            site = (
                self.db.query(Site)
                .filter(Site.id == manufacturer.site_id, Site.is_deleted.is_(False))
                .first()
            )
            if site is not None:
                assert_site_ownership(self.db, site, current_user)

        try:
            version_service.ensure_baseline_for_existing("MANUFACTURER_MODEL", model)
            previous_value = json.dumps(
                model_to_audit_dict(model),
                default=str,
            )

            model.is_active = False
            model.updated_at = utc_now()
            TicketWorkflowRepository.deactivate_model(
                self.db,
                model,
            )

            latest_value = json.dumps(
                model_to_audit_dict(model),
                default=str,
            )
            changes = calculate_changes(previous_value, latest_value)

            self.audit_service.save_log(
                message=f"Manufacturer model '{model.name}' deactivated successfully",
                user_name=current_user.email if current_user else None,
                operation=OperationType.UPDATE,
                module="CONFIGURATION",
                entity_type="MANUFACTURER_MODEL",
                entity_id=model.id,
                previous_value=previous_value,
                latest_value=latest_value,
                changes=changes,
            )

            self.db.commit()
        except Exception:
            self.db.rollback()
            raise


class ThermalCameraProfileService:

    def __init__(self, db: Session):
        self.db = db
        self.audit_service = ApplicationLogService(db)

    def _snapshot(self, profile):
        if not profile:
            return None
        return json.dumps(model_to_audit_dict(profile), default=str)

    def _log(
        self, profile, current_user, operation,
        message, previous_value=None, latest_value=None, changes=None,
    ):
        self.audit_service.save_log(
            message=message,
            user_name=current_user.email if current_user else None,
            operation=operation,
            module="CONFIGURATION",
            entity_type="THERMAL_CAMERA_PROFILE",
            entity_id=profile.id,
            previous_value=previous_value,
            latest_value=latest_value,
            changes=changes,
        )

    def list_profiles(
        self,
        manufacturer: str | None = None,
        model: str | None = None,
        is_active: bool | None = True,
        is_approved: bool | None = None,
    ):
        return [
            ThermalCameraProfileResponse.model_validate(
                item, from_attributes=True
            )
            for item in ThermalCameraProfileRepository.list_profiles(
                self.db,
                manufacturer=manufacturer,
                model=model,
                is_active=is_active,
                is_approved=is_approved,
            )
        ]

    def get_profile(self, profile_id: UUID) -> ThermalCameraProfileResponse:
        profile = ThermalCameraProfileRepository.get_by_id(
            self.db, profile_id
        )
        if profile is None:
            raise HTTPException(404, "Thermal camera profile not found")
        return ThermalCameraProfileResponse.model_validate(
            profile, from_attributes=True
        )

    def get_default_profile(self) -> GlobalDefaultCameraResponse:
        profile = ThermalCameraProfileRepository.get_default_profile(self.db)
        if profile is None:
            return GlobalDefaultCameraResponse(
                is_configured=False,
                profile=None,
                message="No global default camera profile is configured",
            )
        return GlobalDefaultCameraResponse(
            is_configured=True,
            profile=ThermalCameraProfileResponse.model_validate(
                profile, from_attributes=True
            ),
            message="Global default camera profile retrieved successfully",
        )

    def set_default_profile(self, profile_id: UUID, current_user) -> ThermalCameraProfileResponse:
        profile = ThermalCameraProfileRepository.get_by_id(self.db, profile_id)
        if profile is None:
            raise HTTPException(404, "Thermal camera profile not found")

        if not profile.is_active:
            raise HTTPException(
                400, "Cannot set inactive camera profile as global default. Please activate the profile first."
            )

        if not profile.is_approved:
            raise HTTPException(
                400, "Cannot set unapproved camera profile as global default. Please approve the profile first."
            )

        previous_default = ThermalCameraProfileRepository.get_default_profile(self.db)
        if previous_default and previous_default.id == profile.id and profile.is_default:
            return ThermalCameraProfileResponse.model_validate(profile, from_attributes=True)

        try:
            previous_snapshot = self._snapshot(previous_default) if previous_default else None
            updated = ThermalCameraProfileRepository.set_default_profile(self.db, profile.id)
            if not updated:
                raise HTTPException(404, "Thermal camera profile not found")

            latest_snapshot = self._snapshot(updated)

            self._log(
                updated, current_user, OperationType.UPDATE,
                f"Global default camera profile set to {updated.manufacturer} {updated.model}",
                previous_value=previous_snapshot,
                latest_value=latest_snapshot,
                changes={"is_default": {"old": False, "new": True}},
            )
            self.db.commit()
            self.db.refresh(updated)
            return ThermalCameraProfileResponse.model_validate(updated, from_attributes=True)
        except HTTPException:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

    def clear_default_profile(self, current_user) -> GlobalDefaultCameraResponse:
        previous_default = ThermalCameraProfileRepository.get_default_profile(self.db)
        if not previous_default:
            return GlobalDefaultCameraResponse(
                is_configured=False,
                profile=None,
                message="No global default camera profile is currently configured",
            )

        try:
            previous_snapshot = self._snapshot(previous_default)
            cleared = ThermalCameraProfileRepository.clear_default_profile(self.db)
            self._log(
                previous_default, current_user, OperationType.UPDATE,
                "Global default camera profile cleared",
                previous_value=previous_snapshot,
                latest_value=None,
                changes={"is_default": {"old": True, "new": False}},
            )
            self.db.commit()
            return GlobalDefaultCameraResponse(
                is_configured=False,
                profile=None,
                message="Global default camera profile cleared successfully",
            )
        except Exception:
            self.db.rollback()
            raise

    def update_status(
        self, profile_id: UUID, is_active: bool, current_user
    ) -> ThermalCameraProfileResponse:
        profile = ThermalCameraProfileRepository.get_by_id(self.db, profile_id)
        if profile is None:
            raise HTTPException(404, "Thermal camera profile not found")

        if is_active:
            if profile.is_active:
                raise HTTPException(400, "Camera profile is already active")
        else:
            if not profile.is_active:
                raise HTTPException(400, "Profile is already inactive")
            if profile.is_default:
                raise HTTPException(
                    400,
                    "Cannot deactivate the global default camera profile. Please set another default camera first.",
                )

        try:
            previous = self._snapshot(profile)
            ThermalCameraProfileRepository.update_status(self.db, profile, is_active)
            latest = self._snapshot(profile)

            self._log(
                profile,
                current_user,
                OperationType.UPDATE,
                "Thermal camera profile activated" if is_active else "Thermal camera profile deactivated",
                previous,
                latest,
                {"is_active": {"old": not is_active, "new": is_active}},
            )
            self.db.commit()
            self.db.refresh(profile)
            return ThermalCameraProfileResponse.model_validate(profile, from_attributes=True)
        except Exception:
            self.db.rollback()
            raise

    def update_approval(
        self, profile_id: UUID, is_approved: bool, current_user
    ) -> ThermalCameraProfileResponse:
        profile = ThermalCameraProfileRepository.get_by_id(self.db, profile_id)
        if profile is None:
            raise HTTPException(404, "Thermal camera profile not found")

        if is_approved:
            if profile.is_approved:
                raise HTTPException(400, "Camera profile is already approved")
        else:
            if not profile.is_approved:
                raise HTTPException(400, "Camera profile is already unapproved")
            if profile.is_default:
                raise HTTPException(
                    400,
                    "Cannot unapprove the global default camera profile. Please set another default camera first.",
                )

        try:
            previous = self._snapshot(profile)
            ThermalCameraProfileRepository.update_approval(self.db, profile, is_approved)
            latest = self._snapshot(profile)

            self._log(
                profile,
                current_user,
                OperationType.UPDATE,
                "Thermal camera profile approved" if is_approved else "Thermal camera profile unapproved",
                previous,
                latest,
                {"is_approved": {"old": not is_approved, "new": is_approved}},
            )
            self.db.commit()
            self.db.refresh(profile)
            return ThermalCameraProfileResponse.model_validate(profile, from_attributes=True)
        except Exception:
            self.db.rollback()
            raise

    def activate_profile(self, profile_id: UUID, current_user) -> ThermalCameraProfileResponse:
        return self.update_status(profile_id, is_active=True, current_user=current_user)

    def deactivate_profile(self, profile_id: UUID, current_user) -> ThermalCameraProfileResponse:
        return self.update_status(profile_id, is_active=False, current_user=current_user)

    def approve_profile(self, profile_id: UUID, current_user) -> ThermalCameraProfileResponse:
        return self.update_approval(profile_id, is_approved=True, current_user=current_user)

    def unapprove_profile(self, profile_id: UUID, current_user) -> ThermalCameraProfileResponse:
        return self.update_approval(profile_id, is_approved=False, current_user=current_user)


    def create_profile(self, data: ThermalCameraProfileCreate, current_user) -> ThermalCameraProfileResponse:
        manufacturer = data.manufacturer.strip()
        model = data.model.strip()

        if not manufacturer or not model:
            raise HTTPException(400, "Manufacturer and model are required")

        duplicate = ThermalCameraProfileRepository.get_duplicate(
            self.db, manufacturer, model,
            data.resolution_width, data.resolution_height,
        )
        if duplicate:
            if duplicate.is_active:
                raise HTTPException(
                    409, "This camera model and resolution already exist"
                )

            # Reactivate the existing profile rather than violating the unique constraint.
            try:
                previous = self._snapshot(duplicate)
                duplicate.default_emissivity = data.default_emissivity
                duplicate.accuracy = data.accuracy
                duplicate.supported_format = data.supported_format
                duplicate.description = data.description
                duplicate.is_active = True
                duplicate.is_approved = data.is_approved
                duplicate.updated_at = utc_now()
                latest = self._snapshot(duplicate)

                self._log(
                    duplicate, current_user, OperationType.UPDATE,
                    "Thermal camera profile reactivated",
                    previous, latest,
                    calculate_changes(previous, latest),
                )
                self.db.commit()
                self.db.refresh(duplicate)
                return ThermalCameraProfileResponse.model_validate(
                    duplicate, from_attributes=True
                )
            except Exception:
                self.db.rollback()
                raise

        try:
            now = utc_now()
            profile = ThermalCameraProfile(
                manufacturer=manufacturer,
                model=model,
                resolution_width=data.resolution_width,
                resolution_height=data.resolution_height,
                default_emissivity=data.default_emissivity,
                accuracy=data.accuracy,
                supported_format=data.supported_format,
                description=data.description,
                is_active=True,
                is_approved=data.is_approved,
                is_default=False,
                created_at=now,
                updated_at=now,
            )
            ThermalCameraProfileRepository.create(self.db, profile)
            latest = self._snapshot(profile)

            self._log(
                profile, current_user, OperationType.CREATE,
                "Thermal camera profile created",
                latest_value=latest,
            )
            self.db.commit()
            self.db.refresh(profile)
            return ThermalCameraProfileResponse.model_validate(
                profile, from_attributes=True
            )
        except Exception:
            self.db.rollback()
            raise

    def update_profile(self, profile_id: UUID, data: ThermalCameraProfileUpdate, current_user) -> ThermalCameraProfileResponse:
        profile = ThermalCameraProfileRepository.get_by_id(
            self.db, profile_id
        )
        if profile is None:
            raise HTTPException(404, "Thermal camera profile not found")

        updates = data.model_dump(exclude_unset=True)

        # Disallow deactivating or unapproving an active global default profile
        if profile.is_default:
            if updates.get("is_active") is False:
                raise HTTPException(
                    400, "Cannot deactivate the global default camera profile. Please set another default camera first."
                )
            if updates.get("is_approved") is False:
                raise HTTPException(
                    400, "Cannot unapprove the global default camera profile. Please set another default camera first."
                )

        for key in ("manufacturer", "model"):
            if key in updates:
                updates[key] = updates[key].strip()
                if not updates[key]:
                    raise HTTPException(400, f"{key} cannot be empty")

        values = {
            "manufacturer": updates.get("manufacturer", profile.manufacturer),
            "model": updates.get("model", profile.model),
            "resolution_width": updates.get(
                "resolution_width", profile.resolution_width
            ),
            "resolution_height": updates.get(
                "resolution_height", profile.resolution_height
            ),
        }

        duplicate = ThermalCameraProfileRepository.get_duplicate(
            self.db, values["manufacturer"], values["model"],
            values["resolution_width"], values["resolution_height"],
        )
        if duplicate and duplicate.id != profile.id:
            raise HTTPException(
                409, "This camera model and resolution already exist"
            )

        try:
            previous = self._snapshot(profile)
            for key, value in updates.items():
                if key == "supported_formats":
                    continue
                if hasattr(profile, key):
                    setattr(profile, key, value)

            profile.updated_at = utc_now()
            latest = self._snapshot(profile)

            self._log(
                profile, current_user, OperationType.UPDATE,
                "Thermal camera profile updated",
                previous, latest,
                calculate_changes(previous, latest),
            )
            self.db.commit()
            self.db.refresh(profile)
            return ThermalCameraProfileResponse.model_validate(
                profile, from_attributes=True
            )
        except Exception:
            self.db.rollback()
            raise

    def delete_profile(self, profile_id: UUID, current_user) -> ThermalCameraProfileDeleteResponse:
        self.deactivate_profile(profile_id, current_user)
        return ThermalCameraProfileDeleteResponse(
            success=True,
            message="Thermal camera profile deactivated successfully",
        )


    def get_manufacturers(self):
        rows = (
            self.db.query(ThermalCameraProfile.manufacturer)
            .filter(ThermalCameraProfile.is_active.is_(True))
            .distinct()
            .order_by(ThermalCameraProfile.manufacturer)
            .all()
        )
        return [row[0] for row in rows]

    def get_models(self, manufacturer: str):
        rows = (
            self.db.query(ThermalCameraProfile.model)
            .filter(
                ThermalCameraProfile.is_active.is_(True),
                ThermalCameraProfile.manufacturer == manufacturer,
            )
            .distinct()
            .order_by(ThermalCameraProfile.model)
            .all()
        )
        return [row[0] for row in rows]

    def validate_camera_metadata(
        self,
        data: CameraMetadataValidationRequest,
    ) -> CameraMetadataValidationResponse:
        messages: list[str] = []
        is_valid = True
        status_label = "VALID"
        matched_profile: ThermalCameraProfile | None = None
        is_default_applied = False

        # 1. Selected camera profile validation (explicit selection by user)
        if data.selected_camera_id is not None:
            sel_profile = ThermalCameraProfileRepository.get_by_id(self.db, data.selected_camera_id)
            if not sel_profile:
                return CameraMetadataValidationResponse(
                    is_valid=False,
                    status="REJECTED",
                    validation_messages=[f"Selected camera profile '{data.selected_camera_id}' does not exist."],
                    extracted_metadata=data.model_dump(exclude_none=True),
                    effective_emissivity=data.embedded_emissivity,
                    is_default_camera_applied=False,
                )
            if not sel_profile.is_active:
                return CameraMetadataValidationResponse(
                    is_valid=False,
                    status="REJECTED",
                    validation_messages=[f"Selected camera profile '{sel_profile.manufacturer} {sel_profile.model}' is inactive."],
                    matched_profile=ThermalCameraProfileResponse.model_validate(sel_profile, from_attributes=True),
                    extracted_metadata=data.model_dump(exclude_none=True),
                    effective_emissivity=data.embedded_emissivity or sel_profile.default_emissivity,
                    is_default_camera_applied=False,
                )
            if not sel_profile.is_approved:
                return CameraMetadataValidationResponse(
                    is_valid=False,
                    status="REJECTED",
                    validation_messages=[f"Selected camera profile '{sel_profile.manufacturer} {sel_profile.model}' is not an approved camera profile."],
                    matched_profile=ThermalCameraProfileResponse.model_validate(sel_profile, from_attributes=True),
                    extracted_metadata=data.model_dump(exclude_none=True),
                    effective_emissivity=data.embedded_emissivity or sel_profile.default_emissivity,
                    is_default_camera_applied=False,
                )
            matched_profile = sel_profile

            # Check if image specifies a different camera model
            if data.camera_model and data.camera_model.strip().lower() != sel_profile.model.strip().lower():
                embedded_match = ThermalCameraProfileRepository.find_matching_approved_profile(
                    self.db, model=data.camera_model, manufacturer=data.camera_manufacturer
                )
                if embedded_match:
                    messages.append(
                        f"Embedded image camera metadata identifies '{data.camera_model}', which differs from selected camera '{sel_profile.model}'."
                    )
                    status_label = "FLAGGED"
                else:
                    messages.append(
                        f"Embedded image camera metadata identifies '{data.camera_model}', which is not an approved hardware profile."
                    )
                    status_label = "FLAGGED"

        # 2. Match from image metadata if camera model is provided and no selected profile was given
        elif data.camera_model:
            matched = ThermalCameraProfileRepository.find_matching_approved_profile(
                self.db,
                model=data.camera_model,
                manufacturer=data.camera_manufacturer,
                width=data.resolution_width,
                height=data.resolution_height,
            )
            if matched:
                matched_profile = matched
            else:
                # If exact resolution didn't match, check if this camera model exists as an approved profile
                # with a different configured resolution (resolution mismatch scenario)
                model_match = ThermalCameraProfileRepository.find_matching_approved_profile(
                    self.db,
                    model=data.camera_model,
                    manufacturer=data.camera_manufacturer,
                    width=None,
                    height=None,
                )
                if model_match:
                    matched_profile = model_match
                else:
                    # Check if it exists in DB but is unapproved or inactive
                    all_matching = ThermalCameraProfileRepository.list_profiles(
                        self.db, model=data.camera_model, is_active=None, is_approved=None
                    )
                    if all_matching:
                        prof = all_matching[0]
                        if not prof.is_approved:
                            is_valid = False
                            status_label = "REJECTED"
                            messages.append(f"Camera model '{prof.manufacturer} {prof.model}' exists but is not an approved profile.")
                            matched_profile = prof
                        elif not prof.is_active:
                            is_valid = False
                            status_label = "REJECTED"
                            messages.append(f"Camera model '{prof.manufacturer} {prof.model}' exists but is inactive.")
                            matched_profile = prof
                    else:
                        is_valid = True
                        status_label = "FLAGGED"
                        messages.append(
                            f"Camera model '{data.camera_model}' is not recognized as an approved camera hardware profile and has been flagged."
                        )

        # 3. Fallback to global default camera when no profile selected and no model identifiable
        else:
            default_profile = ThermalCameraProfileRepository.get_default_profile(self.db)
            if default_profile and default_profile.is_active and default_profile.is_approved:
                matched_profile = default_profile
                is_default_applied = True
                messages.append(
                    f"No camera profile identified in image metadata; applied global default camera '{default_profile.manufacturer} {default_profile.model}'."
                )
            else:
                messages.append(
                    "Image does not contain identifiable camera metadata, and no approved global default camera is configured."
                )
                status_label = "FLAGGED"

        # 4. Resolution validation
        if matched_profile and data.resolution_width and data.resolution_height:
            if (
                data.resolution_width != matched_profile.resolution_width
                or data.resolution_height != matched_profile.resolution_height
            ):
                messages.append(
                    f"Image resolution ({data.resolution_width}x{data.resolution_height}) differs from configured profile resolution ({matched_profile.resolution_width}x{matched_profile.resolution_height})."
                )
                if status_label != "REJECTED":
                    status_label = "FLAGGED"

        # Check SRS recommended minimum resolution (320x240)
        if data.resolution_width and data.resolution_height:
            if data.resolution_width < 320 or data.resolution_height < 240:
                messages.append(
                    f"Image resolution {data.resolution_width}x{data.resolution_height} is below recommended minimum specification (320x240)."
                )
                if status_label != "REJECTED":
                    status_label = "FLAGGED"

        # 5. Emissivity and Radiometric metadata preservation (IMG-02)
        # Never overwrite actual embedded emissivity metadata with profile default
        if data.embedded_emissivity is not None:
            effective_emissivity = data.embedded_emissivity
        elif matched_profile is not None:
            effective_emissivity = matched_profile.default_emissivity
            messages.append(
                f"No embedded emissivity found; utilizing configured profile default emissivity ({matched_profile.default_emissivity})."
            )
        else:
            effective_emissivity = None

        extracted = data.model_dump(exclude_none=True)

        return CameraMetadataValidationResponse(
            is_valid=is_valid,
            status=status_label,
            matched_profile=(
                ThermalCameraProfileResponse.model_validate(matched_profile, from_attributes=True)
                if matched_profile else None
            ),
            validation_messages=messages,
            extracted_metadata=extracted,
            effective_emissivity=effective_emissivity,
            is_default_camera_applied=is_default_applied,
        )

    def extract_image_metadata(
        self,
        file_bytes: bytes,
        filename: str,
        selected_camera_id: UUID | None = None,
    ) -> CameraMetadataValidationResponse:
        """
        Parses JPEG / PNG image binary structures to extract resolution,
        camera make and model from EXIF / TIFF markers, and validates against
        configured camera profiles.
        """
        camera_model: str | None = None
        camera_mfg: str | None = None
        width: int | None = None
        height: int | None = None

        if len(file_bytes) >= 8 and file_bytes[:8] == b'\x89PNG\r\n\x1a\n':
            # PNG IHDR chunk starts at byte 16
            if len(file_bytes) >= 24:
                import struct
                width, height = struct.unpack(">II", file_bytes[16:24])
        elif len(file_bytes) >= 2 and file_bytes[:2] == b'\xff\xd8':
            # JPEG parsing
            import struct
            idx = 2
            length = len(file_bytes)
            while idx < length - 4:
                if file_bytes[idx] != 0xFF:
                    idx += 1
                    continue
                marker = file_bytes[idx + 1]
                idx += 2
                if marker in (0xD8, 0xD9, 0x00):
                    continue
                if idx + 2 > length:
                    break
                seg_len = struct.unpack(">H", file_bytes[idx:idx + 2])[0]
                if seg_len < 2:
                    break
                seg_data = file_bytes[idx + 2 : idx + seg_len]

                # SOF0 (0xC0) or SOF2 (0xC2) for dimensions
                if marker in (0xC0, 0xC1, 0xC2) and len(seg_data) >= 5:
                    h, w = struct.unpack(">HH", seg_data[1:5])
                    if not width:
                        width, height = w, h

                # APP1 (0xE1) EXIF
                if marker == 0xE1 and seg_data.startswith(b"Exif\x00\x00"):
                    tiff_data = seg_data[6:]
                    if len(tiff_data) >= 8:
                        endian = tiff_data[:2]
                        fmt = "<" if endian == b"II" else ">"
                        try:
                            offset = struct.unpack(f"{fmt}I", tiff_data[4:8])[0]
                            if offset + 2 <= len(tiff_data):
                                num_entries = struct.unpack(f"{fmt}H", tiff_data[offset:offset+2])[0]
                                curr = offset + 2
                                for _ in range(num_entries):
                                    if curr + 12 > len(tiff_data):
                                        break
                                    tag, tag_type, count, val_or_off = struct.unpack(
                                        f"{fmt}HHI4s", tiff_data[curr:curr+12]
                                    )
                                    curr += 12
                                    if tag in (0x010F, 0x0110):  # 0x10F: Make, 0x110: Model
                                        if count > 4:
                                            val_offset = struct.unpack(f"{fmt}I", val_or_off)[0]
                                            val_bytes = tiff_data[val_offset:val_offset+count]
                                        else:
                                            val_bytes = val_or_off[:count]
                                        str_val = val_bytes.decode("ascii", errors="ignore").strip("\x00 ").strip()
                                        if tag == 0x010F and not camera_mfg:
                                            camera_mfg = str_val
                                        elif tag == 0x0110 and not camera_model:
                                            camera_model = str_val
                        except Exception:
                            pass

                idx += seg_len

        req = CameraMetadataValidationRequest(
            camera_model=camera_model,
            camera_manufacturer=camera_mfg,
            resolution_width=width,
            resolution_height=height,
            selected_camera_id=selected_camera_id,
        )
        return self.validate_thermal_image(req)

    def validate_thermal_image(
        self,
        data: CameraMetadataValidationRequest,
    ) -> CameraMetadataValidationResponse:
        """
        Two-Mode Thermal Camera Image Metadata Validation:
        - Scenario A: Site Engineer selects a configured camera profile (selected_camera_id is provided).
          Validates exclusively against the selected profile.
        - Scenario B: Site Engineer selects External Source (selected_camera_id is None).
          Searches and matches against eligible configured active & approved camera profiles.
        """
        messages: list[str] = []
        is_valid = True
        status_label = "VALID"
        matched_profile: ThermalCameraProfile | None = None
        is_default_applied = False
        effective_emissivity: float | None = None

        extracted = data.model_dump(exclude_none=True)

        # ======================================================================
        # SCENARIO A: Configured Camera Profile Selected
        # ======================================================================
        if data.selected_camera_id is not None:
            sel_profile = ThermalCameraProfileRepository.get_by_id(self.db, data.selected_camera_id)
            if not sel_profile:
                return CameraMetadataValidationResponse(
                    is_valid=False,
                    status="REJECTED",
                    validation_messages=[f"Selected camera profile '{data.selected_camera_id}' does not exist."],
                    extracted_metadata=extracted,
                    effective_emissivity=data.embedded_emissivity,
                    is_default_camera_applied=False,
                )
            if not sel_profile.is_active:
                return CameraMetadataValidationResponse(
                    is_valid=False,
                    status="REJECTED",
                    validation_messages=[f"Selected camera profile '{sel_profile.manufacturer} {sel_profile.model}' is inactive."],
                    matched_profile=ThermalCameraProfileResponse.model_validate(sel_profile, from_attributes=True),
                    extracted_metadata=extracted,
                    effective_emissivity=data.embedded_emissivity or sel_profile.default_emissivity,
                    is_default_camera_applied=False,
                )
            if not sel_profile.is_approved:
                return CameraMetadataValidationResponse(
                    is_valid=False,
                    status="REJECTED",
                    validation_messages=[f"Selected camera profile '{sel_profile.manufacturer} {sel_profile.model}' is not an approved camera profile."],
                    matched_profile=ThermalCameraProfileResponse.model_validate(sel_profile, from_attributes=True),
                    extracted_metadata=extracted,
                    effective_emissivity=data.embedded_emissivity or sel_profile.default_emissivity,
                    is_default_camera_applied=False,
                )

            # Selected profile exists, is active, and is approved
            matched_profile = sel_profile
            is_default_applied = False

            # Check for missing metadata
            if not data.camera_model:
                messages.append(
                    f"Image is missing camera model metadata; cannot verify against selected camera '{sel_profile.model}'."
                )
                status_label = "FLAGGED"

            if not data.camera_manufacturer:
                messages.append("Image is missing camera manufacturer metadata.")
                status_label = "FLAGGED"

            if not data.resolution_width or not data.resolution_height:
                messages.append("Image resolution could not be extracted from image file.")
                status_label = "FLAGGED"

            # Check model mismatch
            if data.camera_model:
                clean_img_model = data.camera_model.strip().lower()
                clean_sel_model = sel_profile.model.strip().lower()
                if clean_img_model != clean_sel_model:
                    messages.append(
                        f"Embedded image camera model '{data.camera_model}' differs from selected camera profile '{sel_profile.model}'."
                    )
                    status_label = "FLAGGED"

            # Check manufacturer conflict
            if data.camera_manufacturer:
                clean_img_mfg = data.camera_manufacturer.strip().lower()
                clean_sel_mfg = sel_profile.manufacturer.strip().lower()
                if clean_img_mfg != clean_sel_mfg and clean_img_mfg not in clean_sel_mfg and clean_sel_mfg not in clean_img_mfg:
                    messages.append(
                        f"Embedded image camera manufacturer '{data.camera_manufacturer}' conflicts with selected camera profile '{sel_profile.manufacturer}'."
                    )
                    status_label = "FLAGGED"

            # Check resolution mismatch
            if data.resolution_width and data.resolution_height:
                if (
                    data.resolution_width != sel_profile.resolution_width
                    or data.resolution_height != sel_profile.resolution_height
                ):
                    messages.append(
                        f"Image resolution ({data.resolution_width}x{data.resolution_height}) differs from configured profile resolution ({sel_profile.resolution_width}x{sel_profile.resolution_height})."
                    )
                    status_label = "FLAGGED"

            # Emissivity handling for Scenario A
            if data.embedded_emissivity is not None:
                effective_emissivity = data.embedded_emissivity
            else:
                effective_emissivity = sel_profile.default_emissivity
                messages.append(
                    f"No embedded emissivity found; utilizing configured profile default emissivity ({sel_profile.default_emissivity})."
                )

        # ======================================================================
        # SCENARIO B: External Source (selected_camera_id is None)
        # ======================================================================
        else:
            is_default_applied = False

            if not data.camera_model:
                messages.append(
                    "Image does not contain identifiable camera model metadata; cannot match against configured profiles."
                )
                status_label = "FLAGGED"
                matched_profile = None
                effective_emissivity = data.embedded_emissivity
            else:
                clean_model = data.camera_model.strip().lower()
                clean_mfg = data.camera_manufacturer.strip().lower() if data.camera_manufacturer else None

                # 1. Check if model exists in DB but is inactive or unapproved (confidently identifiable)
                all_matching = ThermalCameraProfileRepository.list_profiles(
                    self.db, model=data.camera_model, is_active=None, is_approved=None
                )
                if clean_mfg:
                    all_matching = [
                        p for p in all_matching
                        if clean_mfg == p.manufacturer.strip().lower()
                        or clean_mfg in p.manufacturer.strip().lower()
                        or p.manufacturer.strip().lower() in clean_mfg
                    ]

                active_approved_existing = [p for p in all_matching if p.is_active and p.is_approved]

                if all_matching and not active_approved_existing:
                    prof = all_matching[0]
                    if not prof.is_approved:
                        return CameraMetadataValidationResponse(
                            is_valid=False,
                            status="REJECTED",
                            validation_messages=[
                                f"Camera model '{prof.manufacturer} {prof.model}' exists but is not an approved camera profile."
                            ],
                            matched_profile=ThermalCameraProfileResponse.model_validate(prof, from_attributes=True),
                            extracted_metadata=extracted,
                            effective_emissivity=data.embedded_emissivity or prof.default_emissivity,
                            is_default_camera_applied=False,
                        )
                    elif not prof.is_active:
                        return CameraMetadataValidationResponse(
                            is_valid=False,
                            status="REJECTED",
                            validation_messages=[
                                f"Camera model '{prof.manufacturer} {prof.model}' exists but is inactive."
                            ],
                            matched_profile=ThermalCameraProfileResponse.model_validate(prof, from_attributes=True),
                            extracted_metadata=extracted,
                            effective_emissivity=data.embedded_emissivity or prof.default_emissivity,
                            is_default_camera_applied=False,
                        )

                # 2. Search all eligible active and approved camera profiles
                exact_res_matches = ThermalCameraProfileRepository.find_all_matching_approved_profiles(
                    self.db,
                    model=data.camera_model,
                    manufacturer=data.camera_manufacturer,
                    width=data.resolution_width,
                    height=data.resolution_height,
                )

                if len(exact_res_matches) == 1:
                    matched_profile = exact_res_matches[0]
                    status_label = "VALID"
                elif len(exact_res_matches) > 1:
                    status_label = "FLAGGED"
                    matched_profile = None
                    messages.append(
                        "Multiple equally plausible camera profiles match the image metadata; flagged for manual review."
                    )
                else:
                    # Exact resolution did not match; check if model (+ manufacturer) matches with different resolution
                    model_matches = ThermalCameraProfileRepository.find_all_matching_approved_profiles(
                        self.db,
                        model=data.camera_model,
                        manufacturer=data.camera_manufacturer,
                        width=None,
                        height=None,
                    )

                    if len(model_matches) == 1:
                        matched_profile = model_matches[0]
                        status_label = "FLAGGED"
                        if data.resolution_width and data.resolution_height:
                            messages.append(
                                f"Image resolution ({data.resolution_width}x{data.resolution_height}) differs from configured profile resolution ({matched_profile.resolution_width}x{matched_profile.resolution_height})."
                            )
                        else:
                            messages.append(
                                "Image resolution could not be extracted; cannot verify resolution against matched profile."
                            )
                    elif len(model_matches) > 1:
                        status_label = "FLAGGED"
                        matched_profile = None
                        messages.append(
                            "Multiple camera profiles match the model with different resolutions; flagged for manual review."
                        )
                    else:
                        status_label = "FLAGGED"
                        matched_profile = None
                        if data.camera_manufacturer:
                            messages.append(
                                f"Camera model '{data.camera_model}' does not match any configured approved profile for manufacturer '{data.camera_manufacturer}'."
                            )
                        else:
                            messages.append(
                                f"Camera model '{data.camera_model}' does not match any configured approved camera profile."
                            )

                # Emissivity handling for Scenario B
                if data.embedded_emissivity is not None:
                    effective_emissivity = data.embedded_emissivity
                elif matched_profile is not None:
                    effective_emissivity = matched_profile.default_emissivity
                    messages.append(
                        f"No embedded emissivity found; utilizing matched profile default emissivity ({matched_profile.default_emissivity})."
                    )
                else:
                    effective_emissivity = None

        # ======================================================================
        # Common Checks: SRS Recommended Minimum Resolution (320x240)
        # ======================================================================
        if data.resolution_width and data.resolution_height:
            if data.resolution_width < 320 or data.resolution_height < 240:
                messages.append(
                    f"Image resolution {data.resolution_width}x{data.resolution_height} is below recommended minimum specification (320x240)."
                )
                if status_label != "REJECTED":
                    status_label = "FLAGGED"

        if status_label == "REJECTED":
            is_valid = False
        else: 
            is_valid = True

        return CameraMetadataValidationResponse(
            is_valid=is_valid,
            status=status_label,
            matched_profile=(
                ThermalCameraProfileResponse.model_validate(matched_profile, from_attributes=True)
                if matched_profile else None
            ),
            validation_messages=messages,
            extracted_metadata=extracted,
            effective_emissivity=effective_emissivity,
            is_default_camera_applied=is_default_applied,
        )


# =========================================================
# CONFIG MASTER SERVICE
# =========================================================

class ConfigMasterService:
    """
    Centralized configuration registry service.
    Provides listing of all registered configuration mechanisms
    with optional active-status filtering and display-order sorting.
    """

    COMMON_CONFIG_KEYS = {
        "equipment_category",
        "asset_condition",
        "priority",
        "service_model",
        "inspection_frequency",
        "contract_status",
        "application_type",
        "classification_scheme",
        "severity",
        "measurement_type",
    }

    SPECIAL_CONFIG_KEYS = {
        "manufacturer",
        "manufacturer_model",
    }

    SUPPORTED_CONFIG_KEYS = COMMON_CONFIG_KEYS | SPECIAL_CONFIG_KEYS

    def __init__(self, db: Session):
        self.db = db

    def get_all(
        self,
        is_active: bool | None = None,
    ) -> list[ConfigMasterResponse]:
        query = self.db.query(ConfigMaster)
        if is_active is not None:
            query = query.filter(ConfigMaster.is_active.is_(is_active))

        records = query.order_by(
            ConfigMaster.display_order.asc(),
            ConfigMaster.item_name.asc(),
        ).all()

        return [
            ConfigMasterResponse.model_validate(record, from_attributes=True)
            for record in records
        ]

    def get_by_key(self, item_key: str) -> ConfigMasterResponse | None:
        record = (
            self.db.query(ConfigMaster)
            .filter(ConfigMaster.item_key == item_key)
            .first()
        )
        if not record:
            return None
        return ConfigMasterResponse.model_validate(record, from_attributes=True)

    def get_values(
        self,
        item_key: str,
        site_id: UUID | None = None,
        manufacturer_id: UUID | None = None,
        is_active: bool | None = True,
        search: str | None = None,
        current_user: User | None = None,
    ) -> ConfigValuesResponse:
        # 1. Fetch registry definition
        config_def = (
            self.db.query(ConfigMaster)
            .filter(ConfigMaster.item_key == item_key)
            .first()
        )
        if not config_def:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Configuration item '{item_key}' not found",
            )

        if not config_def.is_active:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Configuration item '{item_key}' is inactive",
            )

        if item_key not in self.SUPPORTED_CONFIG_KEYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Configuration item '{item_key}' is not supported for value retrieval",
            )

        items: list[ConfigValueItem] = []

        # 2. Explicit, safe model mapping (never using raw table_name from database)
        if item_key in self.COMMON_CONFIG_KEYS:
            query = self.db.query(DropdownOption).filter(DropdownOption.dropdown_key == item_key)

            if is_active is not None:
                query = query.filter(DropdownOption.is_active.is_(is_active))

            if search and search.strip():
                pattern = f"%{search.strip()}%"
                query = query.filter(
                    or_(
                        DropdownOption.value.ilike(pattern),
                        DropdownOption.description.ilike(pattern),
                    )
                )

            records = query.order_by(
                DropdownOption.sort_order.asc(),
                DropdownOption.value.asc(),
                DropdownOption.id.asc(),
            ).all()

            for r in records:
                extra = None
                if item_key == "application_type" and (r.ai_service_key or r.allowed_image_types):
                    extra = {}
                    if r.ai_service_key is not None:
                        extra["ai_service_key"] = r.ai_service_key
                    if r.allowed_image_types is not None:
                        extra["allowed_image_types"] = r.allowed_image_types

                items.append(
                    ConfigValueItem(
                        id=r.id,
                        key=r.value,
                        label=r.value,
                        description=r.description,
                        sort_order=r.sort_order,
                        is_active=r.is_active,
                        extra=extra,
                    )
                )

        elif item_key == "manufacturer":
            if site_id is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="site_id is required for manufacturer configuration",
                )

            site = (
                self.db.query(Site)
                .filter(
                    Site.id == site_id,
                    Site.is_deleted.is_(False),
                )
                .first()
            )
            if site is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Site not found",
                )

            if current_user is None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Authentication required",
                )

            assert_client_visible(self.db, current_user, site.client_id)

            query = self.db.query(SiteManufacturer).filter(SiteManufacturer.site_id == site_id)

            if is_active is not None:
                query = query.filter(SiteManufacturer.is_active.is_(is_active))

            if search and search.strip():
                pattern = f"%{search.strip()}%"
                query = query.filter(SiteManufacturer.name.ilike(pattern))

            records = query.order_by(
                SiteManufacturer.name.asc(),
                SiteManufacturer.id.asc(),
            ).all()

            for r in records:
                items.append(
                    ConfigValueItem(
                        id=r.id,
                        key=r.name,
                        label=r.name,
                        description=None,
                        sort_order=None,
                        is_active=r.is_active,
                        extra={"site_id": str(r.site_id)},
                    )
                )

        elif item_key == "manufacturer_model":
            if manufacturer_id is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="manufacturer_id is required for manufacturer_model configuration",
                )

            mfg = (
                self.db.query(SiteManufacturer)
                .filter(SiteManufacturer.id == manufacturer_id)
                .first()
            )
            if mfg is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Manufacturer not found",
                )

            site = (
                self.db.query(Site)
                .filter(
                    Site.id == mfg.site_id,
                    Site.is_deleted.is_(False),
                )
                .first()
            )
            if site is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Site not found",
                )

            if current_user is None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Authentication required",
                )

            assert_client_visible(self.db, current_user, site.client_id)

            query = self.db.query(ManufacturerModel).filter(ManufacturerModel.manufacturer_id == manufacturer_id)

            if is_active is not None:
                query = query.filter(ManufacturerModel.is_active.is_(is_active))

            if search and search.strip():
                pattern = f"%{search.strip()}%"
                query = query.filter(ManufacturerModel.name.ilike(pattern))

            records = query.order_by(
                ManufacturerModel.name.asc(),
                ManufacturerModel.id.asc(),
            ).all()

            for r in records:
                items.append(
                    ConfigValueItem(
                        id=r.id,
                        key=r.name,
                        label=r.name,
                        description=None,
                        sort_order=None,
                        is_active=r.is_active,
                        extra={"manufacturer_id": str(r.manufacturer_id)},
                    )
                )

        return ConfigValuesResponse(
            item_key=config_def.item_key,
            item_name=config_def.item_name,
            table_name=config_def.table_name,
            total=len(items),
            items=items,
        )
