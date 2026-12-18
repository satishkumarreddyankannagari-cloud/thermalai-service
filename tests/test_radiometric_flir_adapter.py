import io

import numpy as np
import pytest
from PIL import Image

from app.modules.radiometric import flir_adapter
from app.modules.radiometric.base import UnsupportedRadiometricImageError
from app.modules.radiometric.flir_adapter import FlirRadiometricAdapter, raw_to_celsius
from app.modules.radiometric.registry import extract_radiometric

CALIBRATION = {
    "Make": "FLIR Systems AB",
    "Model": "FLIR C2",
    "RawThermalImageType": "TIFF",
    "Emissivity": 0.95,
    "SubjectDistance": 1.0,
    "AtmosphericTemperature": 20.0,
    "ReflectedApparentTemperature": 20.0,
    "IRWindowTemperature": 20.0,
    "IRWindowTransmission": 1.0,
    "RelativeHumidity": 50.0,
    "PlanckR1": 21106.77,
    "PlanckB": 1501.0,
    "PlanckF": 1.0,
    "PlanckO": -7340.0,
    "PlanckR2": 0.012545258,
}


def _raw_png_bytes(values: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(values.astype(np.uint16)).save(buffer, format="TIFF")
    return buffer.getvalue()


def test_extract_returns_float32_native_grid_with_null_optional_metadata(monkeypatch):
    raw = np.full((4, 6), 14000, dtype=np.uint16)
    adapter = FlirRadiometricAdapter()
    monkeypatch.setattr(adapter, "_tags", lambda path, tags: dict(CALIBRATION))
    monkeypatch.setattr(adapter, "_run", lambda args, path: _raw_png_bytes(raw))

    result = adapter.extract("unused.jpg")

    assert result.matrix_c.dtype == np.float32
    assert result.matrix_c.shape == (4, 6)
    expected = raw_to_celsius(
        raw,
        emissivity=0.95, distance=1.0, reflected=20.0, atmosphere=20.0,
        window=20.0, transmission=1.0, humidity=50.0,
        pr1=21106.77, pb=1501.0, pf=1.0, po=-7340.0, pr2=0.012545258,
    )
    np.testing.assert_allclose(result.matrix_c, expected.astype(np.float32), rtol=1e-6)
    assert result.metadata["captured_at"] is None
    assert result.metadata["gps_latitude"] is None
    assert result.metadata["gps_longitude"] is None


def test_timestamp_with_fraction_and_offset_is_parsed():
    assert flir_adapter._to_iso_timestamp("2021:06:04 11:33:30.523+00:00") == "2021-06-04T11:33:30"
    assert flir_adapter._to_iso_timestamp(None) is None


def test_missing_calibration_is_rejected_instead_of_guessed(monkeypatch):
    tags = {k: v for k, v in CALIBRATION.items() if k != "PlanckR1"}
    adapter = FlirRadiometricAdapter()
    monkeypatch.setattr(adapter, "_tags", lambda path, names: dict(tags))
    monkeypatch.setattr(adapter, "_run", lambda args, path: _raw_png_bytes(np.ones((2, 2))))

    with pytest.raises(UnsupportedRadiometricImageError, match="PlanckR1"):
        adapter.extract("unused.jpg")


def test_non_flir_file_is_not_accepted(monkeypatch):
    monkeypatch.setattr(FlirRadiometricAdapter, "_tags", lambda self, path, names: {"Make": "Canon"})

    with pytest.raises(UnsupportedRadiometricImageError):
        extract_radiometric("unused.jpg")


def test_missing_exiftool_is_reported_as_runtime_error(monkeypatch):
    monkeypatch.setattr(flir_adapter.shutil, "which", lambda name: None)

    with pytest.raises(RuntimeError, match="ExifTool is not installed"):
        FlirRadiometricAdapter()._run(["-j"], "unused.jpg")
