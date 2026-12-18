"""Bounded, data-only contract for exporting a displayed dashboard snapshot."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StringConstraints, model_validator

ExportFormat = Literal['pdf', 'xlsx']
ExportView = Literal['administrator', 'admin-details', 'finding', 'engineer']
SectionKey = Literal[
    'admin-kpis', 'ticket-status', 'ticket-intake', 'action-centre', 'operations-health',
    'conditions', 'heatmap', 'readiness', 'customers', 'tickets', 'approvals', 'assets',
    'findings', 'finding', 'engineer-kpis', 'calendar', 'agenda', 'my-tickets',
]
Label = Annotated[str, StringConstraints(min_length=1, max_length=512)]
CellText = Annotated[str, StringConstraints(max_length=4000, strict=True)]
Cell = CellText | Annotated[StrictInt, Field(ge=-10**15, le=10**15)] | Annotated[StrictFloat, Field(ge=-10**15, le=10**15, allow_inf_nan=False)] | None
MAX_CELLS = 20_000
MAX_TEXT = 500_000
MAX_BODY_BYTES = 2_500_000


class ExportModel(BaseModel):
    model_config = ConfigDict(extra='forbid')
 

class ExportSection(ExportModel):
    key: SectionKey
    title: Label
    columns: list[Label] = Field(min_length=1, max_length=48)
    rows: list[list[Cell]] = Field(max_length=1000)
    note: Annotated[str, StringConstraints(max_length=1000)] | None = None

    @model_validator(mode='after')
    def validate_rows(self):
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError('Every row must match its column headers')
        return self


class DashboardExportSnapshot(ExportModel):
    owner_id: UUID
    view: ExportView
    title: Label
    filters: list[tuple[Label, CellText]] = Field(max_length=16)
    sections: list[ExportSection] = Field(min_length=1, max_length=16)

    @model_validator(mode='after')
    def validate_limits(self):
        if len({section.key for section in self.sections}) != len(self.sections):
            raise ValueError('Section keys must be unique')
        cells = sum(len(s.columns) * len(s.rows) for s in self.sections)
        text = sum(len(str(cell)) for s in self.sections for row in s.rows for cell in row)
        if cells > MAX_CELLS or text > MAX_TEXT:
            raise ValueError('Export exceeds snapshot limits; use a smaller view')
        return self
