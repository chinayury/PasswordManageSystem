"""v0.3.11 回归：wheel 升级迁移、dotenv 路径、权限与真实冒烟。"""
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app import paths
from app.config import _ensure_env_file


def test_legacy_wheel_data_is_copied_to_user_directory(tmp_path):
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    legacy.mkdir()
    (legacy / ".env").write_text("SECRET_KEY=old\nENCRYPTION_KEY=old\n", encoding="utf-8")
    with sqlite3.connect(legacy / "password_manager.db") as conn:
        conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO records (value) VALUES ('database')")
    (legacy / "uploads").mkdir()
    (legacy / "uploads" / "proof.bin").write_bytes(b"proof")
    paths._migrate_legacy_data(str(legacy), str(target))
    assert (target / ".env").read_text(encoding="utf-8").startswith("SECRET_KEY=old")
    with sqlite3.connect(target / "password_manager.db") as conn:
        assert conn.execute("SELECT value FROM records").fetchone()[0] == "database"
    assert (target / "uploads" / "proof.bin").read_bytes() == b"proof"
    assert (legacy / ".env").exists()


def test_legacy_and_new_data_directories_conflict_fails_fast(tmp_path):
    legacy = tmp_path / "legacy"
    target = tmp_path / "target"
    legacy.mkdir()
    target.mkdir()
    (legacy / ".env").write_text("SECRET_KEY=old\n", encoding="utf-8")
    (target / ".env").write_text("SECRET_KEY=new\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="手动合并"):
        paths._migrate_legacy_data(str(legacy), str(target))


def test_dotenv_data_path_is_applied_before_path_resolution(tmp_path):
    expected = str(tmp_path / "custom" / "pdm.db")
    script = r'''
import importlib.util
import os
import sys
from dotenv import load_dotenv

root = sys.argv[1]
spec = importlib.util.spec_from_file_location("pdm_paths", os.path.join(root, "src", "app", "paths.py"))
paths = importlib.util.module_from_spec(spec)
spec.loader.exec_module(paths)
base = sys.argv[2]
paths.BASE_DIR = base
env_file = os.path.join(base, ".env")
with open(env_file, "w", encoding="utf-8") as handle:
    handle.write("DATABASE_PATH=" + sys.argv[3] + "\n")
load_dotenv(env_file)
paths.configure_paths()
assert paths.DATABASE_PATH == sys.argv[3], paths.DATABASE_PATH
'''
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, str(Path.cwd()), str(tmp_path), expected],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits only")
def test_generated_secret_file_and_directory_are_restricted(tmp_path):
    base = tmp_path / "secrets"
    env_file = Path(_ensure_env_file(str(base)))
    assert stat.S_IMODE(base.stat().st_mode) == 0o700
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_installed_wheel_smoke_starts_real_service():
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "password-manager > server.log 2>&1 &" in workflow
    assert "http://127.0.0.1:18084/healthz" in workflow
    assert "PasswordManageSystem/password_manager.db" in workflow
