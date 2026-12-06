"""v0.3.6 回归：交付包敏感排除、 ragged 导入拒绝与跨进程数据库锁。"""
import csv
import io
import multiprocessing
import threading

import pytest
from cryptography.fernet import Fernet
from flask import Flask
from openpyxl import Workbook
from werkzeug.datastructures import FileStorage

from app import create_app
from app.db import close_db, exclusive_db_lock, get_db, init_db
from app.services.excelio import EXPORT_COLUMNS, read_import_file
from app.utils.validators import ValidationError
from package_release import should_exclude


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "v036-test-secret",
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


def test_ragged_csv_extra_data_cell_is_rejected(app):
    headers = EXPORT_COLUMNS + [""]
    row = ["device", "", "", "", "", "root", "secret", "22", "", "", "", "", "otpauth://secret"]
    with app.app_context():
        with pytest.raises(ValidationError, match="标准列之外的非空数据"):
            read_import_file(_csv_file(headers, row))


def test_blank_header_xlsx_extra_data_cell_is_rejected(app):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(EXPORT_COLUMNS + [""])
    sheet.append(["device", "", "", "", "", "root", "secret", "22", "", "", "", "", "otpauth://secret"])
    stream = io.BytesIO()
    workbook.save(stream)
    stream.seek(0)
    uploaded = FileStorage(stream=stream, filename="import.xlsx")
    with app.app_context():
        with pytest.raises(ValidationError, match="标准列之外的非空数据"):
            read_import_file(uploaded)


@pytest.mark.parametrize("path", [
    ".env.production", ".env.local", "tls.key", "server.pem",
    "password_manager.db-journal",
])
def test_packager_excludes_secret_and_sqlite_sidecar_files(path):
    assert should_exclude(path)


def test_packager_keeps_environment_example():
    assert not should_exclude(".env.example")


def _hold_shared_db_lock(db_path, ready, release):
    app = Flask(__name__)
    app.config["DATABASE"] = db_path
    with app.app_context():
        get_db()
        ready.set()
        release.wait(timeout=15)
        close_db()


def test_exclusive_restore_lock_waits_for_other_process_connection(tmp_path):
    db_path = str(tmp_path / "shared-lock.db")
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    release = context.Event()
    acquired = context.Event()
    process = context.Process(target=_hold_shared_db_lock, args=(db_path, ready, release))
    process.start()
    try:
        assert ready.wait(timeout=15)
        thread = threading.Thread(target=lambda: _acquire_exclusive(db_path, acquired))
        thread.start()
        assert not acquired.wait(timeout=0.5)
        release.set()
        assert acquired.wait(timeout=15)
        thread.join(timeout=15)
        assert not thread.is_alive()
    finally:
        release.set()
        process.join(timeout=15)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
    assert process.exitcode == 0


def _acquire_exclusive(db_path, acquired):
    with exclusive_db_lock(db_path):
        acquired.set()
