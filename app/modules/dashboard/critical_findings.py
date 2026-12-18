"""Reviewed critical findings, not a physical remediation register."""
from collections.abc import Mapping


def _key(value):
    return value.strip().lower() if isinstance(value, str) else ''


def _index(value):
    try:
        index = int(value)
        return index if index >= 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def critical_finding_records(panels, classification, reviews, application, defaults, mappings):
    """Reviewed findings whose effective severity is Critical (dashboard KPI)."""
    for record in reviewed_finding_records(panels, classification, reviews, application, defaults, mappings):
        if _key(record['severity']) == 'critical':
            yield {**record, 'severity': 'Critical'}


def reviewed_finding_records(panels, classification, reviews, application, defaults, mappings):
    """One row per current reviewed panel (or image-level finding), any severity.

    'severity' is the raw effective severity string ('' when none is known).

    defaults: class key -> (label, severity); mappings: (application, class)
    -> (label, severity, actionable). No recommendation queries per finding.
    An explicit engineer override wins; a matching saved recommendation
    snapshot preserves its severity; otherwise use current configured defaults.
    """
    if not isinstance(reviews, list):
        return
    sources = {}
    if isinstance(panels, list):
        for panel in panels:
            if isinstance(panel, Mapping):
                index = _index(panel.get('panel_index', 0))
                if index is not None:
                    sources[index] = panel
    is_image_level = not sources
    if not sources and isinstance(classification, Mapping) and classification.get('defect_class'):
        sources[0] = classification
    by_index = {}
    for review in reviews:
        if isinstance(review, Mapping):
            index = _index(review.get('panel_index'))
            if index is not None:
                by_index[index] = review
    for index, source in sorted(sources.items()):
        review = by_index.get(index, {})
        if review.get('review_decision') not in ('confirmed', 'edited'):
            continue
        key = _key(review.get('override_defect_class') or source.get('defect_class'))
        if not key or key == 'normal':
            continue
        mapping = mappings.get((_key(application), key))
        if mapping is not None and not mapping[2]:
            continue
        label, default_severity = mapping[:2] if mapping is not None else defaults.get(key, (key.replace('_', ' '), ''))
        snapshot = review.get('recommendation_selection')
        if not isinstance(snapshot, Mapping) or _key(snapshot.get('failure_mode')) != key:
            snapshot = {}
        severity = review.get('override_severity') or snapshot.get('severity') or default_severity
        yield {
            'panel_index': index,
            'label': snapshot.get('failure_mode_label') or label,
            'ai_failure_mode': source.get('defect_class'),
            'effective_failure_mode': key,
            'severity': severity.strip() if isinstance(severity, str) else '',
            'severity_source': 'Engineer override' if review.get('override_severity') else (
                'Saved recommendation' if snapshot.get('severity') else 'Configured default'),
            'review_decision': review['review_decision'],
            'review_note': review.get('review_note') or None,
            'recommendation_title': snapshot.get('title'),
            'recommendation_text': snapshot.get('resolved_text'),
            'is_image_level': is_image_level,
            'source': source,
        }


def reviewed_critical_findings(panels, classification, reviews, application, defaults, mappings):
    """Compatibility iterator for callers that only need index and label."""
    for record in critical_finding_records(panels, classification, reviews, application, defaults, mappings):
        yield record['panel_index'], record['label']


def jpeg_preview(value):
    """Only stored raster previews, not arbitrary URLs or full report content."""
    import base64
    import binascii
    if not isinstance(value, str) or not value or len(value) > 8_000_000:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        return None
    if raw.startswith(b'\xff\xd8\xff'):
        return 'data:image/jpeg;base64,' + value
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'data:image/png;base64,' + value
    return None

