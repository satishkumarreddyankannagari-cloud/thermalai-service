"""Sanitizers used by the ST-030 Inspection integration (AI-COM-09)."""

from __future__ import annotations
from typing import Any


RECOMMENDATION_SAFETY_NOTE = (
    "This recommendation is based on automated (AI) analysis and is advisory "
    "only. Before any action is taken, it must be reviewed by a competent "
    "person and carried out under your own site safety procedures."
)

_UNAPPROVED_AI_TEXT_KEYS = {
    "recommendation", "recommendations", "recommendation_text",
    "recommended_action", "recommended_actions", "suggested_action",
    "suggested_recommendation", "action_recommendation",
    "maintenance_recommendation", "corrective_action", "corrective_actions",
    "narrative", "narrative_text", "narrative_html",
    "narrative_observations", "analysis_summary", "ai_summary",
}


def strip_unapproved_ai_content(value: Any) -> Any:
    """Return a copy without free-form AI narrative/action fields.

    Measurements, classifications, confidence and image metadata are retained.
    The Inspection integration must reconstruct report text from approved
    configuration and recommendation-library content.
    """
    if isinstance(value, dict):
        return {
            key: strip_unapproved_ai_content(item)
            for key, item in value.items()
            if str(key).strip().lower() not in _UNAPPROVED_AI_TEXT_KEYS
        }
    if isinstance(value, list):
        return [strip_unapproved_ai_content(item) for item in value]
    return value


strip_unapproved_ai_recommendations = strip_unapproved_ai_content
