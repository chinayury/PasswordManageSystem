"""v0.3.10 回归：wheel 数据目录、恢复连接关闭与摘要提取。"""
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from flask import g

from app import create_app
from app import paths
from app.db import init_db
from app.services import backup as backup_svc
from package_release import should_exclude


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "v040-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
    })
    init_db(app)
    return app


def test_installed_wheel_fallback_uses_user_data_directory(monkeypatch):
    monkeypatch.setattr(paths, "_ROOT_MARKERS", ())
    monkeypatch.setattr(paths, "_migrate_legacy_data", lambda legacy, target: None)
    base = paths._base_dir()
    assert Path(base).name == "PasswordManageSystem"
    assert "site-packages" not in base.lower()


def test_env_example_is_exact_case_only():
    assert not should_exclude(".env.example")
    assert should_exclude(".ENV.EXAMPLE")
    assert should_exclude(".Env.Example")


def test_restore_closes_bypass_audit_connection_before_return(app):
    with app.app_context():
        name = backup_svc.create_backup(1)
        backup = backup_svc.backup_path(name)
        assert backup
        ok, message = backup_svc.restore_backup(backup, 1)
        assert ok, message
        assert "db" not in g


def test_extract_image_digest_selects_exact_repository():
    script = Path("scripts/extract_image_digest.py")
    prefix = "ghcr.io/chinayury/passwordmanagesystem@sha256:"
    expected = prefix + "a" * 64
    fixture = f"pdm@sha256:{'b' * 64}\n{expected}\n"
    result = subprocess.run(
        [sys.executable, str(script), prefix],
        input=fixture, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0
    assert result.stdout.strip() == expected


def test_extract_image_digest_rejects_no_match():
    script = Path("scripts/extract_image_digest.py")
    result = subprocess.run(
        [sys.executable, str(script), "ghcr.io/chinayury/passwordmanagesystem@sha256:"],
        input="pdm@sha256:" + "b" * 64 + "\n",
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 1
    assert result.stdout == ""
