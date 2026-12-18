"""Focused ST-107 tests; no network or real MinIO required."""
import asyncio
import sys
from types import SimpleNamespace as Row
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.modules.inspections import optical_pair as pair


def valid_pair():
    inspection, group, session = uuid4(), uuid4(), uuid4()
    rows = []
    for kind in ("flir", "optical"):
        file_id = uuid4()
        rows.append((Row(file_id=file_id, image_type=kind, image_group_id=group,
                         upload_session_id=session, pairing_status="AUTO_MATCHED",
                         inspection_id=inspection, is_deleted=False),
                     Row(id=file_id, parent_type="inspections", parent_id=inspection,
                         scan_status="CLEAN", is_deleted=False, storage_path="paired/photo.jpg",
                         mime_type="image/jpeg")))
    return rows, inspection, rows[0][0].file_id


@pytest.mark.parametrize("status", ["AUTO_MATCHED", "MANUAL_MATCHED"])
def test_valid_pair(status):
    rows, inspection, source = valid_pair()
    for image, _ in rows:
        image.pairing_status = status
    assert pair.resolve_optical_member(rows[::-1], inspection, source) is rows[1][1]


@pytest.mark.parametrize("case", ["missing", "extra", "wrong_type", "wrong_source", "no_group", "different_group",
                                  "different_session", "unmatched", "mixed_status", "deleted_image", "missing_file",
                                  "deleted_file", "other_inspection", "file_mismatch", "other_parent_type",
                                  "other_parent_id", "unsafe_scan"])
def test_reject_invalid_pair(case):
    rows, inspection, source = valid_pair()
    thermal, _ = rows[0]
    optical, record = rows[1]
    if case == "missing": rows.pop()
    elif case == "extra": rows.append(rows[1])
    elif case == "wrong_type": optical.image_type = "flir"
    elif case == "wrong_source": source = uuid4()
    elif case == "no_group": thermal.image_group_id = None
    elif case == "different_group": optical.image_group_id = uuid4()
    elif case == "different_session": optical.upload_session_id = uuid4()
    elif case == "unmatched": thermal.pairing_status = "UNMATCHED"
    elif case == "mixed_status": optical.pairing_status = "MANUAL_MATCHED"
    elif case == "deleted_image": optical.is_deleted = True
    elif case == "missing_file": rows[1] = (optical, None)
    elif case == "deleted_file": record.is_deleted = True
    elif case == "other_inspection": optical.inspection_id = uuid4()
    elif case == "file_mismatch": record.id = uuid4()
    elif case == "other_parent_type": record.parent_type = "tickets"
    elif case == "other_parent_id": record.parent_id = uuid4()
    elif case == "unsafe_scan": record.scan_status = "PENDING_SCAN"
    assert pair.resolve_optical_member(rows, inspection, source) is None


@pytest.mark.parametrize("record,status", [(None, 404), (Row(storage_path=""), 404),
                                              (Row(storage_path="x", mime_type="text/html"), 415),
                                              (Row(storage_path="x", mime_type=None), 415)])
def test_reject_unavailable_or_unsafe_content(monkeypatch, record, status):
    monkeypatch.setattr(pair, "find_optical_file", lambda *_: record)
    with pytest.raises(HTTPException) as exc:
        pair.stream_paired_optical(None, uuid4(), uuid4())
    assert exc.value.status_code == status


def test_stream_and_release(monkeypatch):
    obj = Mock()
    obj.read.side_effect = [b"abc", b"def", b""]
    getter = Mock(return_value=obj)
    monkeypatch.setitem(sys.modules, "app.core.minio_client", Row(get_file=getter))
    record = Row(storage_path="paired/photo.jpg", mime_type="image/jpeg")
    monkeypatch.setattr(pair, "find_optical_file", lambda *_: record)
    response = pair.stream_paired_optical(None, uuid4(), uuid4())
    async def consume():
        return b"".join([chunk async for chunk in response.body_iterator])
    assert asyncio.run(consume()) == b"abcdef"
    assert response.media_type == "image/jpeg"
    assert response.headers["cache-control"] == "private, no-store"
    getter.assert_called_once_with(record.storage_path)
    obj.close.assert_called_once()
    obj.release_conn.assert_called_once()


def test_storage_failure(monkeypatch):
    monkeypatch.setitem(sys.modules, "app.core.minio_client", Row(get_file=Mock(side_effect=OSError)))
    monkeypatch.setattr(pair, "find_optical_file", lambda *_: Row(storage_path="x", mime_type="image/png"))
    with pytest.raises(HTTPException) as exc:
        pair.stream_paired_optical(None, uuid4(), uuid4())
    assert exc.value.status_code == 502


def test_stream_read_failure_releases_connection(monkeypatch):
    obj = Mock()
    obj.read.side_effect = OSError
    monkeypatch.setitem(sys.modules, "app.core.minio_client", Row(get_file=Mock(return_value=obj)))
    monkeypatch.setattr(pair, "find_optical_file", lambda *_: Row(storage_path="x", mime_type="image/png"))
    response = pair.stream_paired_optical(None, uuid4(), uuid4())
    async def consume():
        return [chunk async for chunk in response.body_iterator]
    with pytest.raises(OSError):
        asyncio.run(consume())
    obj.close.assert_called_once()
    obj.release_conn.assert_called_once()


def test_query_exact_scope_and_group(monkeypatch):
    """Execute the production SELECTs on a minimal in-memory schema."""
    from sqlalchemy import create_engine, Column, String, Boolean
    from sqlalchemy.orm import declarative_base, Session
    Base = declarative_base()
    class Image(Base):
        __tablename__ = "inspection_bulk_upload_images"
        file_id = Column(String, primary_key=True)
        inspection_id = Column(String)
        image_group_id = Column(String)
        upload_session_id = Column(String)
        image_type = Column(String)
        pairing_status = Column(String)
        is_deleted = Column(Boolean)
    class File(Base):
        __tablename__ = "file_master"
        id = Column(String, primary_key=True)
        parent_type = Column(String)
        parent_id = Column(String)
        scan_status = Column(String)
        is_deleted = Column(Boolean)
        storage_path = Column(String)
    monkeypatch.setitem(sys.modules, "app.modules.inspection_bulk_upload.models", Row(InspectionBulkUploadImage=Image))
    monkeypatch.setitem(sys.modules, "app.modules.files.models", Row(FileMaster=File))
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for fid, kind, group, inspection in [("t1", "flir", "g1", "i1"), ("o1", "optical", "g1", "i1"),
                                               ("t2", "flir", "g2", "i1"), ("o2", "optical", "g2", "i1"),
                                               ("t3", "flir", "g3", "i2")]:
            db.add(Image(file_id=fid, inspection_id=inspection, image_group_id=group,
                         upload_session_id="s1", image_type=kind, pairing_status="AUTO_MATCHED", is_deleted=False))
            db.add(File(id=fid, parent_type="inspections", parent_id=inspection, scan_status="CLEAN",
                        is_deleted=False, storage_path=fid))
        db.commit()
        assert pair.find_optical_file(db, "i1", "t1").id == "o1"
        assert pair.find_optical_file(db, "i1", "t2").id == "o2"
        assert pair.find_optical_file(db, "i1", "t3") is None
        assert pair.find_optical_file(db, "i1", "o1") is None
        assert pair.find_optical_file(db, "i2", "t3") is None
        db.get(Image, "t2").image_group_id = None
        db.commit()
        assert pair.find_optical_file(db, "i1", "t2") is None
        db.get(File, "o1").is_deleted = True
        db.commit()
        assert pair.find_optical_file(db, "i1", "t1") is None
    engine.dispose()
