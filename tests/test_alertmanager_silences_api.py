import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session


MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "keep/api/models/db/migrations/versions/2026-12-24-09-00_f3a9c7e21b45.py"
)
TABLE_NAME = "alertmanagersilence"
EXPECTED_INDEXES = {
    "ix_alertmanager_silence_tenant_provider_fingerprint_state": [
        "tenant_id",
        "provider_id",
        "fingerprint",
        "state",
    ],
    "ix_alertmanager_silence_tenant_provider_silence": [
        "tenant_id",
        "provider_id",
        "silence_id",
    ],
    "ix_alertmanager_silence_state_ends_at": ["state", "ends_at"],
}


def _load_migration():
    spec = importlib.util.spec_from_file_location(
        "alertmanager_silence_migration", MIGRATION_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _silence_model():
    from keep.api.models.db.alertmanager_silence import AlertmanagerSilence

    return AlertmanagerSilence


def _create_request():
    from keep.api.models.alertmanager_silence import AlertmanagerSilenceCreate

    return AlertmanagerSilenceCreate


def _lifecycle_utils():
    from keep.api.utils.alertmanager_silence import (
        effective_alert_status,
        is_suppressing_silence,
    )

    return effective_alert_status, is_suppressing_silence


def test_db_model_persists_operation_and_lifecycle_fields():
    now = datetime.utcnow()
    matchers = [
        {"name": "AlertName", "value": "HighCPU", "isRegex": False, "isEqual": True}
    ]

    silence = _silence_model()(
        tenant_id="tenant-id",
        provider_id="provider-id",
        fingerprint="keep-fingerprint",
        source_fingerprint="source-fingerprint",
        matchers=matchers,
        starts_at=now,
        ends_at=now + timedelta(hours=1),
        origin="keep",
        created_by="user@example.com",
        comment="Planned maintenance",
    )

    assert isinstance(silence.operation_id, UUID)
    assert silence.tenant_id == "tenant-id"
    assert silence.provider_id == "provider-id"
    assert silence.fingerprint == "keep-fingerprint"
    assert silence.source_fingerprint == "source-fingerprint"
    assert silence.silence_id is None
    assert silence.matchers == matchers
    assert silence.starts_at == now
    assert silence.ends_at == now + timedelta(hours=1)
    assert silence.origin == "keep"
    assert silence.state == "creating"
    assert silence.created_by == "user@example.com"
    assert silence.comment == "Planned maintenance"
    assert silence.created_at is not None
    assert silence.updated_at is not None
    assert silence.last_error is None


def test_db_model_uses_soft_provider_reference_and_required_indexes():
    table = _silence_model().__table__

    assert not table.c.provider_id.foreign_keys
    assert {fk.target_fullname for fk in table.c.tenant_id.foreign_keys} == {
        "tenant.id"
    }
    assert table.c.silence_id.nullable is True
    assert table.c.operation_id.primary_key is True
    assert table.c.matchers.type.__class__.__name__ == "JSON"
    assert {
        index.name: [column.name for column in index.columns]
        for index in table.indexes
        if index.name in EXPECTED_INDEXES
    } == EXPECTED_INDEXES


def test_lifecycle_states_are_stable_strings():
    from keep.api.models.alertmanager_silence import AlertmanagerSilenceState

    assert {state.value for state in AlertmanagerSilenceState} == {
        "creating",
        "active",
        "delete_pending",
        "expired",
        "deleted",
    }
    assert all(isinstance(state, str) for state in AlertmanagerSilenceState)


def test_create_request_accepts_future_timezone_aware_ends_at():
    ends_at = datetime.now(timezone.utc) + timedelta(hours=1)

    request = _create_request()(endsAt=ends_at, comment="Planned maintenance")

    assert request.ends_at == ends_at
    assert request.comment == "Planned maintenance"


@pytest.mark.parametrize(
    "ends_at",
    [
        datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
        datetime.now(timezone.utc) - timedelta(seconds=1),
        datetime.now(timezone.utc),
    ],
)
def test_create_request_rejects_naive_or_non_future_ends_at(ends_at):
    with pytest.raises(ValidationError):
        _create_request()(endsAt=ends_at, comment="Planned maintenance")


@pytest.mark.parametrize("comment", ["", " ", "\t\n"])
def test_create_request_rejects_empty_comment(comment):
    with pytest.raises(ValidationError):
        _create_request()(
            endsAt=datetime.now(timezone.utc) + timedelta(hours=1),
            comment=comment,
        )


@pytest.mark.parametrize("state", ["active", "delete_pending"])
def test_unexpired_active_and_unconfirmed_delete_suppress(state):
    _, is_suppressing_silence = _lifecycle_utils()
    now = datetime.now(timezone.utc)

    assert is_suppressing_silence(state, now, now + timedelta(minutes=5)) is True


@pytest.mark.parametrize("state", ["creating", "expired", "deleted"])
def test_other_lifecycle_states_do_not_suppress(state):
    _, is_suppressing_silence = _lifecycle_utils()
    now = datetime.now(timezone.utc)

    assert is_suppressing_silence(state, now, now + timedelta(minutes=5)) is False


@pytest.mark.parametrize("state", ["active", "delete_pending"])
def test_expiration_is_determined_by_ends_at(state):
    _, is_suppressing_silence = _lifecycle_utils()
    now = datetime.now(timezone.utc)

    assert is_suppressing_silence(state, now, now) is False
    assert is_suppressing_silence(state, now, now - timedelta(seconds=1)) is False


def test_expired_state_does_not_suppress_even_with_future_ends_at():
    _, is_suppressing_silence = _lifecycle_utils()
    now = datetime.now(timezone.utc)

    assert is_suppressing_silence("expired", now, now + timedelta(hours=1)) is False


@pytest.mark.parametrize("state", ["active", "delete_pending"])
def test_resolved_status_remains_authoritative(state):
    effective_alert_status, _ = _lifecycle_utils()

    assert effective_alert_status("resolved", [state]) == "resolved"


@pytest.mark.parametrize("state", ["active", "delete_pending"])
def test_non_resolved_status_is_suppressed_by_effective_silence(state):
    effective_alert_status, _ = _lifecycle_utils()

    assert effective_alert_status("firing", [state]) == "suppressed"
    assert effective_alert_status("acknowledged", [state]) == "suppressed"


@pytest.mark.parametrize(
    "states", [[], ["creating"], ["expired"], ["deleted"], ["creating", "expired"]]
)
def test_non_suppressing_states_preserve_alert_status(states):
    effective_alert_status, _ = _lifecycle_utils()

    assert effective_alert_status("firing", states) == "firing"


def test_migration_upgrade_creates_table_and_indexes_and_downgrade_removes_them():
    migration = _load_migration()
    engine = create_engine("sqlite:///:memory:")

    assert migration.revision == "f3a9c7e21b45"
    assert migration.down_revision == "67ff7efffed4"

    with engine.connect() as connection:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

        inspector = inspect(connection)
        assert TABLE_NAME in inspector.get_table_names()
        columns = {
            column["name"]: column for column in inspector.get_columns(TABLE_NAME)
        }
        assert set(columns) == {
            "operation_id",
            "tenant_id",
            "provider_id",
            "fingerprint",
            "source_fingerprint",
            "silence_id",
            "matchers",
            "starts_at",
            "ends_at",
            "origin",
            "state",
            "created_by",
            "comment",
            "created_at",
            "updated_at",
            "last_error",
        }
        assert columns["silence_id"]["nullable"] is True
        assert columns["last_error"]["nullable"] is True
        assert {
            index["name"]: index["column_names"]
            for index in inspector.get_indexes(TABLE_NAME)
        } == EXPECTED_INDEXES
        foreign_keys = inspector.get_foreign_keys(TABLE_NAME)
        assert [fk["referred_table"] for fk in foreign_keys] == ["tenant"]
        assert foreign_keys[0]["constrained_columns"] == ["tenant_id"]

        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()

        assert TABLE_NAME not in inspect(connection).get_table_names()


def test_migration_upgrade_supports_persistent_round_trip():
    migration = _load_migration()
    silence_model = _silence_model()
    engine = create_engine("sqlite:///:memory:")
    now = datetime.utcnow()

    with engine.begin() as connection:
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        connection.exec_driver_sql(
            "CREATE TABLE tenant (id VARCHAR(36) NOT NULL PRIMARY KEY)"
        )
        connection.exec_driver_sql("INSERT INTO tenant (id) VALUES ('tenant-id')")
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

    with Session(engine) as session:
        silence = silence_model(
            tenant_id="tenant-id",
            provider_id="provider-id",
            fingerprint="keep-fingerprint",
            source_fingerprint="source-fingerprint",
            silence_id="remote-id",
            matchers=[{"name": "severity", "value": "critical"}],
            starts_at=now,
            ends_at=now + timedelta(hours=1),
            origin="alertmanager",
            state="active",
            created_by="user@example.com",
            comment="Planned maintenance",
        )
        session.add(silence)
        session.commit()
        session.refresh(silence)

        assert silence.operation_id is not None
        assert silence.silence_id == "remote-id"
        assert silence.matchers == [{"name": "severity", "value": "critical"}]
