"""ST-130: open-finding severity helpers for the site risk heatmap.

Severity strings come from engineer overrides, saved recommendation snapshots
or the configured defect-class default, so the same level can appear under
different names (e.g. "High" in older data, "Major" in configuration). They
are mapped onto one ordered scale so every site is ranked consistently.
"""
from collections.abc import Iterable

# Most severe first. Names follow the defect-class configuration.
SEVERITY_LEVELS: tuple[str, ...] = ("Critical", "Major", "Minor", "Advisory")
UNCLASSIFIED = "Unclassified"

_ALIASES = {level.lower(): level for level in SEVERITY_LEVELS} | {
    "high": "Major",
    "medium": "Minor",
    "moderate": "Minor",
    "low": "Advisory",
}


def canonical_severity(value: str | None) -> str:
    """Map a raw severity onto the shared scale; unknown names are kept readable."""
    text = (value or "").strip()
    if not text:
        return UNCLASSIFIED
    key = text.lower().replace("_", " ")
    return _ALIASES.get(key, key.title())


def severity_columns(seen: Iterable[str]) -> list[str]:
    """Heatmap columns: the standard levels, then any other observed level
    (alphabetical), then Unclassified. Standard levels always appear so the
    grid keeps the same shape across pages and filters."""
    seen = set(seen)
    extras = sorted(seen - set(SEVERITY_LEVELS) - {UNCLASSIFIED})
    columns = [*SEVERITY_LEVELS, *extras]
    if UNCLASSIFIED in seen:
        columns.append(UNCLASSIFIED)
    return columns


def risk_sort_key(counts: dict[str, int], columns: list[str], client_name: str, site_name: str):
    """Riskiest first: more Critical, then more Major, and so on; then by name."""
    return (*(-counts.get(column, 0) for column in columns),
            client_name.lower(), site_name.lower())
