"""Upload helpers for the FormFill broker.

Files are written with mode 0600 into a private (0700) directory, under a
sanitised basename, and capped at 10 MiB.  ``save_b64`` returns a ``SavedFile``
which *is* the absolute path (str subclass) and also carries ``sha256``/``size``.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import secrets
import tempfile
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024
DEFAULT_DIR = os.getenv("FF_UPLOADS", "/tmp/ff_uploads")
_CHUNK = 64 * 1024
_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_NAME = 120


class SavedFile(str):
    """Absolute path of a stored upload, with hash/size metadata."""

    sha256: str = ""
    size: int = 0
    name: str = ""

    def __new__(cls, path: str, sha256: str, size: int, name: str):
        obj = super().__new__(cls, path)
        obj.sha256 = sha256
        obj.size = size
        obj.name = name
        return obj

    def as_dict(self) -> dict:
        return {"path": str(self), "sha256": self.sha256,
                "size": self.size, "name": self.name}


def safe_filename(name: str | None, fallback: str = "upload.bin") -> str:
    """Return a harmless basename (no directories, no traversal, no NULs)."""
    raw = (name or "").replace("\\", "/").split("/")[-1]
    raw = raw.replace("\x00", "").strip().strip(".")
    raw = _SAFE_RE.sub("_", raw)
    if not raw or raw in (".", ".."):
        raw = fallback
    if len(raw) > _MAX_NAME:
        stem, dot, ext = raw.rpartition(".")
        if dot and 0 < len(ext) <= 12:
            raw = stem[: _MAX_NAME - len(ext) - 1] + "." + ext
        else:
            raw = raw[:_MAX_NAME]
    return raw


def _prepare_dir(directory: str | os.PathLike[str]) -> Path:
    path = Path(directory).expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _unique_path(directory: Path, name: str) -> Path:
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    for _ in range(20):
        token = secrets.token_hex(4)
        alt = directory / (f"{stem}-{token}.{ext}" if ext else f"{stem}-{token}")
        if not alt.exists():
            return alt
    raise RuntimeError("could not allocate a unique upload filename")


def _write_bytes(directory: Path, name: str, data: bytes) -> SavedFile:
    if len(data) > MAX_BYTES:
        raise ValueError(f"file too large: {len(data)} bytes (max {MAX_BYTES})")
    target = _unique_path(directory, name)
    fd, tmp = tempfile.mkstemp(prefix=".ff-", dir=str(directory))
    try:
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        os.chmod(target, 0o600)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    digest = hashlib.sha256(data).hexdigest()
    return SavedFile(str(target), digest, len(data), target.name)


def _decode_b64(b64: str | bytes) -> bytes:
    if isinstance(b64, bytes):
        try:
            text = b64.decode("ascii")
        except UnicodeDecodeError:
            text = b64.decode("utf-8", errors="replace")
    else:
        text = b64
    text = "".join(text.split())
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    # Reject obvious oversize payloads before allocating the decoded bytes.
    if len(text) * 3 // 4 > MAX_BYTES + 3:
        raise ValueError(f"file too large (encoded length {len(text)})")
    padding = -len(text) % 4
    if padding:
        text += "=" * padding
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"invalid base64: {exc}") from exc
    if len(data) > MAX_BYTES:
        raise ValueError(f"file too large: {len(data)} bytes (max {MAX_BYTES})")
    return data


def save_b64(name: str | None, b64: str | bytes,
             dir: str | os.PathLike[str] = DEFAULT_DIR) -> SavedFile:
    """Decode *b64* and store it as *name*; returns path + sha256."""
    directory = _prepare_dir(dir)
    data = _decode_b64(b64)
    return _write_bytes(directory, safe_filename(name), data)


async def save_multipart(request_file,
                         dir: str | os.PathLike[str] = DEFAULT_DIR) -> SavedFile:
    """Stream a FastAPI ``UploadFile`` to disk, enforcing the 10 MiB cap."""
    directory = _prepare_dir(dir)
    name = safe_filename(getattr(request_file, "filename", None))
    buf = bytearray()
    while True:
        chunk = await request_file.read(_CHUNK)
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        buf.extend(chunk)
        if len(buf) > MAX_BYTES:
            raise ValueError(f"file too large (max {MAX_BYTES} bytes)")
    return _write_bytes(directory, name, bytes(buf))
