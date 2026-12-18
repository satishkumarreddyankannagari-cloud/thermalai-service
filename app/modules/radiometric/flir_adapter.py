"""FLIR radiometric JPEG (R-JPEG) adapter.

Reads the raw sensor grid and calibration tags with ExifTool and converts the
raw values to degrees Celsius. The conversion matches the reference pipeline in
thermalai-updated/thermalai/flir.py, but the grid is returned at native sensor
resolution (no 4x upscale).
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
from datetime import datetime
from typing import Any

import numpy as np
from PIL import Image

from app.modules.radiometric.base import (
    RadiometricAdapter,
    RadiometricResult,
    UnsupportedRadiometricImageError,
)

_EXIF_TAGS = [
    "Make",
    "Model",
    "DateTimeOriginal",
    "GPSLatitude#",
    "GPSLongitude#",
    "RawThermalImageType",
    "Emissivity",
    "SubjectDistance",
    "AtmosphericTemperature",
    "ReflectedApparentTemperature",
    "IRWindowTemperature",
    "IRWindowTransmission",
    "RelativeHumidity",
    "PlanckR1",
    "PlanckB",
    "PlanckF",
    "PlanckO",
    "PlanckR2",
]

# Calibration values needed for the conversion. Without them we cannot produce
# correct temperatures, so their absence is an error rather than a guessed value.
_REQUIRED_CALIBRATION = (
    "Emissivity",
    "SubjectDistance",
    "AtmosphericTemperature",
    "ReflectedApparentTemperature",
    "IRWindowTemperature",
    "IRWindowTransmission",
    "RelativeHumidity",
    "PlanckR1",
    "PlanckB",
    "PlanckF",
    "PlanckO",
    "PlanckR2",
)


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().split()[0])
    except (ValueError, IndexError):
        return None


def _to_iso_timestamp(value: Any) -> str | None:
    if not value:
        return None
    # ExifTool adds fractional seconds and a UTC offset, e.g. "2021:06:04 11:33:30.523+00:00".
    try:
        return datetime.strptime(str(value).strip()[:19], "%Y:%m:%d %H:%M:%S").isoformat()
    except ValueError:
        return None


def raw_to_celsius(
    raw: np.ndarray,
    *,
    emissivity: float,
    distance: float,
    reflected: float,
    atmosphere: float,
    window: float,
    transmission: float,
    humidity: float,
    pr1: float,
    pb: float,
    pf: float,
    po: float,
    pr2: float,
) -> np.ndarray:
    """FLIR raw sensor values to Celsius (same formula as thermalai-updated flir.py)."""
    raw = np.asarray(raw, dtype=np.float64)
    ata1, ata2, atb1, atb2, atx = 0.006569, 0.01262, -0.002276, -0.00667, 1.9
    window_emission = 1.0 - transmission
    window_reflection = 0.0
    humidity_abs = (humidity / 100.0) * np.exp(
        1.5587 + 0.06939 * atmosphere - 0.00027816 * atmosphere**2 + 0.00000068455 * atmosphere**3
    )
    tau = atx * np.exp(-np.sqrt(distance / 2.0) * (ata1 + atb1 * np.sqrt(humidity_abs))) + (1.0 - atx) * np.exp(
        -np.sqrt(distance / 2.0) * (ata2 + atb2 * np.sqrt(humidity_abs))
    )

    def radiance(temp_c: float) -> float:
        return pr1 / (pr2 * (np.exp(pb / (temp_c + 273.15)) - pf)) - po

    reflected_radiance = radiance(reflected)
    atmosphere_radiance = radiance(atmosphere)
    window_radiance = radiance(window)
    raw_object = (
        raw / emissivity / tau / transmission / tau
        - (1.0 - tau) / emissivity / tau * atmosphere_radiance
        - (1.0 - tau) / emissivity / tau / transmission / tau * atmosphere_radiance
        - window_emission / emissivity / tau / transmission * window_radiance
        - (1.0 - emissivity) / emissivity * reflected_radiance
        - window_reflection / emissivity / tau / transmission * reflected_radiance
    )
    return pb / np.log(pr1 / (pr2 * (raw_object + po)) + pf) - 273.15


class FlirRadiometricAdapter(RadiometricAdapter):
    name = "flir"

    def _run(self, args: list[str], path: str) -> bytes:
        tool = shutil.which("exiftool")
        if tool is None:
            raise RuntimeError(
                "ExifTool is not installed on the server, so radiometric extraction is unavailable."
            )
        return subprocess.run(
            [tool, *args, path], capture_output=True, check=True, timeout=120
        ).stdout

    def _tags(self, path: str, tags: list[str]) -> dict[str, Any]:
        # Text output matches the reference pipeline; "#" gives GPS as decimal degrees.
        return json.loads(self._run(["-j", *[f"-{t}" for t in tags]], path))[0]

    def can_read(self, path: str) -> bool:
        try:
            tags = self._tags(path, ["Make"])
        except (subprocess.SubprocessError, json.JSONDecodeError, IndexError, OSError):
            return False
        return "FLIR" in str(tags.get("Make", "")).upper()

    def extract(self, path: str) -> RadiometricResult:
        try:
            tags = self._tags(path, _EXIF_TAGS)
            image_type = str(tags.get("RawThermalImageType", "")).upper().strip()
            thermal_bytes = self._run(["-RawThermalImage", "-b"], path)
        except (subprocess.SubprocessError, json.JSONDecodeError, IndexError, OSError) as exc:
            raise UnsupportedRadiometricImageError(
                "This file could not be read as a FLIR radiometric image."
            ) from exc

        if not thermal_bytes:
            raise UnsupportedRadiometricImageError(
                "No radiometric thermal data was found. Upload the original FLIR JPG from the camera."
            )

        missing = [t for t in _REQUIRED_CALIBRATION if _to_float(tags.get(t)) is None]
        if missing:
            raise UnsupportedRadiometricImageError(
                "Required calibration values are missing from the file: " + ", ".join(missing)
            )

        try:
            thermal = np.array(Image.open(io.BytesIO(thermal_bytes)))
        except OSError as exc:
            raise UnsupportedRadiometricImageError("The embedded thermal data could not be decoded.") from exc

        if image_type != "TIFF":
            # Non-TIFF raw data is stored big-endian; swap bytes to little-endian values.
            thermal = thermal.astype(np.uint16)
            thermal = ((thermal >> 8) | ((thermal & 0x00FF) << 8)).astype(np.float64)
        else:
            thermal = thermal.astype(np.float64)

        cal = {t: _to_float(tags.get(t)) for t in _REQUIRED_CALIBRATION}
        celsius = raw_to_celsius(
            thermal,
            emissivity=cal["Emissivity"],
            distance=cal["SubjectDistance"],
            reflected=cal["ReflectedApparentTemperature"],
            atmosphere=cal["AtmosphericTemperature"],
            window=cal["IRWindowTemperature"],
            transmission=cal["IRWindowTransmission"],
            humidity=cal["RelativeHumidity"],
            pr1=cal["PlanckR1"],
            pb=cal["PlanckB"],
            pf=cal["PlanckF"],
            po=cal["PlanckO"],
            pr2=cal["PlanckR2"],
        )

        metadata = {
            "camera_make": str(tags["Make"]).strip() if tags.get("Make") else None,
            "camera_model": str(tags["Model"]).strip() if tags.get("Model") else None,
            "captured_at": _to_iso_timestamp(tags.get("DateTimeOriginal")),
            "emissivity": cal["Emissivity"],
            "reflected_temperature_c": cal["ReflectedApparentTemperature"],
            "ambient_temperature_c": cal["AtmosphericTemperature"],
            "distance_m": cal["SubjectDistance"],
            "relative_humidity_pct": cal["RelativeHumidity"],
            "window_temperature_c": cal["IRWindowTemperature"],
            "window_transmission": cal["IRWindowTransmission"],
            "gps_latitude": _to_float(tags.get("GPSLatitude")),
            "gps_longitude": _to_float(tags.get("GPSLongitude")),
        }
        return RadiometricResult(
            adapter=self.name,
            matrix_c=celsius.astype(np.float32),
            metadata=metadata,
        )
