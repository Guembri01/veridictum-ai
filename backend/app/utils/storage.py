"""
VeriDictum AI — Storage Utilities
Handles upload, signed URL generation, and deletion.
Falls back to local filesystem when Azure is not configured (dev mode).
"""

import hashlib
import mimetypes
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Optional
from uuid import UUID

from app.config import settings

# Local storage fallback directory
_LOCAL_STORAGE = Path(__file__).parent.parent.parent / "tmp_storage"


def _is_azure_configured() -> bool:
    cs = settings.AZURE_STORAGE_CONNECTION_STRING or ""
    return bool(cs) and "AccountName=youraccount" not in cs and "DefaultEndpointsProtocol" in cs


def upload_blob(
    container: str,
    blob_name: str,
    data: bytes | BinaryIO,
    content_type: Optional[str] = None,
    overwrite: bool = False,
) -> str:
    """Upload to Azure Blob or local filesystem (dev fallback). Returns path."""
    if _is_azure_configured():
        from azure.storage.blob import BlobServiceClient, ContentSettings
        client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
        container_client = client.get_container_client(container)
        if not container_client.exists():
            container_client.create_container(public_access=None)
        blob_client = container_client.get_blob_client(blob_name)
        cs = ContentSettings(content_type=content_type) if content_type else None
        blob_client.upload_blob(data, overwrite=overwrite, content_settings=cs)
    else:
        # Local fallback
        local_path = _LOCAL_STORAGE / container / blob_name
        local_path.parent.mkdir(parents=True, exist_ok=True)
        raw = data if isinstance(data, bytes) else data.read()
        local_path.write_bytes(raw)

    return f"{container}/{blob_name}"


def generate_sas_url(container: str, blob_name: str, expiry_hours: int = 24, permission: str = "r") -> str:
    """Generate signed URL. Returns local path URL in dev."""
    if _is_azure_configured():
        from azure.storage.blob import BlobServiceClient, BlobSasPermissions, generate_blob_sas
        client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
        account_name = client.account_name
        account_key = client.credential.account_key
        sas_token = generate_blob_sas(
            account_name=account_name,
            container_name=container,
            blob_name=blob_name,
            account_key=account_key,
            permission=BlobSasPermissions(read="r" in permission, write="w" in permission),
            expiry=datetime.now(timezone.utc) + timedelta(hours=expiry_hours),
        )
        return f"https://{account_name}.blob.core.windows.net/{container}/{blob_name}?{sas_token}"
    return f"file://local/{container}/{blob_name}"


def delete_blob(container: str, blob_name: str) -> None:
    if _is_azure_configured():
        from azure.storage.blob import BlobServiceClient
        client = BlobServiceClient.from_connection_string(settings.AZURE_STORAGE_CONNECTION_STRING)
        blob = client.get_blob_client(container=container, blob=blob_name)
        blob.delete_blob(delete_snapshots="include")
    else:
        local_path = _LOCAL_STORAGE / container / blob_name
        if local_path.exists():
            local_path.unlink()


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_audio_blob_name(case_id: UUID, audio_id: UUID, filename: str) -> str:
    ext = (filename or "bin").rsplit(".", 1)[-1].lower()
    return f"cases/{case_id}/audio/{audio_id}.{ext}"


def build_document_blob_name(case_id: UUID, doc_id: UUID, filename: str) -> str:
    ext = (filename or "bin").rsplit(".", 1)[-1].lower()
    return f"cases/{case_id}/documents/{doc_id}.{ext}"


def build_report_blob_name(case_id: UUID, report_id: UUID, fmt: str = "pdf") -> str:
    return f"cases/{case_id}/reports/{report_id}.{fmt}"


def detect_mime_type(filename: str) -> str:
    mime, _ = mimetypes.guess_type(filename or "")
    return mime or "application/octet-stream"
