"""Unit tests for app.uploads — temp dirs only, no network."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import stat

import pytest

from app import uploads

PAYLOAD = b"formfill test payload \x00\x01\x02"


def test_save_b64_roundtrip(tmp_path):
    saved = uploads.save_b64("proof.png", base64.b64encode(PAYLOAD).decode(), dir=tmp_path)
    assert os.path.isabs(saved)
    assert os.path.exists(saved)
    assert os.path.basename(saved) == "proof.png"
    with open(saved, "rb") as fh:
        assert fh.read() == PAYLOAD
    assert saved.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert saved.size == len(PAYLOAD)
    assert saved.as_dict()["path"] == str(saved)


def test_saved_file_is_path_string(tmp_path):
    saved = uploads.save_b64("a.txt", base64.b64encode(b"abc").decode(), dir=tmp_path)
    assert isinstance(saved, str)
    assert str(saved) == saved
    assert os.path.getsize(saved) == 3


def test_saved_file_permissions_are_600(tmp_path):
    saved = uploads.save_b64("a.txt", base64.b64encode(b"abc").decode(), dir=tmp_path)
    mode = stat.S_IMODE(os.stat(saved).st_mode)
    assert mode == 0o600, oct(mode)


def test_dir_is_private(tmp_path):
    target = tmp_path / "nested" / "uploads"
    uploads.save_b64("a.txt", base64.b64encode(b"abc").decode(), dir=target)
    mode = stat.S_IMODE(os.stat(target).st_mode)
    assert mode == 0o700, oct(mode)


def test_filename_traversal_is_neutralised(tmp_path):
    saved = uploads.save_b64("../../etc/passwd", base64.b64encode(b"x").decode(), dir=tmp_path)
    assert os.path.dirname(saved) == str(tmp_path)
    assert os.path.basename(saved) == "passwd"


def test_safe_filename_edge_cases():
    assert uploads.safe_filename(None) == "upload.bin"
    assert uploads.safe_filename("..") == "upload.bin"
    assert uploads.safe_filename("a b\x00c?.txt") == "a_bc_.txt"
    assert uploads.safe_filename("C:\\tmp\\x.bin") == "x.bin"
    long_name = "a" * 300 + ".txt"
    out = uploads.safe_filename(long_name)
    assert len(out) <= uploads._MAX_NAME
    assert out.endswith(".txt")


def test_data_url_prefix_is_accepted(tmp_path):
    b64 = base64.b64encode(PAYLOAD).decode()
    saved = uploads.save_b64("d.bin", "data:application/octet-stream;base64," + b64, dir=tmp_path)
    assert saved.sha256 == hashlib.sha256(PAYLOAD).hexdigest()


def test_invalid_base64_raises(tmp_path):
    with pytest.raises(ValueError):
        uploads.save_b64("bad.bin", "!!!not-base64!!!", dir=tmp_path)


def test_size_limit_is_enforced(tmp_path):
    with pytest.raises(ValueError):
        uploads.save_b64("big.bin", base64.b64encode(b"x" * (uploads.MAX_BYTES + 1)).decode(),
                         dir=tmp_path)


def test_encoded_oversize_rejected_before_decode(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_BYTES", 8)
    with pytest.raises(ValueError):
        uploads.save_b64("big.bin", base64.b64encode(b"x" * 100).decode(), dir=tmp_path)


def test_unique_names_do_not_overwrite(tmp_path):
    first = uploads.save_b64("same.txt", base64.b64encode(b"one").decode(), dir=tmp_path)
    second = uploads.save_b64("same.txt", base64.b64encode(b"two").decode(), dir=tmp_path)
    assert first != second
    with open(first, "rb") as fh:
        assert fh.read() == b"one"
    with open(second, "rb") as fh:
        assert fh.read() == b"two"


class _FakeUpload:
    def __init__(self, filename: str, data: bytes):
        self.filename = filename
        self._buf = data
        self._pos = 0

    async def read(self, size: int = -1) -> bytes:
        end = len(self._buf) if size is None or size < 0 else self._pos + size
        chunk = self._buf[self._pos:end]
        self._pos = end
        return chunk


def test_save_multipart_streams_file(tmp_path):
    fake = _FakeUpload("doc.pdf", PAYLOAD)
    saved = asyncio.run(uploads.save_multipart(fake, dir=tmp_path))
    assert os.path.basename(saved) == "doc.pdf"
    assert saved.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert saved.size == len(PAYLOAD)
    assert stat.S_IMODE(os.stat(saved).st_mode) == 0o600


def test_save_multipart_enforces_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_BYTES", 10)
    fake = _FakeUpload("big.bin", b"x" * 100)
    with pytest.raises(ValueError):
        asyncio.run(uploads.save_multipart(fake, dir=tmp_path))
