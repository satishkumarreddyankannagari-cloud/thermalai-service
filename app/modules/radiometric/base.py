"""Common contract for radiometric (temperature-bearing) camera adapters.

Every camera vendor adapter reads its own file format and returns the same
result: a float32 temperature matrix in degrees Celsius plus camera metadata.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np

METADATA_FIELDS = (
    "camera_make",
    "camera_model",
    "captured_at",
    "emissivity",
    "reflected_temperature_c",
    "ambient_temperature_c",
    "distance_m",
    "relative_humidity_pct",
    "window_temperature_c",
    "window_transmission",
    "gps_latitude",
    "gps_longitude",
)


class UnsupportedRadiometricImageError(ValueError):
    """The file is not a radiometric image that an adapter can read."""


@dataclass(frozen=True)
class RadiometricResult:
    adapter: str
    matrix_c: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.matrix_c.dtype != np.float32 or self.matrix_c.ndim != 2:
            raise ValueError("matrix_c must be a 2-D float32 array in degrees Celsius.")
        missing = [key for key in METADATA_FIELDS if key not in self.metadata]
        if missing:
            raise ValueError(f"Metadata is missing keys: {', '.join(missing)}")


class RadiometricAdapter(ABC):
    name: str

    @abstractmethod
    def can_read(self, path: str) -> bool:
        """Return True when this adapter recognises the file as its camera format."""

    @abstractmethod
    def extract(self, path: str) -> RadiometricResult:
        """Read temperatures and metadata. Raise UnsupportedRadiometricImageError on bad input."""
