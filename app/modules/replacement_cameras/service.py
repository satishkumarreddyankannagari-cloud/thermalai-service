from app.common.utils import utc_now
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.access import (
    assert_site_visible,
    has_permission,
    is_admin_family,
)
from app.core.exceptions import AppException
from app.modules.configuration.models import ThermalCameraProfile
from app.modules.replacement_cameras.models import ReplacementCameraRequest
from app.modules.notifications.service import NotificationService
from app.modules.replacement_cameras.repository import ReplacementCameraRequestRepository
from app.modules.tickets.models import Ticket
from app.modules.replacement_cameras.schemas import (
    CreateReplacementCameraRequest,
    RejectReplacementCameraRequest,
)
from app.modules.users.models import User


class ReplacementCameraService:
    def __init__(self, db: Session):
        self.db = db

    def _ticket_or_404(self, ticket_id: UUID) -> Ticket:
        ticket = self.db.scalar(
            select(Ticket).where(
                Ticket.id == ticket_id,
                Ticket.is_deleted.is_(False),
            )
        )
        if ticket is None:
            raise AppException("Ticket not found", status_code=404)
        return ticket

    def _assert_ticket_access(
        self,
        ticket: Ticket,
        current_user: User,
        *,
        allow_admin: bool = True,
    ) -> None:
        if ticket.assigned_site_engineer_id == current_user.id:
            return

        if allow_admin and is_admin_family(self.db, current_user):
            try:
                assert_site_visible(
                    self.db,
                    current_user,
                    ticket.client_id,
                    ticket.site_id,
                )
                return
            except AppException:
                pass

        # Return 404 rather than revealing whether another user's ticket exists.
        raise AppException("Ticket not found", status_code=404)


    
    def _notify_admins_replacement_request(
        self,
        ticket: Ticket,
        request: ReplacementCameraRequest,
        current_user: User,
    ) -> int:
        """Notify eligible Admin and Super Admin users about a pending
        replacement camera request.

        Notifications are created in the caller's transaction.
        """

        from sqlalchemy import func

        from app.modules.roles.models import Role

        # Normalize role names so that "Super Admin" becomes "SUPER_ADMIN".
        normalized_role_name = func.upper(
            func.replace(func.trim(Role.name), " ", "_")
        )

        # Find active Admin and Super Admin users.
        recipients = self.db.scalars(
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
                Role.is_deleted.is_(False),
                normalized_role_name.in_(("ADMIN", "SUPER_ADMIN")),
            )
            .distinct()
            .order_by(User.id)
        ).all()

        actor_name = current_user.email or "A Site Engineer"
        ticket_number = ticket.ticket_number or str(ticket.id)

        notification_count = 0

        for recipient in recipients:

            # Respect the recipient's site-level access.
            try:
                assert_site_visible(
                    self.db,
                    recipient,
                    ticket.client_id,
                    ticket.site_id,
                )
            except AppException:
                continue

            NotificationService.create_in_transaction(
                db=self.db,
                recipient_user_id=recipient.id,
                actor_user_id=current_user.id,
                ticket_id=ticket.id,
                notification_type="REPLACEMENT_CAMERA_REQUEST_SUBMITTED",
                title="Replacement camera approval required",
                message=(
                    f"{actor_name} submitted a replacement camera request "
                    f"for ticket {ticket_number}."
                ),
                metadata_json={
                    "replacement_request_id": str(request.id),
                    "ticket_id": str(ticket.id),
                    "ticket_number": ticket_number,
                    "request_type": request.request_type,
                    "manufacturer": request.manufacturer,
                    "model": request.model,
                    "status": request.status,
                },
            )

            notification_count += 1

        return notification_count


    @staticmethod
    def _profile_values(profile: ThermalCameraProfile) -> dict:
        return {
            "manufacturer": profile.manufacturer,
            "model": profile.model,
            "resolution_width": profile.resolution_width,
            "resolution_height": profile.resolution_height,
            "default_emissivity": profile.default_emissivity,
            "accuracy": profile.accuracy,
            "supported_format": profile.supported_format,
        }

    def create_for_ticket(
        self,
        ticket_id: UUID,
        data: CreateReplacementCameraRequest,
        current_user: User,
    ) -> ReplacementCameraRequest:
        ticket = self._ticket_or_404(ticket_id)
        self._assert_ticket_access(ticket, current_user)

        if ticket.camera_profile_id is None:
            raise AppException(
                "A camera must be assigned to the ticket before requesting a replacement.",
                status_code=400,
            )

        pending = self.db.scalar(
            select(ReplacementCameraRequest.id).where(
                ReplacementCameraRequest.ticket_id == ticket.id,
                ReplacementCameraRequest.status == "PENDING_APPROVAL",
            )
        )
        if pending:
            raise AppException(
                "A replacement camera request is already awaiting Admin approval.",
                status_code=409,
            )

        if data.request_type == "EXISTING_PROFILE":
            profile = self.db.get(ThermalCameraProfile, data.replacement_profile_id)
            if profile is None or not profile.is_active or not profile.is_approved:
                raise AppException(
                    "The selected camera profile is not available as an approved replacement.",
                    status_code=400,
                )
            if profile.id == ticket.camera_profile_id:
                raise AppException(
                    "The replacement camera must be different from the currently assigned camera.",
                    status_code=400,
                )
            profile_values = self._profile_values(profile)
            replacement_profile_id = profile.id
        else:
            specs = data.replacement_camera
            # Pydantic validates this branch, but keep this guard for safe service use.
            if specs is None:
                raise AppException("New camera specifications are required.", status_code=422)
            profile_values = {
                "manufacturer": specs.manufacturer,
                "model": specs.model,
                "resolution_width": specs.resolution_width,
                "resolution_height": specs.resolution_height,
                "default_emissivity": specs.default_emissivity,
                "accuracy": specs.accuracy,
                "supported_format": ", ".join(specs.supported_formats) or None,
            }
            replacement_profile_id = None

        request = ReplacementCameraRequest(
            ticket_id=ticket.id,
            existing_camera_profile_id=ticket.camera_profile_id,
            replacement_profile_id=replacement_profile_id,
            request_type=data.request_type,
            **profile_values,
            replacement_reason=data.replacement_reason,
            status="PENDING_APPROVAL",
            submitted_by=current_user.id,
            submitted_at=utc_now(),
            updated_at=utc_now(),
        )
        self.db.add(request)
        self.db.flush()

        # Notify eligible Admin and Super Admin users.
        self._notify_admins_replacement_request(
            ticket=ticket,
            request=request,
            current_user=current_user,
        )

        self.db.flush()

        return request

    def list_for_ticket(
        self,
        ticket_id: UUID,
        current_user: User,
    ) -> list[ReplacementCameraRequest]:
        ticket = self._ticket_or_404(ticket_id)
        self._assert_ticket_access(ticket, current_user)
        return list(
            self.db.scalars(
                select(ReplacementCameraRequest)
                .where(ReplacementCameraRequest.ticket_id == ticket.id)
                .order_by(ReplacementCameraRequest.submitted_at.desc())
            ).all()
        )

    def _can_review_replacement(self, current_user: User) -> bool:
        return any(
            has_permission(self.db, current_user, name)
            for name in (
                "TICKETS_REPLACEMENT_CAMERA_ADMIN_LIST_VIEW",
                "TICKETS_REPLACEMENT_CAMERA_ADMIN_DETAILS_VIEW",
                "TICKETS_REPLACEMENT_CAMERA_APPROVE_PATCH",
                "TICKETS_REPLACEMENT_CAMERA_REJECT_PATCH",
            )
        )

    def _admin_ticket_access(self, ticket: Ticket, current_user: User) -> None:
        if not self._can_review_replacement(current_user):
            raise AppException("You do not have permission to review replacement requests.", status_code=403)
        assert_site_visible(self.db, current_user, ticket.client_id, ticket.site_id)

    def list_for_admin(
        self,
        current_user: User,
        status_filter: str | None = None,
    ) -> list[ReplacementCameraRequest]:
        if not self._can_review_replacement(current_user):
            raise AppException("You do not have permission to review replacement requests.", status_code=403)

        # Respect the same site-level data scope used by the rest of the app.
        visible: list[ReplacementCameraRequest] = []
        ticket_query = (
            select(ReplacementCameraRequest, Ticket)
            .join(Ticket, Ticket.id == ReplacementCameraRequest.ticket_id)
            .where(Ticket.is_deleted.is_(False))
        )
        if status_filter:
            ticket_query = ticket_query.where(
                ReplacementCameraRequest.status == status_filter
            )
        ticket_rows = self.db.execute(
            ticket_query.order_by(ReplacementCameraRequest.submitted_at.desc())
        ).all()
        for request, ticket in ticket_rows:
            if status_filter and request.status != status_filter:
                continue
            try:
                assert_site_visible(
                    self.db,
                    current_user,
                    ticket.client_id,
                    ticket.site_id,
                )
            except AppException:
                continue
            visible.append(request)
        return visible

    def get_for_admin(
        self,
        request_id: UUID,
        current_user: User,
        *,
        for_update: bool = False,
    ) -> ReplacementCameraRequest:
        request = ReplacementCameraRequestRepository.get_by_id(
            self.db, request_id, for_update=for_update
        )
        if request is None:
            raise AppException("Replacement camera request not found.", status_code=404)
        ticket = self._ticket_or_404(request.ticket_id)
        self._admin_ticket_access(ticket, current_user)
        return request

    def approve(
        self,
        request_id: UUID,
        current_user: User,
    ) -> ReplacementCameraRequest:
        request = self.get_for_admin(request_id, current_user, for_update=True)
        if request.status != "PENDING_APPROVAL":
            raise AppException("Only pending replacement requests can be approved.", status_code=409)

        ticket = self._ticket_or_404(request.ticket_id)
        self.db.refresh(ticket, with_for_update=True)
        if ticket.is_deleted:
            raise AppException("Ticket not found", status_code=404)
        if ticket.camera_profile_id != request.existing_camera_profile_id:
            raise AppException(
                "The ticket's assigned camera has changed since this request was submitted. Refresh the ticket before reviewing it.",
                status_code=409,
            )

        if request.request_type == "EXISTING_PROFILE":
            profile = self.db.get(ThermalCameraProfile, request.replacement_profile_id)
            if profile is None or not profile.is_active or not profile.is_approved:
                raise AppException(
                    "The selected replacement camera profile is no longer active and approved.",
                    status_code=409,
                )
        else:
            profile = self.db.scalar(
                select(ThermalCameraProfile).where(
                    ThermalCameraProfile.manufacturer == request.manufacturer,
                    ThermalCameraProfile.model == request.model,
                    ThermalCameraProfile.resolution_width == request.resolution_width,
                    ThermalCameraProfile.resolution_height == request.resolution_height,
                )
            )
            if profile is not None:
                if not profile.is_active or not profile.is_approved:
                    raise AppException(
                        "A matching camera profile already exists but is not active and approved. Review that profile before approving this request.",
                        status_code=409,
                    )
                same_emissivity = abs(
                    profile.default_emissivity - request.default_emissivity
                ) < 1e-6
                if (
                    not same_emissivity
                    or profile.accuracy != request.accuracy
                    or profile.supported_format != request.supported_format
                ):
                    raise AppException(
                        "A camera with the same manufacturer, model, and resolution already exists with different specifications. Update the existing profile before approving this request.",
                        status_code=409,
                    )
            else:
                profile = ThermalCameraProfile(
                    manufacturer=request.manufacturer,
                    model=request.model,
                    resolution_width=request.resolution_width,
                    resolution_height=request.resolution_height,
                    default_emissivity=request.default_emissivity,
                    accuracy=request.accuracy,
                    supported_format=request.supported_format,
                    description=f"Created from approved ticket replacement request {str(request.id)[:8]}",
                    is_active=True,
                    is_approved=True,
                    is_default=False,
                    created_at=utc_now(),
                    updated_at=utc_now(),
                )
                self.db.add(profile)
                self.db.flush()
            request.created_profile_id = profile.id

        ticket.camera_profile_id = profile.id
        request.status = "APPROVED"
        request.reviewed_by = current_user.id
        request.reviewed_at = utc_now()
        request.rejection_reason = None
        request.updated_at = utc_now()
        if ticket.assigned_site_engineer_id is not None:
            camera_name = f"{profile.manufacturer} - {profile.model}"
            NotificationService.create_in_transaction(
                db=self.db,
                recipient_user_id=ticket.assigned_site_engineer_id,
                actor_user_id=current_user.id,
                ticket_id=ticket.id,
                notification_type="REPLACEMENT_CAMERA_REQUEST_APPROVED",
                title="Replacement camera approved",
                message=f"{camera_name} is approved and assigned to {ticket.ticket_number}.",
                metadata_json={
                    "ticket_number": ticket.ticket_number,
                    "replacement_request_id": str(request.id),
                    "camera_profile_id": str(profile.id),
                },
            )
        self.db.flush()
        return request

    def reject(
        self,
        request_id: UUID,
        data: RejectReplacementCameraRequest,
        current_user: User,
    ) -> ReplacementCameraRequest:
        request = self.get_for_admin(request_id, current_user, for_update=True)
        if request.status != "PENDING_APPROVAL":
            raise AppException("Only pending replacement requests can be rejected.", status_code=409)

        request.status = "REJECTED"
        request.reviewed_by = current_user.id
        request.reviewed_at = utc_now()
        request.rejection_reason = data.rejection_reason
        request.updated_at = utc_now()
        self.db.flush()
        return request
