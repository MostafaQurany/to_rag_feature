from __future__ import annotations

import re
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

from src.core.config import Settings, settings
from src.storage import file_store as file_store_module
from src.storage.file_store import SecureFileStore


def _upload(name: str, content: bytes) -> UploadFile:
    return UploadFile(file=BytesIO(content), filename=name, headers={"content-type": "application/pdf"})


@pytest.mark.asyncio
async def test_upload_limits_follow_settings_and_rejected_upload_is_not_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "max_upload_mb", 20)
    monkeypatch.setattr(settings, "max_uncompressed_mb", 200)
    store = SecureFileStore(str(tmp_path))

    oversized = b"%PDF-" + b"x" * (21 * 1024 * 1024 - 5)
    with pytest.raises(HTTPException) as exc_info:
        await store.save_quarantined_file("00000000-0000-0000-0000-000000000001", _upload("big.pdf", oversized))
    assert getattr(exc_info.value, "status_code", None) == 413
    assert not [path for path in tmp_path.rglob("*") if path.is_file()]

    accepted = b"%PDF-" + b"x" * (19 * 1024 * 1024 - 5)
    stored, _, size, _ = await store.save_quarantined_file(
        "00000000-0000-0000-0000-000000000001", _upload("small.pdf", accepted)
    )
    assert size == len(accepted)
    assert Path(stored).is_file()


def test_zip_expansion_limit_uses_configured_200_mb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(settings, "max_uncompressed_mb", 200)
    path = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/workbook.xml", "ok")

    class OversizedInfo:
        filename = "xl/workbook.xml"
        file_size = 201 * 1024 * 1024
        compress_size = 1

    class FakeZip:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            self.infos = [OversizedInfo()]

        def __enter__(self) -> FakeZip:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def infolist(self) -> list[OversizedInfo]:
            return self.infos

    monkeypatch.setattr(file_store_module.zipfile, "ZipFile", FakeZip)
    with pytest.raises(HTTPException) as exc_info:
        SecureFileStore(str(tmp_path)).verify_structure(path, "xlsx")
    assert "decompression bomb" in str(exc_info.value.detail)


def test_server_upload_limits_and_pool_budget_are_declared() -> None:
    compose = Path("deploy/server/compose.yml").read_text(encoding="utf-8")
    env_script = Path("deploy/server/gen-env.sh").read_text(encoding="utf-8")
    assert "MAX_UPLOAD_MB: ${MAX_UPLOAD_MB:-20}" in compose
    assert "MAX_UNCOMPRESSED_MB: ${MAX_UNCOMPRESSED_MB:-200}" in compose
    assert "JWT_EXPIRE_MINUTES: ${JWT_EXPIRE_MINUTES:-480}" in compose
    assert "MAX_UPLOAD_MB=20" in env_script
    assert "MAX_UNCOMPRESSED_MB=200" in env_script
    assert "JWT_EXPIRE_MINUTES=480" in env_script

    api_block = compose.split("  api:", 1)[1].split("  worker:", 1)[0]
    pool_size = int(re.search(r"DB_POOL_SIZE: \$\{DB_POOL_SIZE:-([0-9]+)\}", api_block).group(1))
    overflow = int(re.search(r"DB_MAX_OVERFLOW: \$\{DB_MAX_OVERFLOW:-([0-9]+)\}", api_block).group(1))
    api_total = pool_size + overflow + 2 + 1
    worker_total = 0 if 'DB_NULL_POOL: "1"' in compose else pool_size + overflow
    assert (pool_size, overflow) == (5, 5)
    assert api_total == 13
    assert api_total + worker_total < 20


def test_pool_settings_have_development_defaults() -> None:
    configured = Settings(_env_file=None)
    assert (configured.db_pool_size, configured.db_max_overflow) == (10, 20)


def test_seaweed_config_is_generated_and_mounted_read_only() -> None:
    compose = Path("deploy/server/compose.yml").read_text(encoding="utf-8")
    env_script = Path("deploy/server/gen-env.sh").read_text(encoding="utf-8")
    readme = Path("deploy/server/README.md").read_text(encoding="utf-8")
    assert "-s3.config=/etc/seaweedfs/s3.json" in compose
    assert "./s3.config.json:/etc/seaweedfs/s3.json:ro" in compose
    assert "s3.config.json" in env_script
    assert "chmod 0440" in env_script
    assert '"actions": ["Read", "Write", "List", "Tagging", "Admin"]' in env_script
    assert "uid 10001" in readme
