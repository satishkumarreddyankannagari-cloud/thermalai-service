from app.common.utils import utc_now

from datetime import datetime
from uuid import UUID

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.modules.severity_configuration.models import SeverityConfiguration


class SeverityConfigurationRepository:
    """Database operations for severity configurations."""

    @staticmethod
    def get_by_id(
        db: Session,
        configuration_id: UUID,
    ) -> SeverityConfiguration | None:
        statement = (
            select(SeverityConfiguration)
            .options(
                selectinload(SeverityConfiguration.severity_bands)
            )
            .where(
                SeverityConfiguration.id == configuration_id,
                SeverityConfiguration.is_deleted.is_(False),
            )
        )
        return db.scalar(statement)

    @staticmethod
    def list_page(
        db: Session,
        *,
        search: str | None = None,
        classification_scheme: str | None = None,
        equipment_category: str | None = None,
        status: str | None = None,
        client_id: UUID | None = None,
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[SeverityConfiguration], int]:
        statement = (
            select(SeverityConfiguration)
            .options(
                selectinload(SeverityConfiguration.severity_bands)
            )
            .where(
                SeverityConfiguration.is_deleted.is_(False),
                SeverityConfiguration.status.in_(
                    ("ACTIVE", "INACTIVE")
                ),
            )
        )

        # Search across configuration fields.
        if search and search.strip():
            term = f"%{search.strip()}%"
            statement = statement.where(
                or_(
                    SeverityConfiguration.name.ilike(term),
                    SeverityConfiguration.classification_scheme.ilike(term),
                    SeverityConfiguration.edition.ilike(term),
                    SeverityConfiguration.equipment_category.ilike(term),
                    SeverityConfiguration.measurement_type.ilike(term),
                    SeverityConfiguration.comparison_method.ilike(term),
                    SeverityConfiguration.unit.ilike(term),
                )
            )

        if classification_scheme:
            statement = statement.where(
                SeverityConfiguration.classification_scheme
                == classification_scheme
            )

        if equipment_category:
            statement = statement.where(
                SeverityConfiguration.equipment_category
                == equipment_category
            )

        if status:
            statement = statement.where(
                SeverityConfiguration.status == status
            )

        if client_id is not None:
            statement = statement.where(
                SeverityConfiguration.client_id == client_id
            )

        count_statement = select(func.count()).select_from(
            statement.order_by(None).subquery()
        )
        total = db.scalar(count_statement) or 0

        statement = (
            statement
            .order_by(SeverityConfiguration.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        records = list(db.scalars(statement).all())

        return records, total

    @staticmethod
    def summary(
        db: Session,
        *,
        client_id: UUID | None = None,
    ) -> dict[str, int]:
        statement = (
            select(
                func.count(
                    SeverityConfiguration.id
                ).label("total"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                SeverityConfiguration.status
                                == "INACTIVE",
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("inactive"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                SeverityConfiguration.status
                                == "ACTIVE",
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("active"),
            )
            .where(
                SeverityConfiguration.is_deleted.is_(False),
                SeverityConfiguration.status.in_(
                    ("ACTIVE", "INACTIVE")
                ),
            )
        )

        if client_id is not None:
            statement = statement.where(
                SeverityConfiguration.client_id == client_id
            )

        total, inactive, active = db.execute(statement).one()

        return {
            "total_configurations": total or 0,
            "inactive_configurations": inactive or 0,
            "active_configurations": active or 0,
        }

    @staticmethod
    def create(
        db: Session,
        configuration: SeverityConfiguration,
    ) -> SeverityConfiguration:
        try:
            db.add(configuration)
            db.commit()
            db.refresh(configuration)

            saved = SeverityConfigurationRepository.get_by_id(
                db,
                configuration.id,
            )

            if saved is None:
                raise RuntimeError(
                    "Created configuration could not be retrieved."
                )

            return saved

        except Exception:
            db.rollback()
            raise

    @staticmethod
    def update(
        db: Session,
        configuration: SeverityConfiguration,
    ) -> SeverityConfiguration:
        try:
            db.commit()

            saved = SeverityConfigurationRepository.get_by_id(
                db,
                configuration.id,
            )

            if saved is None:
                raise RuntimeError(
                    "Updated configuration could not be retrieved."
                )

            return saved

        except Exception:
            db.rollback()
            raise

    @staticmethod
    def delete(
        db: Session,
        configuration: SeverityConfiguration,
    ) -> None:
        try:
            configuration.is_deleted = True
            configuration.updated_at = utc_now()
            db.commit()

        except Exception:
            db.rollback()
            raise
