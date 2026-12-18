"""
ai_service_config.py  —  Maps AI service keys to their base URLs.

Service URLs live ONLY in .env — never in the DB, never sent to the frontend.
The frontend calls one endpoint on the main backend; this module decides
internally which AI service to proxy the request to.

To add a new algorithm:
  1. Add its URL to .env:  ELECTRIC_AI_BASE_URL=http://localhost:8003
  2. Add its key here:     "electric": os.getenv("ELECTRIC_AI_BASE_URL", "")
  3. Configure an application type through the application-types API:
     dropdown_key="application_type", value="ELECTRICAL PANEL",
     ai_service_key="electric", allowed_image_types="flir"

ELECTRICAL PANEL is a ThermalNXG exception: InspectionService proxies it to
the service's /predict endpoint. Other electric application types use the
standard analyze path below.
"""

import os

# Maps service_key (stored in common_config_options.ai_service_key)
# → base URL of the corresponding AI service (read from .env only)
SERVICE_URL_MAP: dict[str, str] = {
    "solar":       os.getenv("SOLAR_AI_BASE_URL",       "http://localhost:8002"),
    "electric":    os.getenv("ELECTRIC_AI_BASE_URL",    "http://localhost:8003"),
    "transformer": os.getenv("TRANSFORMER_AI_BASE_URL", "http://localhost:8004"),
    "joints":      os.getenv("JOINTS_AI_BASE_URL", os.getenv("THERMAL_AI_BASE_URL", "")),
}

# Maps service_key → the analyze path on that AI service
# Pattern: /api/{service_key}/analyze/{image_type}
# e.g. solar + flir  → /api/solar/analyze/flir
#      electric + optical → /api/electric/analyze/optical
#      ELECTRICAL PANEL + electric → /predict (handled by InspectionService)
ANALYZE_PATH_TEMPLATE = "/api/{service_key}/analyze/{image_type}"
