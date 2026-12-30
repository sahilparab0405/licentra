"""Local filesystem storage adapter using stdlib only."""

import os
import stat
import tempfile
from pathlib import Path

from app.storage.base import (
    InvalidStorageKeyError,
    ObjectNotFoundError,
    StorageConfigurationError,
    StorageError,
    validate_storage_key,
)

_DIR_MODE = 0o700
_FILE_MODE = 0o600


class LocalStorageAdapter:
    """Store private objects beneath a resolved root with strict traversal protection."""

    def __init__(self, root: str | Path) -> None:
        raw = str(root).strip()
        if not raw:
            raise StorageConfigurationError("STORAGE_LOCAL_PATH must be non-empty.")
        candidate = Path(raw).expanduser()
        if candidate.exists() and not candidate.is_dir():
            raise StorageConfigurationError("STORAGE_LOCAL_PATH must be a directory.")
        candidate.mkdir(parents=True, exist_ok=True)
        if candidate.is_symlink():
            raise StorageConfigurationError("STORAGE_LOCAL_PATH must not be a symlink.")
        self._root = candidate.resolve(strict=True)

    @property
    def root(self) -> Path:
        return self._root

    def _reject_symlink_chain(self, key: str) -> Path:
        current = self._root
        for segment in key.split("/"):
            current = current / segment
            if current.is_symlink():
                raise InvalidStorageKeyError("Storage path traverses a symbolic link.")
        return current

    def _resolve_target(self, key: str) -> Path:
        safe_key = validate_storage_key(key)
        target = self._reject_symlink_chain(safe_key)
        resolved = target.resolve(strict=False)
        if not resolved.is_relative_to(self._root) or resolved == self._root:
            raise InvalidStorageKeyError("Resolved storage path escapes the configured root.")
        return resolved

    def _ensure_parent_dir(self, key: str) -> Path:
        safe_key = validate_storage_key(key)
        parts = safe_key.split("/")
        current = self._root
        for segment in parts[:-1]:
            current = current / segment
            if current.is_symlink():
                raise InvalidStorageKeyError("Storage directory traverses a symbolic link.")
            if current.exists():
                if not current.is_dir():
                    raise StorageError("Storage parent path is not a directory.")
            else:
                current.mkdir(mode=_DIR_MODE, exist_ok=True)
                try:
                    os.chmod(current, _DIR_MODE)
                except OSError:
                    pass
        target = current / parts[-1]
        if target.is_symlink():
            raise InvalidStorageKeyError("Storage target path is a symbolic link.")
        resolved = target.resolve(strict=False)
        if not resolved.is_relative_to(self._root) or resolved == self._root:
            raise InvalidStorageKeyError("Resolved storage path escapes the configured root.")
        return resolved

    def put_bytes(self, key: str, data: bytes, *, content_type: str) -> None:
        del content_type  # Local filesystem stores raw bytes without sidecar metadata.
        target = self._ensure_parent_dir(key)
        parent = target.parent
        tmp_path: str | None = None
        try:
            fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", dir=str(parent))
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            except BaseException:
                raise
            try:
                os.chmod(tmp_path, _FILE_MODE)
            except OSError:
                pass
            if target.is_symlink():
                raise InvalidStorageKeyError("Storage target path is a symbolic link.")
            os.replace(tmp_path, target)
            tmp_path = None
        except StorageError:
            raise
        except OSError as exc:
            raise StorageError("Failed to write object to local storage.") from exc
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def get_bytes(self, key: str) -> bytes:
        target = self._resolve_target(key)
        try:
            st = target.lstat()
        except FileNotFoundError:
            raise ObjectNotFoundError("Object not found in local storage.") from None
        except OSError as exc:
            raise StorageError("Failed to inspect object in local storage.") from exc
        if stat.S_ISLNK(st.st_mode):
            raise InvalidStorageKeyError("Storage target path is a symbolic link.")
        if not stat.S_ISREG(st.st_mode):
            raise ObjectNotFoundError("Object not found in local storage.")
        try:
            return target.read_bytes()
        except FileNotFoundError:
            raise ObjectNotFoundError("Object not found in local storage.") from None
        except OSError as exc:
            raise StorageError("Failed to read object from local storage.") from exc

    def delete(self, key: str) -> None:
        target = self._resolve_target(key)
        try:
            st = target.lstat()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StorageError("Failed to inspect object for deletion.") from exc
        if stat.S_ISLNK(st.st_mode):
            raise InvalidStorageKeyError("Storage target path is a symbolic link.")
        if not stat.S_ISREG(st.st_mode):
            raise StorageError("Storage target is not a regular file.")
        try:
            target.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StorageError("Failed to delete object from local storage.") from exc

    def exists(self, key: str) -> bool:
        target = self._resolve_target(key)
        try:
            st = target.lstat()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise StorageError("Failed to inspect object in local storage.") from exc
        if stat.S_ISLNK(st.st_mode):
            raise InvalidStorageKeyError("Storage target path is a symbolic link.")
        return stat.S_ISREG(st.st_mode)
