"""v0.3.12 回归：venv 识别、上传目录、WAL 迁移与存量权限。"""
import os
import sqlite3
import stat
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app import create_app, paths
from app.config import _ensure_env_file
from app.db import init_db


def test_project_local_venv_is_treated_as_installed_wheel(tmp_path, monkeypatch):
    project = tmp_path / "project"
    package = project / ".venv" / "lib" / "python3.11" / "site-packages" / "app"
    package.mkdir(parents=True)
    (package / "paths.py").write_text("", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    target = str(tmp_path / "user-data")
    monkeypatch.setattr(paths, "_user_data_dir", lambda: target)
    monkeypatch.setattr(paths, "_migrate_legacy_data", lambda legacy, dest: None)
    assert paths._base_dir(str(package / "paths.py")) == target


def test_upload_folder_from_env_reaches_flask_config(tmp_path, monkeypatch):
    upload = str(tmp_path / "custom-uploads")
    monkeypatch.setenv("UPLOAD_FOLDER", upload)
    paths.configure_paths()
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "v042-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
    })
    init_db(app)
    assert app.config["UPLOAD_FOLDER"] == upload


def test_legacy_wal_database_migration_uses_consistent_snapshot(tmp_path):
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    legacy.mkdir()
    db_path = legacy / "password_manager.db"
    writer = sqlite3.connect(db_path)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT)")
        writer.execute("INSERT INTO records (value) VALUES ('committed')")
        writer.commit()
        assert (legacy / "password_manager.db-wal").exists()
        paths._migrate_legacy_data(str(legacy), str(target))
        with sqlite3.connect(target / "password_manager.db") as restored:
            assert restored.execute("SELECT value FROM records").fetchone()[0] == "committed"
    finally:
        writer.close()


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits only")
def test_existing_secret_file_permissions_are_tightened(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET_KEY=old\n", encoding="utf-8")
    env_file.chmod(0o644)
    _ensure_env_file(str(tmp_path))
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits only")
def test_migrated_secret_file_permissions_are_tightened(tmp_path):
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    legacy.mkdir()
    (legacy / ".env").write_text("SECRET_KEY=old\n", encoding="utf-8")
    (legacy / ".env").chmod(0o644)
    paths._migrate_legacy_data(str(legacy), str(target))
    assert stat.S_IMODE((target / ".env").stat().st_mode) == 0o600
