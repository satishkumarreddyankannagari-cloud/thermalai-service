from uuid import UUID


class AssetSeverityResolver:
    """Adapter boundary for the inspection/report module.

    The report contract is still being developed. Until its authoritative
    severity field and report-finalization rules are confirmed, this resolver
    deliberately returns NO_DATA rather than inferring severity from asset
    condition, criticality, health_score, or ticket status.
    """

    def get_latest_severity(self, asset_id: UUID) -> dict:
        return {
            "severity": "NO_DATA",
            "severity_updated_at": None,
            "source_report_id": None,
        }
