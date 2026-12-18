from io import BytesIO
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from PIL import Image
from app.modules.inspections.pair_review import review_pair


def image(role, number, time="2026:12:14 14:00:01", serial="C123", model="FLIR C2"):
    buf = BytesIO()
    exif = Image.Exif()
    exif[272] = model
    if time:
        exif[306] = time
    if serial:
        exif[42033] = serial
    Image.new("RGB", (8, 8)).save(buf, "JPEG", exif=exif)
    return role, SimpleNamespace(filename=f"FLIR{number}.jpg"), ".jpg", buf.getvalue()


def test_timestamp():
    pair = [image("flir", 1), image("optical", 2)]
    assert review_pair(pair, True, False)["pairing_method"] == "timestamp"
    with pytest.raises(HTTPException):
        review_pair(pair, False, True)


@pytest.mark.parametrize("kwargs,warning", [
    (dict(serial="C456"), "serial"),
    (dict(model="Other"), "models"),
    (dict(time=None, serial=None), "Consecutive"),
    (dict(time="2026:12:14 14:00:03"), "times differ"),
])
def test_conflicts_require_review(kwargs, warning):
    pair = [image("flir", 1), image("optical", 2, **kwargs)]
    with pytest.raises(HTTPException) as err:
        review_pair(pair, True, False)
    assert err.value.status_code == 409 and warning in err.value.detail
    result = review_pair(pair, True, True)
    assert result["warning_acknowledged"] and warning in result["pairing_warning"]
    assert "C123" not in str(result)


def test_missing_metadata():
    pair = [image("flir", 1), image("optical", 7, time=None)]
    assert review_pair(pair, True, True)["pairing_method"] == "none"
    assert review_pair([], True, True)["pairing_method"] == "unknown"
