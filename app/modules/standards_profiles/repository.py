from datetime import date
from uuid import UUID

from app.modules.configuration_versioning.models import ConfigVersionHistory
from app.modules.severity_configuration.models import (
    SeverityBand,
    SeverityConfiguration,
)
from app.modules.standards_profiles.models import StandardsProfileVersion
from app.modules.users.models import User
from sqlalchemy import func, select
from sqlalchemy.orm import Session


class StandardsProfileRepository:
    """Database operations for standards profile versions."""

    @staticmethod
    def get_by_id(
        db: Session,
        version_id: UUID,
    ) -> StandardsProfileVersion | None:
        return db.get(StandardsProfileVersion, version_id)

    @staticmethod
    def get_effective_version(
        db: Session,
        severity_profile_id: UUID,
        on_date: date,
        *,
        lock: bool = False,
    ) -> StandardsProfileVersion | None:
        statement = (
            select(StandardsProfileVersion)
            .where(
                StandardsProfileVersion.severity_profile_id == severity_profile_id,
                StandardsProfileVersion.approved_at.is_not(None),
                StandardsProfileVersion.effective_from <= on_date,
            )
            .order_by(
                StandardsProfileVersion.effective_from.desc(),
                StandardsProfileVersion.version_number.desc(),
            )
            .limit(1)
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update()

        return db.scalar(statement)

    @staticmethod
    def list_source_page(
        db: Session,
        severity_profile_id: UUID | None,
        offset: int,
        limit: int,
    ) -> tuple[list[tuple[UUID, str]], int]:
        # Page severity profiles so a page boundary never splits a profile group.
        has_visible_version = (
            select(StandardsProfileVersion.id)
            .where(
                StandardsProfileVersion.severity_profile_id == SeverityConfiguration.id,
                StandardsProfileVersion.discarded_at.is_(None),
            )
            .exists()
        )

        statement = select(
            SeverityConfiguration.id,
            SeverityConfiguration.name,
        ).where(has_visible_version)

        if severity_profile_id is not None:
            statement = statement.where(SeverityConfiguration.id == severity_profile_id)

        total = db.scalar(
            select(func.count()).select_from(statement.subquery())
        ) or 0

        rows = db.execute(
            statement
            .order_by(SeverityConfiguration.name, SeverityConfiguration.id)
            .offset(offset)
            .limit(limit)
        ).all()

        return [(source_id, name) for source_id, name in rows], total

    @staticmethod
    def list_visible_versions(
        db: Session,
        severity_profile_ids: list[UUID],
    ) -> list[StandardsProfileVersion]:
        statement = (
            select(StandardsProfileVersion)
            .where(
                StandardsProfileVersion.severity_profile_id.in_(severity_profile_ids),
                StandardsProfileVersion.discarded_at.is_(None),
            )
            .order_by(StandardsProfileVersion.version_number.desc())
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def list_versions(
        db: Session,
        severity_profile_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[StandardsProfileVersion]:
        # History and version allocation both include discarded versions.
        statement = (
            select(StandardsProfileVersion)
            .where(StandardsProfileVersion.severity_profile_id == severity_profile_id)
            .order_by(StandardsProfileVersion.version_number.desc())
        )
        if for_update:
            statement = statement.execution_options(
                populate_existing=True
            ).with_for_update()

        return list(db.scalars(statement).all())

    @staticmethod
    def get_approver_names(
        db: Session,
        user_ids: set[UUID],
    ) -> dict[UUID, str]:
        if not user_ids:
            return {}

        users = db.scalars(
            select(User).where(User.id.in_(user_ids))
        ).all()

        return {user.id: user.name or user.email for user in users}

    @staticmethod
    def list_bands_for_update(
        db: Session,
        severity_profile_id: UUID,
    ) -> list[SeverityBand]:
        statement = (
            select(SeverityBand)
            .where(SeverityBand.configuration_id == severity_profile_id)
            .order_by(SeverityBand.priority)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        return list(db.scalars(statement).all())

    @staticmethod
    def save_version(db: Session, version: StandardsProfileVersion) -> None:
        db.add(version)
        db.flush()

    @staticmethod
    def get_discard_actor_names(
        db: Session,
        entity_type: str,
        version_ids: list[UUID],
    ) -> dict[UUID, str]:
        if not version_ids:
            return {}

        rows = db.execute(
            select(
                ConfigVersionHistory.entity_id,
                ConfigVersionHistory.changed_by_user_name,
                User.first_name,
                User.last_name,
            )
            .select_from(ConfigVersionHistory)
            .outerjoin(User, User.id == ConfigVersionHistory.changed_by_user_id)
            .where(
                ConfigVersionHistory.entity_type == entity_type,
                ConfigVersionHistory.entity_id.in_(version_ids),
                ConfigVersionHistory.operation == "DISCARD",
            )
        ).all()

        names: dict[UUID, str] = {}
        for version_id, recorded_actor, first_name, last_name in rows:
            display_name = f"{first_name or ''} {last_name or ''}".strip()
            actor = display_name or recorded_actor
            if actor:
                names[version_id] = actor

        return names
