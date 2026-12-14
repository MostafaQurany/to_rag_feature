"""Secure File Storage & Quarantine Layer.

Uploads are streamed to disk in chunks (never fully buffered in memory), size-limited while
streaming, hashed, and verified: magic bytes, OOXML structure (xlsx vs docx) and
decompression-bomb limits.
"""

import asyncio
import hashlib
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import HTTPException, UploadFile, status

from src.core.config import settings

# Magic byte signatures for supported enterprise file types
MAGIC_SIGNATURES = {
    "pdf": b"%PDF-",
    "docx": b"PK\x03\x04",
    "xlsx": b"PK\x03\x04",
}

TEXT_TABLE_EXTENSIONS = {"csv", "tsv"}  # delimited text tables (no magic bytes; checked as text)

# Entry that must exist inside the OOXML zip for each extension
OOXML_REQUIRED_ENTRY = {
    "xlsx": "xl/workbook.xml",
    "docx": "word/document.xml",
}

MAX_ZIP_ENTRIES = 10_000
MAX_COMPRESSION_RATIO = 200
CHUNK_SIZE = 1024 * 1024


def _max_file_size_bytes() -> int:
    return settings.max_upload_mb * 1024 * 1024


def _max_uncompressed_bytes() -> int:
    return settings.max_uncompressed_mb * 1024 * 1024


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


S3_PREFIX = "s3://"


class SecureFileStore:
    def __init__(self, base_dir: str = "data/raw"):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._minio: Any = None

    # ---- object storage (MinIO / S3 API) -------------------------------------------------
    @property
    def use_object_storage(self) -> bool:
        return settings.storage_backend == "minio"

    def _client(self) -> Any:
        if self._minio is None:
            from minio import Minio

            self._minio = Minio(
                settings.minio_endpoint,
                access_key=settings.minio_access_key,
                secret_key=settings.minio_secret_key,
                secure=settings.minio_secure,
            )
            if not self._minio.bucket_exists(settings.minio_bucket_name):
                self._minio.make_bucket(settings.minio_bucket_name)
        return self._minio

    @staticmethod
    def _split_s3(storage_path: str) -> tuple[str, str]:
        bucket, _, key = storage_path[len(S3_PREFIX) :].partition("/")
        return bucket, key

    async def materialize(self, storage_path: str) -> str:
        """Return a local filesystem path for a stored file (downloads object-store files)."""
        if not storage_path.startswith(S3_PREFIX):
            return storage_path
        bucket, key = self._split_s3(storage_path)
        cache_dir = Path(tempfile.gettempdir()) / "onboarding_object_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        target = cache_dir / (hashlib.sha256(key.encode()).hexdigest() + Path(key).suffix)
        if not target.exists():
            await asyncio.to_thread(self._client().fget_object, bucket, key, str(target))
        return str(target)

    async def delete(self, storage_path: str) -> None:
        """Remove a stored binary (local file or object). Missing files are ignored."""
        if storage_path.startswith(S3_PREFIX):
            bucket, key = self._split_s3(storage_path)
            await asyncio.to_thread(self._client().remove_object, bucket, key)
            cached = Path(tempfile.gettempdir()) / "onboarding_object_cache" / (
                hashlib.sha256(key.encode()).hexdigest() + Path(key).suffix
            )
            cached.unlink(missing_ok=True)
        else:
            Path(storage_path).unlink(missing_ok=True)

    def validate_magic_bytes(self, content: bytes, file_name: str) -> str:
        """Validate actual file signature matches allowed extension."""
        ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
        if ext in TEXT_TABLE_EXTENSIONS:
            # delimited text has no signature: it must look like text (no NUL bytes, decodes as UTF-8 or the
            # Arabic Windows code page); an executable or archive renamed to .csv fails here
            head = content[:CHUNK_SIZE]
            if b"\x00" in head:
                raise _bad_request(f"Security violation: .{ext} file contains binary data")
            for encoding in ("utf-8", "cp1256"):
                try:
                    head.decode(encoding)
                    return ext
                except UnicodeDecodeError as exc:
                    if encoding == "utf-8" and exc.start >= len(head) - 4:
                        return ext  # a multi-byte character cut at the end of the first chunk
            raise _bad_request(f"File is not a readable .{ext} text table")
        if ext not in MAGIC_SIGNATURES:
            raise _bad_request(f"Unsupported file format '.{ext}'. Allowed: PDF, XLSX, DOCX, CSV, TSV")

        if not content.startswith(MAGIC_SIGNATURES[ext]):
            raise _bad_request(
                f"Security violation: File signature does not match declared .{ext} format"
            )
        return ext

    def verify_structure(self, path: Path, ext: str) -> None:
        """Check OOXML container really is the declared type and is not a zip bomb."""
        required = OOXML_REQUIRED_ENTRY.get(ext)
        if required is None:
            return
        try:
            with zipfile.ZipFile(path) as zf:
                infos = zf.infolist()
                if len(infos) > MAX_ZIP_ENTRIES:
                    raise _bad_request("Archive rejected: too many entries")
                total = sum(i.file_size for i in infos)
                compressed = max(sum(i.compress_size for i in infos), 1)
                if total > _max_uncompressed_bytes() or total / compressed > MAX_COMPRESSION_RATIO:
                    raise _bad_request("Archive rejected: decompression bomb suspected")
                if required not in {i.filename for i in infos}:
                    raise _bad_request(
                        f"Security violation: file content is not a valid .{ext} document"
                    )
        except zipfile.BadZipFile as exc:
            raise _bad_request(f"File is not a valid .{ext} document") from exc

    async def save_quarantined_file(
        self, tenant_id: str, upload_file: UploadFile
    ) -> tuple[str, str, int, str]:
        """Stream an upload into the tenant quarantine folder with validation.

        Returns:
            (storage_path, sha256_hash, file_size_bytes, mime_type)
        """
        try:
            tenant_part = str(uuid.UUID(tenant_id))
        except ValueError as exc:
            raise _bad_request("Invalid tenant identifier") from exc

        file_name = upload_file.filename or "unknown"
        first = await upload_file.read(CHUNK_SIZE)
        if not first:
            raise _bad_request("Empty file upload rejected")
        ext = self.validate_magic_bytes(first, file_name)

        quarantine_dir = self.base_dir / "tenants" / tenant_part / "quarantine"
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        target_path = quarantine_dir / f"{uuid.uuid4()}.{ext}"

        digest = hashlib.sha256()
        size = 0
        try:
            with open(target_path, "wb") as out:
                chunk = first
                while chunk:
                    size += len(chunk)
                    max_file_size = _max_file_size_bytes()
                    if size > max_file_size:
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=(
                                "File exceeds maximum allowed size "
                                f"({max_file_size // (1024 * 1024)}MB)"
                            ),
                        )
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
                    chunk = await upload_file.read(CHUNK_SIZE)
            await asyncio.to_thread(self.verify_structure, target_path, ext)
        except BaseException:
            target_path.unlink(missing_ok=True)
            raise

        mime_type = upload_file.content_type or f"application/{ext}"
        if self.use_object_storage:
            key = f"tenants/{tenant_part}/quarantine/{target_path.name}"
            try:
                await asyncio.to_thread(
                    lambda: self._client().fput_object(settings.minio_bucket_name, key, str(target_path))
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Object storage is unavailable.",
                ) from exc
            finally:
                target_path.unlink(missing_ok=True)  # local copy was only scratch space
            return f"{S3_PREFIX}{settings.minio_bucket_name}/{key}", digest.hexdigest(), size, mime_type
        return str(target_path), digest.hexdigest(), size, mime_type


file_store = SecureFileStore(settings.storage_local_dir)
