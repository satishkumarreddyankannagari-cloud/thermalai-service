"""Selects the radiometric adapter that can read a given file."""

from __future__ import annotations

from app.modules.radiometric.base import (
    RadiometricAdapter,
    RadiometricResult,
    UnsupportedRadiometricImageError,
)
from app.modules.radiometric.flir_adapter import FlirRadiometricAdapter

_ADAPTERS: tuple[RadiometricAdapter, ...] = (FlirRadiometricAdapter(),)


def extract_radiometric(path: str) -> RadiometricResult:
    for adapter in _ADAPTERS:
        if adapter.can_read(path):
            return adapter.extract(path)
    raise UnsupportedRadiometricImageError(
        "Not a supported radiometric image. Upload the original FLIR radiometric JPG from the camera."
    )
