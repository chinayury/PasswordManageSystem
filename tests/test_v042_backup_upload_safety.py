"""v0.3.12 回归：原子备份、附件上传与回收站输出安全。"""
import io
import sqlite3
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from werkzeug.datastructures import FileStorage

from app import create_app
from app.db import get_db, init_db
from app.services import backup as backup_svc
from app.services import records as record_svc
from app.utils.validators import ValidationError


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "v042-backup-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
        "UPLOAD_FOLDER": str(tmp_path / "uploads"),
    })
    init_db(app)
    return app


def test_backup_creation_is_atomic_and_unique(app):
    with app.app_context():
        first = backup_svc.create_backup(1)
        second = backup_svc.create_backup(1)
        assert first != second
        for name in (first, second):
            path = backup_svc.backup_path(name)
            assert path
            with sqlite3.connect(path) as conn:
                assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not list(Path(app.config["BACKUP_FOLDER"]).glob(".backup_*.tmp"))


def test_failed_backup_publication_leaves_no_partial_files(app, monkeypatch):
    with app.app_context():
        before = set(Path(app.config["BACKUP_FOLDER"]).glob("backup_*.db"))
        monkeypatch.setattr(backup_svc.os, "replace", lambda *args: (_ for _ in ()).throw(OSError("simulated")))
        with pytest.raises(OSError):
            backup_svc.create_backup(1)
        after = set(Path(app.config["BACKUP_FOLDER"]).glob("backup_*.db"))
        assert after == before
        assert not list(Path(app.config["BACKUP_FOLDER"]).glob(".backup_*.tmp"))


def test_upload_traversal_name_is_replaced_with_uuid(app):
    payload = b"\x89PNG\r\n\x1a\n" + b"payload"
    uploaded = FileStorage(
        stream=io.BytesIO(payload), filename="../../escape.png",
        content_type="image/png",
    )
    with app.app_context():
        stored = record_svc.save_uploaded_file(uploaded)
        assert stored and "/" not in stored and "\\" not in stored
        assert (Path(app.config["UPLOAD_FOLDER"]) / stored).read_bytes() == payload


def test_non_image_content_disguised_as_image_is_rejected(app):
    uploaded = FileStorage(
        stream=io.BytesIO(b"not-an-image-payload"),
        filename="payload.png", content_type="image/png",
    )
    with app.app_context():
        with pytest.raises(ValidationError, match="文件头"):
            record_svc.save_uploaded_file(uploaded)


def test_recycle_bin_escapes_stored_script_labels(app):
    with app.app_context():
        get_db().execute("UPDATE users SET must_change_password=0 WHERE username='admin'")
        get_db().execute(
            "INSERT INTO passwords (user_id, device_model, username, port, deleted_at)"
            " VALUES (1, '<script>alert(1)</script>', 'root', '22', datetime('now'))"
        )
        get_db().commit()
    client = app.test_client()
    assert client.post(
        "/login", data={"username": "admin", "password": "admin123"}
    ).status_code == 302
    response = client.get("/recycle-bin")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in body
