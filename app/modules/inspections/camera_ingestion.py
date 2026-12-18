"""File adapters inspect originals without transcoding. No vendor SDK is loaded."""
import hashlib
import io
import logging
import warnings
from pathlib import Path
from typing import Protocol
from fastapi import HTTPException
from PIL import Image


class CameraAdapter(Protocol):
    name: str
    def supports(self, image: Image.Image) -> bool: ...


class FlirJpeg:
    name = "flir-jpeg"

    def supports(self, image):
        if image.format != "JPEG":
            return False
        blocks = [data for tag, data in getattr(image, "applist", ())
                  if tag == "APP1" and data.startswith(b"FLIR\x00")]
        if not blocks:
            return False
        # C2 optical JPEGs can carry a complete but empty FFF directory.
        # Use only the tested camera profile. Never infer roles from filenames.
        exif = image.getexif()
        if str(exif.get(272, "")).strip().casefold() == "flir c2":
            if image.size == (640, 480) and len(blocks) == 1:
                block = blocks[0]
                if (len(block) == 520 and block.startswith(b"FLIR\x00\x01\x00\x00FFF\x00")
                        and block[32:40] == b"\x00\x00\x00@\x00\x00\x00\x0e"
                        and not any(block[72:])):
                    return False
            if image.size != (320, 240):
                raise ValueError("Unexpected C2 image profile")
            # Reassemble the segmented directory and require an in-bounds
            # raw thermal record (type 1) before accepting the thermal role.
            if len(blocks) > 256 or any(
                len(chunk) <= 8 or chunk[6:8] != bytes((i, len(blocks)-1))
                for i, chunk in enumerate(blocks)
            ):
                raise ValueError("Incomplete C2 JPEG segments")
            data = b"".join(chunk[8:] for chunk in blocks)
            start = int.from_bytes(data[24:28], "big")
            count = int.from_bytes(data[28:32], "big")
            end = start + count * 32
            if (not data.startswith(b"FFF\x00") or start < 64 or
                    not 1 <= count <= 4096 or end > len(data)):
                raise ValueError("Invalid C2 directory")
            for pos in range(start, end, 32):
                if data[pos:pos+2] == b"\x00\x01":
                    offset = int.from_bytes(data[pos+12:pos+16], "big")
                    size = int.from_bytes(data[pos+16:pos+20], "big")
                    if offset >= end and size > 32 and offset + size <= len(data):
                        return True
            raise ValueError("Missing C2 thermal record")
        return any(len(block) > 8 for block in blocks)


ADAPTERS: tuple[CameraAdapter, ...] = (FlirJpeg(),)
FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG",
           ".webp": "WEBP", ".tif": "TIFF", ".tiff": "TIFF"}


def inspect_original(data, ext, thermal):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=[FORMATS[ext]]) as image:
                if image.width * image.height > 25_000_000:
                    raise ValueError("Image exceeds decoding budget")
                adapter = next((a.name for a in ADAPTERS if a.supports(image)), None)
                image.load()
    except Exception as exc:
        raise HTTPException(422, "Unreadable, oversized or unsupported camera image.") from exc
    if thermal and not adapter:
        raise HTTPException(422, "Choose the original FLIR radiometric JPEG.")
    if not thermal and adapter:
        raise HTTPException(422, "Choose a separate visual reference photo.")
    return adapter


def read_pair(thermal, visual):
    originals = []
    for role, file in (("flir", thermal), ("optical", visual)):
        file.file.seek(0)
        data = file.file.read()
        ext = Path(file.filename or "").suffix.lower()
        inspect_original(data, ext, role == "flir")
        originals.append((role, file, ext, data))
    return originals


def verified_upload(*, file_object, object_name, content_type, file_size):
    from app.core.minio_client import upload_file, download_file, delete_file
    file_object.seek(0)
    original = file_object.read()
    file_object.seek(0)
    upload_file(file_object=file_object, object_name=object_name,
                content_type=content_type, file_size=file_size)
    try:
        stored = download_file(object_name)
        if len(stored) != file_size or hashlib.sha256(stored).digest() != hashlib.sha256(original).digest():
            raise HTTPException(502, "Stored image checksum differs. Please retry.")
    except Exception:
        try:
            delete_file(object_name)
        except Exception:
            logging.exception("Could not remove failed upload %s", object_name)
        raise
