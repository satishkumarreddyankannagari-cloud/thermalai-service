import json
from datetime import datetime, timezone, timedelta
from uuid import UUID, uuid5, NAMESPACE_URL
from fastapi import HTTPException
from sqlalchemy import JSON, select, func, and_, false, tuple_, or_, type_coerce, case
from sqlalchemy.orm import Session
from app.common.utils import normalize_name
from app.core.access import (is_root_admin, assigned_permissions, is_data_unrestricted,
    allowed_client_ids, allowed_site_ids, has_full_client_scope)
from app.modules.clients.models import Client
from app.modules.sites.models import Site
from app.modules.assets.models import Asset
from app.modules.tickets.models import Ticket
from app.modules.inspections.models import Inspection
from app.modules.configuration.models import TicketStatus, DropdownOption
from app.modules.severity_configuration.models import DefectClass
from app.modules.recommendation_library.models import ApplicationDefectClassMapping
from .critical_findings import critical_finding_records, reviewed_finding_records, jpeg_preview
from app.modules.contract_sla.models import Contract
from .schemas import Summary, DetailPage, FindingDetail, SiteRiskSummary
from .site_risk import canonical_severity, severity_columns, risk_sort_key

SECTION_PERMISSIONS = {'customers': 'CLIENTS_VIEW', 'tickets': 'TICKETS_VIEW_ALL',
                       'approvals': 'WORKBENCH_INSPECTIONS_LIST_VIEW',
                       'assets': 'ASSETS_LIST_VIEW', 'contracts': 'CONTRACTS_LIST_VIEW',
                       'findings': 'INSPECTIONS_FINDINGS_VIEW'}
UNKNOWN = 'Not recorded'
CRITICAL_INSPECTION_BATCH_SIZE = 100

def status_group(status: str, terminal: bool) -> str:
    key = normalize_name(status).replace('/', '_')
    if key == 'CLOSED': return 'closed'
    if terminal or key == 'CANCELLED': return 'other_terminal'
    return 'active'

def fill_trend(start, days, counts):
    return [{'date': start + timedelta(days=i), 'count': counts.get(start + timedelta(days=i), 0)} for i in range(days)]

class DashboardService:
    def __init__(self, db: Session, user):
        self.db = db
        self.user = user
        self.root = is_root_admin(db, user)
        self.permissions = set() if self.root else assigned_permissions(db, user)
        self.unrestricted = is_data_unrestricted(db, user)
        self.clients = None if self.unrestricted else allowed_client_ids(db, user)
        self.scopes = None if self.unrestricted else [(cid, sid) for cid in self.clients for sid in allowed_site_ids(db, user, cid)]
        self.now = datetime.now(timezone.utc)
        self.today = self.now.date()

    def can(self, section):
        if self.root:
            return True
        if section == 'findings':
            return {SECTION_PERMISSIONS['findings'], SECTION_PERMISSIONS['approvals'],
                    SECTION_PERMISSIONS['tickets']}.issubset(self.permissions)
        return SECTION_PERMISSIONS[section] in self.permissions

    def scope(self, client_col, site_col=None):
        if self.unrestricted: return []
        if site_col is None: return [client_col.in_(self.clients)] if self.clients else [false()]
        return [tuple_(client_col, site_col).in_(self.scopes)] if self.scopes else [false()]

    def customer_query(self):
        return select(Client.id.label('id'), Client.name.label('name'), Client.client_code.label('reference'), Client.status.label('status')).where(Client.is_deleted.is_(False), *self.scope(Client.id))

    def ticket_query(self):
        return select(Ticket.id.label('id'), Ticket.title.label('name'), Ticket.ticket_number.label('reference'), Client.name.label('customer'), Ticket.status.label('status'), Ticket.due_date.label('date')).select_from(Ticket).join(Client, Client.id == Ticket.client_id).join(Site, and_(Site.id == Ticket.site_id, Site.client_id == Client.id)).where(Ticket.is_deleted.is_(False), Client.is_deleted.is_(False), Site.is_deleted.is_(False), *self.scope(Ticket.client_id, Ticket.site_id))

    def approval_query(self):
        return select(Inspection.id.label('id'), Inspection.inspection_number.label('name'), Ticket.ticket_number.label('reference'), Client.name.label('customer'), Inspection.status.label('status'), func.date(Inspection.created_at).label('date')).select_from(Inspection).join(Ticket, Ticket.id == Inspection.ticket_id).join(Client, Client.id == Ticket.client_id).join(Site, and_(Site.id == Ticket.site_id, Site.client_id == Client.id)).where(Inspection.is_deleted.is_(False), Ticket.is_deleted.is_(False), Client.is_deleted.is_(False), Site.is_deleted.is_(False), Inspection.status == 'PENDING_ADMIN_REVIEW', *self.scope(Ticket.client_id, Ticket.site_id))

    def asset_query(self):
        return select(Asset.id.label('id'), Asset.name.label('name'), Asset.code.label('reference'), Client.name.label('customer'), func.coalesce(func.nullif(func.trim(Asset.condition), ''), UNKNOWN).label('status')).select_from(Asset).join(Site, Site.id == Asset.site_id).join(Client, Client.id == Site.client_id).where(Asset.is_deleted.is_(False), Site.is_deleted.is_(False), Client.is_deleted.is_(False), *self.scope(Client.id, Site.id))

    def count(self, stmt):
        return int(self.db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)

    def terminal_names(self):
        names = self.db.scalars(select(TicketStatus.name).where(TicketStatus.is_terminal.is_(True))).all()
        return {normalize_name(name).replace('/', '_') for name in names} | {'CLOSED', 'CANCELLED'}

    def ticket_filter(self, stmt, kind, status=None):
        terminal = self.terminal_names()
        normalized = func.upper(func.replace(func.replace(func.replace(func.trim(Ticket.status), ' ', '_'), '.', '_'), '/', '_'))
        if kind == 'active': stmt = stmt.where(normalized.not_in(terminal))
        elif kind == 'closed': stmt = stmt.where(normalized == 'CLOSED')
        elif kind == 'other_terminal': stmt = stmt.where(normalized.in_(terminal - {'CLOSED'}))
        elif kind == 'overdue': stmt = stmt.where(normalized.not_in(terminal), Ticket.due_date < self.today)
        if status is not None: stmt = stmt.where(Ticket.status == status)
        return stmt

    @staticmethod
    def _compact_panels(panel_type, panel_count, indexes, classes):
        """Return None when projection is ambiguous, requiring original JSON."""
        if panel_type is None or panel_type == 'NULL':
            return []
        if panel_type != 'ARRAY':
            return None
        if panel_count == 0:
            return []
        if (not isinstance(indexes, list) or not isinstance(classes, list)
                or len(indexes) != panel_count or len(classes) != panel_count
                or any(isinstance(value, (list, dict)) for value in (*indexes, *classes))):
            return None
        return [{'panel_index': index, 'defect_class': label}
                for index, label in zip(indexes, classes)]

    def _critical_payloads(self, query, ids, *, compact):
        scoped = query.where(Inspection.id.in_(ids)).order_by(None)
        if not compact:
            return self.db.execute(scoped).all()
        report = Inspection.report_details
        def extract(path):
            return type_coerce(func.json_extract(report, path), JSON)
        classification = type_coerce(case(
            (func.json_type(func.json_extract(report, '$.image_classification')) == 'OBJECT',
             func.json_object('defect_class', func.json_extract(report, '$.image_classification.defect_class'))),
            else_=None,
        ), JSON)
        projected = scoped.with_only_columns(
            Inspection.id, Inspection.application_type,
            func.json_type(func.json_extract(report, '$.panels')),
            func.json_length(report, '$.panels'),
            extract('$.panels[*].panel_index'), extract('$.panels[*].defect_class'),
            classification, report['findings_review'],
            Ticket.id, Ticket.ticket_number, Ticket.status, Client.name, Asset.name,
            Inspection.inspection_number, maintain_column_froms=True,
        )
        result, fallback = [], []
        for row in self.db.execute(projected):
            iid, app, panel_type, count, indexes, classes, classification, reviews, *context = row
            panels = self._compact_panels(panel_type, count, indexes, classes)
            if panels is None:
                fallback.append(iid)
            else:
                result.append((iid, app, panels, classification, reviews, *context))
        if fallback:
            result.extend(self.db.execute(scoped.where(Inspection.id.in_(fallback))).all())
        return result

    def _taxonomy(self):
        # Fetch taxonomy metadata once; do not call the per-finding recommendation service.
        defaults = {key.strip().lower(): (label, severity) for key, label, severity in self.db.execute(
            select(DefectClass.ai_key, DefectClass.display_label, DefectClass.default_severity)
            .where(DefectClass.is_active.is_(True)))}
        m = ApplicationDefectClassMapping
        mappings = {(app.strip().lower(), key.strip().lower()): (label, severity, actionable)
                    for app, key, label, severity, actionable in self.db.execute(
            select(DropdownOption.value, DefectClass.ai_key,
                   func.coalesce(m.display_label_override, DefectClass.display_label),
                   func.coalesce(m.default_severity_override, DefectClass.default_severity), m.is_recommendable)
            .select_from(m).join(DefectClass, DefectClass.id == m.defect_class_id)
            .join(DropdownOption, DropdownOption.id == m.application_type_id)
            .where(m.is_active.is_(True), DefectClass.is_active.is_(True),
                   DropdownOption.is_active.is_(True), DropdownOption.dropdown_key == 'application_type'))}
        return defaults, mappings

    def _open_finding_query(self):
        """Scoped inspections that may hold open reviewed findings. Returns (query, mysql)."""
        # Only current, non-deleted inspections on visible, non-terminal tickets.
        # Select JSON fragments rather than the complete report or binary images.
        q = select(Inspection.id, Inspection.application_type,
                   Inspection.report_details['panels'], Inspection.report_details['image_classification'],
                   Inspection.report_details['findings_review'], Ticket.id, Ticket.ticket_number,
                   Ticket.status, Client.name, Asset.name, Inspection.inspection_number).select_from(Inspection).join(
            Ticket, Ticket.id == Inspection.ticket_id).join(Client, Client.id == Ticket.client_id).join(
            Site, and_(Site.id == Ticket.site_id, Site.client_id == Client.id)).join(
            Asset, and_(Asset.id == Inspection.asset_id, Asset.site_id == Site.id)).where(
            Inspection.is_deleted.is_(False), Inspection.report_details.is_not(None),
            Ticket.is_deleted.is_(False), Client.is_deleted.is_(False), Site.is_deleted.is_(False),
            Asset.is_deleted.is_(False), *self.scope(Ticket.client_id, Ticket.site_id))
        q = self.ticket_filter(q, 'active')
        mysql = self.db.get_bind().dialect.name == 'mysql'
        if mysql:
            # JSON_CONTAINS matches review objects inside the array. This is
            # only a candidate filter; Python still determines effective severity.
            q = q.where(or_(*(
                func.json_contains(Inspection.report_details,
                    json.dumps({'review_decision': decision}), '$.findings_review') == 1
                for decision in ('confirmed', 'edited')
            )))
        return q, mysql

    def critical_rows(self, inspection_id=None, panel_index=None, *, include_previews=True, any_severity=False):
        """Critical findings (KPI and drill-down). With any_severity=True the
        single-finding detail lookup accepts open findings of every severity
        (ST-130 site risk drill-down); listing still yields Critical only."""
        defaults, mappings = self._taxonomy()
        q, mysql = self._open_finding_query()
        # Direct detail lookup: the same authorization and severity logic as the KPI.
        # Only a single inspection is read; never sort the JSON projection.
        if inspection_id is not None:
            if include_previews:
                detail_query = q.add_columns(Inspection.report_details['optical_image']).where(Inspection.id == inspection_id)
                row = self.db.execute(detail_query.order_by(None)).one_or_none()
            else:
                # Metadata-only request: the shared scoped query still validates
                # the finding, but no preview is encoded or sent to the browser.
                payloads = self._critical_payloads(q, [inspection_id], compact=mysql)
                row = None
                if payloads:
                    row = (*payloads[0], None)
            if row is not None:
                iid, app, panels, classification, reviews, tid, reference, status, customer, asset, number, optical = row
                records = (reviewed_finding_records if any_severity else critical_finding_records)(
                    panels, classification, reviews, app, defaults, mappings)
                for record in records:
                    if record['panel_index'] != panel_index:
                        continue
                    if any_severity:
                        record = {**record, 'severity': canonical_severity(record['severity'])}
                    source = record['source']
                    yield FindingDetail(inspection_id=iid, inspection_number=number,
                        ticket_id=tid, ticket_number=reference, ticket_status=status,
                        customer=customer, equipment=asset, application_type=app,
                        panel_index=panel_index, is_image_level=record['is_image_level'],
                        finding_name=record['label'], ai_failure_mode=record['ai_failure_mode'],
                        effective_failure_mode=record['effective_failure_mode'],
                        severity=record['severity'], severity_source=record['severity_source'],
                        review_decision=record['review_decision'], review_note=record['review_note'],
                        recommendation_title=record['recommendation_title'],
                        recommendation_text=record['recommendation_text'],
                        thermal_preview=jpeg_preview(source.get('hotspot_image')) if include_previews else None,
                        optical_preview=jpeg_preview(optical if record['is_image_level'] else source.get('optical_image')) if include_previews else None)
                    break
            return
        # Sort only narrow primary keys in MySQL. Sorting projected JSON fragments
        # can exhaust the server sort buffer (MySQL error 1038), even with yield_per.
        id_query = q.with_only_columns(Inspection.id, maintain_column_froms=True).order_by(Inspection.id)
        last_id = None
        while True:
            batch = id_query if last_id is None else id_query.where(Inspection.id > last_id)
            ids = self.db.scalars(batch.limit(CRITICAL_INSPECTION_BATCH_SIZE)).all()
            if not ids:
                break
            # Reapply the same access and active-ticket filters. No SQL ORDER BY
            # on the JSON projection; restore the deterministic order in Python.
            payload = self._critical_payloads(q, ids, compact=mysql)
            by_id = {row[0]: row for row in payload}
            for iid in ids:
                row = by_id.get(iid)
                if row is None:
                    continue
                _, app, panels, classification, reviews, tid, reference, status, customer, asset, _number = row
                for record in critical_finding_records(panels, classification, reviews, app, defaults, mappings):
                    index, label = record['panel_index'], record['label']
                    yield dict(id=uuid5(NAMESPACE_URL, f'thermalai:dashboard:finding:{iid}:{index}'),
                               name=label, reference=reference, customer=customer, status=status,
                               equipment=asset, ticket_id=tid, inspection_id=iid, panel_index=index)
            last_id = ids[-1]
            if len(ids) < CRITICAL_INSPECTION_BATCH_SIZE:
                break

    def finding_detail(self, inspection_id: UUID, panel_index: int, *, include_previews: bool = True,
                       any_severity: bool = False):
        if not self.can('findings'):
            raise HTTPException(403, 'Dashboard section not permitted')
        finding = next(self.critical_rows(inspection_id, panel_index, include_previews=include_previews,
                                          any_severity=any_severity), None)
        if finding is None:
            # Same response for missing, out-of-scope, closed or (critical scope) no longer critical.
            raise HTTPException(404, 'Finding not available' if any_severity else 'Critical finding not available')
        return finding

    # ── ST-130: site risk heatmap ─────────────────────────────────────────────

    def open_findings(self, site_id: UUID | None = None):
        """Yield every open reviewed finding (any severity) in the user's scope.

        "Open" uses the same rule as the Critical findings KPI: engineer
        confirmed or edited, not Normal, on a non-terminal ticket. Ordered by
        inspection, then panel."""
        defaults, mappings = self._taxonomy()
        q, mysql = self._open_finding_query()
        if site_id is not None:
            q = q.where(Site.id == site_id)
        # Batch over narrow primary keys, as critical_rows does (MySQL sort-buffer safety).
        id_query = q.with_only_columns(Inspection.id, maintain_column_froms=True).order_by(Inspection.id)
        last_id = None
        while True:
            batch = id_query if last_id is None else id_query.where(Inspection.id > last_id)
            ids = self.db.scalars(batch.limit(CRITICAL_INSPECTION_BATCH_SIZE)).all()
            if not ids:
                break
            payload = {row[0]: row for row in self._critical_payloads(q, ids, compact=mysql)}
            # Site context per inspection, through the same scoped joins.
            places = {iid: (cid, cname, sid, sname) for iid, cid, cname, sid, sname in self.db.execute(
                q.with_only_columns(Inspection.id, Client.id, Client.name, Site.id, Site.name,
                                    maintain_column_froms=True).where(Inspection.id.in_(ids)).order_by(None))}
            for iid in ids:
                row, place = payload.get(iid), places.get(iid)
                if row is None or place is None:
                    continue
                _, app, panels, classification, reviews, tid, reference, status, _customer, asset, _number = row
                client_id, client_name, site, site_name = place
                for record in reviewed_finding_records(panels, classification, reviews, app, defaults, mappings):
                    index = record['panel_index']
                    yield dict(id=uuid5(NAMESPACE_URL, f'thermalai:dashboard:finding:{iid}:{index}'),
                               name=record['label'], reference=reference, customer=client_name,
                               status=status, equipment=asset, ticket_id=tid, inspection_id=iid,
                               panel_index=index, severity=canonical_severity(record['severity']),
                               client_id=client_id, site_id=site, site_name=site_name)
            last_id = ids[-1]
            if len(ids) < CRITICAL_INSPECTION_BATCH_SIZE:
                break

    def site_risk(self, page: int, page_size: int, client_id: UUID | None = None) -> SiteRiskSummary:
        """Open findings per site × severity, riskiest site first."""
        if not self.can('findings'):
            raise HTTPException(403, 'Dashboard section not permitted')
        sites, customers = {}, {}
        for finding in self.open_findings():
            customers[finding['client_id']] = finding['customer']
            if client_id is not None and finding['client_id'] != client_id:
                continue
            site = sites.setdefault(finding['site_id'], {
                'client_id': finding['client_id'], 'client_name': finding['customer'],
                'site_id': finding['site_id'], 'site_name': finding['site_name'],
                'total': 0, 'counts': {}})
            site['total'] += 1
            site['counts'][finding['severity']] = site['counts'].get(finding['severity'], 0) + 1
        columns = severity_columns(level for site in sites.values() for level in site['counts'])
        ranked = sorted(sites.values(), key=lambda s: risk_sort_key(
            s['counts'], columns, s['client_name'], s['site_name']))
        totals = {column: sum(site['counts'].get(column, 0) for site in ranked) for column in columns}
        start = (page - 1) * page_size
        return SiteRiskSummary(
            generated_at=self.now, restricted_scope=not self.unrestricted,
            severities=columns,
            totals=[{'label': column, 'count': totals[column]} for column in columns],
            total_findings=sum(site['total'] for site in ranked),
            total_sites=len(ranked),
            customers=[{'client_id': cid, 'client_name': name}
                       for cid, name in sorted(customers.items(), key=lambda item: item[1].lower())],
            rows=[{'client_id': s['client_id'], 'client_name': s['client_name'],
                   'site_id': s['site_id'], 'site_name': s['site_name'], 'total': s['total'],
                   'cells': [{'label': column, 'count': s['counts'][column]}
                             for column in columns if s['counts'].get(column)]}
                  for s in ranked[start:start + page_size]],
            page=page, page_size=page_size)

    def summary(self, days: int, heatmap_page: int = 1):
        out = Summary(generated_at=self.now, days=days, restricted_scope=not self.unrestricted, heatmap_page=heatmap_page)
        if self.can('customers'): out.total_customers = self.count(self.customer_query())
        if self.can('tickets'):
            q = self.ticket_query()
            # Use workflow master for ordering and terminal classification, including inactive historical statuses.
            master = {normalize_name(name).replace('/', '_'): (terminal, order) for name, terminal, order in self.db.execute(select(TicketStatus.name, TicketStatus.is_terminal, TicketStatus.sort_order))}
            counts = self.db.execute(q.with_only_columns(Ticket.status, func.count(Ticket.id), maintain_column_froms=True).group_by(Ticket.status)).all()
            rows = [{'label': name, 'count': count, 'group': status_group(name, master.get(normalize_name(name).replace('/', '_'), (False, 0))[0])} for name, count in counts]
            rows.sort(key=lambda r: (master.get(normalize_name(r['label']).replace('/', '_'), (False, 999999))[1], r['label']))
            out.statuses = rows
            out.active_tickets = sum(r['count'] for r in rows if r['group'] == 'active')
            out.closed_tickets = sum(r['count'] for r in rows if r['group'] == 'closed')
            out.other_terminal_tickets = sum(r['count'] for r in rows if r['group'] == 'other_terminal')
            out.overdue_tickets = self.count(self.ticket_filter(q, 'overdue'))
            start = self.today - timedelta(days=days-1)
            day = func.date(Ticket.created_at)
            result = self.db.execute(q.with_only_columns(day, func.count(Ticket.id), maintain_column_froms=True).where(Ticket.created_at >= datetime.combine(start, datetime.min.time()), Ticket.created_at < datetime.combine(self.today + timedelta(days=1), datetime.min.time())).group_by(day)).all()
            from datetime import date
            out.trend = fill_trend(start, days, {date.fromisoformat(str(d)): n for d,n in result})
        if self.can('findings'): out.critical_findings = sum(1 for _ in self.critical_rows())
        if self.can('approvals'): out.pending_approvals = self.count(self.approval_query())
        if self.can('assets'):
            q = self.asset_query()
            sub = q.subquery()
            out.conditions = [{'label': label, 'count': n} for label,n in self.db.execute(select(sub.c.status, func.count()).group_by(sub.c.status).order_by(func.count().desc(), sub.c.status))]
            out.total_assets = sum(r.count for r in out.conditions)
            # Limit the customer heatmap in SQL, while totals cover every visible asset.
            top = list(self.db.scalars(q.with_only_columns(Client.id, maintain_column_froms=True).group_by(Client.id).order_by(func.count(Asset.id).desc(), Client.id).offset((heatmap_page - 1) * 12).limit(12)).all())
            out.heatmap_customer_count = int(self.db.scalar(select(func.count(func.distinct(Site.client_id))).select_from(Asset).join(Site, Site.id == Asset.site_id).join(Client, Client.id == Site.client_id).where(Asset.is_deleted.is_(False), Site.is_deleted.is_(False), Client.is_deleted.is_(False), *self.scope(Client.id, Site.id))) or 0)
            condition = func.coalesce(func.nullif(func.trim(Asset.condition), ''), UNKNOWN)
            groups = self.db.execute(q.with_only_columns(Client.id, Client.name, condition, func.count(Asset.id), maintain_column_froms=True).where(Client.id.in_(top)).group_by(Client.id, Client.name, condition)).all()
            heat = {}
            for cid,name,label,n in groups:
                row = heat.setdefault(cid, {'client_id':cid,'client_name':name,'total':0,'cells':[]})
                row['total'] += n; row['cells'].append({'label':label,'count':n})
            out.heatmap = sorted(heat.values(), key=lambda r: (-r['total'], str(r['client_id'])))
        if self.can('contracts'):
            full = None if self.unrestricted else [cid for cid in self.clients if has_full_client_scope(self.db,self.user,cid)]
            q = select(Contract.currency, func.sum(Contract.annual_value), func.count(Contract.id)).join(Client, Client.id == Contract.client_id).where(Contract.is_deleted.is_(False), Client.is_deleted.is_(False), func.lower(Contract.status)=='active', Contract.start_date <= self.today, Contract.end_date >= self.today)
            if full is not None: q = q.where(Contract.client_id.in_(full))
            out.contract_values = [{'currency': c, 'annual_value': str(v), 'count': n} for c,v,n in self.db.execute(q.group_by(Contract.currency).order_by(Contract.currency))]
        return out

    def details(self, section, kind, status, client_id, page, page_size, site_id=None, severity=None):
        if not self.can('findings' if section == 'site_findings' else section): raise HTTPException(403, 'Dashboard section not permitted')
        if section != 'tickets' and kind != 'all': raise HTTPException(422, 'kind applies only to tickets')
        if status is not None and section not in ('tickets','assets'): raise HTTPException(422, 'status applies only to tickets and assets')
        if client_id is not None and section != 'assets': raise HTTPException(422, 'client_id applies only to assets')
        if (site_id is not None or severity is not None) and section != 'site_findings':
            raise HTTPException(422, 'site_id and severity apply only to site_findings')
        if section == 'site_findings':
            # ST-130 drill-down: open findings of one site, optionally one severity.
            if site_id is None: raise HTTPException(422, 'site_id is required for site_findings')
            start = (page - 1) * page_size
            items, total = [], 0
            for row in self.open_findings(site_id=site_id):
                if severity is not None and row['severity'] != severity:
                    continue
                if start <= total < start + page_size:
                    items.append(row)
                total += 1
            return DetailPage(items=items, total=total, page=page, page_size=page_size)
        if section == 'findings':
            start = (page - 1) * page_size
            items, total = [], 0
            for row in self.critical_rows():
                if start <= total < start + page_size:
                    items.append(row)
                total += 1
            return DetailPage(items=items, total=total, page=page, page_size=page_size)
        if section == 'customers': q = self.customer_query()
        elif section == 'tickets': q = self.ticket_filter(self.ticket_query(),kind,status)
        elif section == 'approvals': q = self.approval_query()
        elif section == 'assets':
            q = self.asset_query()
            if client_id is not None: q = q.where(Client.id == client_id)
            if status is not None: q = q.where(func.coalesce(func.nullif(func.trim(Asset.condition), ''), UNKNOWN) == status)
        else: raise HTTPException(422,'Unsupported section')
        sub = q.subquery()
        total = self.count(q)
        rows = self.db.execute(select(sub).order_by(sub.c.name,sub.c.id).offset((page-1)*page_size).limit(page_size)).mappings().all()
        return DetailPage(items=[dict(row) for row in rows], total=total, page=page, page_size=page_size)
