import json
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import and_, false, or_, select
from sqlalchemy.orm import Session

from app.common.utils import to_timezone
from app.core.access import (
    allowed_client_ids,
    allowed_site_ids,
    has_permission,
    is_root_admin,
)
from app.core.exceptions import UnauthorizedException
from app.modules.assets.models import Asset
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.models import ApplicationLog
from app.modules.audit_logs.repository import ApplicationLogRepository
from app.modules.inspections.models import Inspection
from app.modules.tickets.models import Ticket
from app.modules.users.models import User


class ApplicationLogService:

    def __init__(self, db: Session):
        self.db = db
        self.repository = ApplicationLogRepository(db)

    def _log_scope_condition(self, current_user: User):
        if is_root_admin(self.db, current_user):
            return None
        # Audit logs contain raw before/after JSON: allow only entity types
        # whose site/client ownership can be proven by an indexed record.
        client_ids = allowed_client_ids(self.db, current_user)
        site_ids = set()
        for client_id in client_ids:
            site_ids.update(allowed_site_ids(self.db, current_user, client_id))
        clauses = []
        if client_ids:
            clauses.append(and_(
                ApplicationLog.entity_type == "CLIENT",
                ApplicationLog.entity_id.in_(client_ids),
            ))
        if site_ids:
            clauses.extend([
                and_(ApplicationLog.entity_type == "SITE", ApplicationLog.entity_id.in_(site_ids)),
                and_(ApplicationLog.entity_type == "ASSET", ApplicationLog.entity_id.in_(
                    select(Asset.id).where(Asset.site_id.in_(site_ids))
                )),
                and_(ApplicationLog.entity_type == "TICKET", ApplicationLog.entity_id.in_(
                    select(Ticket.id).where(Ticket.site_id.in_(site_ids))
                )),
                and_(ApplicationLog.entity_type == "INSPECTION", ApplicationLog.entity_id.in_(
                    select(Inspection.id).join(Ticket, Inspection.ticket_id == Ticket.id)
                    .where(Ticket.site_id.in_(site_ids))
                )),
            ])
        return or_(*clauses) if clauses else false()

    # ---------------------------------------------------------
    # WRITE
    # ---------------------------------------------------------

    def save_log(
        self,
        message: str,
        user_name: str | None,
        operation: OperationType,
        module: str,
        entity_type: str,
        entity_id: UUID | None,
        previous_value,
        latest_value,
        changes,
    ) -> ApplicationLog:

        audit_log = ApplicationLog(
            id=uuid4(),
            timestamp=datetime.now(timezone.utc).replace(tzinfo=None),
            message=message,
            user_name=user_name,
            operation=operation.value,
            module=module,
            entity_type=entity_type,
            entity_id=entity_id,
            previous_value=self._encode(previous_value),
            latest_value=self._encode(latest_value),
            changes=self._encode(changes),
        )

        return self.repository.create(audit_log)

    # ---------------------------------------------------------
    # READ
    # ---------------------------------------------------------

    def get_all_audit_logs(
        self,
        current_user: User,
        offset: int = 0,
        limit: int = 100,
        module: str | None = None,
        entity_type: str | None = None,
        entity_id: UUID | None = None,
        operation: str | None = None,
        user_name: str | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        display_timezone: str = "Asia/Kolkata",
    ) -> tuple[list[dict], int]:
        if not is_root_admin(self.db, current_user) and not (
            has_permission(self.db, current_user, "AUDIT_LOGS_VIEW")
            or has_permission(self.db, current_user, "VIEW_AUDIT_LOGS")
        ):
            raise UnauthorizedException()
        scope_condition = self._log_scope_condition(current_user)

        items = self.repository.get_all(
            offset=offset,
            limit=limit,
            module=module,
            entity_type=entity_type,
            entity_id=entity_id,
            operation=operation,
            user_name=user_name,
            start_date=start_date,
            end_date=end_date,
            scope_condition=scope_condition,
        )

        total = self.repository.count(
            module=module,
            entity_type=entity_type,
            entity_id=entity_id,
            operation=operation,
            user_name=user_name,
            start_date=start_date,
            end_date=end_date,
            scope_condition=scope_condition,
        )

        return [
            self._serialize_log(item, display_timezone)
            for item in items
        ], total

    # ---------------------------------------------------------
    # HELPERS
    # ---------------------------------------------------------

    @staticmethod
    def _encode(value):
        """
        Normalize a value before saving to the DB.
        - None      → None
        - str       → stored as-is (caller already JSON-encoded)
        - dict/list → json.dumps once
        """
        if value is None:
            return None
        if isinstance(value, str):
            return value
        return json.dumps(value, default=str)

    @staticmethod
    def _parse_json(value):
        """
        Decode a stored value into a Python object.

        Handles:
          - None                  → None
          - dict / list           → returned as-is
          - str (single-encoded)  → parsed once
          - str (double-encoded)  → parsed recursively until not a str
          - invalid JSON string   → returned as-is
        """
        if value is None:
            return None
        if isinstance(value, (dict, list)):
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            try:
                parsed = json.loads(stripped)
            except (TypeError, ValueError):
                return value

            # If json.loads produced another string, parse once more.
            # This unwraps legacy double-encoded rows.
            if isinstance(parsed, str):
                return ApplicationLogService._parse_json(parsed)
            return parsed
        return value

    @staticmethod
    def _serialize_log(
        log: ApplicationLog,
        tz_name: str = "Asia/Kolkata",
    ) -> dict:
        return {
            "id": log.id,
            "timestamp": to_timezone(log.timestamp, tz_name),
            "message": log.message,
            "user_name": log.user_name,
            "operation": log.operation,
            "module": log.module,
            "entity_type": log.entity_type,
            "entity_id": log.entity_id,
            "previous_value": ApplicationLogService._parse_json(
                log.previous_value
            ),
            "latest_value": ApplicationLogService._parse_json(
                log.latest_value
            ),
            "changes": ApplicationLogService._parse_json(
                log.changes
            ),
        }
