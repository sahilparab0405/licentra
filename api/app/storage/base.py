"""Shared storage interface, typed errors, and strict storage-key validation."""

import uuid
from typing import Protocol


class StorageError(Exception):
    """Base error for private object storage failures."""


class InvalidStorageKeyError(StorageError):
    """Raised when a storage key violates path-safety invariants."""


class ObjectNotFoundError(StorageError):
    """Raised when the requested object does not exist in private storage."""


class StorageConfigurationError(StorageError):
    """Raised when a storage adapter cannot be initialized safely."""


def validate_storage_key(key: str) -> str:
    """Validate and return a safe relative POSIX-style object storage key.

    Rejects empty strings, whitespace, control characters, backslashes, leading
    slashes, empty segments, ``.`` / ``..`` segments, and Windows drive prefixes.
    """
    if not isinstance(key, str) or not key:
        raise InvalidStorageKeyError("Storage key must be a non-empty string.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in key):
        raise InvalidStorageKeyError("Storage key must not contain whitespace or control chars.")
    if key.startswith("/") or key.endswith("/"):
        raise InvalidStorageKeyError("Storage key must be relative without leading/trailing slash.")
    if "\\" in key:
        raise InvalidStorageKeyError("Storage key must not contain backslashes.")
    segments = key.split("/")
    if ":" in segments[0]:
        raise InvalidStorageKeyError("Storage key must not contain a drive or scheme prefix.")
    for segment in segments:
        if not segment or segment in (".", ".."):
            raise InvalidStorageKeyError("Storage key contains an unsafe path segment.")
    return key


def build_document_storage_key(
    org_id: uuid.UUID,
    agreement_id: uuid.UUID,
    document_id: uuid.UUID,
) -> str:
    """Generate a deterministic, tenant-namespaced, client-independent PDF key."""
    return validate_storage_key(
        f"orgs/{org_id}/agreements/{agreement_id}/documents/{document_id}.pdf"
    )


class StorageAdapter(Protocol):
    """Minimal private object storage adapter contract."""

    def put_bytes(self, key: str, data: bytes, *, content_type: str) -> None:
        """Atomically store ``data`` under ``key``."""

    def get_bytes(self, key: str) -> bytes:
        """Return stored bytes for ``key``, raising ``ObjectNotFoundError`` if absent."""

    def delete(self, key: str) -> None:
        """Delete ``key`` if present; deleting an absent key is a no-op."""

    def exists(self, key: str) -> bool:
        """Return ``True`` if an object exists at ``key``."""
