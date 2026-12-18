"""Render inert dashboard data using the application's existing file libraries."""
import os
import re
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from threading import Lock
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab import __file__ as reportlab_path
from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    LongTable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    TableStyle,
)

from .export_schemas import DashboardExportSnapshot, ExportFormat, ExportSection

TEAL = '179086'
DARK = '173B3A'
MUTED = '64748B'
PALE = 'E7F5F2'
WHITE = 'FFFFFF'
NOTICE = 'Displayed-view snapshot supplied by the application. Not an approved inspection report or independently verified record.'
CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff\ud800-\udfff]')
FONT_DIR = Path(reportlab_path).parent / 'fonts'
PDF_FONT = 'ThermalDashboardRegular'
PDF_BOLD = 'ThermalDashboardBold'

# Lazily initialize the PDF fonts so a PDF configuration issue cannot prevent application startup.
_font_lock = Lock()


def _ensure_fonts():
    with _font_lock:
        if PDF_FONT in pdfmetrics.getRegisteredFontNames() and PDF_BOLD in pdfmetrics.getRegisteredFontNames():
            return
        try:
            pdfmetrics.registerFont(TTFont(PDF_FONT, os.getenv('THERMALAI_EXPORT_FONT_PATH') or str(FONT_DIR / 'Vera.ttf')))
            pdfmetrics.registerFont(TTFont(PDF_BOLD, os.getenv('THERMALAI_EXPORT_BOLD_FONT_PATH') or os.getenv('THERMALAI_EXPORT_FONT_PATH') or str(FONT_DIR / 'VeraBd.ttf')))
        except Exception as exc:
            raise UnsupportedPdfText('PDF export font is unavailable. Use Excel or check the configured font.') from exc


class UnsupportedPdfText(ValueError):
    pass


def clean(value):
    return CONTROL.sub('', value) if isinstance(value, str) else value


def display(value) -> str:
    if value is None:
        return 'Not available'
    return str(clean(value))


def generated_timestamp() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def _cell(ws, row, column, value):
    cell = ws.cell(row, column, clean(value))
    # Explicit string type prevents formula injection, including leading '='.
    if isinstance(value, str):
        cell.data_type = 's'
    cell.alignment = Alignment(vertical='top', wrap_text=True)
    return cell


def _sheet(wb, name: str, columns, rows, note=None):
    ws = wb.create_sheet(name)
    ws.sheet_view.showGridLines = False
    for col, value in enumerate(columns, 1):
        cell = _cell(ws, 1, col, value)
        cell.fill = PatternFill('solid', fgColor=TEAL)
        cell.font = Font(name='Calibri', color=WHITE, bold=True, size=11)
    ws.row_dimensions[1].height = 27
    for index, row in enumerate(rows, 2):
        max_lines = 1
        for col, value in enumerate(row, 1):
            cell = _cell(ws, index, col, value)
            cell.font = Font(name='Calibri', color=DARK, size=11)
            if index % 2 == 0:
                cell.fill = PatternFill('solid', fgColor=PALE)
            max_lines = max(max_lines, min(12, len(display(value)) // 32 + display(value).count('\n') + 1))
        ws.row_dimensions[index].height = max(19, max_lines * 15)
    for col, header in enumerate(columns, 1):
        widest = max([len(header)] + [min(42, len(display(row[col - 1]))) for row in rows])
        ws.column_dimensions[get_column_letter(col)].width = min(46, max(15, widest + 3))
    ws.freeze_panes = 'B2' if len(columns) > 1 else 'A2'
    if rows:
        ws.auto_filter.ref = f'A1:{get_column_letter(len(columns))}{len(rows) + 1}'
    if note:
        c = _cell(ws, len(rows) + 3, 1, note)
        c.font = Font(name='Calibri', italic=True, color=MUTED, size=10)
        if len(columns) > 1:
            ws.merge_cells(start_row=len(rows)+3, start_column=1, end_row=len(rows)+3, end_column=len(columns))
        ws.row_dimensions[len(rows)+3].height = 32
    return ws


def render_excel(snapshot: DashboardExportSnapshot) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    _sheet(wb, 'Export information', ['Field', 'Value'], [
        ['View', snapshot.title], ['Exported at', generated_timestamp()],
        *snapshot.filters, ['Notice', NOTICE],
    ])
    for section in snapshot.sections:
        # Fixed unique keys are safe worksheet names, not arbitrary user names.
        ws = _sheet(wb, section.key, section.columns, section.rows, section.note)
        if (section.key in {'ticket-intake', 'ticket-status'} and len(section.columns) >= 2
                and section.rows and all(isinstance(row[1], (int, float)) for row in section.rows)):
            chart = BarChart()
            chart.title = section.title
            chart.y_axis.title = 'Tickets'
            chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=len(section.rows)+1), titles_from_data=True)
            chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=len(section.rows)+1))
            chart.width = 23
            chart.height = 11
            chart.legend = None
            chart.series[0].graphicalProperties.solidFill = TEAL
            ws.add_chart(chart, f'{get_column_letter(len(section.columns)+2)}2')
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def _paragraph(value, style):
    text = display(value)
    face = pdfmetrics.getFont(style.fontName).face
    # Avoid silent replacement of unsupported names or text in PDFs.
    if any(ord(char) not in face.charWidths for char in text if char not in '\n\r\t'):
        raise UnsupportedPdfText('PDF font does not support some text. Use Excel or configure a Unicode export font.')
    return Paragraph(escape(text).replace('\r\n', '\n').replace('\n', '<br/>'), style)


def _pdf_table(columns, rows, width, body, header):
    sizes = [max(10, min(38, max([len(c)] + [min(38, len(display(r[i]))) for r in rows])))
             for i, c in enumerate(columns)]
    # The first column gets more space for descriptive names.
    sizes[0] *= 1.25
    col_widths = [width * size / sum(sizes) for size in sizes]
    table = LongTable([[_paragraph(c, header) for c in columns]] +
                      [[_paragraph(v, body) for v in row] for row in rows],
                      colWidths=col_widths, repeatRows=1, splitInRow=1, hAlign='LEFT')
    table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#' + TEAL)),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F2F8F7')]),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 8), ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('LINEBELOW', (0, 0), (-1, 0), 0.5, colors.HexColor('#' + TEAL)),
    ]))
    return table


def _column_groups(section: ExportSection):
    # Keep wide heatmaps readable: repeat the first (customer) column in every group.
    count = len(section.columns)
    if count <= 8:
        yield list(range(count))
    else:
        for start in range(1, count, 7):
            yield [0, *range(start, min(count, start + 7))]



def _trend_chart(section: ExportSection, width: float):
    if section.key != 'ticket-intake' or len(section.columns) != 2 or not section.rows:
        return None
    if not all(isinstance(row[1], (int, float)) and row[1] >= 0 for row in section.rows):
        return None
    values = [row[1] for row in section.rows]
    peak = max(1, max(values))
    chart = Drawing(width - 4, 120)
    left, bottom, plot_width, plot_height = 34, 26, width - 55, 78
    for step in (0, 1, 2):
        y = bottom + plot_height * step / 2
        chart.add(Line(left, y, left + plot_width, y, strokeColor=colors.HexColor('#DDE7E6'), strokeWidth=.6))
    chart.add(String(2, bottom, '0', fontName=PDF_FONT, fontSize=8))
    chart.add(String(2, bottom + plot_height, str(peak), fontName=PDF_FONT, fontSize=8))
    slot = plot_width / len(values)
    for index, value in enumerate(values):
        if value:
            chart.add(Rect(left + slot * index, bottom, max(.2, slot * .77), plot_height * value / peak,
                           fillColor=colors.HexColor('#' + TEAL), strokeColor=None))
    for label, x, anchor in [(display(section.rows[0][0]), left, 'start'),
                              (display(section.rows[-1][0]), left + plot_width, 'end')]:
        # The validated app trend uses ISO dates. Avoid drawing unvalidated arbitrary text.
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', label):
            chart.add(String(x, 10, label, fontName=PDF_FONT, fontSize=8, textAnchor=anchor))
    return chart

def render_pdf(snapshot: DashboardExportSnapshot) -> bytes:
    _ensure_fonts()
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=landscape(A4), leftMargin=34, rightMargin=34,
                            topMargin=42, bottomMargin=36, title='ThermalAI dashboard export')
    body = ParagraphStyle('body', fontName=PDF_FONT, fontSize=9, leading=13, textColor=colors.HexColor('#' + DARK), splitLongWords=True)
    header = ParagraphStyle('header', parent=body, fontName=PDF_BOLD, textColor=colors.white)
    heading = ParagraphStyle('heading', parent=body, fontName=PDF_BOLD, fontSize=13, leading=17,
                             textColor=colors.HexColor('#' + TEAL), spaceBefore=13, spaceAfter=6, keepWithNext=True)
    title = ParagraphStyle('title', parent=heading, fontSize=21, leading=26, textColor=colors.HexColor('#' + DARK))
    small = ParagraphStyle('small', parent=body, fontSize=8, leading=11, textColor=colors.HexColor('#' + MUTED))
    section_note = ParagraphStyle('section-note', parent=small, spaceAfter=4, keepWithNext=True)
    story = [_paragraph(snapshot.title, title), _paragraph('Exported at: ' + generated_timestamp(), small),
             _paragraph(NOTICE, small), Spacer(1, 8)]
    if snapshot.filters:
        story.append(_pdf_table(['Current view / filter', 'Value'], snapshot.filters, doc.width, body, header))
    for section in snapshot.sections:
        groups = list(_column_groups(section))
        for index, indexes in enumerate(groups, 1):
            suffix = f' ({index}/{len(groups)})' if len(groups) > 1 else ''
            story.append(_paragraph(section.title + suffix, heading))
            if section.note and index == 1:
                story.append(_paragraph(section.note, section_note))
            if index == 1:
                chart = _trend_chart(section, doc.width)
                if chart is not None:
                    story.append(chart)
            if section.rows:
                columns = [section.columns[i] for i in indexes]
                rows = [[row[i] for i in indexes] for row in section.rows]
                story.append(_pdf_table(columns, rows, doc.width, body, header))
            else:
                story.append(_paragraph('No matching records', body))
    def page_decoration(canvas, document):
        page_width, page_height = document.pagesize
        canvas.setFillColor(colors.HexColor('#' + TEAL))
        canvas.rect(0, page_height - 5, page_width, 5, fill=1, stroke=0)
        canvas.setFont(PDF_BOLD, 10)
        canvas.drawString(34, page_height - 25, 'ThermalAI | Dashboard export')
        canvas.setFont(PDF_FONT, 8)
        canvas.setFillColor(colors.HexColor('#' + MUTED))
        canvas.drawRightString(page_width - 34, 19, f'Page {document.page}')
    doc.build(story, onFirstPage=page_decoration, onLaterPages=page_decoration)
    return output.getvalue()


def render_export(snapshot: DashboardExportSnapshot, format: ExportFormat) -> tuple[bytes, str, str]:
    date = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    filename = f'thermalai-{snapshot.view}-{date}.{format}'
    if format == 'pdf':
        return render_pdf(snapshot), 'application/pdf', filename
    return render_excel(snapshot), 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', filename
