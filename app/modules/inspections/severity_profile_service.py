from copy import deepcopy
from datetime import datetime
from uuid import UUID

from app.common.utils import utc_now
from app.core.config import settings
from app.modules.assets.models import Asset
from app.modules.configuration.models import DropdownOption
from app.modules.inspections.models import (
    Inspection,
    ReleasedReportVersion,
)
from app.modules.inspections.schemas import (
    EligibleSeverityProfileResponse,
    SeverityProfileAssignmentSummary,
)
from app.modules.inspections.severity_profile_rules import (
    ProfileAssignmentError,
    apply_assignment,
    assert_assignment_context,
    bind_solar_profile_rules,
    build_snapshot,
)
from app.modules.inspections.thermal_severity_classifier import (
    CALCULATION_KEY,
    JOINT_CALCULATION_KEY,
    InvalidThermalSnapshot,
    validate_snapshot,
)
from app.modules.severity_configuration.models import (
    SeverityBand,
    SeverityConfiguration,
)
from app.modules.standards_profiles.service import (
    effective_version,
    standards_business_date,
    standards_evidence,
)
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session


class InspectionSeverityProfileService:
    def __init__(self, db: Session):
        self.db = db

    def _inspection(self, inspection_id: UUID, *, lock: bool) -> Inspection:
        statement = (
            select(Inspection)
            .where(
                Inspection.id == inspection_id,
                Inspection.is_deleted.is_(False),
            )
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update()

        inspection = self.db.scalar(statement)
        if inspection is None:
            raise HTTPException(404, "Inspection not found.")
        return inspection

    def _asset(self, inspection: Inspection, *, lock: bool) -> Asset:
        statement = (
            select(Asset)
            .where(
                Asset.id == inspection.asset_id,
                Asset.is_deleted.is_(False),
            )
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update()

        asset = self.db.scalar(statement)
        if asset is None:
            raise HTTPException(409, "Inspection asset is unavailable.")
        return asset

    def _is_joint_inspection(self, inspection: Inspection) -> bool:
        ai_service_key = self.db.scalar(
            select(DropdownOption.ai_service_key).where(
                DropdownOption.dropdown_key == "application_type",
                DropdownOption.is_active.is_(True),
                DropdownOption.ai_service_key.isnot(None),
                func.lower(DropdownOption.value)
                == (inspection.application_type or "").strip().lower(),
            ).limit(1)
        )
        return ai_service_key == "joints"

    def _contract(self, *, joint: bool) -> tuple[str, str, str]:
        measurement = (
            settings.SEVERITY_DELTA_MEASUREMENT_TYPE or ""
        ).strip().upper()
        comparison = (
            (
                settings.SEVERITY_JOINT_COMPARISON_METHOD
                if joint
                else settings.SEVERITY_PANEL_MAX_AVG_COMPARISON_METHOD
            )
            or ""
        ).strip().upper()
        calculation_key = (
            JOINT_CALCULATION_KEY if joint else CALCULATION_KEY
        )

        if not measurement or not comparison:
            raise HTTPException(
                503,
                "Severity profile eligibility is not configured.",
            )

        for key, value in (
            ("measurement_type", measurement),
            (f"comparison_method:{measurement}", comparison),
        ):
            exists = self.db.scalar(
                select(DropdownOption.id).where(
                    DropdownOption.dropdown_key == key,
                    func.upper(func.trim(DropdownOption.value)) == value,
                    DropdownOption.is_active.is_(True),
                ).limit(1)
            )
            if exists is None:
                raise HTTPException(
                    503,
                    "Configured severity measurement options are unavailable.",
                )

        return measurement, comparison, calculation_key

    def _has_history(self, inspection_id: UUID) -> bool:
        return self.db.scalar(
            select(ReleasedReportVersion.id)
            .where(ReleasedReportVersion.inspection_id == inspection_id)
            .limit(1)
        ) is not None

    def is_assignment_locked(self, inspection: Inspection) -> bool:
        """Return whether existing report history prevents profile changes."""
        return self._has_history(inspection.id)

    def _bands(self, profile_id: UUID, *, lock: bool):
        statement = (
            select(SeverityBand)
            .where(SeverityBand.configuration_id == profile_id)
            .order_by(SeverityBand.priority)
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update()
        return list(self.db.scalars(statement).all())

    def list_eligible(
        self,
        inspection_id: UUID,
    ) -> list[EligibleSeverityProfileResponse]:
        inspection = self._inspection(inspection_id, lock=False)
        asset = self._asset(inspection, lock=False)
        measurement, comparison, calculation_key = self._contract(
            joint=self._is_joint_inspection(inspection),
        )

        profiles = self.db.scalars(
            select(SeverityConfiguration)
            .where(
                SeverityConfiguration.client_id.is_(None),
                SeverityConfiguration.status == "ACTIVE",
                SeverityConfiguration.is_deleted.is_(False),
            )
            .order_by(
                SeverityConfiguration.name,
                SeverityConfiguration.id,
            )
        ).all()

        result = []
        assigned_at = utc_now()
        for profile in profiles:
            try:
                snapshot= self._snapshot_for_assignment(
                    profile,
                    asset,
                    measurement=measurement,
                    comparison=comparison,
                    calculation_key=calculation_key,
                    assigned_at=assigned_at,
                    lock=False,
                )
            except ProfileAssignmentError:
                continue

            result.append(EligibleSeverityProfileResponse(
                id=profile.id,
                name=profile.name,
                standards_approval=snapshot.get("standards_profile"),
            ))

        return result

    def assign(
        self,
        inspection_id: UUID,
        profile_id: UUID,
        actor_id: UUID,
    ) -> SeverityProfileAssignmentSummary:
        inspection = self._inspection(inspection_id, lock=True)
        asset = self._asset(inspection, lock=True)

        # A retry returns the original assignment, including its original
        # actor, timestamp, and snapshot. Source eligibility is not re-read.
        if inspection.severity_profile_id == profile_id:
            try:
                assert_assignment_context(inspection, asset)
            except ProfileAssignmentError as exc:
                raise HTTPException(409, str(exc)) from exc

            return SeverityProfileAssignmentSummary.model_validate(
                inspection,
                from_attributes=True,
            )

        if self.is_assignment_locked(inspection):
            raise HTTPException(
                409,
                "Profile assignment cannot change after report history exists.",
            )

        measurement, comparison, calculation_key = self._contract(
            joint=self._is_joint_inspection(inspection),
        )

        profile = self.db.scalar(
            select(SeverityConfiguration)
            .where(SeverityConfiguration.id == profile_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if profile is None:
            raise HTTPException(422, "The selected profile is not eligible.")

        assigned_at = utc_now()

        try:
            snapshot = self._snapshot_for_assignment(
                profile,
                asset,
                measurement=measurement,
                comparison=comparison,
                calculation_key=calculation_key,
                assigned_at=assigned_at,
                lock=True,
            )
        except ProfileAssignmentError as exc:
            raise HTTPException(
                422,
                "The selected profile is not eligible.",
            ) from exc

        apply_assignment(
            inspection,
            profile_id=profile.id,
            snapshot=snapshot,
            actor_id=actor_id,
            assigned_at=assigned_at,
        )
        self.db.flush()

        # get_db commits the complete assignment atomically.
        return SeverityProfileAssignmentSummary.model_validate(
            inspection,
            from_attributes=True,
        )

    def prepare_analysis(self, inspection_id: UUID) -> dict | None:
        """Validate preserved rules and persist first analysis start."""
        inspection = self._inspection(inspection_id, lock=True)

        snapshot = None
        if inspection.severity_profile_id is not None:
            snapshot = deepcopy(inspection.severity_profile_snapshot)

            try:
                validate_snapshot(
                    snapshot,
                    expected_profile_id=inspection.severity_profile_id,
                )

                asset = self._asset(inspection, lock=True)
                assert_assignment_context(inspection, asset)

            except (
                InvalidThermalSnapshot,
                ProfileAssignmentError,
            ) as exc:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "INVALID_THERMAL_PROFILE",
                        "message": (
                            "The saved severity profile cannot be used. "
                            "Resolve its assignment before analysis."
                        ),
                    },
                ) from exc

        elif inspection.severity_profile_snapshot is not None:
            raise HTTPException(
                status_code=409,
                detail="The saved assignment is inconsistent.",
            )

        if inspection.analysis_started_at is None:
            inspection.analysis_started_at = utc_now()

        self.db.commit()
        return snapshot

    def _snapshot_for_assignment(
        self,
        profile: SeverityConfiguration,
        asset: Asset,
        *,
        measurement: str,
        comparison: str,
        calculation_key: str,
        assigned_at: datetime,
        lock: bool,
    ) -> dict:
        if (
            profile.is_deleted
            or profile.status != "ACTIVE"
            or profile.client_id is not None
        ):
            raise ProfileAssignmentError("Profile is not available.")

        approved = effective_version(
            self.db,
            profile.id,
            standards_business_date(assigned_at),
            lock=lock,
        )
        if approved is None:
            return build_snapshot(
                profile,
                self._bands(profile.id, lock=lock),
                asset,
                measurement_type=measurement,
                comparison_method=comparison,
                calculation_key=calculation_key,
            )

        snapshot = bind_solar_profile_rules(
            approved.rules,
            asset,
            measurement_type=measurement,
            comparison_method=comparison,
            calculation_key=calculation_key,
        )
        snapshot["standards_profile"] = standards_evidence(approved)
        try:
            validate_snapshot(snapshot, expected_profile_id=profile.id)
        except InvalidThermalSnapshot as exc:
            raise ProfileAssignmentError(
                "The approved severity rules are invalid."
            ) from exc
        return snapshot
