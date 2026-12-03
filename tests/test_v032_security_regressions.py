"""v0.3.2 回归：管理员重置吊销 API Key、恢复码兜底、CSV 往返与恢复安全。"""
import csv
import io
import json
import sqlite3

import bcrypt
import pytest
from cryptography.fernet import Fernet
from flask import request
from werkzeug.datastructures import FileStorage

from app import create_app
from app.db import get_db, init_db
from app.routes import admin as admin_routes
from app.services import totp
from app.services.apikeys import authenticate_api_key, create_key
from app.services.auth import admin_reset_password, admin_update_user
from app.services.backup import restore_backup, validate_backup_file
from app.services.excelio import (
    EXPORT_COLUMNS,
    _CSV_ESCAPE_COLUMN,
    _CSV_PASSWORD_ESCAPE,
    build_export,
    import_rows,
    read_import_file,
)


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "v032-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
    })
    init_db(app)
    return app


def _insert_target(app, username="target", email="target@example.invalid"):
    with app.app_context():
        conn = get_db()
        user_id = conn.execute(
            "INSERT INTO users (username, email, password) VALUES (?, ?, ?)",
            (username, email, "x"),
        ).lastrowid
        conn.commit()
        return user_id


@pytest.mark.parametrize("reset_kind", ["update", "reset"])
def test_admin_password_reset_revokes_api_keys(app, reset_kind):
    target_id = _insert_target(app)
    with app.app_context():
        admin_id = get_db().execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
        key = create_key(target_id, "regression")
        if reset_kind == "update":
            ok, _ = admin_update_user(
                admin_id, target_id, "target", "target@example.invalid",
                "Str0ng-NewPass!123",
            )
        else:
            ok, _, _ = admin_reset_password(admin_id, target_id)
        assert ok
        assert get_db().execute(
            "SELECT COUNT(*) FROM api_keys WHERE user_id=?", (target_id,)
        ).fetchone()[0] == 0
        with app.test_request_context(headers={"Authorization": f"Bearer {key}"}):
            user_id, _ = authenticate_api_key(request)
        assert user_id is None


def test_recovery_code_works_when_totp_secret_is_unusable(app):
    recovery_code = "ABCD1234"
    digest = bcrypt.hashpw(recovery_code.encode(), bcrypt.gensalt(rounds=4)).decode()
    with app.app_context():
        conn = get_db()
        user_id = conn.execute(
            "INSERT INTO users (username, email, password, totp_secret, totp_enabled, recovery_codes)"
            " VALUES (?, ?, ?, ?, 1, ?)",
            ("totp-user", "totp@example.invalid", "x", "not-a-fernet-token",
             json.dumps([digest])),
        ).lastrowid
        conn.commit()
        row = get_db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        assert totp.verify_login_code(row, recovery_code) == (True, True)
        row = get_db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        assert totp.verify_login_code(row, recovery_code) == (False, False)


@pytest.mark.parametrize("password", [
    "=secret", "+cmd", "-cmd", "@sum", "\tvalue", "\rvalue",
    "'=legacy", "__PDM_CSV_ESCAPE__:literal", " plain ",
])
def test_csv_password_round_trip_is_lossless(app, password):
    with app.app_context():
        result = import_rows(1, [{
            "device_model": "device", "serial_number": "", "location": "",
            "node_name": "", "ip_address": "", "username": "root",
            "password": password, "port": "22", "access_method": "",
            "project_name": "", "remark1": "", "remark2": "",
        }])
        assert result["imported"] == 1, result
        stream, _, _ = build_export(1, "csv")
        raw = stream.getvalue().decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(raw)))
        assert rows[0][-1] == _CSV_ESCAPE_COLUMN
        assert rows[1][-1] == "1"
        password_index = EXPORT_COLUMNS.index("password")
        assert rows[1][password_index].startswith(_CSV_PASSWORD_ESCAPE) == (
            password[:1] in ("=", "+", "-", "@", "\t", "\r")
            or password.startswith(_CSV_PASSWORD_ESCAPE)
        )
        uploaded = FileStorage(stream=io.BytesIO(stream.getvalue()), filename="export.csv")
        assert read_import_file(uploaded)[0]["password"] == password


def test_legacy_csv_without_marker_keeps_existing_import_behavior(app):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS)
    writer.writerow(["device", "", "", "", "", "root", "'=legacy", "22", "", "", "", ""])
    uploaded = FileStorage(
        stream=io.BytesIO(buffer.getvalue().encode("utf-8-sig")),
        filename="legacy.csv",
    )
    with app.app_context():
        assert read_import_file(uploaded)[0]["password"] == "'=legacy"


def _write_invalid_backup(path):
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE passwords (id INTEGER PRIMARY KEY)")
        conn.execute("PRAGMA application_id = 1346653489")


def test_invalid_backup_is_rejected_without_replacing_current_database(app, tmp_path):
    invalid = tmp_path / "invalid.db"
    _write_invalid_backup(invalid)
    ok, message = validate_backup_file(str(invalid))
    assert not ok and "缺少必要列" in message
    with app.app_context():
        ok, message = restore_backup(str(invalid), 1)
        assert not ok
        columns = {row[1] for row in get_db().execute("PRAGMA table_info(users)")}
        assert "username" in columns
        assert get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 1


def test_restore_route_removes_temp_file_after_success(app, monkeypatch):
    with app.app_context():
        get_db().execute("UPDATE users SET must_change_password=0 WHERE username='admin'")
        get_db().commit()
    captured = {}

    def fake_restore(path, user_id):
        captured["path"] = path
        return True, "恢复成功"

    monkeypatch.setattr(admin_routes.backup_svc, "restore_backup", fake_restore)
    client = app.test_client()
    login = client.post("/login", data={"username": "admin", "password": "admin123"})
    assert login.status_code == 302
    response = client.post(
        "/restore",
        data={
            "confirm": "RESTORE",
            "backup_file": (io.BytesIO(b"temporary"), "backup.db"),
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert captured["path"]
    from pathlib import Path
    assert not Path(captured["path"]).exists()
