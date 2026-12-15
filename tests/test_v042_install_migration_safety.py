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
    old_paths = {
        name: getattr(paths, name)
        for name in ("BASE_DIR", "DATABASE_PATH", "UPLOAD_FOLDER", "BACKUP_FOLDER", "LOG_FOLDER")
    }
    upload = str(tmp_path / "custom-uploads")
    monkeypatch.setenv("UPLOAD_FOLDER", upload)
    try:
        paths.configure_paths()
        app = create_app({
            "TESTING": True,
            "SECRET_KEY": "v042-test-secret",
            "ENCRYPTION_KEY": Fernet.generate_key().decode(),
            "DATABASE": str(tmp_path / "test.db"),
        })
        init_db(app)
        assert app.config["UPLOAD_FOLDER"] == upload
    finally:
        for name, value in old_paths.items():
            setattr(paths, name, value)


def _write_legacy_data(folder, value="migrated"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".env").write_text("SECRET_KEY=old\n", encoding="utf-8")
    with sqlite3.connect(folder / "password_manager.db") as conn:
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO records (value) VALUES (?)", (value,))


def test_migration_is_idempotent_across_restarts(tmp_path):
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    _write_legacy_data(legacy)
    paths._migrate_legacy_data(str(legacy), str(target))
    assert (target / paths._MIGRATION_MARKER).exists()
    paths._migrate_legacy_data(str(legacy), str(target))
    with sqlite3.connect(target / "password_manager.db") as conn:
        assert conn.execute("SELECT value FROM records").fetchone()[0] == "migrated"


def test_first_run_data_does_not_block_later_starts(tmp_path):
    """无旧数据时，首次运行在用户目录生成的数据不应被误判为迁移冲突。"""
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    target.mkdir()
    (target / ".env").write_text("SECRET_KEY=new\n", encoding="utf-8")
    paths._migrate_legacy_data([str(legacy)], str(target))
    assert (target / paths._MIGRATION_MARKER).exists()
    assert (target / ".env").read_text(encoding="utf-8") == "SECRET_KEY=new\n"
    # 二次启动直接返回，不重复写标记、不改动已有数据
    paths._migrate_legacy_data([str(legacy)], str(target))
    assert (target / ".env").read_text(encoding="utf-8") == "SECRET_KEY=new\n"


def test_target_and_legacy_data_still_require_manual_merge(tmp_path):
    """新旧目录同时有数据且缺少标记时仍拒绝启动，避免覆盖。"""
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    _write_legacy_data(legacy, value="legacy")
    target.mkdir()
    (target / ".env").write_text("SECRET_KEY=new\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="人工核对"):
        paths._migrate_legacy_data(str(legacy), str(target))
    assert not (target / paths._MIGRATION_MARKER).exists()


def test_project_local_venv_migrates_project_root_data(tmp_path, monkeypatch):
    project = tmp_path / "project"
    package = project / ".venv" / "lib" / "python3.11" / "site-packages" / "app"
    package.mkdir(parents=True)
    (package / "paths.py").write_text("", encoding="utf-8")
    (project / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    _write_legacy_data(project, value="project-root-data")
    target = tmp_path / "user-data"
    monkeypatch.setattr(paths, "_user_data_dir", lambda: str(target))
    assert paths._base_dir(str(package / "paths.py")) == str(target)
    with sqlite3.connect(target / "password_manager.db") as conn:
        assert conn.execute("SELECT value FROM records").fetchone()[0] == "project-root-data"
    assert (target / ".env").read_text(encoding="utf-8").startswith("SECRET_KEY=old")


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
def test_existing_secret_permission_failure_does_not_abort_startup(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET_KEY=old\n", encoding="utf-8")

    def failing_chmod(path, mode):
        raise PermissionError("read-only mounted secret")

    monkeypatch.setattr(os, "chmod", failing_chmod)
    assert _ensure_env_file(str(tmp_path)) == str(env_file)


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
