"""v0.3.5 回归：导入列防丢、恢复暂存安全与发布/加密基线。"""
import csv
import io
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, MultiFernet
from openpyxl import Workbook
from werkzeug.datastructures import FileStorage

from app import create_app
from app.db import init_db
from app.services import backup as backup_svc
from app.services.excelio import EXPORT_COLUMNS, read_import_file
from app.utils.validators import ValidationError
from package_release import should_exclude


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "v035-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
    })
    init_db(app)
    return app


def _csv_file(headers, row):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerow(row)
    return FileStorage(
        stream=io.BytesIO(buffer.getvalue().encode("utf-8-sig")),
        filename="import.csv",
    )


def test_csv_named_extra_column_is_rejected(app):
    headers = EXPORT_COLUMNS + ["totp"]
    row = ["device", "", "", "", "", "root", "secret", "22", "", "", "", "", "otpauth://x"]
    with app.app_context():
        with pytest.raises(ValidationError, match="不支持的列"):
            read_import_file(_csv_file(headers, row))


def test_xlsx_named_extra_column_is_rejected(app):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(EXPORT_COLUMNS + ["otpauth"])
    sheet.append(["device", "", "", "", "", "root", "secret", "22", "", "", "", "", "otpauth://x"])
    stream = io.BytesIO()
    workbook.save(stream)
    stream.seek(0)
    uploaded = FileStorage(stream=stream, filename="import.xlsx")
    with app.app_context():
        with pytest.raises(ValidationError, match="不支持的列"):
            read_import_file(uploaded)


def test_csv_blank_trailing_columns_are_allowed(app):
    headers = EXPORT_COLUMNS + ["", ""]
    row = ["device", "", "", "", "", "root", "secret", "22", "", "", "", "", "", ""]
    with app.app_context():
        assert read_import_file(_csv_file(headers, row))[0]["password"] == "secret"


def test_restore_staging_uses_unique_paths(tmp_path):
    source = tmp_path / "upload.db"
    target = tmp_path / "live.db"
    source.write_bytes(b"backup")
    first = backup_svc._stage_next_to_target(str(source), str(target))
    second = backup_svc._stage_next_to_target(str(source), str(target))
    try:
        assert first != second
        assert Path(first).read_bytes() == b"backup"
        assert Path(second).read_bytes() == b"backup"
    finally:
        Path(first).unlink(missing_ok=True)
        Path(second).unlink(missing_ok=True)


def test_restore_staging_copy_failure_removes_partial_file(tmp_path, monkeypatch):
    source = tmp_path / "upload.db"
    target = tmp_path / "live.db"
    source.write_bytes(b"backup")

    def failing_copy(src, dst):
        Path(dst).write_bytes(b"partial")
        raise OSError("simulated disk full")

    monkeypatch.setattr(backup_svc.shutil, "copy2", failing_copy)
    with pytest.raises(OSError):
        backup_svc._stage_next_to_target(str(source), str(target))
    assert list(tmp_path.glob(".restore_staged_*")) == []


@pytest.mark.parametrize("path", [
    "password_manager.db.restore_staged",
    "password_manager.db.restore_staged_abc.db",
    "password_manager.db.restore_lock",
])
def test_packager_excludes_restore_artifacts(path):
    assert should_exclude(path)


def test_cryptography_patch_restores_fernet_input_compatibility():
    key = Fernet.generate_key()
    token = Fernet(key).encrypt(b"secret")
    spaced_token = token[:20] + b" \n\t" + token[20:]
    assert Fernet(key).decrypt(spaced_token) == b"secret"
    assert MultiFernet(Fernet(item) for item in [key]).decrypt(token) == b"secret"
