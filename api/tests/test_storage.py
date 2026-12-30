import os
import stat
import uuid
from pathlib import Path

import pytest

from app.core.config import Settings
from app.storage.base import (
    InvalidStorageKeyError,
    ObjectNotFoundError,
    StorageConfigurationError,
    StorageError,
    build_document_storage_key,
    validate_storage_key,
)
from app.storage.factory import build_storage_adapter
from app.storage.local import LocalStorageAdapter
from app.storage.s3 import S3StorageAdapter

_VALID_DB_URL = "postgresql+psycopg://licentra_app:pw@127.0.0.1:5432/licentra"


class _FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.fail_on: str | None = None

    def put_object(self, *, bucket: str, key: str, body: bytes, content_type: str) -> None:
        if self.fail_on == "put":
            raise RuntimeError("boom")
        self.objects[(bucket, key)] = (body, content_type)

    def get_object(self, *, bucket: str, key: str) -> bytes:
        if self.fail_on == "get":
            raise RuntimeError("boom")
        return self.objects[(bucket, key)][0]

    def delete_object(self, *, bucket: str, key: str) -> None:
        if self.fail_on == "delete":
            raise RuntimeError("boom")
        self.objects.pop((bucket, key), None)

    def head_object(self, *, bucket: str, key: str) -> bool:
        if self.fail_on == "head":
            raise RuntimeError("boom")
        return (bucket, key) in self.objects


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        " ",
        "a b/file.pdf",
        "a/file.pdf\n",
        "a/file\x00.pdf",
        "a/file\x7f.pdf",
        "/abs/path.pdf",
        "rel/dir/",
        "a\\b\\file.pdf",
        "C:/Windows/file.pdf",
        "s3://bucket/file.pdf",
        "a//file.pdf",
        "./file.pdf",
        "../escape.pdf",
        "orgs/../escape.pdf",
        "orgs/./file.pdf",
    ],
)
def test_validate_storage_key_rejects_unsafe_keys(bad_key: str) -> None:
    with pytest.raises(InvalidStorageKeyError):
        validate_storage_key(bad_key)


def test_build_document_storage_key_is_tenant_scoped_and_safe() -> None:
    org_id = uuid.uuid4()
    ag_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    key = build_document_storage_key(org_id, ag_id, doc_id)
    assert key == f"orgs/{org_id}/agreements/{ag_id}/documents/{doc_id}.pdf"
    assert validate_storage_key(key) == key


def test_local_storage_put_get_exists_delete_and_atomic_replace(tmp_path: Path) -> None:
    adapter = LocalStorageAdapter(tmp_path / "store")
    key = "orgs/o1/agreements/a1/documents/d1.pdf"

    assert adapter.exists(key) is False
    with pytest.raises(ObjectNotFoundError):
        adapter.get_bytes(key)
    adapter.delete(key)  # idempotent on absent key

    adapter.put_bytes(key, b"%PDF-1.7 first", content_type="application/pdf")
    assert adapter.exists(key) is True
    assert adapter.get_bytes(key) == b"%PDF-1.7 first"

    # Overwrite replaces atomically with no leftover .tmp-* files.
    adapter.put_bytes(key, b"%PDF-1.7 second", content_type="application/pdf")
    assert adapter.get_bytes(key) == b"%PDF-1.7 second"
    target = adapter.root / key
    tmp_leftovers = list(target.parent.glob(".tmp-*"))
    assert tmp_leftovers == []
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700

    adapter.delete(key)
    assert adapter.exists(key) is False


def test_local_storage_rejects_traversal_and_invalid_root(tmp_path: Path) -> None:
    file_root = tmp_path / "not-a-dir"
    file_root.write_text("x", encoding="utf-8")
    with pytest.raises(StorageConfigurationError):
        LocalStorageAdapter(file_root)
    with pytest.raises(StorageConfigurationError):
        LocalStorageAdapter("   ")

    adapter = LocalStorageAdapter(tmp_path / "store")
    with pytest.raises(InvalidStorageKeyError):
        adapter.put_bytes("../outside.pdf", b"%PDF-1.7", content_type="application/pdf")
    with pytest.raises(InvalidStorageKeyError):
        adapter.get_bytes("orgs/../../outside.pdf")
    assert not (tmp_path / "outside.pdf").exists()


def test_local_storage_rejects_symlink_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = LocalStorageAdapter(tmp_path / "store")
    outside = tmp_path / "secret.pdf"
    outside.write_bytes(b"secret")

    key = "orgs/o1/agreements/a1/documents/link.pdf"
    target = adapter.root / key
    target.parent.mkdir(parents=True, exist_ok=True)

    symlink_created = False
    try:
        target.symlink_to(outside)
        symlink_created = True
    except OSError:
        # Windows without Developer Mode / admin privilege may block real symlinks;
        # still deterministically verify symlink rejection via Path.is_symlink.
        pass

    if symlink_created:
        with pytest.raises(InvalidStorageKeyError):
            adapter.get_bytes(key)
        with pytest.raises(InvalidStorageKeyError):
            adapter.put_bytes(key, b"overwrite", content_type="application/pdf")
        with pytest.raises(InvalidStorageKeyError):
            adapter.delete(key)
        with pytest.raises(InvalidStorageKeyError):
            adapter.exists(key)
        assert outside.read_bytes() == b"secret"
    else:
        orig_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            if self == target or self == target.parent:
                return True
            return orig_is_symlink(self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)
        with pytest.raises(InvalidStorageKeyError):
            adapter.get_bytes(key)
        with pytest.raises(InvalidStorageKeyError):
            adapter.put_bytes(key, b"overwrite", content_type="application/pdf")
        with pytest.raises(InvalidStorageKeyError):
            adapter.delete(key)
        with pytest.raises(InvalidStorageKeyError):
            adapter.exists(key)


def test_s3_storage_adapter_contract_with_mock_client() -> None:
    client = _FakeS3Client()
    adapter = S3StorageAdapter(bucket="test-bucket", client=client)
    key = "orgs/o1/agreements/a1/documents/d1.pdf"

    assert adapter.bucket == "test-bucket"
    assert adapter.exists(key) is False
    with pytest.raises(ObjectNotFoundError):
        adapter.get_bytes(key)
    adapter.delete(key)

    adapter.put_bytes(key, b"%PDF-1.7 mock", content_type="application/pdf")
    assert adapter.exists(key) is True
    assert adapter.get_bytes(key) == b"%PDF-1.7 mock"
    assert client.objects[("test-bucket", key)] == (b"%PDF-1.7 mock", "application/pdf")

    with pytest.raises(InvalidStorageKeyError):
        adapter.put_bytes("../bad.pdf", b"%PDF-1.7", content_type="application/pdf")

    client.fail_on = "put"
    with pytest.raises(StorageError):
        adapter.put_bytes(key, b"x", content_type="application/pdf")
    client.fail_on = "get"
    with pytest.raises(StorageError):
        adapter.get_bytes(key)
    client.fail_on = "delete"
    with pytest.raises(StorageError):
        adapter.delete(key)
    client.fail_on = "head"
    with pytest.raises(StorageError):
        adapter.exists(key)
    client.fail_on = None

    adapter.delete(key)
    assert adapter.exists(key) is False


def test_s3_storage_adapter_requires_valid_bucket_and_client() -> None:
    with pytest.raises(StorageConfigurationError):
        S3StorageAdapter(bucket="  ", client=_FakeS3Client())
    with pytest.raises(StorageConfigurationError):
        S3StorageAdapter(bucket="bucket", client=None)
    with pytest.raises(StorageConfigurationError):
        S3StorageAdapter(bucket="bucket", client=object())  # type: ignore[arg-type]


def test_storage_factory_local_and_s3(tmp_path: Path) -> None:
    local_settings = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        storage_backend="local",
        storage_local_path=str(tmp_path / "local"),
    )
    local_adapter = build_storage_adapter(local_settings)
    assert isinstance(local_adapter, LocalStorageAdapter)

    s3_settings = Settings(
        database_url=_VALID_DB_URL,  # type: ignore[arg-type]
        storage_backend="s3",
        s3_endpoint="https://s3.example.invalid",
        s3_bucket="private-docs",
        s3_access_key_id="fake-access-key",  # type: ignore[arg-type]
        s3_secret_access_key="fake-secret-key",  # type: ignore[arg-type]
    )
    with pytest.raises(StorageConfigurationError, match="injected S3 client"):
        build_storage_adapter(s3_settings)
    s3_adapter = build_storage_adapter(s3_settings, s3_client=_FakeS3Client())
    assert isinstance(s3_adapter, S3StorageAdapter)
    assert s3_adapter.bucket == "private-docs"
