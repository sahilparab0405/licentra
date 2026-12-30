"""Factory for constructing the configured private storage adapter."""

from app.core.config import Settings
from app.storage.base import StorageAdapter, StorageConfigurationError
from app.storage.local import LocalStorageAdapter
from app.storage.s3 import S3ClientProtocol, S3StorageAdapter


def build_storage_adapter(
    settings: Settings,
    *,
    s3_client: S3ClientProtocol | None = None,
) -> StorageAdapter:
    """Build the storage adapter specified by ``settings``."""
    if settings.storage_backend == "local":
        return LocalStorageAdapter(settings.storage_local_path)
    if settings.storage_backend == "s3":
        if s3_client is None:
            raise StorageConfigurationError(
                "STORAGE_BACKEND=s3 requires an injected S3 client (no SDK bundled in T12)."
            )
        return S3StorageAdapter(bucket=settings.s3_bucket or "", client=s3_client)
    raise StorageConfigurationError(f"Unsupported STORAGE_BACKEND: {settings.storage_backend!r}.")
