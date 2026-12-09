"""Route-level boundaries for the project-scoped automation API."""
import inspect
import uuid
from datetime import datetime, timezone

from apps.api.models.trash import TrashEntityType
import hashlib
import json
from unittest.mock import MagicMock, patch
import pytest
from pydantic import ValidationError
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from apps.api.middleware.automation_auth import AutomationActor, get_automation_actor
from apps.api.middleware.bootstrap_auth import BootstrapActor, get_bootstrap_actor
from apps.api.models.asset import Asset, AssetVersion, MediaFile, ProcessingStatus
from apps.api.tests.conftest import configure_first_results, configure_project_access_results
from apps.api.routers import automation as automation_module
from apps.api.routers import upload as upload_module
from apps.api.schemas.automation_token import AutomationTokenCreate
from apps.api.schemas.bootstrap import BootstrapProjectAdopt, BootstrapProjectCreate


def _actor():
    user = MagicMock()
    user.id = uuid.uuid4()
    return AutomationActor(token_id=uuid.uuid4(), project_id=uuid.uuid4(), user=user)


def _bootstrap_actor():
    user = MagicMock()
    user.id = uuid.uuid4()
    return BootstrapActor(user=user)


def test_bootstrap_auth_fails_closed_without_configuration(monkeypatch, mock_db):
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_token_sha256", None)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_owner_id", None)

    with pytest.raises(HTTPException) as error:
        get_bootstrap_actor("x" * 48, mock_db)

    assert error.value.status_code == 401


def test_bootstrap_replay_returns_the_same_project_and_token(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    body = BootstrapProjectCreate(name="Program Radio EP3", token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    request_id = uuid.uuid4()
    existing = MagicMock(request_fingerprint=automation_module._bootstrap_fingerprint(body))
    project = MagicMock(id=uuid.uuid4())
    project.name = body.name
    project.project_folder_id = None
    token = MagicMock(id=body.token_id, expires_at="2026-09-07T00:00:00Z")
    mock_db.first.side_effect = [existing, project, token]
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_projects_per_day", 3)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_token_lifetime_hours", 72)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_file_bytes", 10)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_total_upload_bytes", 20)

    response = automation_module.bootstrap_project(body, request_id, mock_db, actor)

    assert response.project_id == project.id
    assert response.token_id == token.id
    assert not mock_db.commit.called


def test_bootstrap_rejects_conflicting_idempotency_reuse(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    body = BootstrapProjectCreate(name="Program Radio EP3", token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    mock_db.first.return_value = MagicMock(request_fingerprint="different")
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_projects_per_day", 3)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_token_lifetime_hours", 72)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_file_bytes", 10)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_total_upload_bytes", 20)

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 409


def _configure_bootstrap_settings(monkeypatch):
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_projects_per_day", 3)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_token_lifetime_hours", 72)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_file_bytes", 10)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_total_upload_bytes", 20)


def test_adopt_bootstrap_project_creates_a_renewable_token(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    project = MagicMock(id=project_id)
    project.name = "Existing UI project"
    membership = MagicMock(role=automation_module.ProjectRole.owner)
    mock_db.first.side_effect = [None, actor.user, project, membership, None]
    mock_db.count.return_value = 0
    _configure_bootstrap_settings(monkeypatch)

    response = automation_module.adopt_bootstrap_project(project_id, body, uuid.uuid4(), mock_db, actor)

    assert response.project_id == project_id
    assert response.token_id == body.token_id
    added = [call.args[0] for call in mock_db.add.call_args_list]
    request = next(item for item in added if isinstance(item, automation_module.AutomationBootstrapRequest))
    token = next(item for item in added if isinstance(item, automation_module.ProjectAutomationToken))
    assert request.project_id == project_id
    assert request.token_id == body.token_id
    assert request.owner_id == actor.user.id

    renewal_db = MagicMock()
    renewal_db.query.return_value = renewal_db
    renewal_db.filter.return_value = renewal_db
    renewal_db.populate_existing.return_value = renewal_db
    renewal_db.with_for_update.return_value = renewal_db
    renewal_membership = MagicMock(role=automation_module.ProjectRole.owner)
    renewal_db.first.side_effect = [None, request, renewal_membership, token, project]
    renewal_db.count.return_value = 0
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_renewals_per_day", 3)
    renewal = automation_module.BootstrapTokenRenewal(token_secret_hash="b" * 64)

    renewed = automation_module.renew_bootstrap_token(project_id, renewal, uuid.uuid4(), renewal_db, actor)

    assert renewed.project_id == project_id
    assert renewed.token_id == body.token_id
    assert token.secret_hash == renewal.token_secret_hash


def test_adopt_bootstrap_project_returns_404_for_non_owner(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    mock_db.first.side_effect = [None, actor.user, MagicMock(id=project_id), MagicMock(role=automation_module.ProjectRole.editor)]
    mock_db.count.return_value = 0
    _configure_bootstrap_settings(monkeypatch)

    with pytest.raises(HTTPException) as error:
        automation_module.adopt_bootstrap_project(project_id, body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 404


def test_adopt_bootstrap_project_returns_404_for_missing_project(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    mock_db.first.side_effect = [None, actor.user, None, None]
    mock_db.count.return_value = 0
    _configure_bootstrap_settings(monkeypatch)

    with pytest.raises(HTTPException) as error:
        automation_module.adopt_bootstrap_project(uuid.uuid4(), body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 404


def test_adopt_bootstrap_project_replays_an_idempotent_request(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    request_id = uuid.uuid4()
    project = MagicMock(id=project_id)
    project.name = "Existing UI project"
    token = MagicMock(id=body.token_id, expires_at="2026-09-07T00:00:00Z")
    existing = MagicMock(request_fingerprint=automation_module._bootstrap_adopt_fingerprint(project_id, body), project_id=project_id, token_id=body.token_id, owner_id=actor.user.id)
    membership = MagicMock(role=automation_module.ProjectRole.owner)
    mock_db.first.side_effect = [existing, project, membership, token]
    _configure_bootstrap_settings(monkeypatch)

    response = automation_module.adopt_bootstrap_project(project_id, body, request_id, mock_db, actor)

    assert response.token_id == body.token_id
    assert not mock_db.add.called
    assert not mock_db.commit.called


def test_adopt_bootstrap_project_replay_requires_current_owner_membership(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    project = MagicMock(id=project_id)
    project.name = "Private UI project"
    existing = MagicMock(
        request_fingerprint=automation_module._bootstrap_adopt_fingerprint(project_id, body),
        project_id=project_id,
        token_id=body.token_id,
        owner_id=actor.user.id,
    )
    membership = MagicMock(role=automation_module.ProjectRole.editor)
    mock_db.first.side_effect = [existing, project, membership]
    _configure_bootstrap_settings(monkeypatch)

    with pytest.raises(HTTPException) as error:
        automation_module.adopt_bootstrap_project(project_id, body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 404
    assert project.name not in error.value.detail
    assert not mock_db.add.called
    assert not mock_db.commit.called


def test_adopt_bootstrap_project_returns_409_for_token_id_collision(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    project = MagicMock(id=project_id)
    project.name = "Existing UI project"
    membership = MagicMock(role=automation_module.ProjectRole.owner)
    mock_db.first.side_effect = [None, actor.user, project, membership, None]
    mock_db.count.return_value = 0
    mock_db.commit.side_effect = IntegrityError("insert", {}, Exception("duplicate token id"))
    _configure_bootstrap_settings(monkeypatch)

    with pytest.raises(HTTPException) as error:
        automation_module.adopt_bootstrap_project(project_id, body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 409
    assert mock_db.rollback.called


def test_adopt_bootstrap_project_hides_another_owners_idempotent_request(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    existing = MagicMock(
        request_fingerprint=automation_module._bootstrap_adopt_fingerprint(project_id, body),
        project_id=project_id,
        token_id=body.token_id,
        owner_id=uuid.uuid4(),
    )
    mock_db.first.return_value = existing
    _configure_bootstrap_settings(monkeypatch)

    with pytest.raises(HTTPException) as error:
        automation_module.adopt_bootstrap_project(project_id, body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 404


def test_adopt_bootstrap_project_rejects_a_second_adoption(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    first_body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    second_body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="b" * 64)
    project = MagicMock(id=project_id)
    project.name = "Existing UI project"
    membership = MagicMock(role=automation_module.ProjectRole.owner)
    existing_adoption = MagicMock(project_id=project_id)
    mock_db.first.side_effect = [
        None,
        actor.user,
        project,
        membership,
        None,
        None,
        actor.user,
        project,
        membership,
        existing_adoption,
    ]
    mock_db.count.return_value = 0
    _configure_bootstrap_settings(monkeypatch)

    automation_module.adopt_bootstrap_project(project_id, first_body, uuid.uuid4(), mock_db, actor)

    with pytest.raises(HTTPException) as error:
        automation_module.adopt_bootstrap_project(project_id, second_body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 409
    tokens = [
        call.args[0]
        for call in mock_db.add.call_args_list
        if isinstance(call.args[0], automation_module.ProjectAutomationToken)
        and call.args[0].project_id == project_id
    ]
    assert len(tokens) == 1


def test_adopt_bootstrap_project_hides_a_prior_adoption_from_non_owner(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = BootstrapProjectAdopt(token_id=uuid.uuid4(), token_secret_hash="a" * 64)
    existing_adoption = MagicMock(project_id=project_id)
    mock_db.first.side_effect = [
        None,
        actor.user,
        MagicMock(id=project_id),
        MagicMock(role=automation_module.ProjectRole.editor),
        existing_adoption,
    ]
    mock_db.count.return_value = 0
    _configure_bootstrap_settings(monkeypatch)

    with pytest.raises(HTTPException) as error:
        automation_module.adopt_bootstrap_project(project_id, body, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 404


def test_bootstrap_quota_reservation_rejects_overages():
    actor = _actor()
    token = MagicMock(max_file_bytes=10, max_total_upload_bytes=20, reserved_upload_bytes=15)
    db = MagicMock()
    db.query.return_value = db
    db.populate_existing.return_value = db
    db.with_for_update.return_value = db
    db.filter.return_value = db
    db.first.return_value = token

    with pytest.raises(HTTPException) as error:
        automation_module._reserve_bootstrap_upload_bytes(db, actor, 6)

    assert error.value.status_code == 413
    assert token.reserved_upload_bytes == 15


def test_bootstrap_quota_reservation_is_atomic_before_upload():
    actor = _actor()
    token = MagicMock(max_file_bytes=10, max_total_upload_bytes=20, reserved_upload_bytes=9)
    db = MagicMock()
    db.query.return_value = db
    db.populate_existing.return_value = db
    db.with_for_update.return_value = db
    db.filter.return_value = db
    db.first.return_value = token

    automation_module._reserve_bootstrap_upload_bytes(db, actor, 10)

    assert token.reserved_upload_bytes == 19
    assert db.with_for_update.called


def test_bootstrap_renewal_rejects_daily_limit(monkeypatch):
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = automation_module.BootstrapTokenRenewal(token_secret_hash="a" * 64)
    token = MagicMock(id=uuid.uuid4(), project_id=project_id, deleted_at=None)
    project = MagicMock(id=project_id, deleted_at=None)
    request = MagicMock(project_id=project_id, token_id=token.id, owner_id=actor.user.id)
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.populate_existing.return_value = db
    db.with_for_update.return_value = db
    membership = MagicMock(role=automation_module.ProjectRole.owner)
    db.first.side_effect = [None, request, membership, token, project]
    db.count.return_value = 3
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_max_renewals_per_day", 3)

    with pytest.raises(HTTPException) as error:
        automation_module.renew_bootstrap_token(project_id, body, uuid.uuid4(), db, actor)

    assert error.value.status_code == 429


def test_bootstrap_renewal_requires_current_owner_membership():
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = automation_module.BootstrapTokenRenewal(token_secret_hash="a" * 64)
    token = MagicMock(id=uuid.uuid4(), secret_hash="previous" * 8, expires_at="2026-09-07T00:00:00Z")
    request = MagicMock(project_id=project_id, token_id=token.id, owner_id=actor.user.id)
    membership = MagicMock(role=automation_module.ProjectRole.editor)
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.populate_existing.return_value = db
    db.with_for_update.return_value = db
    db.first.side_effect = [None, request, membership]
    original_secret_hash = token.secret_hash
    original_expires_at = token.expires_at

    with pytest.raises(HTTPException) as error:
        automation_module.renew_bootstrap_token(project_id, body, uuid.uuid4(), db, actor)

    assert error.value.status_code == 404
    assert token.secret_hash == original_secret_hash
    assert token.expires_at == original_expires_at
    assert not db.commit.called


def test_bootstrap_renewal_replay_rejects_a_stale_secret():
    actor = _bootstrap_actor()
    project_id = uuid.uuid4()
    body = automation_module.BootstrapTokenRenewal(token_secret_hash="a" * 64)
    prior = MagicMock(project_id=project_id, token_id=uuid.uuid4(), request_fingerprint=hashlib.sha256(f"{project_id}:{body.token_secret_hash}".encode()).hexdigest())
    project = MagicMock(id=project_id)
    token = MagicMock(secret_hash="b" * 64)
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    membership = MagicMock(role=automation_module.ProjectRole.owner)
    db.first.side_effect = [prior, project, membership, token]

    with pytest.raises(HTTPException) as error:
        automation_module.renew_bootstrap_token(project_id, body, uuid.uuid4(), db, actor)

    assert error.value.status_code == 409


def test_upload_part_lengths_are_bound_to_declared_upload_size():
    chunk = upload_module._MULTIPART_CHUNK_BYTES
    size = chunk + 17

    assert upload_module._expected_part_length(size, 1) == chunk
    assert upload_module._expected_part_length(size, 2) == 17
    assert upload_module._expected_part_length(size, 3) is None


def test_regular_upload_initiate_does_not_accept_automation_fields():
    parameters = inspect.signature(upload_module.initiate_upload).parameters

    assert "automation_token_id" not in parameters
    assert "client_request_id" not in parameters


def test_token_expiry_requires_a_timezone():
    with pytest.raises(ValidationError):
        AutomationTokenCreate(name="pipeline", expires_at="2026-10-01T12:00:00")


def test_initiate_reuses_the_version_for_the_same_idempotency_key(client, mock_db, monkeypatch):
    actor = _actor()
    version = MagicMock()
    version.id = uuid.uuid4()
    version.asset_id = uuid.uuid4()
    version.upload_id = "upload-1"
    version.deleted_at = None
    version.automation_request_fingerprint = automation_module._request_fingerprint(
        automation_module.InitiateUploadRequest(
            project_id=actor.project_id,
            asset_name="Review",
            original_filename="review.mp4",
            mime_type="video/mp4",
            file_size_bytes=1,
            content_sha256="a" * 64,
        )
    )
    media_file = MagicMock()
    media_file.s3_key_raw = "raw/p/a/v/original.mp4"
    configure_first_results(mock_db, {AssetVersion: version, MediaFile: media_file})
    from apps.api.main import app

    app.dependency_overrides[get_automation_actor] = lambda: actor
    monkeypatch.setattr(automation_module.upload, "initiate_upload", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not create another version")))
    response = client.post(
        "/automation/upload/initiate",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={
            "project_id": str(actor.project_id), "asset_name": "Review", "original_filename": "review.mp4",
                "mime_type": "video/mp4", "file_size_bytes": 1, "content_sha256": "a" * 64,
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "upload_id": "upload-1", "s3_key": "raw/p/a/v/original.mp4",
        "asset_id": str(version.asset_id), "version_id": str(version.id),
    }


def test_automation_cannot_initiate_in_another_project(client, mock_db):
    actor = _actor()
    from apps.api.main import app

    app.dependency_overrides[get_automation_actor] = lambda: actor
    response = client.post(
        "/automation/upload/initiate",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={
            "project_id": str(uuid.uuid4()), "asset_name": "Review", "original_filename": "review.mp4",
                "mime_type": "video/mp4", "file_size_bytes": 1, "content_sha256": "a" * 64,
        },
    )

    assert response.status_code == 403


def test_complete_locks_the_version_before_processing(client, auth_headers, mock_db, test_user, monkeypatch):
    version = MagicMock()
    version.id = uuid.uuid4()
    version.asset_id = uuid.uuid4()
    version.created_by = test_user.id
    version.processing_status = ProcessingStatus.uploading
    media_file = MagicMock()
    media_file.asset_id = version.asset_id
    media_file.s3_key_raw = "raw/p/a/v/original.mp4"
    media_file.file_size_bytes = 1
    configure_project_access_results(
        mock_db, test_user, {AssetVersion: version, Asset: MagicMock(), MediaFile: media_file}
    )
    monkeypatch.setattr(upload_module, "list_upload_parts", lambda key, upload_id: [
        {"PartNumber": 1, "ETag": '"one"', "Size": media_file.file_size_bytes}
    ])
    monkeypatch.setattr(upload_module, "complete_multipart_upload", lambda *args: None)
    monkeypatch.setattr(upload_module, "_kick_processing_dispatch", lambda: None)

    response = client.post(
        "/upload/complete",
        json={
            "s3_key": media_file.s3_key_raw, "upload_id": "upload-1",
            "asset_id": str(media_file.asset_id), "version_id": str(uuid.uuid4()), "parts": [],
        },
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert mock_db.with_for_update.called


def test_comment_export_excludes_resolved_instructions():
    actor = _actor()
    asset_id = uuid.uuid4()
    version_id = uuid.uuid4()
    asset = MagicMock(project_id=actor.project_id)
    open_comment = MagicMock(
        id=uuid.uuid4(), asset_id=asset_id, version_id=version_id, body="clip 1: start",
        timecode_start=10, timecode_end=None, resolved=False, visibility="project", created_at=None,
    )
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.order_by.return_value = db
    db.first.side_effect = [asset, MagicMock()]
    db.all.return_value = [open_comment]

    result = automation_module.list_comments(asset_id, version_id, db, actor)

    assert [item["id"] for item in result] == [open_comment.id]


def test_comment_export_reports_whether_each_clip_range_is_locked():
    actor = _actor()
    asset_id = uuid.uuid4()
    version_id = uuid.uuid4()
    asset = MagicMock(project_id=actor.project_id)
    locked = MagicMock(
        id=uuid.uuid4(), asset_id=asset_id, version_id=version_id, body="Clip 1",
        timecode_start=10, timecode_end=20, resolved=False, visibility="public", created_at=None,
        locked_at=datetime.now(timezone.utc),
    )
    unlocked = MagicMock(
        id=uuid.uuid4(), asset_id=asset_id, version_id=version_id, body="Clip 2",
        timecode_start=30, timecode_end=40, resolved=False, visibility="public", created_at=None,
        locked_at=None,
    )
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.order_by.return_value = db
    db.first.side_effect = [asset, MagicMock()]
    db.all.return_value = [locked, unlocked]

    result = automation_module.list_comments(asset_id, version_id, db, actor)

    assert [(item["id"], item["locked"]) for item in result] == [(locked.id, True), (unlocked.id, False)]


def test_review_comments_include_all_notes_and_replies(monkeypatch):
    actor = _actor()
    asset_id = uuid.uuid4()
    version_id = uuid.uuid4()
    note = MagicMock(
        id=uuid.uuid4(), parent_id=None, asset_id=asset_id, version_id=version_id,
        body="Move the title lower", timecode_start=10, timecode_end=None,
        resolved=False, visibility="project", created_at=None,
    )
    reply = MagicMock(
        id=uuid.uuid4(), parent_id=note.id, asset_id=asset_id, version_id=version_id,
        body="Will do", timecode_start=None, timecode_end=None,
        resolved=True, visibility="project", created_at=None,
    )
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.order_by.return_value = db
    db.first.return_value = MagicMock()
    db.all.return_value = [note, reply]
    scope_check = MagicMock()
    monkeypatch.setattr(automation_module, "_asset_in_scope", scope_check)

    result = automation_module.list_review_comments(asset_id, version_id, db, actor)

    scope_check.assert_called_once_with(db, asset_id, actor)
    assert [item["id"] for item in result] == [note.id, reply.id]
    assert result[1]["parent_id"] == note.id
    assert result[1]["resolved"] is True


@pytest.mark.parametrize(
    "body",
    ["CLIP 1: START", "clip 2: end", " Clip 3: start here ", "clip 4: END HERE", "Clip 5", " clip 10 "],
)
def test_clip_instruction_parser_accepts_short_or_long_edges(body):
    assert automation_module._CLIP_INSTRUCTION.match(body)


@pytest.mark.parametrize("body", ["clip 1: beginning", "clip 2: end now", "my clip 3: start", "clip", "clip 4 great", "clip 5:"])
def test_clip_instruction_parser_rejects_non_instruction_text(body):
    assert automation_module._CLIP_INSTRUCTION.match(body) is None


def test_comment_export_rejects_a_version_from_another_asset():
    actor = _actor()
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.first.side_effect = [MagicMock(project_id=actor.project_id), None]

    with pytest.raises(HTTPException) as error:
        automation_module.list_comments(uuid.uuid4(), uuid.uuid4(), db, actor)

    assert error.value.status_code == 404


def test_review_comments_rejects_a_version_from_another_asset():
    actor = _actor()
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.first.side_effect = [MagicMock(project_id=actor.project_id), None]

    with pytest.raises(HTTPException) as error:
        automation_module.list_review_comments(uuid.uuid4(), uuid.uuid4(), db, actor)

    assert error.value.status_code == 404


def test_review_version_matches_current_viewable_version():
    actor = _actor()
    asset_id = uuid.uuid4()
    asset = MagicMock(project_id=actor.project_id)
    version = MagicMock(
        id=uuid.uuid4(), version_number=2, processing_status=ProcessingStatus.ready
    )
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.order_by.return_value = db
    db.first.side_effect = [asset, version]

    result = automation_module.get_review_version(asset_id, db, actor)

    assert result["id"] == version.id
    assert result["version_number"] == 2


def test_review_version_falls_back_after_no_ready_version():
    actor = _actor()
    asset_id = uuid.uuid4()
    asset = MagicMock(project_id=actor.project_id)
    processing_version = MagicMock(
        id=uuid.uuid4(), version_number=3, processing_status=ProcessingStatus.processing
    )
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.order_by.return_value = db
    db.first.side_effect = [asset, None, processing_version]

    result = automation_module.get_review_version(asset_id, db, actor)

    assert result["id"] == processing_version.id
    assert db.first.call_count == 3


def test_review_version_falls_back_to_the_newest_version_when_needed():
    actor = _actor()
    asset_id = uuid.uuid4()
    asset = MagicMock(project_id=actor.project_id)
    uploading_version = MagicMock(
        id=uuid.uuid4(), version_number=3, processing_status=ProcessingStatus.uploading
    )
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.order_by.return_value = db
    db.first.side_effect = [asset, None, None, uploading_version]

    result = automation_module.get_review_version(asset_id, db, actor)

    assert result["id"] == uploading_version.id
    assert db.first.call_count == 4


def _download_fixture(status=ProcessingStatus.ready):
    actor = _actor()
    asset = MagicMock(id=uuid.uuid4(), project_id=actor.project_id)
    version = MagicMock(
        id=uuid.uuid4(),
        asset_id=asset.id,
        automation_token_id=actor.token_id,
        processing_status=status,
    )
    media_file = MagicMock(
        version_id=version.id,
        s3_key_raw="raw/project/asset/version/original.mp4",
        s3_key_processed="processed/project/asset/version/",
        file_size_bytes=1234,
        mime_type="video/mp4",
    )
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    configure_first_results(
        db, {AssetVersion: version, Asset: asset, MediaFile: media_file}
    )
    return actor, asset, version, media_file, db


@patch("apps.api.routers.automation.generate_presigned_get_url")
def test_automation_version_download_returns_raw_media_url(mock_presign):
    actor, asset, version, media_file, db = _download_fixture()
    mock_presign.return_value = "https://s3.example.com/original.mp4?sig=x"

    result = automation_module.download_version(version.id, db, actor)

    assert result == {
        "version_id": version.id,
        "asset_id": asset.id,
        "url": "https://s3.example.com/original.mp4?sig=x",
        "expires_at": result["expires_at"],
        "file_size_bytes": 1234,
        "content_type": "video/mp4",
    }
    assert result["expires_at"].tzinfo is not None
    mock_presign.assert_called_once_with(
        media_file.s3_key_raw,
        expires_in=automation_module.settings.automation_download_url_ttl_seconds,
    )


@patch("apps.api.routers.automation.generate_presigned_get_url")
def test_automation_version_download_presigns_raw_not_processed(mock_presign):
    actor, _, version, media_file, db = _download_fixture()

    automation_module.download_version(version.id, db, actor)

    assert mock_presign.call_args.args[0] == media_file.s3_key_raw
    assert mock_presign.call_args.args[0] != media_file.s3_key_processed


def test_automation_version_download_hides_another_projects_version():
    actor, asset, version, _, db = _download_fixture()
    asset.project_id = uuid.uuid4()

    with pytest.raises(HTTPException) as error:
        automation_module.download_version(version.id, db, actor)

    assert error.value.status_code == 404


def test_automation_asset_download_hides_another_project_asset():
    actor, asset, _, _, db = _download_fixture()
    asset.project_id = uuid.uuid4()

    with pytest.raises(HTTPException) as error:
        automation_module.download_asset(asset.id, db, actor)

    assert error.value.status_code == 404


@pytest.mark.parametrize("status", [ProcessingStatus.uploading, ProcessingStatus.failed])
def test_automation_version_download_rejects_unavailable_media(status):
    actor, _, version, _, db = _download_fixture(status)

    with pytest.raises(HTTPException) as error:
        automation_module.download_version(version.id, db, actor)

    assert error.value.status_code == 409


@patch("apps.api.routers.automation.generate_presigned_get_url")
def test_automation_version_download_rejects_missing_media_file(mock_presign):
    actor, asset, version, _, db = _download_fixture()
    configure_first_results(db, {AssetVersion: version, Asset: asset, MediaFile: None})

    with pytest.raises(HTTPException) as error:
        automation_module.download_version(version.id, db, actor)

    assert error.value.status_code == 409
    mock_presign.assert_not_called()


@patch("apps.api.routers.automation.generate_presigned_get_url")
def test_automation_asset_download_uses_review_version_from_its_project(mock_presign):
    actor, asset, version, _, db = _download_fixture()
    mock_presign.return_value = "https://s3.example.com/original.mp4?sig=x"
    version.automation_token_id = None

    result = automation_module.download_asset(asset.id, db, actor)

    assert result["version_id"] == version.id


def test_automation_can_soft_delete_an_asset_in_its_project():
    actor = _actor()
    asset_id = uuid.uuid4()
    asset = MagicMock(id=asset_id, project_id=actor.project_id, deleted_at=None)
    owner = MagicMock(user_id=uuid.uuid4())
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.first.side_effect = [asset, owner]
    operation_id = uuid.uuid4()

    def assign_operation_id():
        db.add.call_args.args[0].id = operation_id

    db.flush.side_effect = assign_operation_id

    automation_module.delete_automation_asset(asset_id, db, actor)

    assert asset.deleted_at is not None
    assert asset.trash_operation_id is not None
    operation = db.add.call_args.args[0]
    assert operation.entity_type == TrashEntityType.asset
    assert operation.entity_id == asset_id
    assert operation.project_id == actor.project_id
    assert operation.deleted_by_id == owner.user_id
    assert asset.trash_operation_id == operation_id
    db.commit.assert_called_once()


def test_automation_updates_its_own_project_dropbox_link():
    actor = _actor()
    project = MagicMock(id=actor.project_id, deleted_at=None, dropbox_url=None)
    db = MagicMock()
    db.query.return_value = db
    db.filter.return_value = db
    db.first.return_value = project

    result = automation_module.update_project_dropbox_link(
        automation_module.AutomationDropboxLinkRequest(dropbox_url="https://www.dropbox.com/s/example"),
        db,
        actor,
    )

    assert project.dropbox_url == "https://www.dropbox.com/s/example"
    assert result == {"dropbox_url": "https://www.dropbox.com/s/example"}
    db.commit.assert_called_once()


def test_automation_rejects_invalid_dropbox_link_host():
    with pytest.raises(ValidationError):
        automation_module.AutomationDropboxLinkRequest(dropbox_url="https://example.com/s/example")


def test_automation_dropbox_link_requires_explicit_value():
    with pytest.raises(ValidationError):
        automation_module.AutomationDropboxLinkRequest()


def test_automation_dropbox_link_accepts_explicit_null():
    body = automation_module.AutomationDropboxLinkRequest(dropbox_url=None)

    assert body.dropbox_url is None


def _bootstrap_folder(owner_id, scope=None):
    from apps.api.models.project_folder import ProjectFolderScope

    folder = MagicMock(id=uuid.uuid4(), parent_id=None, owner_id=owner_id, is_private=False)
    folder.scope = scope or ProjectFolderScope.workspace
    return folder


def _configure_bootstrap_create(mock_db, actor, folder):
    from apps.api.models.project_folder import ProjectFolder, ProjectFolderShare
    from apps.api.models.user import User
    from apps.api.models.workspace import WorkspaceMember

    configure_first_results(mock_db, {
        automation_module.AutomationBootstrapRequest: None,
        ProjectFolder: folder,
        ProjectFolderShare: None,
        WorkspaceMember: None,
        User: actor.user,
    })
    mock_db.count.return_value = 0

    def assign_project_id():
        for call in mock_db.add.call_args_list:
            if isinstance(call.args[0], automation_module.Project) and call.args[0].id is None:
                call.args[0].id = uuid.uuid4()

    mock_db.flush.side_effect = assign_project_id


def _bootstrap_body(folder_id=None):
    return BootstrapProjectCreate(name="Program Radio EP5", token_id=uuid.uuid4(), token_secret_hash="a" * 64, folder_id=folder_id)


def _allow_bootstrap_folders(monkeypatch, value):
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_allowed_folder_ids", value)


def test_bootstrap_fingerprint_without_folder_matches_requests_stored_before_folder_id():
    body = _bootstrap_body()
    legacy_payload = {"name": body.name, "description": body.description, "token_id": str(body.token_id), "token_secret_hash": "a" * 64}
    legacy = hashlib.sha256(json.dumps(legacy_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    assert automation_module._bootstrap_fingerprint(body) == legacy
    assert automation_module._bootstrap_fingerprint(_bootstrap_body(uuid.uuid4())) != legacy


def test_bootstrap_without_folder_leaves_project_unfiled_and_never_reads_folders(mock_db, monkeypatch):
    from apps.api.models.project_folder import ProjectFolder

    actor = _bootstrap_actor()
    _configure_bootstrap_create(mock_db, actor, folder=None)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, "")

    automation_module.bootstrap_project(_bootstrap_body(), uuid.uuid4(), mock_db, actor)

    added = [call.args[0] for call in mock_db.add.call_args_list]
    project = next(item for item in added if isinstance(item, automation_module.Project))
    assert project.project_folder_id is None
    assert ProjectFolder not in [call.args[0] for call in mock_db.query.call_args_list if call.args]
    assert mock_db.commit.called


def test_bootstrap_creates_the_project_inside_a_folder_the_owner_can_edit(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    folder = _bootstrap_folder(owner_id=actor.user.id)
    _configure_bootstrap_create(mock_db, actor, folder)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, str(folder.id))

    response = automation_module.bootstrap_project(_bootstrap_body(folder.id), uuid.uuid4(), mock_db, actor)

    added = [call.args[0] for call in mock_db.add.call_args_list]
    project = next(item for item in added if isinstance(item, automation_module.Project))
    assert project.project_folder_id == folder.id
    assert response.project_folder_id == folder.id
    activity = next(item for item in added if isinstance(item, automation_module.ActivityLog))
    assert activity.payload["folder_id"] == str(folder.id)
    assert response.project_name == "Program Radio EP5"
    assert mock_db.commit.called


def test_bootstrap_rejects_a_folder_the_owner_cannot_edit_without_creating_anything(mock_db, monkeypatch):
    from apps.api.models.project_folder import ProjectFolderScope

    actor = _bootstrap_actor()
    folder = _bootstrap_folder(owner_id=uuid.uuid4(), scope=ProjectFolderScope.shared)
    _configure_bootstrap_create(mock_db, actor, folder)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, str(folder.id))

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(_bootstrap_body(folder.id), uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 403
    assert not mock_db.add.called
    assert not mock_db.commit.called


def test_bootstrap_rejects_a_personal_folder_without_creating_anything(mock_db, monkeypatch):
    from apps.api.models.project_folder import ProjectFolderScope

    actor = _bootstrap_actor()
    folder = _bootstrap_folder(owner_id=actor.user.id, scope=ProjectFolderScope.personal)
    _configure_bootstrap_create(mock_db, actor, folder)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, str(folder.id))

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(_bootstrap_body(folder.id), uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 400
    assert not mock_db.add.called
    assert not mock_db.commit.called


def test_bootstrap_rejects_a_missing_folder_without_creating_anything(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    missing_folder_id = uuid.uuid4()
    _configure_bootstrap_create(mock_db, actor, folder=None)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, str(missing_folder_id))

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(_bootstrap_body(missing_folder_id), uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 404
    assert not mock_db.add.called
    assert not mock_db.commit.called


def test_bootstrap_replay_with_the_same_folder_returns_the_same_project(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    body = _bootstrap_body(uuid.uuid4())
    existing = MagicMock(request_fingerprint=automation_module._bootstrap_fingerprint(body))
    project = MagicMock(id=uuid.uuid4())
    project.name = body.name
    project.project_folder_id = body.folder_id
    token = MagicMock(id=body.token_id, expires_at="2026-09-07T00:00:00Z")
    mock_db.first.side_effect = [existing, project, token]
    _configure_bootstrap_settings(monkeypatch)
    # Replays return the stored project even after its folder leaves the allowlist.
    _allow_bootstrap_folders(monkeypatch, "")

    response = automation_module.bootstrap_project(body, uuid.uuid4(), mock_db, actor)

    assert response.project_id == project.id
    assert response.project_folder_id == body.folder_id
    assert not mock_db.add.called
    assert not mock_db.commit.called


def test_bootstrap_rejects_the_same_key_with_a_different_folder(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    first = _bootstrap_body(uuid.uuid4())
    retry = first.model_copy(update={"folder_id": uuid.uuid4()})
    mock_db.first.return_value = MagicMock(request_fingerprint=automation_module._bootstrap_fingerprint(first))
    _configure_bootstrap_settings(monkeypatch)
    monkeypatch.setattr(automation_module.settings, "automation_bootstrap_allowed_folder_ids", "")

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(retry, uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 409
    assert not mock_db.add.called


def _assert_folder_rejected_before_lookup(mock_db, error):
    from apps.api.models.project_folder import ProjectFolder
    from apps.api.models.workspace import Workspace

    assert error.value.status_code == 403
    assert error.value.detail == "Folder is not enabled for bootstrap"
    queried = [call.args[0] for call in mock_db.query.call_args_list if call.args]
    assert ProjectFolder not in queried
    assert Workspace not in queried
    assert not mock_db.add.called
    assert not mock_db.commit.called


def test_bootstrap_rejects_every_folder_when_the_allowlist_is_empty(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    folder = _bootstrap_folder(owner_id=actor.user.id)
    _configure_bootstrap_create(mock_db, actor, folder)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, "")

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(_bootstrap_body(folder.id), uuid.uuid4(), mock_db, actor)

    _assert_folder_rejected_before_lookup(mock_db, error)


@pytest.mark.parametrize("folder_kind", ["editable", "missing", "personal"])
def test_bootstrap_rejects_an_unlisted_folder_the_same_way_whatever_it_is(mock_db, monkeypatch, folder_kind):
    from apps.api.models.project_folder import ProjectFolderScope

    actor = _bootstrap_actor()
    folder = {
        "editable": _bootstrap_folder(owner_id=actor.user.id),
        "missing": None,
        "personal": _bootstrap_folder(owner_id=actor.user.id, scope=ProjectFolderScope.personal),
    }[folder_kind]
    requested_id = folder.id if folder else uuid.uuid4()
    _configure_bootstrap_create(mock_db, actor, folder)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, str(uuid.uuid4()))

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(_bootstrap_body(requested_id), uuid.uuid4(), mock_db, actor)

    _assert_folder_rejected_before_lookup(mock_db, error)


def test_bootstrap_allowlist_ignores_whitespace_and_malformed_entries(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    folder = _bootstrap_folder(owner_id=actor.user.id)
    _configure_bootstrap_create(mock_db, actor, folder)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, f" not-a-uuid , {str(folder.id).upper()} ,, ")

    response = automation_module.bootstrap_project(_bootstrap_body(folder.id), uuid.uuid4(), mock_db, actor)

    assert response.project_folder_id == folder.id
    assert mock_db.commit.called


def test_bootstrap_allowlisted_folder_still_requires_folder_editor_access(mock_db, monkeypatch):
    from apps.api.models.project_folder import ProjectFolderScope

    actor = _bootstrap_actor()
    folder = _bootstrap_folder(owner_id=uuid.uuid4(), scope=ProjectFolderScope.shared)
    _configure_bootstrap_create(mock_db, actor, folder)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, str(folder.id))

    with pytest.raises(HTTPException) as error:
        automation_module.bootstrap_project(_bootstrap_body(folder.id), uuid.uuid4(), mock_db, actor)

    assert error.value.status_code == 403
    assert error.value.detail == "Folder editor access required"
    assert not mock_db.add.called


def test_bootstrap_without_folder_is_unaffected_by_a_set_allowlist(mock_db, monkeypatch):
    actor = _bootstrap_actor()
    _configure_bootstrap_create(mock_db, actor, folder=None)
    _configure_bootstrap_settings(monkeypatch)
    _allow_bootstrap_folders(monkeypatch, str(uuid.uuid4()))

    response = automation_module.bootstrap_project(_bootstrap_body(), uuid.uuid4(), mock_db, actor)

    assert response.project_folder_id is None
    assert mock_db.commit.called
