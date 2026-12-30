"""S3-compatible storage adapter backed by an injectable client protocol.

No S3 SDK (e.g. boto3) is imported or installed in T12; tests inject a mock client.
"""

from typing import Protocol

from app.storage.base import (
    ObjectNotFoundError,
    StorageConfigurationError,
    StorageError,
    validate_storage_key,
)


class S3ClientProtocol(Protocol):
    """Minimal S3-compatible client contract for dependency injection."""

    def put_object(self, *, bucket: str, key: str, body: bytes, content_type: str) -> None:
        """Upload ``body`` to ``bucket/key``."""

    def get_object(self, *, bucket: str, key: str) -> bytes:
        """Return bytes for ``bucket/key``; raise ``FileNotFoundError``/``KeyError`` if missing."""

    def delete_object(self, *, bucket: str, key: str) -> None:
        """Delete ``bucket/key`` (no-op if absent)."""

    def head_object(self, *, bucket: str, key: str) -> bool:
        """Return ``True`` if ``bucket/key`` exists."""


class S3StorageAdapter:
    """Private S3/R2-compatible storage adapter using an injected client."""

    def __init__(self, *, bucket: str, client: S3ClientProtocol | None) -> None:
        cleaned_bucket = bucket.strip() if isinstance(bucket, str) else ""
        if not cleaned_bucket:
            raise StorageConfigurationError("S3_BUCKET must be configured and non-empty.")
        if client is None:
            raise StorageConfigurationError("An S3 client implementation is required.")
        for attr in ("put_object", "get_object", "delete_object", "head_object"):
            if not callable(getattr(client, attr, None)):
                raise StorageConfigurationError(f"S3 client is missing callable method {attr!r}.")
        self._bucket = cleaned_bucket
        self._client = client

    @property
    def bucket(self) -> str:
        return self._bucket

    def put_bytes(self, key: str, data: bytes, *, content_type: str) -> None:
        safe_key = validate_storage_key(key)
        try:
            self._client.put_object(
                bucket=self._bucket,
                key=safe_key,
                body=data,
                content_type=content_type,
            )
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("Failed to store object in S3 storage.") from exc

    def get_bytes(self, key: str) -> bytes:
        safe_key = validate_storage_key(key)
        try:
            return self._client.get_object(bucket=self._bucket, key=safe_key)
        except (ObjectNotFoundError, FileNotFoundError, KeyError):
            raise ObjectNotFoundError("Object not found in S3 storage.") from None
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("Failed to retrieve object from S3 storage.") from exc

    def delete(self, key: str) -> None:
        safe_key = validate_storage_key(key)
        try:
            self._client.delete_object(bucket=self._bucket, key=safe_key)
        except (ObjectNotFoundError, FileNotFoundError, KeyError):
            return
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("Failed to delete object from S3 storage.") from exc

    def exists(self, key: str) -> bool:
        safe_key = validate_storage_key(key)
        try:
            return bool(self._client.head_object(bucket=self._bucket, key=safe_key))
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("Failed to inspect object in S3 storage.") from exc
