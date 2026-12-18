"""Seal a released inspection PDF so its checksum can be printed on the sign-off.

The checksum is the SHA-256 of the PDF with the 64-character checksum field
set to zeros. The stored file contains that checksum in the sign-off, so the
value on the page and the value in the release register are the same string.
"""

from __future__ import annotations

import hashlib

CHECKSUM_SLOT = "0" * 64


def embed_released_checksum(pdf_blank: bytes) -> tuple[bytes, str]:
    """Replace the single zero slot with the SHA-256 of the blank PDF."""
    slot = CHECKSUM_SLOT.encode("ascii")
    if pdf_blank.count(slot) != 1:
        raise ValueError(
            "Released PDF must contain the checksum field exactly once."
        )
    checksum = hashlib.sha256(pdf_blank).hexdigest()
    sealed = pdf_blank.replace(slot, checksum.encode("ascii"), 1)
    return sealed, checksum


def verify_released_checksum(pdf: bytes, checksum: str) -> bool:
    """True when blanking the printed checksum and hashing reproduces it."""
    if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
        return False
    token = checksum.encode("ascii")
    if pdf.count(token) != 1:
        return False
    blank = pdf.replace(token, CHECKSUM_SLOT.encode("ascii"), 1)
    return hashlib.sha256(blank).hexdigest() == checksum
