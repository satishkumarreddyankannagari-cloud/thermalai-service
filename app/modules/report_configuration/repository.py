
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.report_configuration.models import ReportTemplate


class ReportTemplateRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, template: ReportTemplate) -> ReportTemplate:
        self.db.add(template)
        self.db.flush()
        return template

    def get_by_id(self, template_id: UUID) -> ReportTemplate | None:
        return self.db.scalar(
            select(ReportTemplate).where(
                ReportTemplate.id == template_id,
                ReportTemplate.is_deleted.is_(False),
            )
        )

    def list_templates(
        self,
        customer_id: UUID | None = None,
        include_global: bool = True,
        active_only: bool = False,
        all_templates: bool = False,   # True = show all (used by admin config page)
    ) -> list[ReportTemplate]:
        query = select(ReportTemplate).where(
            ReportTemplate.is_deleted.is_(False)
        )

        if not all_templates:
            if customer_id is not None:
                if include_global:
                    query = query.where(
                        (ReportTemplate.customer_id == customer_id)
                        | (ReportTemplate.customer_id.is_(None))
                    )
                else:
                    query = query.where(
                        ReportTemplate.customer_id == customer_id
                    )
            else:
                # No customer_id and not all_templates → global only
                query = query.where(
                    ReportTemplate.customer_id.is_(None)
                )
        # all_templates=True → no customer filter, return everything

        if active_only:
            query = query.where(ReportTemplate.is_active.is_(True))

        query = query.order_by(
            ReportTemplate.created_at.desc()
        )

        return list(self.db.scalars(query).all())

    def get_effective_template(
        self,
        customer_id: UUID | None,
    ) -> ReportTemplate | None:
        # Prefer an active customer-specific template.
        if customer_id is not None:
            customer_template = self.db.scalar(
                select(ReportTemplate)
                .where(
                    ReportTemplate.customer_id == customer_id,
                    ReportTemplate.is_active.is_(True),
                    ReportTemplate.is_deleted.is_(False),
                )
                .order_by(ReportTemplate.updated_at.desc())
                .limit(1)
            )

            if customer_template is not None:
                return customer_template

        # Fall back to the most recently updated active global template.
        return self.db.scalar(
            select(ReportTemplate)
            .where(
                ReportTemplate.customer_id.is_(None),
                ReportTemplate.is_active.is_(True),
                ReportTemplate.is_deleted.is_(False),
            )
            .order_by(ReportTemplate.updated_at.desc())
            .limit(1)
        )
