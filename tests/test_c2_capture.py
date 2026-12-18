from io import BytesIO
from unittest import TestCase
from fastapi import HTTPException
from PIL import Image
from app.modules.inspections.camera_ingestion import inspect_original


def sample(thermal, truncated=False):
    buf = BytesIO()
    exif = Image.Exif()
    exif[272] = "FLIR C2"
    Image.new("RGB", (320, 240) if thermal else (640, 480)).save(buf, "JPEG", exif=exif)
    raw = buf.getvalue()
    directory = bytearray(512)
    directory[:4] = b"FFF\0"
    directory[27], directory[31] = 64, 14
    if thermal:
        directory[65] = 1
        directory[76:80] = (512).to_bytes(4, "big")
        directory[83] = 64
        if not truncated:
            directory.extend(bytes(64))
    payload = b"FLIR\0\1\0\0" + directory
    return raw[:2] + b"\xff\xe1" + (len(payload)+2).to_bytes(2,"big") + payload + raw[2:]


class TestC2(TestCase):
    def test_roles(self):
        for role in (True, False):
            data = sample(role)
            self.assertEqual(bool(inspect_original(data, ".jpg", role)), role)
            with self.assertRaises(HTTPException) as error:
                inspect_original(data, ".jpg", not role)
            self.assertEqual(error.exception.status_code, 422)

    def test_truncated_record(self):
        with self.assertRaises(HTTPException):
            inspect_original(sample(True, True), ".jpg", True)
