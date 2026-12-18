"""Customer-facing findings projection and file formats for ST-127."""

import csv
import io
import json
import math
import re
from decimal import Decimal
from enum import Enum
from typing import NamedTuple
from uuid import UUID

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

from app.modules.inspections.thermal_report_data import thermal_classification_summary


class FindingsExportFormat(str, Enum):
    CSV = "csv"
    XLSX = "xlsx"
    JSON = "json"


MEDIA_TYPES = {
    FindingsExportFormat.CSV: "text/csv",
    FindingsExportFormat.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    FindingsExportFormat.JSON: "application/json",
}


class FindingExportRow(NamedTuple):
    inspection_number: str
    asset_id: str
    asset_code: str | None
    panel_index: int
    severity: str | None
    min_temp_c: float | None
    avg_temp_c: float | None
    max_temp_c: float | None
    recommendation: str | None


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    # Keep the projection representable in the Excel XML writer.
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", value)
    return value if value.strip() else None


def _temperature(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _panel_index(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        index = int(value)
    except ValueError:
        return None
    return index if 0 <= index <= 2_147_483_647 else None


def _records(value: object) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _approved_finding_rows(
    report_details: dict | None,
    *,
    inspection_number: str,
    asset_id: UUID,
    asset_code: str | None,
    severity_defaults: dict[str, str],
) -> list[tuple[str, FindingExportRow]]:
    details = report_details if isinstance(report_details, dict) else {}
    library_enforced = bool(details.get("recommendation_library_enforced"))
    reviews = {}
    for review in _records(details.get("findings_review")):
        index = _panel_index(review.get("panel_index"))
        if index is not None:
            reviews[index] = review

    panels = _records(details.get("panels"))
    classification = details.get("image_classification")
    if not panels and isinstance(classification, dict) and _text(classification.get("defect_class")):
        panels = [{**classification, "panel_index": 0}]

    rows = []
    for position, panel in enumerate(panels):
        index = _panel_index(panel.get("panel_index", position))
        if index is None:
            continue
        review = reviews.get(index, {})
        decision = review.get("review_decision")
        if decision == "rejected" or (library_enforced and decision not in ("confirmed", "edited")):
            continue
        selection = review.get("recommendation_selection")
        if not isinstance(selection, dict):
            selection = {}

        override_class = _text(review.get("override_defect_class"))
        defect_key = (override_class or _text(panel.get("defect_class")) or "").strip().lower()
        thermal = thermal_classification_summary(panel.get("thermal_classification")) or {}
        severity = (
            _text(review.get("override_severity"))
            or _text(selection.get("severity"))
            or _text(thermal.get("severity"))
            or _text(panel.get("severity"))
            or _text(severity_defaults.get(defect_key))
        )

        recommendation = (
            _text(review.get("engineer_recommendation_text"))
            or _text(selection.get("resolved_text"))
        )
        if library_enforced:
            if review.get("recommendation_required") is False and defect_key != "normal":
                recommendation = None
        else:
            recommendation = (
                recommendation
                or _text(panel.get("recommended_action"))
                or _text(details.get("recommendation"))
            )

        rows.append((defect_key, FindingExportRow(
            inspection_number=_text(inspection_number) or "",
            asset_id=str(asset_id),
            asset_code=_text(asset_code),
            panel_index=index,
            severity=severity,
            min_temp_c=_temperature(panel.get("min_temp")),
            avg_temp_c=_temperature(panel.get("avg_temp")),
            max_temp_c=_temperature(panel.get("max_temp")),
            recommendation=recommendation,
        )))

    return rows


def build_export_rows(
    report_details: dict | None,
    *,
    inspection_number: str,
    asset_id: UUID,
    asset_code: str | None,
    severity_defaults: dict[str, str],
) -> list[FindingExportRow]:
    rows = _approved_finding_rows(
        report_details, inspection_number=inspection_number, asset_id=asset_id,
        asset_code=asset_code, severity_defaults=severity_defaults,
    )
    return sorted((row for _, row in rows), key=lambda row: row.panel_index)


def approved_finding_severities(
    report_details: dict | None,
    *,
    inspection_number: str,
    asset_id: UUID,
    severity_defaults: dict[str, str],
) -> list[tuple[str, str | None]]:
    return [
        (defect, row.severity)
        for defect, row in _approved_finding_rows(
            report_details, inspection_number=inspection_number, asset_id=asset_id,
            asset_code=None, severity_defaults=severity_defaults,
        )
    ]


def _csv_value(value: object) -> object:
    if isinstance(value, str):
        leading = value.lstrip()[:1]
        if value.startswith(("\t", "\r", "\n")) or leading in ("=", "+", "-", "@", "＝", "＋", "－", "＠"):
            return "'" + value
    return value


def serialize_findings(rows: list[FindingExportRow], file_format: FindingsExportFormat) -> bytes:
    if file_format == FindingsExportFormat.JSON:
        return json.dumps(
            [row._asdict() for row in rows], ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    if file_format == FindingsExportFormat.CSV:
        output = io.StringIO(newline="")
        writer = csv.writer(output, quoting=csv.QUOTE_ALL)
        writer.writerow(FindingExportRow._fields)
        writer.writerows([_csv_value(value) for value in row] for row in rows)
        return output.getvalue().encode("utf-8-sig")

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Findings")
    sheet.freeze_panes = "A2"
    sheet.append(FindingExportRow._fields)
    for row in rows:
        cells = []
        for value in row:
            if isinstance(value, str):
                cell = WriteOnlyCell(sheet, value=value)
                cell.data_type = "s"
                cells.append(cell)
            else:
                cells.append(value)
        sheet.append(cells)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def export_filename(inspection_number: str, file_format: FindingsExportFormat) -> str:
    identifier = re.sub(r"[^a-zA-Z0-9_-]+", "_", inspection_number).strip("_") or "inspection"
    return f"ThermalAI_Findings_{identifier}.{file_format.value}"
