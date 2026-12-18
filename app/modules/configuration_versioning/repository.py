from typing import Any
from uuid import UUID
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from app.modules.configuration_versioning.models import ConfigVersionHistory

class ConfigVersionRepository:
    @staticmethod
    def lock_entity(db: Session,model: type[Any],entity_id: UUID,) -> Any | None:
        """
        Lock the configuration row before reading its previous state
        and changing it. The caller must keep the transaction open until the
        configuration update and history insertion are complete.
        """
        statement = (
            select(model)
            .where(model.id == entity_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return db.scalar(statement)

    @staticmethod
    def get_latest_version_number(db: Session,entity_type: str,entity_id: UUID,) -> int | None:
        """Return the greatest version ever recorded for an entity."""
        statement = select(
            func.max(ConfigVersionHistory.version_number)
        ).where(
            ConfigVersionHistory.entity_type == entity_type,
            ConfigVersionHistory.entity_id == entity_id,
        )
        return db.scalar(statement)

    @staticmethod
    def get_version(db: Session,entity_type: str,
        entity_id: UUID,
        version_number: int,
        *,
        for_update: bool = False,
    ) -> ConfigVersionHistory | None:
        """Retrieve one specific historical version."""
        statement = select(ConfigVersionHistory).where(
            ConfigVersionHistory.entity_type == entity_type,
            ConfigVersionHistory.entity_id == entity_id,
            ConfigVersionHistory.version_number == version_number,
        )

        if for_update:
            statement = statement.with_for_update()

        return db.scalar(statement)

    @staticmethod
    def get_current_version(
        db: Session,
        entity_type: str,
        entity_id: UUID,
        *,
        for_update: bool = False,
    ) -> ConfigVersionHistory | None:
        """Retrieve the history row marked as the current revision."""
        statement = select(ConfigVersionHistory).where(
            ConfigVersionHistory.entity_type == entity_type,
            ConfigVersionHistory.entity_id == entity_id,
            ConfigVersionHistory.is_current_version.is_(True),
        )

        if for_update:
            statement = statement.with_for_update()

        return db.scalar(statement)

    @staticmethod
    def get_history(db: Session,entity_type: str,entity_id: UUID,) -> list[ConfigVersionHistory]:
        """Return a version timeline from newest to oldest."""
        statement = (
            select(ConfigVersionHistory)
            .where(
                ConfigVersionHistory.entity_type == entity_type,
                ConfigVersionHistory.entity_id == entity_id,
            )
            .order_by(ConfigVersionHistory.version_number.desc())
        )

        return list(db.scalars(statement).all())

    @staticmethod
    def clear_current_versions(db: Session,entity_type: str,entity_id: UUID,) -> None:
        statement = (
            update(ConfigVersionHistory)
            .where(
                ConfigVersionHistory.entity_type == entity_type,
                ConfigVersionHistory.entity_id == entity_id,
                ConfigVersionHistory.is_current_version.is_(True),
            )
            .values(is_current_version=False)
            .execution_options(synchronize_session=False)
        )

        db.execute(statement)

    @staticmethod
    def add_history(db: Session,history: ConfigVersionHistory,) -> ConfigVersionHistory:
        """Insert and flush a history record without committing."""
        db.add(history)
        db.flush()
        return history
