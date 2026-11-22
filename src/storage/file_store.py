"""Secure File Storage & Quarantine Layer.

Uploads are streamed to disk in chunks (never fully buffered in memory), size-limited while
streaming, hashed, and verified: magic bytes, OOXML structure (xlsx vs docx) and
decompression-bomb limits.
"""

import asyncio
import hashlib
import uuid
import zipfile
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from src.core.config import settings

# Magic byte signatures for supported enterprise file types
MAGIC_SIGNATURES = {
    "pdf": b"%PDF-",
    "docx": b"PK\x03\x04",
    "xlsx": b"PK\x03\x04",
}

# Entry that must exist inside the OOXML zip for each extension
OOXML_REQUIRED_ENTRY = {
    "xlsx": "xl/workbook.xml",
    "docx": "word/document.xml",
}

MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_UNCOMPRESSED_BYTES = 500 * 1024 * 1024  # decompression-bomb guard
MAX_ZIP_ENTRIES = 10_000
MAX_COMPRESSION_RATIO = 200
CHUNK_SIZE = 1024 * 1024


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


class SecureFileStore:
    def __init__(self, base_dir: str = "data/raw"):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def validate_magic_bytes(self, content: bytes, file_name: str) -> str:
        """Validate actual file signature matches allowed extension."""
        ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
        if ext not in MAGIC_SIGNATURES:
            raise _bad_request(f"Unsupported file format '.{ext}'. Allowed: PDF, XLSX, DOCX")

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
                if total > MAX_UNCOMPRESSED_BYTES or total / compressed > MAX_COMPRESSION_RATIO:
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
                    if size > MAX_FILE_SIZE_BYTES:
                        raise HTTPException(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=(
                                "File exceeds maximum allowed size "
                                f"({MAX_FILE_SIZE_BYTES // (1024 * 1024)}MB)"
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
        return str(target_path), digest.hexdigest(), size, mime_type


file_store = SecureFileStore(settings.storage_local_dir)
