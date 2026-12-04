"""v0.3.4 回归：旧版 CSV 安全拒绝、附件列校验与 Fernet 补丁基线。"""
import csv
import io
import sqlite3

import pytest
from cryptography.fernet import Fernet
from werkzeug.datastructures import FileStorage

from app import create_app
from app.db import get_db, init_db
from app.services.backup import validate_backup_file
from app.services.crypto import crypto
from app.services.excelio import EXPORT_COLUMNS, read_import_file
from app.utils.validators import ValidationError


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "v034-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
    })
    init_db(app)
    return app


def _csv_with_password(password):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    writer.writerow(["device", "", "", "", "", "root", password, "22", "", "", "", ""])
    return FileStorage(
        stream=io.BytesIO(buffer.getvalue().encode("utf-8-sig")),
        filename="legacy.csv",
    )


@pytest.mark.parametrize("password", [
    "__PDM_CSV_ESCAPE__:=secret",
    "__PDM_CSV_ESCAPE__:__PDM_CSV_ESCAPE__:abc",
])
def test_unmarked_v032_csv_marker_is_rejected_without_silent_corruption(app, password):
    with app.app_context():
        with pytest.raises(ValidationError, match="旧版 CSV 口令转义标记"):
            read_import_file(_csv_with_password(password))


def test_unmarked_legacy_marker_like_password_remains_verbatim(app):
    password = "__PDM_CSV_ESCAPE__:abc"
    with app.app_context():
        assert read_import_file(_csv_with_password(password))[0]["password"] == password


def test_backup_missing_attachment_columns_is_rejected(tmp_path):
    path = tmp_path / "missing-attachments.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, email TEXT,"
            " password TEXT, is_admin INTEGER, email_verified INTEGER, created_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE passwords (id INTEGER PRIMARY KEY, user_id INTEGER, project_id INTEGER,"
            " device_model TEXT, serial_number TEXT, location TEXT, node_name TEXT,"
            " ip_address TEXT, username TEXT, password TEXT, port TEXT, access_method TEXT,"
            " remark1 TEXT, remark2 TEXT, created_at TEXT)"
        )
        conn.execute("PRAGMA application_id = 1346653489")
    ok, message = validate_backup_file(str(path))
    assert not ok and "file1_path" in message


def test_fernet_round_trip_after_cryptography_patch_upgrade(app):
    with app.app_context():
        token = crypto().encrypt("fernet-compatible-secret")
        assert crypto().decrypt(token) == "fernet-compatible-secret"
        assert get_db().execute("SELECT 1").fetchone()[0] == 1
