"""v0.3.8 回归：交付包、恢复锁、发布产物一致性与授权边界。"""
import csv
import io
import time

import bcrypt
import pytest
from cryptography.fernet import Fernet

from app import create_app
from app.db import get_db, init_db
from app.services import backup as backup_svc
from app.services import health as health_svc
from app.services import shares as share_svc
from app.services.excelio import build_export
from app.services.records import list_records
from package_release import should_exclude


@pytest.fixture()
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "v038-test-secret",
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "DATABASE": str(tmp_path / "test.db"),
        "BACKUP_FOLDER": str(tmp_path / "backups"),
    })
    init_db(app)
    return app


def _create_user(app, username, password="TestPassword123!"):
    digest = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=4)).decode()
    with app.app_context():
        conn = get_db()
        user_id = conn.execute(
            "INSERT INTO users (username, email, password, email_verified, is_active)"
            " VALUES (?, ?, ?, 1, 1)",
            (username, f"{username}@example.invalid", digest),
        ).lastrowid
        conn.commit()
        return user_id


def _create_record(app, user_id, device_model):
    with app.app_context():
        conn = get_db()
        record_id = conn.execute(
            "INSERT INTO passwords (user_id, device_model, username, password, port, created_at, updated_at)"
            " VALUES (?, ?, 'root', '', '22', datetime('now'), datetime('now'))",
            (user_id, device_model),
        ).lastrowid
        conn.commit()
        return record_id


@pytest.mark.parametrize("path", [
    "Uploads/private.pdf", "Data/.secrets.env", "vault.sqlite", "vault.sqlite3",
    ".ENV.EXAMPLE", ".Env.Example",
])
def test_packager_excludes_mixed_case_directories_and_sqlite_names(path):
    assert should_exclude(path)


def test_restore_mutex_timeout_is_bounded(monkeypatch):
    monkeypatch.setattr(backup_svc, "_RESTORE_LOCK_TIMEOUT", 0.2)
    backup_svc._restore_lock.acquire()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            with backup_svc._timed_restore_lock():
                pass
        assert time.monotonic() - started < 2
    finally:
        backup_svc._restore_lock.release()
    with backup_svc._timed_restore_lock():
        pass


def test_release_workflow_tests_and_publishes_exact_artifacts():
    workflow = open(".github/workflows/release.yml", encoding="utf-8").read()
    assert "python -m pip install dist/*.whl pytest==9.2.0" in workflow
    assert "docker save pdm:release-smoke -o release-image.tar" in workflow
    assert "docker load -i image/release-image.tar" in workflow
    assert 'docker tag pdm:release-smoke "${IMAGE_NAME}:${RELEASE_TAG}"' in workflow
    assert "python scripts/extract_image_digest.py" in workflow
    assert "printf '%s\\n' \"${{ needs.docker.outputs.digest }}\" > dist/image-digest.txt" in workflow


def test_record_list_search_count_and_export_are_owner_scoped(app):
    owner = _create_user(app, "owner")
    other = _create_user(app, "other")
    _create_record(app, owner, "owner-device")
    _create_record(app, other, "other-device")
    with app.app_context():
        rows, total = list_records(owner, search="device")
        assert total == 1
        assert [row["device_model"] for row in rows] == ["owner-device"]
        stream, _, _ = build_export(owner, "csv")
        exported = list(csv.reader(io.StringIO(stream.getvalue().decode("utf-8-sig"))))
        assert exported[1][0] == "owner-device"
        assert all(row[0] != "other-device" for row in exported[1:])


def test_shared_with_me_only_returns_active_shares(app):
    owner = _create_user(app, "owner")
    recipient = _create_user(app, "recipient")
    stranger = _create_user(app, "stranger")
    shared_record = _create_record(app, owner, "shared-device")
    private_record = _create_record(app, owner, "private-device")
    with app.app_context():
        share_svc.share_record(shared_record, owner, "recipient", False, 0)
        conn = get_db()
        conn.execute(
            "INSERT INTO shared_records (record_id, owner_id, shared_with_id, can_edit, expires_at)"
            " VALUES (?, ?, ?, 0, datetime('now', '-1 hour'))",
            (private_record, owner, recipient),
        )
        conn.commit()
        assert [row["id"] for row in share_svc.shared_with_me(recipient)] == [shared_record]
        assert share_svc.shared_with_me(stranger) == []


def test_health_run_visibility_and_lists_are_scoped(app):
    owner = _create_user(app, "owner")
    other = _create_user(app, "other")
    with app.app_context():
        conn = get_db()
        owner_run = conn.execute(
            "INSERT INTO password_health_runs (scope_type, scope_id, status, created_by)"
            " VALUES ('user', ?, 'done', ?)", (owner, owner),
        ).lastrowid
        other_run = conn.execute(
            "INSERT INTO password_health_runs (scope_type, scope_id, status, created_by)"
            " VALUES ('user', ?, 'done', ?)", (other, other),
        ).lastrowid
        conn.commit()
        assert health_svc.visible_run(owner_run, False, owner)["id"] == owner_run
        assert health_svc.visible_run(owner_run, False, other) is None
        assert [row["id"] for row in health_svc.list_runs(False, other)] == [other_run]
        assert {row["id"] for row in health_svc.list_runs(True, owner)} == {owner_run, other_run}


def test_health_report_route_hides_other_users_run(app):
    owner = _create_user(app, "owner")
    other = _create_user(app, "other")
    with app.app_context():
        conn = get_db()
        owner_run = conn.execute(
            "INSERT INTO password_health_runs (scope_type, scope_id, status, created_by)"
            " VALUES ('user', ?, 'done', ?)", (owner, owner),
        ).lastrowid
        conn.commit()
    client = app.test_client()
    assert client.post(
        "/login", data={"username": "other", "password": "TestPassword123!"}
    ).status_code == 302
    assert client.get(f"/health/report/{owner_run}").status_code == 404
    assert client.get(f"/health/report/{owner_run}/export").status_code == 404
