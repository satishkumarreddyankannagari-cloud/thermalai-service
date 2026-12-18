"""Pure image metadata extraction and thermal/optical pairing logic.

This module intentionally has no FastAPI, SQLAlchemy, MinIO, or application-model
imports. It can be called from an upload-session service after files have been
staged, and its camera-specific rules can be changed without touching the API,
database, or frontend layers.

Current camera profile:
- FLIR C2 thermal JPEG: 320x240
- FLIR C2 visual/optical JPEG: 640x480
- Capture timestamp: EXIF DateTimeOriginal, then DateTimeDigitized, then DateTime

The FLIR C2 dimensions are based on the sample set supplied for ST-068/ST-069.
Do not treat them as universal FLIR rules. Add/adjust a camera profile after the
business team provides representative production samples.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Iterable, Sequence

from PIL import Image, UnidentifiedImageError


class ImageType(str, Enum):
    FLIR = "flir"
    OPTICAL = "optical"
    UNKNOWN = "unknown"


class ImageMetadataExtractionError(ValueError):
    """Raised when an input cannot be read as an image."""


@dataclass(frozen=True)
class ImageMetadata:
    """Metadata required by the pairing engine for one image.

    file_id is optional so this module can be used before database persistence.
    In the upload flow, pass the FileMaster UUID after the staged file record has
    been created.
    """

    file_name: str
    image_type: ImageType
    captured_at: datetime | None = None
    timestamp_source: str | None = None
    sequence_prefix: str | None = None
    sequence_number: int | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    width: int | None = None
    height: int | None = None
    orientation: int | None = None
    classification_source: str | None = None
    file_id: str | None = None

    @property
    def identity(self) -> str:
        """Stable identity inside one pairing call."""
        return self.file_id or self.file_name

    def to_dict(self) -> dict:
        """Return a JSON-friendly representation."""
        data = asdict(self)
        data["image_type"] = self.image_type.value
        data["captured_at"] = (
            self.captured_at.isoformat() if self.captured_at else None
        )
        return data


@dataclass(frozen=True)
class ImagePair:
    pair_id: str
    thermal: ImageMetadata
    optical: ImageMetadata
    matched_by: str
    confidence: str

    def to_dict(self) -> dict:
        return {
            "pair_id": self.pair_id,
            "thermal": self.thermal.to_dict(),
            "optical": self.optical.to_dict(),
            "matched_by": self.matched_by,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class UnmatchedImage:
    image: ImageMetadata
    reason: str

    def to_dict(self) -> dict:
        return {"image": self.image.to_dict(), "reason": self.reason}


@dataclass(frozen=True)
class AmbiguousMatch:
    files: tuple[ImageMetadata, ...]
    reason: str
    matching_by: str

    def to_dict(self) -> dict:
        return {
            "files": [item.to_dict() for item in self.files],
            "reason": self.reason,
            "matching_by": self.matching_by,
        }


@dataclass(frozen=True)
class PairingResult:
    total_files: int
    pairs: tuple[ImagePair, ...]
    unmatched_files: tuple[UnmatchedImage, ...]
    ambiguous_matches: tuple[AmbiguousMatch, ...]

    def to_dict(self) -> dict:
        return {
            "summary": {
                "total_files": self.total_files,
                "matched_pairs": len(self.pairs),
                "matched_files": len(self.pairs) * 2,
                "unmatched_files": len(self.unmatched_files),
                "ambiguous_groups": len(self.ambiguous_matches),
            },
            "pairs": [pair.to_dict() for pair in self.pairs],
            "unmatched_files": [item.to_dict() for item in self.unmatched_files],
            "ambiguous_matches": [item.to_dict() for item in self.ambiguous_matches],
        }


@dataclass(frozen=True)
class PairingConfig:
    """Pairing rules; camera-specific rules stay isolated in this config.

    Timestamp matching is exact by default. EXIF DateTime fields in the supplied
    samples have one-second precision and no timezone offset, so this module
    preserves them as naive camera-local datetimes. No timezone conversion is
    performed.

    Sequence fallback is deliberately explicit/configurable. The provisional
    FLIR C2 sample convention is thermal frame N followed by optical frame N+1.
    The business team should confirm this convention before production rollout.
    """

    enable_timestamp_matching: bool = True
    enable_sequence_matching: bool = True
    sequence_delta: int = 1
    sequence_first_type: ImageType = ImageType.FLIR
    sequence_second_type: ImageType = ImageType.OPTICAL
    require_same_sequence_prefix: bool = True
    require_same_camera_model_when_both_known: bool = True


# EXIF tag IDs from the EXIF specification.
_EXIF_DATETIME = 306
_EXIF_DATETIME_ORIGINAL = 36867
_EXIF_DATETIME_DIGITIZED = 36868
_EXIF_ORIENTATION = 274
_EXIF_MAKE = 271
_EXIF_MODEL = 272
_EXIF_EXIF_IFD = 34665

_THERMAL_NAME_RE = re.compile(r"thermal|therm|infrared", re.I)
_OPTICAL_NAME_RE = re.compile(r"optical|visual|visible|rgb", re.I)


def _as_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip("\x00 ") or None
    text = str(value).strip()
    return text or None


def _parse_exif_datetime(value: object) -> datetime | None:
    text = _as_text(value)
    if not text:
        return None
    # EXIF standard form: YYYY:MM:DD HH:MM:SS. Also accept ISO timestamps
    # emitted by some non-FLIR cameras. Keep timezone-naive values naive.
    candidates = ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S")
    for fmt in candidates:
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
        return parsed
    except ValueError:
        return None


def _read_exif_values(image: Image.Image) -> dict[int, object]:
    """Read root and standard EXIF IFD tags without decoding image pixels."""
    values: dict[int, object] = {}
    try:
        root = image.getexif()
        values.update(dict(root.items()))
        try:
            exif_ifd = root.get_ifd(_EXIF_EXIF_IFD)
            values.update(dict(exif_ifd.items()))
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
    except (AttributeError, OSError, ValueError):
        pass
    return values


def _extract_sequence(file_name: str) -> tuple[str | None, int | None]:
    stem = Path(file_name).stem
    split_at = len(stem)
    while split_at > 0 and stem[split_at - 1].isdigit():
        split_at -= 1

    if split_at == len(stem):
        return None, None

    prefix_text = stem[:split_at]
    number_text = stem[split_at:]
    prefix = re.sub(r"[^A-Za-z0-9]+", "_", prefix_text).strip("_").upper()
    return prefix or None, int(number_text)


def _classify_image(
    file_name: str,
    make: str | None,
    model: str | None,
    width: int,
    height: int,
) -> tuple[ImageType, str | None]:
    """Classify only when there is positive evidence; otherwise return UNKNOWN."""
    name = Path(file_name).stem
    if _THERMAL_NAME_RE.search(name):
        return ImageType.FLIR, "filename_token"
    if _OPTICAL_NAME_RE.search(name):
        return ImageType.OPTICAL, "filename_token"

    normalized_make = (make or "").casefold()
    normalized_model = (model or "").casefold()
    if "flir" in normalized_make and normalized_model.strip() == "flir c2":
        if (width, height) == (320, 240):
            return ImageType.FLIR, "flir_c2_resolution_profile"
        if (width, height) == (640, 480):
            return ImageType.OPTICAL, "flir_c2_resolution_profile"

    # Deliberately do not classify from the word FLIR alone: both thermal and
    # visual images from a FLIR C2 camera use filenames such as FLIR2403.jpg.
    return ImageType.UNKNOWN, None


def extract_image_metadata(
    source: str | Path | bytes | bytearray | BinaryIO,
    *,
    file_name: str | None = None,
    file_id: str | None = None,
) -> ImageMetadata:
    """Extract pairing metadata from an image path, bytes, or binary stream.

    Pillow reads the JPEG header and EXIF blocks; this function does not load
    the full pixel array. For bytes/file streams, provide file_name to retain
    the original client filename used for sequence extraction.
    """
    display_name = file_name
    if display_name is None:
        if isinstance(source, (str, Path)):
            display_name = Path(source).name
        else:
            display_name = Path(getattr(source, "name", "uploaded-image")).name

    image_source: object = source
    if isinstance(source, (bytes, bytearray)):
        image_source = BytesIO(source)

    original_position = None
    if hasattr(image_source, "tell") and hasattr(image_source, "seek"):
        try:
            original_position = image_source.tell()  # type: ignore[union-attr]
            image_source.seek(0)  # type: ignore[union-attr]
        except (OSError, ValueError):
            original_position = None

    try:
        with Image.open(image_source) as image:  # type: ignore[arg-type]
            width, height = image.size
            values = _read_exif_values(image)
    except (UnidentifiedImageError, OSError, ValueError, TypeError) as exc:
        raise ImageMetadataExtractionError(
            f"Cannot read image metadata for '{display_name}': {exc}"
        ) from exc
    finally:
        if original_position is not None:
            try:
                image_source.seek(original_position)  # type: ignore[union-attr]
            except (OSError, ValueError):
                pass

    make = _as_text(values.get(_EXIF_MAKE))
    model = _as_text(values.get(_EXIF_MODEL))

    captured_at = None
    timestamp_source = None
    for tag, source_name in (
        (_EXIF_DATETIME_ORIGINAL, "DateTimeOriginal"),
        (_EXIF_DATETIME_DIGITIZED, "DateTimeDigitized"),
        (_EXIF_DATETIME, "DateTime"),
    ):
        candidate = _parse_exif_datetime(values.get(tag))
        if candidate is not None:
            captured_at = candidate
            timestamp_source = source_name
            break

    image_type, classification_source = _classify_image(
        display_name, make, model, width, height
    )
    sequence_prefix, sequence_number = _extract_sequence(display_name)

    orientation_value = values.get(_EXIF_ORIENTATION)
    try:
        orientation = int(orientation_value) if orientation_value is not None else None
    except (TypeError, ValueError):
        orientation = None

    return ImageMetadata(
        file_name=display_name,
        image_type=image_type,
        captured_at=captured_at,
        timestamp_source=timestamp_source,
        sequence_prefix=sequence_prefix,
        sequence_number=sequence_number,
        camera_make=make,
        camera_model=model,
        width=width,
        height=height,
        orientation=orientation,
        classification_source=classification_source,
        file_id=file_id,
    )


class ImagePairingService:
    """Deterministic pairing engine for thermal and optical inspection images."""

    def __init__(self, config: PairingConfig | None = None) -> None:
        self.config = config or PairingConfig()

    def pair_images(self, images: Iterable[ImageMetadata]) -> PairingResult:
        items = list(images)
        identities = [item.identity for item in items]
        if len(identities) != len(set(identities)):
            raise ValueError("Each image must have a unique file_id or file_name.")

        pairs: list[tuple[ImageMetadata, ImageMetadata, str, str]] = []
        ambiguous: list[AmbiguousMatch] = []
        paired_ids: set[str] = set()
        blocked_ids: set[str] = set()

        if self.config.enable_timestamp_matching:
            timestamp_groups: dict[datetime, list[ImageMetadata]] = {}
            for item in items:
                if item.captured_at is not None and item.image_type != ImageType.UNKNOWN:
                    timestamp_groups.setdefault(item.captured_at, []).append(item)

            for timestamp, group in sorted(
                timestamp_groups.items(), key=lambda x: x[0].isoformat()
            ):
                thermal = [x for x in group if x.image_type == ImageType.FLIR]
                optical = [x for x in group if x.image_type == ImageType.OPTICAL]
                if thermal and optical:
                    if len(thermal) == 1 and len(optical) == 1:
                        pairs.append((thermal[0], optical[0], "timestamp", "high"))
                        paired_ids.update((thermal[0].identity, optical[0].identity))
                    else:
                        candidate_files = tuple(
                            sorted(group, key=lambda x: (x.file_name.casefold(), x.identity))
                        )
                        ambiguous.append(
                            AmbiguousMatch(
                                files=candidate_files,
                                reason=f"Multiple compatible images share capture timestamp {timestamp.isoformat()}",
                                matching_by="timestamp",
                            )
                        )
                        blocked_ids.update(x.identity for x in group)

        if self.config.enable_sequence_matching:
            sequence_pairs, sequence_ambiguous = self._pair_by_sequence(
                items,
                excluded_ids=paired_ids | blocked_ids,
            )
            for thermal, optical in sequence_pairs:
                pairs.append((thermal, optical, "filename_sequence", "review"))
                paired_ids.update((thermal.identity, optical.identity))
            ambiguous.extend(sequence_ambiguous)
            for group in sequence_ambiguous:
                blocked_ids.update(item.identity for item in group.files)

        # Stable output order independent of upload order.
        pairs.sort(
            key=lambda x: (
                x[0].captured_at.isoformat() if x[0].captured_at else "9999-12-31T23:59:59",
                x[0].sequence_prefix or "",
                x[0].sequence_number if x[0].sequence_number is not None else -1,
                x[0].file_name.casefold(),
            )
        )
        pair_results = tuple(
            ImagePair(
                pair_id=f"PAIR-{index:04d}",
                thermal=thermal,
                optical=optical,
                matched_by=matched_by,
                confidence=confidence,
            )
            for index, (thermal, optical, matched_by, confidence) in enumerate(pairs, 1)
        )

        ambiguous_file_ids = {
            item.identity for group in ambiguous for item in group.files
        }
        unmatched: list[UnmatchedImage] = []
        for item in sorted(items, key=lambda x: (x.file_name.casefold(), x.identity)):
            if item.identity in paired_ids or item.identity in ambiguous_file_ids:
                continue
            if item.image_type == ImageType.UNKNOWN:
                reason = "IMAGE_TYPE_UNKNOWN"
            elif item.captured_at is None and item.sequence_number is None:
                reason = "NO_CAPTURE_TIMESTAMP_OR_FILENAME_SEQUENCE"
            else:
                reason = "NO_COMPATIBLE_COUNTERPART"
            unmatched.append(UnmatchedImage(image=item, reason=reason))

        return PairingResult(
            total_files=len(items),
            pairs=pair_results,
            unmatched_files=tuple(unmatched),
            ambiguous_matches=tuple(ambiguous),
        )

    def _pair_by_sequence(
        self,
        images: Sequence[ImageMetadata],
        *,
        excluded_ids: set[str],
    ) -> tuple[list[tuple[ImageMetadata, ImageMetadata]], list[AmbiguousMatch]]:
        """Apply a configurable N -> N+delta filename-sequence rule.

        The default rule (FLIR N, Optical N+1) matches the supplied FLIR C2
        examples. Treat sequence-based matches as lower-confidence suggestions
        so the ST-069 review UI can show their provenance to the engineer.
        """
        first_type = self.config.sequence_first_type
        second_type = self.config.sequence_second_type
        first_candidates = [
            x for x in images
            if x.identity not in excluded_ids
            and x.image_type == first_type
            and x.sequence_number is not None
            and x.sequence_prefix
        ]
        second_candidates = [
            x for x in images
            if x.identity not in excluded_ids
            and x.image_type == second_type
            and x.sequence_number is not None
            and x.sequence_prefix
        ]

        pairs: list[tuple[ImageMetadata, ImageMetadata]] = []
        ambiguous: list[AmbiguousMatch] = []
        consumed: set[str] = set()

        for first in sorted(first_candidates, key=lambda x: (x.sequence_prefix or "", x.sequence_number or -1, x.file_name.casefold())):
            target_number = (first.sequence_number or 0) + self.config.sequence_delta
            candidates = [
                second for second in second_candidates
                if second.identity not in consumed
                and second.sequence_number == target_number
                and (
                    not self.config.require_same_sequence_prefix
                    or second.sequence_prefix == first.sequence_prefix
                )
                and self._same_camera_compatible(first, second)
            ]
            if len(candidates) == 1:
                second = candidates[0]
                # Also ensure there is not a second first-type file targeting
                # this same second image (duplicate sequence data).
                reverse_candidates = [
                    other for other in first_candidates
                    if other.identity != first.identity
                    and other.identity not in consumed
                    and (other.sequence_number or 0) + self.config.sequence_delta == second.sequence_number
                    and (
                        not self.config.require_same_sequence_prefix
                        or other.sequence_prefix == second.sequence_prefix
                    )
                    and self._same_camera_compatible(other, second)
                ]
                if reverse_candidates:
                    ambiguous_files = tuple(
                        sorted([first, second, *reverse_candidates], key=lambda x: x.file_name.casefold())
                    )
                    ambiguous.append(
                        AmbiguousMatch(
                            files=ambiguous_files,
                            reason="Duplicate filename sequence candidates",
                            matching_by="filename_sequence",
                        )
                    )
                    consumed.update(x.identity for x in ambiguous_files)
                    continue
                pairs.append((first, second))
                consumed.update((first.identity, second.identity))
            elif len(candidates) > 1:
                ambiguous_files = tuple(
                    sorted([first, *candidates], key=lambda x: x.file_name.casefold())
                )
                ambiguous.append(
                    AmbiguousMatch(
                        files=ambiguous_files,
                        reason="Multiple optical images match the expected filename sequence",
                        matching_by="filename_sequence",
                    )
                )
                consumed.update(x.identity for x in ambiguous_files)

        return pairs, ambiguous

    def _same_camera_compatible(
        self, first: ImageMetadata, second: ImageMetadata
    ) -> bool:
        if not self.config.require_same_camera_model_when_both_known:
            return True
        first_model = (first.camera_model or "").strip().casefold()
        second_model = (second.camera_model or "").strip().casefold()
        first_make = (first.camera_make or "").strip().casefold()
        second_make = (second.camera_make or "").strip().casefold()
        if first_model and second_model and first_model != second_model:
            return False
        if first_make and second_make and first_make != second_make:
            return False
        return True


def pair_image_sources(
    sources: Sequence[str | Path | bytes | bytearray | BinaryIO],
    *,
    file_names: Sequence[str] | None = None,
    file_ids: Sequence[str] | None = None,
    config: PairingConfig | None = None,
) -> PairingResult:
    """Convenience function: extract metadata then pair a batch of image sources."""
    if file_names is not None and len(file_names) != len(sources):
        raise ValueError("file_names length must match sources length.")
    if file_ids is not None and len(file_ids) != len(sources):
        raise ValueError("file_ids length must match sources length.")

    metadata: list[ImageMetadata] = []
    for index, source in enumerate(sources):
        name = file_names[index] if file_names is not None else None
        file_id = file_ids[index] if file_ids is not None else None
        metadata.append(
            extract_image_metadata(source, file_name=name, file_id=file_id)
        )
    return ImagePairingService(config).pair_images(metadata)
