"""Secure File Storage & Quarantine Layer."""

import hashlib
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

# Magic byte signatures for supported enterprise file types
MAGIC_SIGNATURES = {
    "pdf": b"%PDF-",
    "docx": b"PK\x03\x04",
    "xlsx": b"PK\x03\x04",
}

MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB


class SecureFileStore:
    def __init__(self, base_dir: str = "data/raw"):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def validate_magic_bytes(self, content: bytes, file_name: str) -> str:
        """Validate actual file signature matches allowed extension."""
        ext = file_name.split(".")[-1].lower() if "." in file_name else ""
        if ext not in ["pdf", "xlsx", "docx"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported file format '.{ext}'. Allowed: PDF, XLSX, DOCX",
            )

        signature = MAGIC_SIGNATURES.get(ext)
        if signature and not content.startswith(signature):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Security violation: File signature does not match declared .{ext} format",
            )
        return ext

    async def save_quarantined_file(
        self, tenant_id: str, upload_file: UploadFile
    ) -> tuple[str, str, int, str]:
        """Save uploaded file to isolated tenant quarantine folder with validation.
        
        Returns:
            (storage_path, sha256_hash, file_size_bytes, mime_type)
        """
        content = await upload_file.read()
        file_size = len(content)

        if file_size > MAX_FILE_SIZE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"File exceeds maximum allowed size ({MAX_FILE_SIZE_BYTES / (1024 * 1024)}MB)",
            )

        if file_size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Empty file upload rejected",
            )

        # Validate magic bytes
        ext = self.validate_magic_bytes(content, upload_file.filename or "unknown")

        # Compute SHA-256 hash for integrity and deduplication
        sha256_hash = hashlib.sha256(content).hexdigest()

        # Isolate in tenant quarantine path
        file_uuid = str(uuid.uuid4())
        sanitized_filename = f"{file_uuid}.{ext}"
        tenant_quarantine_dir = self.base_dir / "tenants" / tenant_id / "quarantine"
        tenant_quarantine_dir.mkdir(parents=True, exist_ok=True)

        target_path = tenant_quarantine_dir / sanitized_filename
        with open(target_path, "wb") as f:
            f.write(content)

        mime_type = upload_file.content_type or f"application/{ext}"
        return str(target_path), sha256_hash, file_size, mime_type


file_store = SecureFileStore()
