from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.audit_logs.models import ApplicationLog


class ApplicationLogRepository:

    def __init__(self, db: Session):
        self.db = db

    def create(
        self,
        audit_log: ApplicationLog,
    ) -> ApplicationLog:
        self.db.add(audit_log)
        self.db.flush()
        return audit_log

    def get_all(
        self,
        offset: int = 0,
        limit: int = 100,
        module: str | None = None,
        entity_type: str | None = None,
        entity_id: UUID | None = None,
        operation: str | None = None,
        user_name: str | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        scope_condition=None,
    ) -> list[ApplicationLog]:

        statement = select(ApplicationLog)
        if scope_condition is not None:
            statement = statement.where(scope_condition)

        if module is not None:
            statement = statement.where(ApplicationLog.module == module)
        if entity_type is not None:
            statement = statement.where(ApplicationLog.entity_type == entity_type)
        if entity_id is not None:
            statement = statement.where(ApplicationLog.entity_id == entity_id)
        if operation is not None:
            statement = statement.where(ApplicationLog.operation == operation)
        if user_name is not None:
            statement = statement.where(ApplicationLog.user_name == user_name)
        if start_date is not None:
            statement = statement.where(ApplicationLog.timestamp >= start_date)
        if end_date is not None:
            statement = statement.where(ApplicationLog.timestamp <= end_date)

        statement = (
            statement
            .order_by(ApplicationLog.timestamp.desc())
            .offset(offset)
            .limit(limit)
        )

        return list(self.db.scalars(statement).all())

    def count(
        self,
        module: str | None = None,
        entity_type: str | None = None,
        entity_id: UUID | None = None,
        operation: str | None = None,
        user_name: str | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        scope_condition=None,
    ) -> int:

        statement = select(func.count(ApplicationLog.id))
        if scope_condition is not None:
            statement = statement.where(scope_condition)

        if module is not None:
            statement = statement.where(ApplicationLog.module == module)
        if entity_type is not None:
            statement = statement.where(ApplicationLog.entity_type == entity_type)
        if entity_id is not None:
            statement = statement.where(ApplicationLog.entity_id == entity_id)
        if operation is not None:
            statement = statement.where(ApplicationLog.operation == operation)
        if user_name is not None:
            statement = statement.where(ApplicationLog.user_name == user_name)
        if start_date is not None:
            statement = statement.where(ApplicationLog.timestamp >= start_date)
        if end_date is not None:
            statement = statement.where(ApplicationLog.timestamp <= end_date)

        return self.db.scalar(statement) or 0
