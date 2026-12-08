"""v0.3.7 回归：交付包大小写、锁超时、CSV 标记列与发布门禁。"""
import csv
import io
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from flask import Flask
from werkzeug.datastructures import FileStorage

from app import create_app
from app import db as db_module
from app.db import close_db, exclusive_db_lock, get_db, init_db
from app.services.excelio import EXPORT_COLUMNS, read_import_file
from app.utils.validators import ValidationError
from package_release import should_exclude


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "v037-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
    })
    init_db(app)
    return app


@pytest.mark.parametrize("path", [
    "TLS.KEY", "SERVER.PEM", "vault.sqlite-wal", "vault.sqlite-shm",
    "vault.sqlite-journal", ".ENV.PRODUCTION",
])
def test_packager_normalizes_case_and_excludes_generic_sidecars(path):
    assert should_exclude(path)


def test_csv_marker_column_rejects_unexpected_value(app):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(EXPORT_COLUMNS + ["__pdm_csv_escape_v1__"])
    writer.writerow(["device", "", "", "", "", "root", "secret", "22", "", "", "", "", "otpauth://secret"])
    uploaded = FileStorage(
        stream=io.BytesIO(buffer.getvalue().encode("utf-8-sig")),
        filename="import.csv",
    )
    with app.app_context():
        with pytest.raises(ValidationError, match="标记列仅允许空值或 1"):
            read_import_file(uploaded)


def test_gate_timeout_releases_writer_state(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "_DB_LOCK_TIMEOUT", 0.2)
    db_path = str(tmp_path / "timeout.db")
    app = Flask(__name__)
    app.config["DATABASE"] = db_path
    with app.app_context():
        get_db()
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            with exclusive_db_lock(db_path):
                pass
        assert time.monotonic() - started < 2
        close_db()
    with exclusive_db_lock(db_path):
        pass


def test_release_workflow_gates_docker_on_tests_and_smoke():
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "needs: [build, image-smoke]" in workflow
    assert "python -m pytest tests/ -q" in workflow
    assert "container health verified" in workflow
