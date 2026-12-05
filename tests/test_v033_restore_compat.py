"""v0.3.3 回归：旧备份完整迁移、CSV 新旧格式识别与恢复失败清理。"""
import csv
import io
import sqlite3
import tempfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from werkzeug.datastructures import FileStorage

from app import create_app
from app.db import get_db, init_db
from app.routes import admin as admin_routes
from app.services.backup import restore_backup, validate_backup_file
from app.services.excelio import EXPORT_COLUMNS, read_import_file
from app.services.records import create_record, get_record, record_to_api_dict


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "v033-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
    })
    init_db(app)
    return app


def _write_partial_legacy_backup(path):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, email TEXT,"
            " password TEXT, is_admin INTEGER, email_verified INTEGER, created_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE passwords (id INTEGER PRIMARY KEY, user_id INTEGER, project_id INTEGER,"
            " device_model TEXT, serial_number TEXT, location TEXT, node_name TEXT,"
            " ip_address TEXT, username TEXT, password TEXT, port TEXT, access_method TEXT,"
            " remark1 TEXT, remark2 TEXT, file1_path TEXT, file2_path TEXT, created_at TEXT)"
        )
        conn.execute(
            "INSERT INTO users (id, username, email, password, is_admin, email_verified, created_at)"
            " VALUES (1, 'legacy', 'legacy@example.invalid', 'x', 0, 1, '2026-01-01 00:00:00')"
        )
        conn.execute("PRAGMA application_id = 0")


def test_partial_legacy_backup_is_fully_migrated_before_restore(app, tmp_path):
    backup = tmp_path / "legacy.db"
    _write_partial_legacy_backup(backup)
    ok, message = validate_backup_file(str(backup))
    assert ok, message
    with app.app_context():
        ok, message = restore_backup(str(backup), 1)
        assert ok, message
        tables = {
            row[0] for row in get_db().execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"users", "passwords", "projects", "operation_logs", "api_keys"} <= tables
        user_columns = {row[1] for row in get_db().execute("PRAGMA table_info(users)")}
        assert {"is_active", "totp_enabled", "session_epoch"} <= user_columns
        assert get_db().execute("SELECT username FROM users WHERE id=1").fetchone()[0] == "legacy"
        record_id = create_record(1, {
            "project_id": None, "device_model": "restored-device",
            "serial_number": "", "location": "", "node_name": "",
            "ip_address": "", "username": "root", "password": "secret",
            "port": "22", "access_method": "SSH", "remark1": "", "remark2": "",
        }, None, None)
        api_record = record_to_api_dict(get_record(record_id))
        assert api_record["has_file1"] is False and api_record["has_file2"] is False


def test_legacy_csv_marker_like_password_is_not_decoded(app):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    writer.writerow([
        "device", "", "", "", "", "root", "__PDM_CSV_ESCAPE__:abc", "22", "", "", "", "",
    ])
    uploaded = FileStorage(
        stream=io.BytesIO(buffer.getvalue().encode("utf-8-sig")),
        filename="legacy.csv",
    )
    with app.app_context():
        assert read_import_file(uploaded)[0]["password"] == "__PDM_CSV_ESCAPE__:abc"


def _login_admin(app):
    with app.app_context():
        get_db().execute("UPDATE users SET must_change_password=0 WHERE username='admin'")
        get_db().commit()
    client = app.test_client()
    assert client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    ).status_code == 302
    return client


def test_restore_route_cleans_partial_file_when_save_fails(app, tmp_path, monkeypatch):
    client = _login_admin(app)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

    def failing_save(self, destination, *args, **kwargs):
        Path(destination).write_bytes(b"partial")
        raise OSError("simulated disk full")

    monkeypatch.setattr(FileStorage, "save", failing_save)
    response = client.post(
        "/restore",
        data={
            "confirm": "RESTORE",
            "backup_file": (io.BytesIO(b"temporary"), "backup.db"),
        },
    )
    assert response.status_code == 302
    with client.session_transaction() as session:
        assert any("恢复失败" in message for _, message in session["_flashes"])
    assert list(tmp_path.glob("pm_restore_*.db")) == []


def test_restore_route_cleans_file_when_restore_raises(app, tmp_path, monkeypatch):
    client = _login_admin(app)
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

    def failing_restore(path, user_id):
        raise OSError("simulated restore failure")

    monkeypatch.setattr(admin_routes.backup_svc, "restore_backup", failing_restore)
    response = client.post(
        "/restore",
        data={
            "confirm": "RESTORE",
            "backup_file": (io.BytesIO(b"temporary"), "backup.db"),
        },
    )
    assert response.status_code == 302
    with client.session_transaction() as session:
        assert any("恢复失败" in message for _, message in session["_flashes"])
    assert list(tmp_path.glob("pm_restore_*.db")) == []
