from copy import deepcopy
from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from app.common.utils import utc_now
from app.core.config import settings
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.configuration_versioning.models import ConfigVersionHistory
from app.modules.configuration_versioning.repository import ConfigVersionRepository
from app.modules.configuration_versioning.schemas import (
    ConfigVersionDiffField,
    ConfigVersionDiffResponse,
)
from app.modules.configuration_versioning.service import ConfigVersionService
from app.modules.inspections.severity_profile_rules import (
    ProfileAssignmentError,
    build_profile_rules,
)
from app.modules.severity_configuration.models import SeverityConfiguration
from app.modules.standards_profiles.models import StandardsProfileVersion
from app.modules.standards_profiles.repository import StandardsProfileRepository
from app.modules.standards_profiles.schemas import (
    StandardsProfileCreate,
    StandardsProfileFields,
    StandardsProfileGroup,
    StandardsProfilePage,
    StandardsProfileResponse,
    StandardsProfileSummary,
    StandardsProfileUpdate,
    StandardsVersionListItem,
)
from app.modules.users.models import User
from fastapi import HTTPException
from sqlalchemy.orm import Session

HISTORY_ENTITY = "STANDARDS_PROFILE_VERSION"


def standards_business_date(at: datetime) -> date:
    # utc_now() and persisted application timestamps are naive UTC.
    return (
        at.replace(tzinfo=UTC)
        .astimezone(ZoneInfo(settings.STANDARD_PROFILE_TIMEZONE))
        .date()
    )


def effective_version(
    db: Session,
    severity_profile_id: UUID,
    on_date: date,
    *,
    lock: bool = False,
) -> StandardsProfileVersion | None:
    return StandardsProfileRepository.get_effective_version(
        db,
        severity_profile_id,
        on_date,
        lock=lock,
    )


def standards_evidence(version: StandardsProfileVersion) -> dict:
    assert version.approved_at is not None
    return {
        "version_id": str(version.id),
        "version_number": version.version_number,
        "profile_name": version.name,
        "standard_identifier": version.standard_identifier,
        "standard_edition": version.standard_edition,
        "standard_locator": version.standard_locator,
        "effective_from": version.effective_from.isoformat(),
        "approved_by": str(version.approved_by),
        "approved_at": version.approved_at.isoformat(),
        "supersedes_id": str(version.supersedes_id) if version.supersedes_id else None,
    }


class StandardsProfileService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def _effective_from_versions(
        versions: list[StandardsProfileVersion],
        today: date,
    ) -> StandardsProfileVersion | None:
        return max(
            (
                version
                for version in versions
                if version.approved_at is not None
                and version.effective_from <= today
            ),
            key=lambda version: (version.effective_from, version.version_number),
            default=None,
        )

    def _approver_names(
        self,
        versions: list[StandardsProfileVersion],
    ) -> dict[UUID, str]:
        user_ids = {
            version.approved_by
            for version in versions
            if version.approved_by is not None
        }
        return StandardsProfileRepository.get_approver_names(self.db, user_ids)

    def get_detail(self, version_id: UUID) -> StandardsProfileResponse:
        version = self.get(version_id)
        names = self._approver_names([version])
        response = StandardsProfileResponse.model_validate(version)
        return response.model_copy(update={
            "approved_by_name": (
                names.get(version.approved_by)
                if version.approved_by is not None else None
            ),
        })

    def _version_items(
        self,
        versions: list[StandardsProfileVersion],
        today: date,
        approver_names: dict[UUID, str],
        discard_actor_names: dict[UUID, str] | None = None,
    ) -> list[StandardsVersionListItem]:
        effective = self._effective_from_versions(versions, today)
        items = []
        for version in versions:
            if version.discarded_at is not None:
                status = "DISCARDED"
            elif version.approved_at is None:
                status = "DRAFT"
            elif version.effective_from > today:
                status = "SCHEDULED"
            elif effective is not None and version.id == effective.id:
                status = "EFFECTIVE"
            else:
                status = "SUPERSEDED"

            summary = StandardsProfileSummary.model_validate(version).model_dump()
            summary["approved_by_name"] = (
                approver_names.get(version.approved_by)
                if version.approved_by is not None else None
            )
            if discard_actor_names is not None:
                summary["discarded_by_name"] = discard_actor_names.get(version.id)
            items.append(StandardsVersionListItem(**summary, status=status))
        return items

    def list_profiles(
        self,
        severity_profile_id: UUID | None,
        offset: int,
        limit: int,
    ) -> StandardsProfilePage:
        # Page linked profiles first, so a page never splits a profile's history.
        sources, total = StandardsProfileRepository.list_source_page(
            self.db,
            severity_profile_id,
            offset,
            limit,
        )
        if not sources:
            return StandardsProfilePage(items=[], total=total)

        by_source: dict[UUID, list[StandardsProfileVersion]] = {
            source_id: [] for source_id, _ in sources
        }
        versions = StandardsProfileRepository.list_visible_versions(
            self.db,
            list(by_source),
        )

        approver_names = self._approver_names(versions)

        for version in versions:
            by_source[version.severity_profile_id].append(version)

        today = standards_business_date(utc_now())
        result = []
        for source_id, source_name in sources:
            items = self._version_items(by_source[source_id], today, approver_names)
            result.append(StandardsProfileGroup(
                severity_profile_id=source_id,
                severity_profile_name=source_name,
                effective=next(
                    (item for item in items if item.status == "EFFECTIVE"), None,
                ),
                draft=next((item for item in items if item.status == "DRAFT"), None),
                scheduled=sorted(
                    (item for item in items if item.status == "SCHEDULED"),
                    key=lambda item: item.effective_from,
                ),
            ))
        return StandardsProfilePage(items=result, total=total)

    def list_versions(
        self,
        severity_profile_id: UUID,
    ) -> list[StandardsVersionListItem]:
        versions = StandardsProfileRepository.list_versions(
            self.db,
            severity_profile_id,
        )
        discard_actor_names = StandardsProfileRepository.get_discard_actor_names(
            self.db,
            HISTORY_ENTITY,
            [version.id for version in versions if version.discarded_at is not None],
        )

        return self._version_items(
            versions,
            standards_business_date(utc_now()),
            self._approver_names(versions),
            discard_actor_names,
        )

    def compare_versions(
        self,
        from_version_id: UUID,
        to_version_id: UUID,
    ) -> ConfigVersionDiffResponse:
        if from_version_id == to_version_id:
            raise HTTPException(422, "Select two different versions.")

        before = self.get(from_version_id)
        after = self.get(to_version_id)
        if before.severity_profile_id != after.severity_profile_id:
            raise HTTPException(422, "Select versions of the same Severity Profile.")

        old = {**self._content(self._fields(before), before.rules),
               "effective_from": before.effective_from.isoformat()}
        new = {**self._content(self._fields(after), after.rules),
               "effective_from": after.effective_from.isoformat()}
        changes = ConfigVersionService.calculate_changes(old, new)
        diff: list[ConfigVersionDiffField] = []

        for field in sorted(old.keys() | new.keys()):
            if field not in old:
                status = "ADDED"
            elif field not in new:
                status = "REMOVED"
            elif field in changes:
                status = "MODIFIED"
            else:
                status = "UNCHANGED"

            diff.append(ConfigVersionDiffField(
                field=field,
                old_value=old.get(field),
                new_value=new.get(field),
                status=status,
            ))

        return ConfigVersionDiffResponse(
            from_version=before.version_number,
            to_version=after.version_number,
            diff=diff,
        )

    def get(self, version_id: UUID) -> StandardsProfileVersion:
        version = StandardsProfileRepository.get_by_id(self.db, version_id)
        if version is None:
            raise HTTPException(404, "Standards profile version not found.")
        return version

    def history(self, version_id: UUID) -> list[ConfigVersionHistory]:
        self.get(version_id)
        return ConfigVersionRepository.get_history(
            self.db, HISTORY_ENTITY, version_id,
        )

    def _lock_source(
        self,
        severity_profile_id: UUID,
        *,
        require_eligible: bool = True,
    ) -> SeverityConfiguration:
        source = ConfigVersionRepository.lock_entity(
            self.db,
            SeverityConfiguration,
            severity_profile_id,
        )

        if source is None:
            raise HTTPException(422, "Select an active shared severity profile.")

        if require_eligible and (
            source.is_deleted
            or source.status != "ACTIVE"
            or source.client_id is not None
        ):
            raise HTTPException(422, "Select an active shared severity profile.")

        return source

    def _versions_for_update(
        self,
        severity_profile_id: UUID,
    ) -> list[StandardsProfileVersion]:
        return StandardsProfileRepository.list_versions(
            self.db,
            severity_profile_id,
            for_update=True,
        )

    @staticmethod
    def _open_draft(
        versions: list[StandardsProfileVersion],
    ) -> StandardsProfileVersion | None:
        return next(
            (
                version for version in versions
                if version.approved_at is None and version.discarded_at is None
            ),
            None,
        )

    @staticmethod
    def _next_version_number(versions: list[StandardsProfileVersion]) -> int:
        # _versions_for_update returns every allocated version, newest first.
        return versions[0].version_number + 1 if versions else 1

    def _capture_rules(self, source: SeverityConfiguration) -> dict:
        bands = StandardsProfileRepository.list_bands_for_update(
            self.db,
            source.id,
        )
        try:
            return build_profile_rules(source, bands)
        except ProfileAssignmentError as exc:
            raise HTTPException(422, str(exc)) from exc

    @staticmethod
    def _fields(data: StandardsProfileFields | StandardsProfileVersion) -> dict:
        return {key: getattr(data, key) for key in StandardsProfileFields.model_fields}

    @staticmethod
    def _content(fields: dict, rules: dict) -> dict:
        content = {
            key: value for key, value in fields.items() if key != "effective_from"
        }
        content.update({
            f"rules.{key}": value
            for key, value in rules.items()
            if key not in {
                "source_updated_at",
                "snapshot_format_version",
                "calculation_key",
                "bands",
            }
        })
        for band in rules["bands"]:
            content[f"bands.{band['priority']}"] = {
                key: value for key, value in band.items() if key != "id"
            }
        return content

    def _require_meaningful_change(
        self,
        predecessor: StandardsProfileVersion | None,
        fields: dict,
        rules: dict,
    ) -> None:
        if predecessor is None:
            return
        if self._content(fields, rules) == self._content(
            self._fields(predecessor), predecessor.rules,
        ):
            raise HTTPException(
                422, "Change the reference or rules. A new effective date alone "
                "does not create a successor version.",
            )

    def _record(
        self,
        version: StandardsProfileVersion,
        actor: User,
        operation: str,
        previous: dict | None = None,
    ) -> None:
        StandardsProfileRepository.save_version(self.db, version)
        snapshot = StandardsProfileResponse.model_validate(version).model_dump(
            mode="json"
        )
        ConfigVersionRepository.clear_current_versions(
            self.db, HISTORY_ENTITY, version.id
        )
        ConfigVersionRepository.add_history(
            self.db,
            ConfigVersionHistory(
                entity_type=HISTORY_ENTITY,
                entity_id=version.id,
                version_number=version.edit_number,
                is_current_version=True,
                operation=operation,
                snapshot=snapshot,
                changes=(
                    ConfigVersionService.calculate_changes(previous, snapshot)
                    if previous is not None else None
                ),
                changed_by_user_id=actor.id,
                changed_by_user_name=actor.email,
                changed_at=utc_now(),
            ),
        )
        self._record_application_audit(
            version,
            actor,
            operation,
            previous,
            snapshot,
        )

    def _record_application_audit(
        self,
        version: StandardsProfileVersion,
        actor: User,
        operation: str,
        previous: dict | None,
        snapshot: dict,
    ) -> None:
        if operation == "RESTORE":
            audit_operation = (
                OperationType.CREATE if previous is None else OperationType.UPDATE
            )
            action = f"Restored version {version.copied_from_id} into draft"
        else:
            audit_operation, action = {
                "CREATE": (OperationType.CREATE, "Created draft"),
                "UPDATE": (OperationType.UPDATE, "Updated draft"),
                "APPROVE": (OperationType.UPDATE, "Approved"),
                "DISCARD": (OperationType.DELETE, "Discarded draft"),
            }[operation]

        message = (
            f"{action}: Standards Profile '{version.name}' "
            f"V{version.version_number}"
        )
        if previous is not None and (
            self._content({}, previous["rules"])
            != self._content({}, snapshot["rules"])
        ):
            message += ". Severity rules changed."

        fields = (
            "name",
            "severity_profile_id",
            "version_number",
            "standard_identifier",
            "standard_edition",
            "standard_locator",
            "effective_from",
            "supersedes_id",
            "copied_from_id",
            "approved_by",
            "approved_at",
            "discarded_at",
        )
        before = (
            {field: previous[field] for field in fields}
            if previous is not None
            else None
        )
        after = {field: snapshot[field] for field in fields}

        ApplicationLogService(self.db).save_log(
            message=message,
            user_name=actor.email,
            operation=audit_operation,
            module="CONFIGURATION",
            entity_type=HISTORY_ENTITY,
            entity_id=version.id,
            previous_value=before,
            latest_value=after,
            changes=(
                ConfigVersionService.calculate_changes(before, after)
                if before is not None
                else None
            ),
        )

    def create(
        self, data: StandardsProfileCreate, actor: User,
    ) -> StandardsProfileVersion:
        source = self._lock_source(data.severity_profile_id)
        versions = self._versions_for_update(source.id)
        draft = self._open_draft(versions)
        if draft is not None:
            raise HTTPException(409, {
                "message": "An editable draft already exists for this profile.",
                "draft_id": str(draft.id),
            })

        latest = next(
            (version for version in versions if version.approved_at is not None),
            None,
        )

        fields = self._fields(data)
        rules = (
            self._capture_rules(source)
            if latest is None or data.refresh_rules
            else deepcopy(latest.rules)
        )
        self._require_meaningful_change(latest, fields, rules)

        version = StandardsProfileVersion(
            **fields,
            severity_profile_id=source.id,
            version_number=self._next_version_number(versions),
            supersedes_id=latest.id if latest else None,
            rules=rules,
        )
        self._record(version, actor, "CREATE")
        return version

    def _lock_draft(
        self,
        version_id: UUID,
        expected_edit_number: int,
        *,
        require_eligible_source: bool = True,
    ) -> tuple[
        SeverityConfiguration,
        StandardsProfileVersion,
        list[StandardsProfileVersion],
    ]:
        source_id = self.get(version_id).severity_profile_id
        source = self._lock_source(
            source_id,
            require_eligible=require_eligible_source,
        )
        versions = self._versions_for_update(source.id)
        version = next((row for row in versions if row.id == version_id), None)

        if version is None:
            raise HTTPException(404, "Standards profile version not found.")
        if version.discarded_at is not None:
            raise HTTPException(409, "This draft has already been discarded.")
        if version.approved_at is not None:
            raise HTTPException(409, "This version has already been approved.")
        if version.edit_number != expected_edit_number:
            raise HTTPException(409, "The draft changed. Reload it before continuing.")

        return source, version, versions

    def discard_draft(
        self,
        version_id: UUID,
        expected_edit_number: int,
        actor: User,
    ) -> None:
        _, version, _ = self._lock_draft(
            version_id,
            expected_edit_number,
            require_eligible_source=False,
        )

        previous = StandardsProfileResponse.model_validate(version).model_dump(
            mode="json",
        )
        now = utc_now()
        version.discarded_at = now
        version.updated_at = now
        version.edit_number += 1

        self._record(version, actor, "DISCARD", previous)

    def update(
        self, version_id: UUID, data: StandardsProfileUpdate, actor: User,
    ) -> StandardsProfileVersion:
        source, version, versions = self._lock_draft(
            version_id, data.expected_edit_number,
        )
        fields = self._fields(data)
        current_fields = self._fields(version)
        rules = self._capture_rules(source) if data.refresh_rules else version.rules

        if (
            current_fields == fields
            and self._content(current_fields, version.rules)
            == self._content(fields, rules)
        ):
            return version

        predecessor = next(
            (row for row in versions if row.approved_at is not None), None,
        )
        self._require_meaningful_change(predecessor, fields, rules)
        previous = StandardsProfileResponse.model_validate(version).model_dump(
            mode="json",
        )

        for field, value in fields.items():
            setattr(version, field, value)
        version.rules = rules
        version.edit_number += 1
        version.updated_at = utc_now()
        self._record(version, actor, "UPDATE", previous)
        return version

    def restore_to_draft(
        self,
        source_version_id: UUID,
        effective_from: date,
        actor: User,
        *,
        draft_id: UUID | None = None,
        expected_edit_number: int | None = None,
    ) -> StandardsProfileVersion:
        source_version = self.get(source_version_id)
        source = self._lock_source(source_version.severity_profile_id)
        versions = self._versions_for_update(source.id)
        original = next(row for row in versions if row.id == source_version_id)
        today = standards_business_date(utc_now())
        effective = self._effective_from_versions(versions, today)

        if (
            original.approved_at is None
            or original.effective_from > today
            or effective is None
            or original.id == effective.id
        ):
            raise HTTPException(422, "Only a superseded version can be restored.")

        latest = next(row for row in versions if row.approved_at is not None)
        existing_draft = self._open_draft(versions)
        fields = {**self._fields(original), "effective_from": effective_from}
        rules = deepcopy(original.rules)
        self._require_meaningful_change(latest, fields, rules)

        if draft_id is None:
            if existing_draft is not None:
                raise HTTPException(409, {
                    "message": "Confirm restore into the existing draft.",
                    "draft_id": str(existing_draft.id),
                })
            draft = StandardsProfileVersion(
                **fields,
                severity_profile_id=source.id,
                version_number=self._next_version_number(versions),
                supersedes_id=latest.id,
                copied_from_id=original.id,
                rules=rules,
            )
            self._record(draft, actor, "RESTORE")
            return draft

        if existing_draft is None or existing_draft.id != draft_id:
            raise HTTPException(409, "The draft changed. Reload before restoring.")
        if existing_draft.edit_number != expected_edit_number:
            raise HTTPException(409, "The draft changed. Reload before restoring.")

        current = self._fields(existing_draft)
        if (
            current == fields
            and self._content(current, existing_draft.rules)
            == self._content(fields, rules)
            and existing_draft.copied_from_id == original.id
        ):
            return existing_draft

        previous = StandardsProfileResponse.model_validate(existing_draft).model_dump(
            mode="json",
        )
        for field, value in fields.items():
            setattr(existing_draft, field, value)
        existing_draft.rules = rules
        existing_draft.copied_from_id = original.id
        existing_draft.edit_number += 1
        existing_draft.updated_at = utc_now()
        self._record(existing_draft, actor, "RESTORE", previous)
        return existing_draft

    def approve(
        self, version_id: UUID, expected_edit_number: int, actor: User,
    ) -> StandardsProfileVersion:
        _, version, versions = self._lock_draft(version_id, expected_edit_number)
        now = utc_now()
        if version.effective_from < standards_business_date(now):
            raise HTTPException(422, "The effective date must be today or later.")

        predecessor = next(
            (row for row in versions if row.approved_at is not None), None,
        )
        if (
            predecessor is not None
            and version.effective_from <= predecessor.effective_from
        ):
            raise HTTPException(
                422, "The effective date must be after the previous version's date.",
            )

        self._require_meaningful_change(
            predecessor, self._fields(version), version.rules,
        )

        previous = StandardsProfileResponse.model_validate(version).model_dump(
            mode="json",
        )
        version.approved_by = actor.id
        version.approved_at = now
        version.updated_at = now
        version.edit_number += 1
        self._record(version, actor, "APPROVE", previous)
        return version
