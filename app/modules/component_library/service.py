from collections import defaultdict
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.common.utils import utc_now
from app.modules.configuration.models import DropdownOption
from app.modules.component_library.models import ComponentType, ComponentAILabel
from app.modules.component_library.schemas import (
    ApplicationResponse, ComponentCreate, ComponentUpdate, ComponentResponse,
    ResolutionResponse, normalize_label, ComponentPage, ComponentListItem, ComponentParentOption,
)


class ComponentLibraryService:
    def __init__(self, db: Session):
        self.db = db

    def applications(self):
        rows = self.db.scalars(select(DropdownOption).where(
            DropdownOption.dropdown_key == "application_type",
            DropdownOption.is_active.is_(True),
        ).order_by(DropdownOption.sort_order, DropdownOption.value)).all()
        return [ApplicationResponse.model_validate(row) for row in rows]

    def _application(self, app_id: UUID, *, write=False):
        stmt = select(DropdownOption).where(DropdownOption.id == app_id,
                                            DropdownOption.dropdown_key == "application_type")
        if write:
            # All component writes for an application serialize on its master row.
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        app = self.db.scalar(stmt)
        if app is None:
            raise HTTPException(404, "Application type not found")
        if write and not app.is_active:
            raise HTTPException(409, "Application type is inactive")
        return app

    def _rows(self, app_id, *, lock=False):
        stmt = select(ComponentType).where(ComponentType.application_type_id == app_id)
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(self.db.scalars(stmt.order_by(ComponentType.name, ComponentType.id)).all())

    def _labels(self, app_id, *, lock=False):
        stmt = select(ComponentAILabel).where(ComponentAILabel.application_type_id == app_id)
        if lock:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list(self.db.scalars(stmt.order_by(ComponentAILabel.label)).all())

    @staticmethod
    def _response(row, labels):
        return ComponentResponse(id=row.id, application_type_id=row.application_type_id,
            name=row.name, taxonomy_code=row.taxonomy_code, description=row.description,
            parent_component_id=row.parent_component_id, is_active=row.is_active,
            created_at=row.created_at, updated_at=row.updated_at, ai_labels=labels)

    @staticmethod
    def _find(rows, component_id):
        row = next((row for row in rows if row.id == component_id), None)
        if row is None:
            raise HTTPException(404, "Component not found in this application")
        return row

    def list(self, app_id, search=None, is_active=None):
        self._application(app_id)
        labels = defaultdict(list)
        for label in self._labels(app_id):
            labels[label.component_type_id].append(label.label)
        query = (search or "").strip().casefold()
        return [self._response(row, labels[row.id]) for row in self._rows(app_id)
                if (is_active is None or row.is_active == is_active) and
                (not query or query in " ".join([row.name, row.taxonomy_code, row.description, *labels[row.id]]).casefold())]

    def list_paginated(self, app_id=None, search=None, is_active=None, page=1, page_size=10):
        if not 1 <= page <= 21474836 or not 1 <= page_size <= 100:
            raise HTTPException(422, "Invalid pagination parameters")
        if app_id is not None:
            self._application(app_id)
        # Only active application masters are visible in the management list.
        # Component status is an independent filter.
        stmt = select(ComponentType).join(
            DropdownOption, DropdownOption.id == ComponentType.application_type_id
        ).where(DropdownOption.dropdown_key == "application_type",
                DropdownOption.is_active.is_(True))
        if app_id is not None:
            stmt = stmt.where(ComponentType.application_type_id == app_id)
        if is_active is not None:
            stmt = stmt.where(ComponentType.is_active == is_active)
        term = (search or "").strip().lower()
        if term:
            label_match = select(ComponentAILabel.id).where(
                ComponentAILabel.application_type_id == ComponentType.application_type_id,
                ComponentAILabel.component_type_id == ComponentType.id,
                func.lower(ComponentAILabel.label).contains(term, autoescape=True),
            ).exists()
            stmt = stmt.where(or_(
                ComponentType.name_key.contains(term.casefold(), autoescape=True),
                func.lower(ComponentType.taxonomy_code).contains(term, autoescape=True),
                func.lower(ComponentType.description).contains(term, autoescape=True),
                label_match,
            ))
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        parent = aliased(ComponentType)
        page_stmt = stmt.add_columns(parent.name).outerjoin(
            parent, (parent.id == ComponentType.parent_component_id) &
            (parent.application_type_id == ComponentType.application_type_id),
        ).order_by(ComponentType.name_key, ComponentType.id).offset((page - 1) * page_size).limit(page_size)
        rows = self.db.execute(page_stmt).all()
        labels = defaultdict(list)
        if rows:
            for label in self.db.scalars(select(ComponentAILabel).where(
                ComponentAILabel.component_type_id.in_([row.id for row, _ in rows])
            ).order_by(ComponentAILabel.label)):
                labels[label.component_type_id].append(label.label)
        return ComponentPage(
            items=[ComponentListItem(**self._response(row, labels[row.id]).model_dump(), parent_name=parent_name)
                   for row, parent_name in rows],
            total=total, page=page, page_size=page_size,
            total_pages=(total + page_size - 1) // page_size,
        )

    def parent_options(self, app_id):
        self._application(app_id, write=False)
        # Lightweight hierarchy for one application, only requested by the drawer.
        # Include inactive nodes to validate ancestor chains and preserve an existing parent.
        stmt = select(ComponentType.id, ComponentType.application_type_id,
                      ComponentType.parent_component_id, ComponentType.name,
                      ComponentType.taxonomy_code, ComponentType.is_active).where(
            ComponentType.application_type_id == app_id
        ).order_by(ComponentType.name_key, ComponentType.id)
        return [ComponentParentOption.model_validate(row) for row in self.db.execute(stmt).mappings()]

    def get(self, app_id, component_id):
        self._application(app_id)
        row = self._find(self._rows(app_id), component_id)
        return self._response(row, [label.label for label in self._labels(app_id) if label.component_type_id == row.id])

    @staticmethod
    def _validate(rows, labels, data, current_id=None):
        by_id = {row.id: row for row in rows}
        if any(row.id != current_id and row.name_key == data.name.casefold() for row in rows):
            raise HTTPException(409, "Component name already exists in this application")
        if isinstance(data, ComponentCreate) and any(row.taxonomy_code == data.taxonomy_code for row in rows):
            raise HTTPException(409, "Taxonomy code already exists in this application")
        parent_id = data.parent_component_id
        visited = {current_id} if current_id else set()
        while parent_id is not None:
            if parent_id in visited:
                raise HTTPException(422, "Circular component hierarchy is not allowed")
            visited.add(parent_id)
            parent = by_id.get(parent_id)
            if parent is None:
                raise HTTPException(422, "Parent must belong to the same application")
            if data.is_active and not parent.is_active:
                raise HTTPException(409, "An active component requires active ancestors")
            parent_id = parent.parent_component_id
        if not data.is_active and current_id and any(row.parent_component_id == current_id and row.is_active for row in rows):
            raise HTTPException(409, "Deactivate active child components first")
        if any(label.component_type_id != current_id and label.label in data.ai_labels for label in labels):
            raise HTTPException(409, "AI label is already assigned in this application")

    def _flush(self):
        try:
            self.db.flush()
        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(409, "Conflicting component, parent or AI label") from exc

    def _audit(self, actor, operation, before, after):
        # Production callers pass the authenticated actor; seed/tests may omit it.
        if actor is None:
            return
        from app.modules.audit_logs.enums import OperationType
        from app.modules.audit_logs.service import ApplicationLogService
        old = before.model_dump(mode="json") if before else None
        new = after.model_dump(mode="json") if after else None
        entity = after if after is not None else before
        changes = {key: {"old": (old or {}).get(key), "new": (new or {}).get(key)}
                   for key in (old or {}).keys() | (new or {}).keys()
                   if (old or {}).get(key) != (new or {}).get(key)}
        ApplicationLogService(self.db).save_log(
            message=f"Component {entity.taxonomy_code}: {operation.lower()}",
            user_name=actor.email, operation=OperationType(operation), module="CONFIGURATION",
            entity_type="COMPONENT_TYPE", entity_id=entity.id,
            previous_value=old, latest_value=new, changes=changes)

    def _write(self, app_id, data, component_id=None, actor=None):
        self._application(app_id, write=True)
        rows, labels = self._rows(app_id, lock=True), self._labels(app_id, lock=True)
        row = self._find(rows, component_id) if component_id else None
        self._validate(rows, labels, data, component_id)
        old_labels = [label.label for label in labels if row and label.component_type_id == row.id]
        before = self._response(row, old_labels) if row else None
        if row is None:
            row = ComponentType(application_type_id=app_id, taxonomy_code=data.taxonomy_code)
            self.db.add(row)
        row.name = data.name
        row.name_key = data.name.casefold()
        row.description = data.description
        row.parent_component_id = data.parent_component_id
        row.is_active = data.is_active
        row.updated_at = utc_now()
        self._flush()
        # Diff labels instead of deleting/reinserting unchanged mappings.
        for label in labels:
            if label.component_type_id == row.id and label.label not in data.ai_labels:
                self.db.delete(label)
        self._flush()
        for label in set(data.ai_labels) - set(old_labels):
            self.db.add(ComponentAILabel(application_type_id=app_id, component_type_id=row.id, label=label))
        self._flush()
        after = self._response(row, sorted(data.ai_labels))
        self._audit(actor, "UPDATE" if before else "CREATE", before, after)
        return after

    def create(self, app_id, data, actor=None):
        return self._write(app_id, data, actor=actor)

    def update(self, app_id, component_id, data, actor=None):
        return self._write(app_id, data, component_id, actor)

    def set_status(self, app_id, component_id, is_active, actor=None):
        self._application(app_id, write=True)
        rows, labels = self._rows(app_id, lock=True), self._labels(app_id, lock=True)
        row = self._find(rows, component_id)
        current = self._response(row, [label.label for label in labels if label.component_type_id == row.id])
        if current.is_active == is_active:
            return current
        data = ComponentUpdate(name=current.name, description=current.description,
            parent_component_id=current.parent_component_id, is_active=is_active, ai_labels=current.ai_labels)
        return self._write(app_id, data, component_id, actor)

    def delete(self, app_id, component_id, actor=None):
        self._application(app_id, write=True)

        rows = self._rows(app_id, lock=True)
        row = self._find(rows, component_id)

        # Only inactive components can be permanently deleted.
        if row.is_active:
            raise HTTPException(
                status_code=409,
                detail="Deactivate the component before deleting it."
            )

        # Prevent deletion if active or inactive child components exist.
        if any(
            child.parent_component_id == component_id
            for child in rows
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Cannot delete a component with child components. "
                    "Reassign or delete its children first."
                )
            )

        labels = [
            label
            for label in self._labels(app_id, lock=True)
            if label.component_type_id == component_id
        ]

        before = self._response(
            row,
            [label.label for label in labels]
        )

        try:
            for label in labels:
                self.db.delete(label)

            self.db.flush()

            self.db.delete(row)
            self.db.flush()

            self._audit(actor, "DELETE", before, None)

        except IntegrityError as exc:
            self.db.rollback()

            raise HTTPException(
                status_code=409,
                detail=(
                    "Cannot delete component because it is "
                    "referenced by another record"
                )
            ) from exc
    def resolve(self, app_id, label):
        app = self._application(app_id)
        if not app.is_active:
            return ResolutionResponse(status="APPLICATION_INACTIVE")
        if not label or not label.strip():
            return ResolutionResponse(status="NO_LABEL")
        key = normalize_label(label)
        rows = {row.id: row for row in self._rows(app_id)}
        labels = self._labels(app_id)
        match = next((item for item in labels if item.label == key), None)
        if match:
            row = rows.get(match.component_type_id)
            if row and row.is_active:
                return ResolutionResponse(status="MAPPED", component=self._response(row,
                    [item.label for item in labels if item.component_type_id == row.id]))
        return ResolutionResponse(status="UNMAPPED")
