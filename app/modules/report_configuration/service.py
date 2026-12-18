
import json
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.utils import generate_uuid, utc_now
from app.modules.audit_logs.enums import OperationType
from app.modules.audit_logs.service import ApplicationLogService
from app.modules.audit_logs.utils import (
    calculate_changes,
    model_to_audit_dict,
)
from app.modules.clients.models import Client
from app.modules.report_configuration.models import ReportTemplate
from app.modules.report_configuration.repository import (
    ReportTemplateRepository,
)
from app.modules.report_configuration.schemas import (
    ReportTemplateCreate,
    ReportTemplateUpdate,
)
from app.modules.users.models import User


class ReportTemplateService:
    def __init__(self, db: Session):
        self.db = db
        self.repository = ReportTemplateRepository(db)
        self.audit_service = ApplicationLogService(db)

    def _validate_customer(self, customer_id: UUID | None) -> None:
        if customer_id is None:
            return

        customer = self.db.get(Client, customer_id)

        if customer is None or customer.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Customer/client not found",
            )

    def _client_name(self, customer_id: UUID | None) -> str | None:
        """Resolve the client name from the DB at read time — never stored."""
        if customer_id is None:
            return None
        client = self.db.get(Client, customer_id)
        return client.name if (client and not client.is_deleted) else None

    def _enrich(self, template: ReportTemplate) -> dict:
        """Return a dict suitable for ReportTemplateResponse, injecting client_name.
        Excludes internal-only fields (is_deleted, deleted_at) from the response.
        Normalises standard_clauses — old records stored dicts; new format is plain strings.
        """
        from sqlalchemy import inspect as sqlinsp

        # Fields that exist on the model but NOT on the response schema
        _EXCLUDE = {"is_deleted", "deleted_at"}

        mapper = sqlinsp(ReportTemplate)
        data = {
            attr.key: getattr(template, attr.key)
            for attr in mapper.mapper.column_attrs
            if attr.key not in _EXCLUDE
        }

        # Normalise standard_clauses: dict entries → "title: content" strings
        raw_clauses = data.get("standard_clauses") or []
        normalised: list[str] = []
        for item in raw_clauses:
            if isinstance(item, str):
                normalised.append(item)
            elif isinstance(item, dict):
                title   = item.get("title",   "")
                content = item.get("content", "")
                normalised.append(
                    f"{title}: {content}".strip(": ") if title else content
                )
        data["standard_clauses"] = normalised if normalised else None

        # Normalise recommendation_library same way
        raw_recs = data.get("recommendation_library") or []
        norm_recs: list[str] = []
        for item in raw_recs:
            if isinstance(item, str):
                norm_recs.append(item)
            elif isinstance(item, dict):
                norm_recs.append(str(item))
        data["recommendation_library"] = norm_recs if norm_recs else None

        data["client_name"] = self._client_name(template.customer_id)
        return data

    @staticmethod
    def _audit_json(value: dict | None) -> str | None:
        if value is None:
            return None
        return json.dumps(value, default=str)

    def create_template(
        self,
        data: ReportTemplateCreate,
        current_user: User,
    ) -> ReportTemplate:
        self._validate_customer(data.customer_id)

        now = utc_now()

        template = ReportTemplate(
            id=generate_uuid(),
            customer_id=data.customer_id,
            name=data.name,
            logo_url=data.logo_url,
            primary_color=data.primary_color,
            secondary_color=data.secondary_color,
            header_text=data.header_text,
            footer_text=data.footer_text,
            standard_clauses=data.standard_clauses,
            recommendation_library=data.recommendation_library,
            disclaimer=data.disclaimer,
            is_active=data.is_active,
            created_at=now,
            updated_at=now,
            created_by=current_user.id,
            updated_by=current_user.id,
        )

        try:
            self.repository.create(template)

            latest = model_to_audit_dict(template)
            self.audit_service.save_log(
                message=f"Report template '{template.name}' created",
                user_name=current_user.email,
                operation=OperationType.CREATE,
                module="REPORT_CONFIGURATION",
                entity_type="REPORT_TEMPLATE",
                entity_id=template.id,
                previous_value=None,
                latest_value=self._audit_json(latest),
                changes=None,
            )

            self.db.commit()
            self.db.refresh(template)
            return template

        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Could not create report template. Check the customer/client reference.",
            ) from exc
        except Exception:
            self.db.rollback()
            raise

    def list_templates(
        self,
        customer_id: UUID | None = None,
        include_global: bool = True,
        active_only: bool = False,
    ) -> list[ReportTemplate]:
        if customer_id is not None:
            self._validate_customer(customer_id)

        # When no customer_id filter is given (admin config page),
        # return ALL templates — global + per-client.
        all_templates = customer_id is None

        return self.repository.list_templates(
            customer_id=customer_id,
            include_global=include_global,
            active_only=active_only,
            all_templates=all_templates,
        )

    def get_template(self, template_id: UUID) -> ReportTemplate:
        template = self.repository.get_by_id(template_id)

        if template is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Report template not found",
            )

        return template

    def get_effective_template(
        self,
        customer_id: UUID | None,
    ) -> ReportTemplate:
        if customer_id is not None:
            self._validate_customer(customer_id)

        template = self.repository.get_effective_template(customer_id)

        if template is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No active report template is configured",
            )

        return template

    def update_template(
        self,
        template_id: UUID,
        data: ReportTemplateUpdate,
        current_user: User,
    ) -> ReportTemplate:
        template = self.get_template(template_id)

        previous = model_to_audit_dict(template)
        updates  = data.model_dump(exclude_unset=True)

        if "customer_id" in updates:
            self._validate_customer(updates["customer_id"])

        try:
            for field, value in updates.items():
                setattr(template, field, value)

            template.updated_at = utc_now()
            template.updated_by = current_user.id

            self.db.flush()

            latest  = model_to_audit_dict(template)
            # calculate_changes expects JSON strings, not raw dicts
            previous_json = self._audit_json(previous)
            latest_json   = self._audit_json(latest)
            changes = calculate_changes(previous_json, latest_json)

            self.audit_service.save_log(
                message       = f"Report template '{template.name}' updated",
                user_name     = current_user.email,
                operation     = OperationType.UPDATE,
                module        = "REPORT_CONFIGURATION",
                entity_type   = "REPORT_TEMPLATE",
                entity_id     = template.id,
                previous_value= previous_json,
                latest_value  = latest_json,
                changes       = self._audit_json(changes),
            )

            self.db.commit()
            self.db.refresh(template)
            return template

        except IntegrityError as exc:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Could not update report template. Check the customer/client reference.",
            ) from exc
        except Exception:
            self.db.rollback()
            raise

    def delete_template(
        self,
        template_id: UUID,
        current_user: User,
    ) -> None:
        """Soft-delete a report template."""
        template = self.repository.get_by_id(template_id)
        if not template or template.is_deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Report template not found.",
            )

        template.is_deleted  = True
        template.deleted_at  = utc_now()
        template.updated_at  = utc_now()
        template.updated_by  = current_user.id
        self.db.commit()

    def generate_sample_pdf(self, template_id: UUID) -> bytes:
        """
        Generates a sample A4 PDF using the template's branding settings.
        Colours, logo (fetched from URL), font sizes, header, footer, disclaimer.
        """
        template = self.get_template(template_id)

        logo_w        = template.logo_width        or 80
        logo_h        = template.logo_height       or 28
        header_fs     = template.header_font_size  or 10
        footer_fs     = template.footer_font_size  or 8
        title_fs      = template.title_font_size   or 20
        body_fs       = template.body_font_size    or 9
        primary_hex   = template.primary_color     or "#0d9488"
        secondary_hex = template.secondary_color   or "#0f172a"
        header_text   = template.header_text       or template.name
        footer_text   = template.footer_text       or "Generated by ThermalAI"
        disclaimer    = template.disclaimer        or ""
        logo_url      = template.logo_url          or ""

        def _hex(h: str):
            from reportlab.lib import colors as rlc
            h = h.lstrip("#")
            if len(h) == 3:
                h = "".join(c * 2 for c in h)
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
            return rlc.Color(r / 255, g / 255, b / 255)

        import io as _io

        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import cm, mm
        from reportlab.lib import colors as rlc
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.platypus import (
            SimpleDocTemplate, Paragraph, Spacer, Table,
            TableStyle, HRFlowable, Image,
        )

        pri   = _hex(primary_hex)
        sec   = _hex(secondary_hex)
        white = rlc.white

        buf = _io.BytesIO()
        doc = SimpleDocTemplate(
            buf, pagesize=A4,
            leftMargin=2 * cm, rightMargin=2 * cm,
            topMargin=2 * cm, bottomMargin=2 * cm,
        )
        styles = getSampleStyleSheet()

        title_style = ParagraphStyle(
            "ST", parent=styles["Title"],
            fontSize=title_fs, textColor=_hex(secondary_hex), spaceAfter=4,
        )
        body_style = ParagraphStyle(
            "SB", parent=styles["BodyText"],
            fontSize=body_fs, textColor=_hex(secondary_hex),
        )
        footer_style = ParagraphStyle(
            "SF", parent=styles["Normal"],
            fontSize=footer_fs, textColor=rlc.HexColor("#94a3b8"),
        )
        muted_style = ParagraphStyle(
            "SM", parent=styles["Normal"],
            fontSize=max(7, body_fs - 1), textColor=rlc.HexColor("#64748b"),
            fontName="Helvetica-Oblique",
        )

        story = []

        # ── Header bar ────────────────────────────────────────────────────────
        logo_cell = None
        if logo_url:
            try:
                from app.core.minio_client import minio_client, MINIO_BUCKET
                from app.core.config import settings

                # Derive the object_name from the stored MinIO URL.
                # URL format: https://<host>/<bucket>/<object_path>
                _url_path = logo_url.replace("https://", "").replace("http://", "")
                # strip host
                _url_path = "/" + "/".join(_url_path.split("/")[1:])
                _bucket_prefix = f"/{MINIO_BUCKET}/"
                if _url_path.startswith(_bucket_prefix):
                    object_name = _url_path[len(_bucket_prefix):]
                else:
                    raise ValueError(f"Unexpected logo URL format: {logo_url}")

                logo_bytes_buf = _io.BytesIO()
                response = minio_client.get_object(MINIO_BUCKET, object_name)
                try:
                    logo_bytes_buf.write(response.read())
                finally:
                    response.close()
                    response.release_conn()
                logo_bytes_buf.seek(0)
                logo_cell = Image(
                    logo_bytes_buf,
                    width=logo_w * 0.75,
                    height=logo_h * 0.75,
                )
            except Exception as _logo_err:
                import logging
                logging.getLogger(__name__).warning(
                    "generate_sample_pdf: could not load logo '%s': %s",
                    logo_url, _logo_err,
                )
                logo_cell = None

        if logo_cell is None:
            logo_cell = Paragraph(
                "<b>LOGO</b>",
                ParagraphStyle(
                    "LogoPH", parent=styles["Normal"],
                    fontSize=max(8, int(logo_h * 0.35)),
                    textColor=rlc.HexColor("#ffffffbb"),
                    fontName="Helvetica-Bold",
                ),
            )

        header_right = Paragraph(
            header_text,
            ParagraphStyle(
                "HR", parent=styles["Normal"],
                fontSize=header_fs, textColor=white, alignment=2,
            ),
        )

        logo_col_w = logo_w * 0.75 + 12
        header_table = Table(
            [[logo_cell, header_right]],
            colWidths=[logo_col_w, None],
        )
        header_table.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, -1), pri),
            ("TOPPADDING",    (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
            ("LEFTPADDING",   (0, 0), (-1, -1), 12),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 12),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(header_table)

        # ── Accent bar (secondary colour, 3pt) ────────────────────────────────
        story.append(HRFlowable(width="100%", thickness=3, color=sec, spaceAfter=16))

        # ── Template name (secondary colour, title font size) ─────────────────
        story.append(Paragraph(template.name, title_style))
        story.append(Spacer(1, 8))

        # ── Dashed placeholder box (mirrors preview) ──────────────────────────
        placeholder = Table(
            [[Paragraph(
                "<b>Report content will appear here</b><br/>"
                "<font color='#94a3b8'>Inspection overview, panel analysis,<br/>"
                "thermal charts and efficiency data</font>",
                ParagraphStyle(
                    "PH", parent=body_style,
                    textColor=rlc.HexColor("#64748b"),
                    alignment=1,
                    fontSize=body_fs,
                    leading=body_fs * 1.6,
                ),
            )]],
            colWidths=["100%"],
            rowHeights=[160],
        )
        placeholder.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, -1), rlc.HexColor("#f8fafc")),
            ("BOX",           (0, 0), (-1, -1), 1.0, rlc.HexColor("#cbd5e1")),
            ("TOPPADDING",    (0, 0), (-1, -1), 40),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 40),
            ("LEFTPADDING",   (0, 0), (-1, -1), 20),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 20),
            ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(placeholder)
        story.append(Spacer(1, 16))

        # ── Standard clauses (only if filled in) ──────────────────────────────
        clauses = template.standard_clauses or []
        if clauses:
            story.append(Paragraph("Standard Clauses", ParagraphStyle(
                "SCH", parent=styles["Heading2"],
                fontSize=max(9, body_fs + 1), textColor=pri,
                spaceBefore=4, spaceAfter=4,
            )))
            story.append(HRFlowable(width="100%", thickness=1.5, color=pri, spaceAfter=6))
            clause_style = ParagraphStyle(
                "CL", parent=body_style,
                fontSize=body_fs, textColor=rlc.HexColor("#475569"),
                leftIndent=8, leading=body_fs * 1.5,
            )
            for i, clause in enumerate(clauses, 1):
                story.append(Paragraph(f"{i}. {clause}", clause_style))
            story.append(Spacer(1, 14))

        # ── Disclaimer (only if filled in) ────────────────────────────────────
        if disclaimer:
            disc_box = Table([[Paragraph(
                f"<i><b>Disclaimer:</b> {disclaimer}</i>",
                ParagraphStyle(
                    "DC", parent=body_style,
                    fontSize=max(7, body_fs - 1),
                    textColor=rlc.HexColor("#64748b"),
                    fontName="Helvetica-Oblique",
                ),
            )]])
            disc_box.setStyle(TableStyle([
                ("BACKGROUND",    (0, 0), (-1, -1), rlc.HexColor("#f8fafc")),
                ("BOX",           (0, 0), (-1, -1), 0.4, rlc.HexColor("#e2e8f0")),
                ("TOPPADDING",    (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING",   (0, 0), (-1, -1), 10),
                ("RIGHTPADDING",  (0, 0), (-1, -1), 10),
            ]))
            story.append(disc_box)
            story.append(Spacer(1, 16))

        # ── Footer ────────────────────────────────────────────────────────────
        story.append(Spacer(1, 20))
        story.append(HRFlowable(
            width="100%", thickness=0.5,
            color=rlc.HexColor("#e2e8f0"), spaceAfter=4,
        ))
        story.append(Paragraph(
            f"{footer_text}    |    Page 1 of 1",
            footer_style,
        ))

        doc.build(story)
        buf.seek(0)
        return buf.read()
