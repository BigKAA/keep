import importlib.util
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID

import pytest
import requests
from freezegun import freeze_time
from pydantic import ValidationError
from sqlalchemy import UniqueConstraint, create_engine, inspect
from sqlalchemy.orm import Session
from sqlmodel import SQLModel
from sqlmodel import Session as SQLModelSession

from keep.api.core.dependencies import SINGLE_TENANT_EMAIL, SINGLE_TENANT_UUID
from keep.api.models.action_type import ActionType
from keep.api.models.alert import AlertStatus
from keep.api.models.db.alert import Alert, AlertAudit, AlertEnrichment
from keep.api.models.db.alertmanager_silence import AlertmanagerSilence
from keep.api.models.db.provider import Provider
from keep.api.models.db.tenant import Tenant
from tests.fixtures.client import client, test_app  # noqa: F401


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
    assert silence.delete_requested is False
    assert silence.local_sync_pending is False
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
    assert table.c.comment.type.__class__.__name__ == "TEXT"
    assert {
        "tenant_id": 36,
        "provider_id": 255,
        "fingerprint": 255,
        "source_fingerprint": 255,
        "silence_id": 191,
        "origin": 32,
        "state": 32,
    } == {
        name: table.c[name].type.length
        for name in (
            "tenant_id",
            "provider_id",
            "fingerprint",
            "source_fingerprint",
            "silence_id",
            "origin",
            "state",
        )
    }
    assert any(
        isinstance(constraint, UniqueConstraint)
        and [column.name for column in constraint.columns]
        == ["tenant_id", "provider_id", "fingerprint", "silence_id"]
        for constraint in table.constraints
    )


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
    assert migration.down_revision == "alert_audit_status_is_dedup"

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
            "delete_requested",
            "local_sync_pending",
        }
        assert columns["silence_id"]["nullable"] is True
        assert columns["delete_requested"]["nullable"] is False
        assert columns["last_error"]["nullable"] is True
        assert {
            index["name"]: index["column_names"]
            for index in inspector.get_indexes(TABLE_NAME)
        } == EXPECTED_INDEXES
        assert any(
            constraint["column_names"]
            == ["tenant_id", "provider_id", "fingerprint", "silence_id"]
            for constraint in inspector.get_unique_constraints(TABLE_NAME)
        )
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
            delete_requested=True,
            created_by="user@example.com",
            comment="Planned maintenance",
        )
        session.add(silence)
        session.commit()
        session.refresh(silence)

        assert silence.operation_id is not None
        assert silence.silence_id == "remote-id"
        assert silence.matchers == [{"name": "severity", "value": "critical"}]
        assert silence.delete_requested is True


@pytest.mark.skipif(
    not os.environ.get("ALERTMANAGER_TEST_MYSQL_URL"),
    reason="Real MySQL test URL is not configured",
)
def test_migration_mysql_upgrade_long_comment_round_trip_and_downgrade():
    migration = _load_migration()
    silence_model = _silence_model()
    engine = create_engine(os.environ["ALERTMANAGER_TEST_MYSQL_URL"])
    now = datetime.utcnow()
    operation_id = UUID("12345678-1234-5678-1234-567812345678")
    long_comment = "External maintenance " + "x" * 10000

    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE tenant (id VARCHAR(36) NOT NULL PRIMARY KEY)"
            )
            connection.exec_driver_sql("INSERT INTO tenant (id) VALUES ('tenant-id')")
            from alembic.migration import MigrationContext
            from alembic.operations import Operations

            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()

        with Session(engine) as session:
            session.add(
                silence_model(
                    operation_id=operation_id,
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
                    comment=f"{long_comment}\nkeep-operation-id: {operation_id}",
                )
            )
            session.commit()

        with Session(engine) as session:
            persisted = session.get(silence_model, operation_id)
            assert persisted.comment.startswith(long_comment)
            assert persisted.comment.endswith(f"keep-operation-id: {operation_id}")
            assert persisted.tenant_id == "tenant-id"

        with engine.begin() as connection:
            from alembic.migration import MigrationContext
            from alembic.operations import Operations

            with Operations.context(MigrationContext.configure(connection)):
                migration.downgrade()
            assert TABLE_NAME not in inspect(connection).get_table_names()
    finally:
        engine.dispose()


API_PATH = "/alerts/{fingerprint}/alertmanager-silence"
_DEFAULT_SOURCE_LABELS = object()


def _add_provider(
    db_session,
    tenant_id=SINGLE_TENANT_UUID,
    provider_id="test",
    provider_type="prometheus",
):
    provider = Provider(
        id=provider_id,
        tenant_id=tenant_id,
        name=provider_id,
        description=None,
        type=provider_type,
        installed_by="tests@keephq.dev",
        installation_time=datetime.utcnow(),
        configuration_key=f"{tenant_id}_{provider_type}_{provider_id}",
        validatedScopes={},
        provider_metadata={},
    )
    db_session.add(provider)
    db_session.commit()
    return provider


def _create_source_alert(
    db_session,
    create_alert,
    fingerprint="keep-fingerprint",
    status=AlertStatus.FIRING,
    tenant_id=SINGLE_TENANT_UUID,
    source_labels=_DEFAULT_SOURCE_LABELS,
    source_fingerprint="source-fingerprint",
    with_provider=True,
):
    if with_provider:
        _add_provider(db_session, tenant_id=tenant_id)
    create_alert(
        fingerprint,
        status,
        datetime.utcnow(),
        {
            "source": ["keep"],
            "severity": "critical",
            "sourceLabels": (
                {"AlertName": "HighCPU", "environment": "Production"}
                if source_labels is _DEFAULT_SOURCE_LABELS
                else source_labels
            ),
            "sourceFingerprint": source_fingerprint,
        },
        tenant_id=tenant_id,
    )
    db_session.query(Alert).filter(
        Alert.tenant_id == tenant_id, Alert.fingerprint == fingerprint
    ).update({"provider_type": "prometheus"})
    db_session.commit()
    return fingerprint


def _add_silence(
    db_session,
    fingerprint="keep-fingerprint",
    state="active",
    silence_id="remote-uuid",
    tenant_id=SINGLE_TENANT_UUID,
    provider_id="test",
    ends_at=None,
):
    now = datetime.utcnow()
    silence = AlertmanagerSilence(
        tenant_id=tenant_id,
        provider_id=provider_id,
        fingerprint=fingerprint,
        source_fingerprint="source-fingerprint",
        silence_id=silence_id,
        matchers=[
            {
                "name": "AlertName",
                "value": "HighCPU",
                "isRegex": False,
                "isEqual": True,
            }
        ],
        starts_at=now - timedelta(minutes=5),
        ends_at=ends_at or now + timedelta(hours=1),
        origin="keep",
        state=state,
        created_by=SINGLE_TENANT_EMAIL,
        comment="Planned maintenance",
    )
    db_session.add(silence)
    db_session.commit()
    db_session.refresh(silence)
    return silence


def _add_suppression_enrichment(db_session, fingerprint="keep-fingerprint"):
    enrichment = AlertEnrichment(
        tenant_id=SINGLE_TENANT_UUID,
        alert_fingerprint=fingerprint,
        enrichments={
            "status": "suppressed",
            "alertmanagerSilences": [{"silenceId": "remote-uuid", "status": "active"}],
        },
    )
    db_session.add(enrichment)
    db_session.commit()
    return enrichment


def _get_enrichment(db_session, fingerprint="keep-fingerprint"):
    return (
        db_session.query(AlertEnrichment)
        .filter(
            AlertEnrichment.tenant_id == SINGLE_TENANT_UUID,
            AlertEnrichment.alert_fingerprint == fingerprint,
        )
        .one_or_none()
    )


def _create_payload():
    return {
        "endsAt": (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat(),
        "comment": "Planned maintenance",
    }


def _mock_provider(monkeypatch, configured=True):
    provider = MagicMock()
    provider.alertmanager_configured = configured
    provider.create_alertmanager_silence.return_value = "remote-uuid"
    factory = MagicMock(return_value=provider)
    from keep.providers.providers_factory import ProvidersFactory

    monkeypatch.setattr(ProvidersFactory, "get_installed_provider", factory)
    return provider, factory


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
class TestAlertmanagerSilenceAPI:
    @pytest.fixture(autouse=True)
    def auth_headers(self, client):
        client.headers.update({"x-api-key": "some-key"})

    def test_create_persists_exact_matchers_and_suppresses_without_side_effects(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        provider, factory = _mock_provider(monkeypatch)
        pusher = MagicMock()
        elastic = MagicMock()
        workflow_manager = MagicMock()
        monkeypatch.setattr("keep.api.routes.alerts.get_pusher_client", lambda: pusher)
        monkeypatch.setattr("keep.api.routes.alerts.ElasticClient", elastic)
        monkeypatch.setattr(
            "keep.api.routes.alerts.WorkflowManager.get_instance", workflow_manager
        )
        alert_count = db_session.query(Alert).count()
        payload = {
            **_create_payload(),
            "startsAt": "2020-01-01T00:00:00Z",
            "createdBy": "caller-supplied@example.com",
        }

        response = client.post(API_PATH.format(fingerprint=fingerprint), json=payload)

        assert response.status_code == 201
        body = response.json()
        assert body["status"] == "active"
        assert body["silenceId"] == "remote-uuid"
        assert body["fingerprint"] == fingerprint
        assert body["providerId"] == "test"
        assert body["alertStatus"] == "suppressed"
        assert datetime.fromisoformat(
            body["endsAt"].replace("Z", "+00:00")
        ) == datetime.fromisoformat(payload["endsAt"])
        assert (
            datetime.fromisoformat(body["startsAt"].replace("Z", "+00:00")).tzinfo
            is not None
        )
        factory.assert_called_once_with(
            tenant_id=SINGLE_TENANT_UUID,
            provider_id="test",
            provider_type="prometheus",
        )

        create_call = provider.create_alertmanager_silence.call_args
        assert create_call.kwargs["matchers"] == [
            {
                "name": "AlertName",
                "value": "HighCPU",
                "isRegex": False,
                "isEqual": True,
            },
            {
                "name": "environment",
                "value": "Production",
                "isRegex": False,
                "isEqual": True,
            },
        ]
        assert all(
            matcher["name"] != "fingerprint"
            for matcher in create_call.kwargs["matchers"]
        )
        assert create_call.kwargs["created_by"] == SINGLE_TENANT_EMAIL
        assert create_call.kwargs["starts_at"].year != 2020
        assert create_call.kwargs["ends_at"] == datetime.fromisoformat(
            payload["endsAt"]
        )
        operation_id = create_call.kwargs["comment"].split("keep-operation-id: ")[-1]
        assert UUID(operation_id)
        assert create_call.kwargs["comment"].startswith("Planned maintenance\n")

        silence = db_session.query(AlertmanagerSilence).one()
        assert str(silence.operation_id) == operation_id
        assert silence.silence_id == "remote-uuid"
        assert silence.state == "active"
        assert silence.created_by == SINGLE_TENANT_EMAIL
        assert silence.source_fingerprint == "source-fingerprint"
        enrichment = _get_enrichment(db_session).enrichments
        assert enrichment["status"] == "suppressed"
        assert enrichment["alertmanagerSilences"] == [
            {
                "operationId": operation_id,
                "silenceId": "remote-uuid",
                "status": "active",
                "startsAt": body["startsAt"],
                "endsAt": body["endsAt"],
            }
        ]
        assert "dismissed" not in enrichment
        assert "dismissUntil" not in enrichment
        assert db_session.query(Alert).count() == alert_count
        audit = (
            db_session.query(AlertAudit)
            .filter(AlertAudit.action == ActionType.ALERTMANAGER_SILENCE.value)
            .one()
        )
        assert audit.fingerprint == fingerprint
        assert audit.description == (
            f"Alertmanager silence created by {SINGLE_TENANT_EMAIL}"
        )
        workflow_manager.assert_not_called()
        pusher.trigger.assert_called_once_with(
            f"private-{SINGLE_TENANT_UUID}",
            "poll-alerts",
            {"fingerprints": [fingerprint]},
        )
        elastic.return_value.index_alert.assert_called_once()
        assert (
            elastic.return_value.index_alert.call_args.kwargs["alert"].status
            == AlertStatus.SUPPRESSED.value
        )

    def test_get_returns_provider_configuration_and_known_silences(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        _mock_provider(monkeypatch)

        response = client.get(API_PATH.format(fingerprint=fingerprint))

        assert response.status_code == 200
        body = response.json()
        assert body["providerId"] == "test"
        assert body["providerType"] == "prometheus"
        assert body["alertmanagerConfigured"] is True
        assert body["alertStatus"] == "suppressed"
        assert body["silences"] == [
            {
                "operationId": str(silence.operation_id),
                "silenceId": "remote-uuid",
                "fingerprint": fingerprint,
                "providerId": "test",
                "startsAt": silence.starts_at.isoformat() + "Z",
                "endsAt": silence.ends_at.isoformat() + "Z",
                "status": "active",
                "alertStatus": "suppressed",
            }
        ]

    def test_get_reports_missing_alertmanager_configuration(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        _mock_provider(monkeypatch, configured=False)

        response = client.get(API_PATH.format(fingerprint=fingerprint))

        assert response.status_code == 200
        assert response.json()["alertmanagerConfigured"] is False
        assert response.json()["silences"] == []

    @pytest.mark.parametrize(
        "payload",
        [
            {"endsAt": "2020-01-01T00:00:00Z", "comment": "Past"},
            {"endsAt": "2999-01-01T00:00:00", "comment": "Naive"},
            {
                "endsAt": "2999-01-01T00:00:00Z",
                "comment": " \t",
            },
        ],
    )
    def test_create_rejects_invalid_time_or_comment_without_persisting(
        self, db_session, client, test_app, create_alert, monkeypatch, payload
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)

        response = client.post(API_PATH.format(fingerprint=fingerprint), json=payload)

        assert response.status_code == 422
        provider.create_alertmanager_silence.assert_not_called()
        assert db_session.query(AlertmanagerSilence).count() == 0

    def test_create_does_not_cross_tenant_boundaries(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        db_session.add(
            Tenant(id="other-tenant", name="other", created_by="tests@keephq.dev")
        )
        db_session.commit()
        fingerprint = _create_source_alert(
            db_session, create_alert, tenant_id="other-tenant"
        )
        provider, factory = _mock_provider(monkeypatch)

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "Alert not found"
        factory.assert_not_called()
        provider.create_alertmanager_silence.assert_not_called()
        assert db_session.query(AlertmanagerSilence).count() == 0

    def test_create_requires_the_exact_installed_provider(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(
            db_session, create_alert, with_provider=False
        )
        provider, factory = _mock_provider(monkeypatch)

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 404
        assert response.json()["detail"] == "Provider not found"
        factory.assert_not_called()
        provider.create_alertmanager_silence.assert_not_called()

    def test_create_rejects_missing_alertmanager_configuration(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch, configured=False)

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 400
        assert response.json()["detail"]["retryable"] is False
        provider.create_alertmanager_silence.assert_not_called()
        assert db_session.query(AlertmanagerSilence).count() == 0

    @pytest.mark.parametrize(
        "source_labels,source_fingerprint",
        [(None, "source-fingerprint"), ({"AlertName": "HighCPU"}, None), ({}, "")],
    )
    def test_create_rejects_legacy_alerts_without_source_identity(
        self,
        db_session,
        client,
        test_app,
        create_alert,
        monkeypatch,
        source_labels,
        source_fingerprint,
    ):
        fingerprint = _create_source_alert(
            db_session,
            create_alert,
            source_labels=source_labels,
            source_fingerprint=source_fingerprint,
        )
        provider, _ = _mock_provider(monkeypatch)

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 400
        assert response.json()["detail"]["retryable"] is False
        provider.create_alertmanager_silence.assert_not_called()
        assert db_session.query(AlertmanagerSilence).count() == 0

    def test_create_rejects_duplicate_active_silence(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        provider, _ = _mock_provider(monkeypatch)

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["operationId"] == str(silence.operation_id)
        assert detail["silenceId"] == "remote-uuid"
        assert detail["localState"] == "active"
        assert detail["remoteState"] == "active"
        assert detail["retryable"] is False
        provider.create_alertmanager_silence.assert_not_called()
        assert db_session.query(AlertmanagerSilence).count() == 1

    def test_create_timeout_persists_recoverable_operation_without_local_success(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        provider.authentication_config = SimpleNamespace(
            alertmanager_username="secret-user",
            alertmanager_password="secret-password",
            alertmanager_url="https://secret-user:secret-password@alertmanager.example.com",
        )
        provider.create_alertmanager_silence.side_effect = requests.Timeout(
            "https://secret-user:secret-password@alertmanager.example.com "
            "secret-password secret-user " + "x" * 1000
        )

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 502
        detail = response.json()["detail"]
        assert UUID(detail["operationId"])
        assert detail["silenceId"] is None
        assert detail["localState"] == "creating"
        assert detail["remoteState"] == "unknown"
        assert detail["retryable"] is True
        assert "secret-password" not in response.text
        assert len(response.text) < 1000
        silence = db_session.query(AlertmanagerSilence).one()
        assert str(silence.operation_id) == detail["operationId"]
        assert silence.state == "creating"
        assert silence.silence_id is None
        assert len(silence.last_error) <= 500
        assert "secret-password" not in silence.last_error
        assert "secret-user" not in silence.last_error
        assert "https://[redacted]@alertmanager.example.com" in silence.last_error
        assert _get_enrichment(db_session) is None

    def test_delete_of_unconfirmed_create_keeps_status_and_operation_recoverable(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        provider.create_alertmanager_silence.side_effect = requests.Timeout()

        create_response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert create_response.status_code == 502
        silence = db_session.query(AlertmanagerSilence).one()
        operation_id = str(silence.operation_id)
        assert silence.state == "creating"
        assert silence.silence_id is None
        assert f"keep-operation-id: {operation_id}" in silence.comment
        assert _get_enrichment(db_session) is None

        delete_response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert delete_response.status_code == 502
        detail = delete_response.json()["detail"]
        assert detail["operationId"] == operation_id
        assert detail["localState"] == "creating"
        assert detail["retryable"] is True
        provider.delete_alertmanager_silence.assert_not_called()
        db_session.refresh(silence)
        assert silence.state == "creating"
        assert silence.silence_id is None
        enrichment = _get_enrichment(db_session).enrichments
        assert enrichment["status"] == "firing"
        assert enrichment["alertmanagerSilences"] == []

        silence.silence_id = "remote-created-before-timeout"
        db_session.add(silence)
        db_session.commit()
        retry_response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert retry_response.status_code == 200
        assert retry_response.json()["alertStatus"] == "firing"
        provider.delete_alertmanager_silence.assert_called_once_with(
            "remote-created-before-timeout"
        )
        db_session.refresh(silence)
        assert str(silence.operation_id) == operation_id
        assert silence.state == "deleted"
        assert _get_enrichment(db_session).enrichments["status"] == "firing"

    def test_reconciliation_deletes_recovered_create_with_delete_intent(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        provider.create_alertmanager_silence.side_effect = requests.Timeout()

        create_response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )
        delete_response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert create_response.status_code == 502
        assert delete_response.status_code == 502
        silence = db_session.query(AlertmanagerSilence).one()
        operation_id = str(silence.operation_id)
        assert silence.state == "creating"
        assert silence.silence_id is None
        assert _get_enrichment(db_session).enrichments["status"] == "firing"
        provider.delete_alertmanager_silence.assert_not_called()

        provider.get_alertmanager_alerts.return_value = []
        provider.get_alertmanager_silences.return_value = [
            {
                "id": "remote-created-before-timeout",
                "matchers": [],
                "startsAt": datetime.now(timezone.utc).isoformat(),
                "endsAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                "createdBy": SINGLE_TENANT_EMAIL,
                "comment": silence.comment,
                "status": {"state": "active"},
            }
        ]
        provider.create_alertmanager_silence.reset_mock()
        provider.create_alertmanager_silence.side_effect = None
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.get_pusher_client",
            lambda: MagicMock(),
        )
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.ElasticClient", MagicMock()
        )

        AlertmanagerSilencesBl.run_reconciliation(
            logging.getLogger(__name__), session=db_session
        )

        provider.delete_alertmanager_silence.assert_called_once_with(
            "remote-created-before-timeout"
        )
        provider.create_alertmanager_silence.assert_not_called()
        db_session.refresh(silence)
        assert str(silence.operation_id) == operation_id
        assert silence.state == "deleted"
        assert silence.delete_requested is True
        assert _get_enrichment(db_session).enrichments == {
            "status": "firing",
            "alertmanagerSilences": [],
        }

    def test_create_repeated_reconciliation_and_delete_restore_acknowledged(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl
        from keep.api.utils.enrichment_helpers import convert_db_alerts_to_dto_alerts

        fingerprint = _create_source_alert(db_session, create_alert)
        db_session.add(
            AlertEnrichment(
                tenant_id=SINGLE_TENANT_UUID,
                alert_fingerprint=fingerprint,
                enrichments={
                    "status": "acknowledged",
                    "alertmanagerSilences": [],
                },
            )
        )
        db_session.commit()
        provider, _ = _mock_provider(monkeypatch)

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 201
        assert response.json()["alertStatus"] == "suppressed"
        silence = db_session.query(AlertmanagerSilence).one()
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.get_pusher_client",
            lambda: MagicMock(),
        )
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.ElasticClient", MagicMock()
        )

        def set_active_snapshot(ends_at):
            provider.get_alertmanager_alerts.return_value = [
                {
                    "fingerprint": "source-fingerprint",
                    "labels": {
                        "AlertName": "HighCPU",
                        "environment": "Production",
                    },
                    "status": {
                        "state": "suppressed",
                        "silencedBy": ["remote-uuid"],
                        "inhibitedBy": [],
                    },
                }
            ]
            provider.get_alertmanager_silences.return_value = [
                {
                    "id": "remote-uuid",
                    "matchers": silence.matchers,
                    "startsAt": silence.starts_at.replace(
                        tzinfo=timezone.utc
                    ).isoformat(),
                    "endsAt": ends_at.isoformat(),
                    "createdBy": SINGLE_TENANT_EMAIL,
                    "comment": silence.comment,
                    "status": {"state": "active"},
                }
            ]

        def assert_persisted_status(expected):
            assert _get_enrichment(db_session).enrichments["status"] == expected
            alert = (
                db_session.query(Alert).filter(Alert.fingerprint == fingerprint).one()
            )
            dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]
            assert dto.status == expected

        remote_base = silence.ends_at.replace(tzinfo=timezone.utc)
        set_active_snapshot(remote_base + timedelta(minutes=5))
        AlertmanagerSilencesBl.run_reconciliation(
            logging.getLogger(__name__), session=db_session
        )
        assert_persisted_status("suppressed")

        set_active_snapshot(remote_base + timedelta(minutes=10))
        AlertmanagerSilencesBl.run_reconciliation(
            logging.getLogger(__name__), session=db_session
        )
        assert_persisted_status("suppressed")

        provider.get_alertmanager_alerts.return_value = []
        provider.get_alertmanager_silences.return_value = []
        AlertmanagerSilencesBl.run_reconciliation(
            logging.getLogger(__name__), session=db_session
        )

        db_session.refresh(silence)
        assert silence.state == "deleted"
        assert_persisted_status("acknowledged")

    def test_remote_create_success_with_local_failure_is_explicitly_retryable(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        _mock_provider(monkeypatch)
        monkeypatch.setattr(
            "keep.api.bl.enrichments_bl.EnrichmentsBl.enrich_entity",
            MagicMock(side_effect=RuntimeError("local database unavailable")),
        )

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 500
        detail = response.json()["detail"]
        assert UUID(detail["operationId"])
        assert detail["silenceId"] == "remote-uuid"
        assert detail["localState"] == "active"
        assert detail["remoteState"] == "active"
        assert detail["synchronizationState"] == "remote_confirmed_local_failed"
        assert detail["retryable"] is True
        silence = db_session.query(AlertmanagerSilence).one()
        assert silence.state == "active"
        assert silence.silence_id == "remote-uuid"
        assert silence.last_error == "local database unavailable"
        assert _get_enrichment(db_session) is None

    def test_delete_confirmed_absence_restores_status_without_dismissal(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        _add_suppression_enrichment(db_session)
        provider, _ = _mock_provider(monkeypatch)
        pusher = MagicMock()
        monkeypatch.setattr("keep.api.routes.alerts.get_pusher_client", lambda: pusher)

        response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert response.status_code == 200
        assert response.json()["status"] == "deleted"
        assert response.json()["alertStatus"] == "firing"
        provider.delete_alertmanager_silence.assert_called_once_with("remote-uuid")
        db_session.refresh(silence)
        assert silence.state == "deleted"
        enrichment = _get_enrichment(db_session).enrichments
        assert enrichment["status"] == "firing"
        assert enrichment["alertmanagerSilences"] == []
        assert "dismissed" not in enrichment
        assert "dismissUntil" not in enrichment
        pusher.trigger.assert_called_once_with(
            f"private-{SINGLE_TENANT_UUID}",
            "poll-alerts",
            {"fingerprints": [fingerprint]},
        )
        delete_audit = (
            db_session.query(AlertAudit)
            .filter(AlertAudit.action == ActionType.ALERTMANAGER_UNSILENCE.value)
            .one()
        )
        assert delete_audit.description == (
            f"Alertmanager silence deleted by {SINGLE_TENANT_EMAIL}"
        )

    def test_delete_timeout_keeps_delete_pending_and_suppression_then_retries(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        _add_suppression_enrichment(db_session)
        provider, _ = _mock_provider(monkeypatch)
        provider.delete_alertmanager_silence.side_effect = requests.Timeout(
            "secret-password"
        )

        response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail["operationId"] == str(silence.operation_id)
        assert detail["silenceId"] == "remote-uuid"
        assert detail["localState"] == "delete_pending"
        assert detail["remoteState"] == "unknown"
        assert detail["retryable"] is True
        assert "secret-password" not in response.text
        db_session.refresh(silence)
        assert silence.state == "delete_pending"
        enrichment = _get_enrichment(db_session).enrichments
        assert enrichment["status"] == "suppressed"
        assert enrichment["alertmanagerSilences"][0]["status"] == "delete_pending"

        provider.delete_alertmanager_silence.side_effect = None
        retry_response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert retry_response.status_code == 200
        db_session.refresh(silence)
        assert silence.state == "deleted"
        assert _get_enrichment(db_session).enrichments["status"] == "firing"

    def test_delete_removes_all_active_creating_and_delete_pending_silences(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        silences = [
            _add_silence(db_session, state="active", silence_id="remote-active"),
            _add_silence(db_session, state="creating", silence_id="remote-creating"),
            _add_silence(
                db_session, state="delete_pending", silence_id="remote-pending"
            ),
        ]
        _add_suppression_enrichment(db_session)
        provider, _ = _mock_provider(monkeypatch)

        response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert response.status_code == 200
        assert {
            call.args[0] for call in provider.delete_alertmanager_silence.call_args_list
        } == {"remote-active", "remote-creating", "remote-pending"}
        for silence in silences:
            db_session.refresh(silence)
            assert silence.state == "deleted"
        assert _get_enrichment(db_session).enrichments["status"] == "firing"

    def test_delete_multiple_silences_keeps_suppression_when_one_is_unconfirmed(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        deleted = _add_silence(db_session, state="active", silence_id="remote-delete")
        pending = _add_silence(db_session, state="active", silence_id="remote-timeout")
        _add_suppression_enrichment(db_session)
        provider, _ = _mock_provider(monkeypatch)
        provider.delete_alertmanager_silence.side_effect = [None, requests.Timeout()]

        response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert response.status_code == 502
        assert provider.delete_alertmanager_silence.call_count == 2
        db_session.refresh(deleted)
        db_session.refresh(pending)
        assert deleted.state == "deleted"
        assert pending.state == "delete_pending"
        enrichment = _get_enrichment(db_session).enrichments
        assert enrichment["status"] == "suppressed"
        assert enrichment["alertmanagerSilences"] == [
            {
                "operationId": str(pending.operation_id),
                "silenceId": "remote-timeout",
                "status": "delete_pending",
                "startsAt": pending.starts_at.isoformat() + "Z",
                "endsAt": pending.ends_at.isoformat() + "Z",
            }
        ]

    @pytest.mark.parametrize(
        "failure_target",
        [
            "keep.api.routes.alerts.get_alerts_by_fingerprint",
            "keep.api.routes.alerts.convert_db_alerts_to_dto_alerts",
            "keep.api.routes.alerts.get_pusher_client",
        ],
    )
    @pytest.mark.parametrize("remote_confirmed", [True, False])
    def test_notification_failures_preserve_primary_create_response(
        self,
        db_session,
        client,
        test_app,
        create_alert,
        monkeypatch,
        caplog,
        failure_target,
        remote_confirmed,
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        if not remote_confirmed:
            provider.create_alertmanager_silence.side_effect = requests.Timeout()
        monkeypatch.setattr(
            failure_target,
            MagicMock(side_effect=RuntimeError("notification infrastructure failed")),
        )
        client.raise_server_exceptions = False

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        if remote_confirmed:
            assert response.status_code == 201
            assert response.json()["silenceId"] == "remote-uuid"
            assert response.json()["alertStatus"] == "suppressed"
        else:
            assert response.status_code == 502
            detail = response.json()["detail"]
            assert UUID(detail["operationId"])
            assert detail["localState"] == "creating"
            assert detail["retryable"] is True
        assert "Failed to notify about Alertmanager silence change" in caplog.text

    def test_create_and_delete_keep_resolved_alert_resolved(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(
            db_session, create_alert, status=AlertStatus.RESOLVED
        )
        provider, _ = _mock_provider(monkeypatch)

        create_response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert create_response.status_code == 201
        assert create_response.json()["alertStatus"] == "resolved"
        assert _get_enrichment(db_session).enrichments["status"] == "resolved"

        delete_response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert delete_response.status_code == 200
        assert delete_response.json()["alertStatus"] == "resolved"
        assert _get_enrichment(db_session).enrichments["status"] == "resolved"
        provider.delete_alertmanager_silence.assert_called_once_with("remote-uuid")

    def test_uncertain_create_retry_returns_existing_operation_without_duplicate_post(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        provider.create_alertmanager_silence.side_effect = requests.Timeout()

        first = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )
        second = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert first.status_code == 502
        assert second.status_code == 409
        assert (
            second.json()["detail"]["operationId"]
            == first.json()["detail"]["operationId"]
        )
        assert second.json()["detail"]["localState"] == "creating"
        assert provider.create_alertmanager_silence.call_count == 1
        assert db_session.query(AlertmanagerSilence).count() == 1

    def test_delete_intent_wins_concurrent_create_completion_and_reconciles(
        self, db_session, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        create_started = threading.Event()
        finish_create = threading.Event()

        def delayed_create(**kwargs):
            create_started.set()
            assert finish_create.wait(timeout=10)
            return "remote-concurrent-create"

        provider.create_alertmanager_silence.side_effect = delayed_create
        request = _create_request()(**_create_payload())

        with SQLModelSession(db_session.bind) as create_session:
            create_bl = AlertmanagerSilencesBl(SINGLE_TENANT_UUID, create_session)
            with ThreadPoolExecutor(max_workers=1) as executor:
                create_future = executor.submit(
                    create_bl.create_silence,
                    fingerprint,
                    request,
                    SINGLE_TENANT_EMAIL,
                )
                assert create_started.wait(timeout=10)
                with SQLModelSession(db_session.bind) as delete_session:
                    with pytest.raises(Exception) as delete_error:
                        AlertmanagerSilencesBl(
                            SINGLE_TENANT_UUID, delete_session
                        ).delete_silences(fingerprint, SINGLE_TENANT_EMAIL)
                    assert getattr(delete_error.value, "status_code", None) == 502
                finish_create.set()
                create_future.result(timeout=10)

        silence = db_session.query(AlertmanagerSilence).one()
        assert silence.silence_id == "remote-concurrent-create"
        assert silence.delete_requested is True
        provider.get_alertmanager_alerts.return_value = []
        provider.get_alertmanager_silences.return_value = [
            {
                "id": "remote-concurrent-create",
                "matchers": silence.matchers,
                "startsAt": datetime.now(timezone.utc).isoformat(),
                "endsAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                "createdBy": SINGLE_TENANT_EMAIL,
                "comment": silence.comment,
                "status": {"state": "active"},
            }
        ]
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.get_pusher_client",
            lambda: MagicMock(),
        )
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.ElasticClient", MagicMock()
        )

        AlertmanagerSilencesBl.run_reconciliation(
            logging.getLogger(__name__), session=db_session
        )

        db_session.refresh(silence)
        assert silence.state == "deleted"
        assert provider.create_alertmanager_silence.call_count == 1
        provider.delete_alertmanager_silence.assert_called_once_with(
            "remote-concurrent-create"
        )
        assert _get_enrichment(db_session).enrichments["status"] == "firing"

    def test_local_create_failure_recovers_on_unchanged_reconciliations(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl
        from keep.api.bl.enrichments_bl import EnrichmentsBl
        from keep.api.utils.enrichment_helpers import convert_db_alerts_to_dto_alerts

        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        original_enrich = EnrichmentsBl.enrich_entity
        monkeypatch.setattr(
            EnrichmentsBl,
            "enrich_entity",
            MagicMock(side_effect=RuntimeError("local database unavailable")),
        )

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 500
        silence = db_session.query(AlertmanagerSilence).one()
        assert silence.state == "active"
        monkeypatch.setattr(EnrichmentsBl, "enrich_entity", original_enrich)
        duplicate = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )
        assert duplicate.status_code == 409
        assert provider.create_alertmanager_silence.call_count == 1

        provider.get_alertmanager_alerts.return_value = [
            {
                "fingerprint": "source-fingerprint",
                "labels": {
                    "AlertName": "HighCPU",
                    "environment": "Production",
                },
                "status": {
                    "state": "suppressed",
                    "silencedBy": ["remote-uuid"],
                    "inhibitedBy": [],
                },
            }
        ]
        provider.get_alertmanager_silences.return_value = [
            {
                "id": "remote-uuid",
                "matchers": silence.matchers,
                "startsAt": silence.starts_at.replace(tzinfo=timezone.utc).isoformat(),
                "endsAt": silence.ends_at.replace(tzinfo=timezone.utc).isoformat(),
                "createdBy": SINGLE_TENANT_EMAIL,
                "comment": silence.comment,
                "status": {"state": "active"},
            }
        ]
        pusher = MagicMock()
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.get_pusher_client", lambda: pusher
        )
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.ElasticClient", MagicMock()
        )

        for _ in range(2):
            AlertmanagerSilencesBl.run_reconciliation(
                logging.getLogger(__name__), session=db_session
            )

        db_session.refresh(silence)
        assert silence.last_error is None
        assert _get_enrichment(db_session).enrichments["status"] == "suppressed"
        alert = db_session.query(Alert).filter(Alert.fingerprint == fingerprint).one()
        dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]
        assert dto.status == "suppressed"
        assert provider.create_alertmanager_silence.call_count == 1
        pusher.trigger.assert_called_once_with(
            f"private-{SINGLE_TENANT_UUID}",
            "poll-alerts",
            {"fingerprints": [fingerprint]},
        )

    @pytest.mark.parametrize("failure_phase", ["commit", "refresh"])
    def test_remote_create_success_with_local_persist_failure_is_structured(
        self,
        db_session,
        create_alert,
        monkeypatch,
        failure_phase,
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)

        def create_then_fail(**kwargs):
            monkeypatch.setattr(
                db_session,
                failure_phase,
                MagicMock(side_effect=RuntimeError("local persistence failed")),
            )
            return "remote-persist-failure"

        provider.create_alertmanager_silence.side_effect = create_then_fail
        request = _create_request()(**_create_payload())

        with pytest.raises(Exception) as error:
            AlertmanagerSilencesBl(SINGLE_TENANT_UUID, db_session).create_silence(
                fingerprint, request, SINGLE_TENANT_EMAIL
            )

        assert getattr(error.value, "status_code", None) == 500
        detail = error.value.detail
        assert detail["operationId"]
        assert detail["silenceId"] == "remote-persist-failure"
        assert detail["remoteState"] == "active"
        assert detail["retryable"] is True
        assert detail["synchronizationState"] == "remote_confirmed_local_failed"

    def test_remote_delete_success_with_local_commit_failure_is_structured(
        self, db_session, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        provider, _ = _mock_provider(monkeypatch)

        def delete_then_fail(_silence_id):
            monkeypatch.setattr(
                db_session,
                "commit",
                MagicMock(side_effect=RuntimeError("local persistence failed")),
            )

        provider.delete_alertmanager_silence.side_effect = delete_then_fail

        with pytest.raises(Exception) as error:
            AlertmanagerSilencesBl(SINGLE_TENANT_UUID, db_session).delete_silences(
                fingerprint, SINGLE_TENANT_EMAIL
            )

        assert getattr(error.value, "status_code", None) == 500
        detail = error.value.detail
        assert detail["operationId"] == str(silence.operation_id)
        assert detail["silenceId"] == "remote-uuid"
        assert detail["remoteState"] == "absent"
        assert detail["retryable"] is True
        assert detail["synchronizationState"] == "remote_confirmed_local_failed"

    def test_duplicate_delete_pending_reports_pending_remote_state(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session, state="delete_pending")
        provider, _ = _mock_provider(monkeypatch)

        response = client.post(
            API_PATH.format(fingerprint=fingerprint), json=_create_payload()
        )

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["operationId"] == str(silence.operation_id)
        assert detail["localState"] == "delete_pending"
        assert detail["remoteState"] == "unknown"
        assert detail["synchronizationState"] == "deletion_pending"
        assert detail["retryable"] is True
        provider.create_alertmanager_silence.assert_not_called()

    def test_get_effective_status_includes_resolved_and_restored_independent_status(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        _mock_provider(monkeypatch)
        db_session.add(
            AlertEnrichment(
                tenant_id=SINGLE_TENANT_UUID,
                alert_fingerprint=fingerprint,
                enrichments={
                    "status": "resolved",
                    "alertmanagerSilences": [],
                },
            )
        )
        db_session.commit()

        resolved_response = client.get(API_PATH.format(fingerprint=fingerprint))

        assert resolved_response.status_code == 200
        assert resolved_response.json()["alertStatus"] == "resolved"

        silence.ends_at = datetime.utcnow() - timedelta(seconds=1)
        enrichment = _get_enrichment(db_session)
        enrichment.enrichments = {
            "status": "suppressed",
            "alertmanagerSilences": [],
            "alertmanagerPreviousStatus": "acknowledged",
        }
        db_session.add_all([silence, enrichment])
        db_session.commit()

        restored_response = client.get(API_PATH.format(fingerprint=fingerprint))

        assert restored_response.status_code == 200
        assert restored_response.json()["alertStatus"] == "acknowledged"

    @pytest.mark.parametrize(
        "ends_at,expires_at",
        [
            ("2026-12-24T18:30:00+05:30", "2026-12-24T13:01:00Z"),
            ("2026-12-24T05:30:00-07:00", "2026-12-24T12:31:00Z"),
        ],
    )
    def test_non_utc_end_time_round_trips_as_same_utc_instant(
        self,
        db_session,
        client,
        test_app,
        create_alert,
        monkeypatch,
        ends_at,
        expires_at,
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        expected = datetime.fromisoformat(ends_at).astimezone(timezone.utc)

        with freeze_time("2026-12-24T12:00:00Z"):
            response = client.post(
                API_PATH.format(fingerprint=fingerprint),
                json={"endsAt": ends_at, "comment": "Offset maintenance"},
            )

        assert response.status_code == 201
        assert (
            datetime.fromisoformat(response.json()["endsAt"].replace("Z", "+00:00"))
            == expected
        )
        remote_ends_at = provider.create_alertmanager_silence.call_args.kwargs[
            "ends_at"
        ]
        assert remote_ends_at == expected
        assert remote_ends_at.utcoffset() == timedelta(0)

        silence = db_session.query(AlertmanagerSilence).one()
        db_session.refresh(silence)
        assert silence.ends_at == expected.replace(tzinfo=None)
        with SQLModelSession(db_session.bind) as new_session:
            persisted = new_session.get(AlertmanagerSilence, silence.operation_id)
            assert persisted.ends_at == expected.replace(tzinfo=None)

        with freeze_time(expires_at):
            affected = AlertmanagerSilencesBl._expire_local_silences(db_session)

        db_session.refresh(silence)
        assert silence.state == "expired"
        assert affected == {(SINGLE_TENANT_UUID, fingerprint)}

    def test_two_initial_creates_are_serialized_across_database_sessions(
        self, tmp_path, monkeypatch, test_app
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        engine = create_engine(
            f"sqlite:///{tmp_path}/initial-create-race.db",
            connect_args={"check_same_thread": False},
        )
        SQLModel.metadata.create_all(engine)
        fingerprint = "keep-fingerprint"
        with SQLModelSession(engine) as session:
            session.add(
                Tenant(
                    id=SINGLE_TENANT_UUID,
                    name="test-tenant",
                    created_by="tests@keephq.dev",
                )
            )
            session.commit()
            _add_provider(session)
            session.add(
                Alert(
                    tenant_id=SINGLE_TENANT_UUID,
                    provider_type="prometheus",
                    provider_id="test",
                    fingerprint=fingerprint,
                    alert_hash=None,
                    event={
                        "status": "firing",
                        "source": ["prometheus"],
                        "sourceLabels": {
                            "AlertName": "HighCPU",
                            "environment": "Production",
                        },
                        "sourceFingerprint": "source-fingerprint",
                    },
                )
            )
            session.commit()
        provider, _ = _mock_provider(monkeypatch)
        request = _create_request()(**_create_payload())
        original_known = AlertmanagerSilencesBl._known_silences
        first_read_barrier = threading.Barrier(2)
        read_sessions = set()
        remote_calls = 0
        remote_lock = threading.Lock()

        def synchronize_first_read(
            self, fingerprint, provider_id, states=None, for_update=False
        ):
            result = original_known(
                self, fingerprint, provider_id, states, for_update=for_update
            )
            if id(self.session) not in read_sessions:
                read_sessions.add(id(self.session))
                first_read_barrier.wait(timeout=10)
            return result

        def create_remote(**kwargs):
            nonlocal remote_calls
            with remote_lock:
                remote_calls += 1
                call_number = remote_calls
            return f"remote-initial-{call_number}"

        monkeypatch.setattr(
            AlertmanagerSilencesBl, "_known_silences", synchronize_first_read
        )
        provider.create_alertmanager_silence.side_effect = create_remote

        def create_in_session():
            with SQLModelSession(engine) as session:
                try:
                    AlertmanagerSilencesBl(SINGLE_TENANT_UUID, session).create_silence(
                        fingerprint, request, SINGLE_TENANT_EMAIL
                    )
                    return 201
                except Exception as error:
                    return getattr(error, "status_code", 500)

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(lambda _: create_in_session(), range(2)))

        with SQLModelSession(engine) as session:
            assert session.query(AlertmanagerSilence).count() == 1
        engine.dispose()
        assert sorted(statuses) == [201, 409]
        assert provider.create_alertmanager_silence.call_count == 1

    def test_stale_missing_snapshot_recovers_after_fresh_remote_evidence(
        self, db_session, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        fingerprint = _create_source_alert(db_session, create_alert)
        provider, _ = _mock_provider(monkeypatch)
        create_started = threading.Event()
        finish_create = threading.Event()
        stale_snapshot_started = threading.Event()
        release_stale_snapshot = threading.Event()

        def delayed_create(**kwargs):
            create_started.set()
            assert finish_create.wait(timeout=10)
            return "remote-stale-create"

        def stale_silences():
            stale_snapshot_started.set()
            assert release_stale_snapshot.wait(timeout=10)
            return []

        provider.create_alertmanager_silence.side_effect = delayed_create
        provider.get_alertmanager_alerts.return_value = []
        provider.get_alertmanager_silences.side_effect = stale_silences
        request = _create_request()(**_create_payload())
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.get_pusher_client",
            lambda: MagicMock(),
        )
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.ElasticClient", MagicMock()
        )

        with ThreadPoolExecutor(max_workers=2) as executor:
            create_future = executor.submit(
                self._create_in_new_session, db_session, fingerprint, request
            )
            assert create_started.wait(timeout=10)
            reconcile_future = executor.submit(
                self._reconcile_in_new_session, db_session
            )
            assert stale_snapshot_started.wait(timeout=10)
            finish_create.set()
            create_future.result(timeout=10)
            release_stale_snapshot.set()
            reconcile_future.result(timeout=10)

        silence = db_session.query(AlertmanagerSilence).one()
        assert silence.state == "deleted"
        provider.get_alertmanager_alerts.return_value = [
            {
                "fingerprint": "source-fingerprint",
                "labels": {
                    "AlertName": "HighCPU",
                    "environment": "Production",
                },
                "status": {
                    "state": "suppressed",
                    "silencedBy": ["remote-stale-create"],
                    "inhibitedBy": [],
                },
            }
        ]
        provider.get_alertmanager_silences.side_effect = None
        provider.get_alertmanager_silences.return_value = [
            {
                "id": "remote-stale-create",
                "matchers": silence.matchers,
                "startsAt": silence.starts_at.replace(tzinfo=timezone.utc).isoformat(),
                "endsAt": silence.ends_at.replace(tzinfo=timezone.utc).isoformat(),
                "createdBy": SINGLE_TENANT_EMAIL,
                "comment": silence.comment,
                "status": {"state": "active"},
            }
        ]

        AlertmanagerSilencesBl.run_reconciliation(
            logging.getLogger(__name__), session=db_session
        )

        db_session.refresh(silence)
        assert silence.state == "active"
        assert _get_enrichment(db_session).enrichments["status"] == "suppressed"
        assert provider.create_alertmanager_silence.call_count == 1

    def _create_in_new_session(self, db_session, fingerprint, request):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        with SQLModelSession(db_session.bind) as session:
            return AlertmanagerSilencesBl(SINGLE_TENANT_UUID, session).create_silence(
                fingerprint, request, SINGLE_TENANT_EMAIL
            )

    def _reconcile_in_new_session(self, db_session):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        with SQLModelSession(db_session.bind) as session:
            AlertmanagerSilencesBl.run_reconciliation(
                logging.getLogger(__name__), session=session
            )

    def test_delete_enrichment_failure_converges_without_second_remote_delete(
        self, db_session, client, test_app, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl
        from keep.api.bl.enrichments_bl import EnrichmentsBl
        from keep.api.utils.enrichment_helpers import convert_db_alerts_to_dto_alerts

        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        enrichment = _add_suppression_enrichment(db_session)
        enrichment.enrichments = {
            **enrichment.enrichments,
            "alertmanagerPreviousStatus": "acknowledged",
        }
        db_session.add(enrichment)
        db_session.commit()
        provider, _ = _mock_provider(monkeypatch)
        original_enrich = EnrichmentsBl.enrich_entity
        monkeypatch.setattr(
            EnrichmentsBl,
            "enrich_entity",
            MagicMock(side_effect=RuntimeError("delete enrichment failed")),
        )

        response = client.delete(API_PATH.format(fingerprint=fingerprint))

        assert response.status_code == 500
        db_session.refresh(silence)
        assert silence.state == "deleted"
        assert silence.local_sync_pending is True
        monkeypatch.setattr(EnrichmentsBl, "enrich_entity", original_enrich)
        provider.get_alertmanager_alerts.return_value = []
        provider.get_alertmanager_silences.return_value = []
        pusher = MagicMock()
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.get_pusher_client", lambda: pusher
        )
        monkeypatch.setattr(
            "keep.api.bl.alertmanager_silences_bl.ElasticClient", MagicMock()
        )

        for _ in range(2):
            AlertmanagerSilencesBl.run_reconciliation(
                logging.getLogger(__name__), session=db_session
            )

        db_session.refresh(silence)
        assert silence.local_sync_pending is False
        assert silence.last_error is None
        assert _get_enrichment(db_session).enrichments["status"] == "acknowledged"
        alert = db_session.query(Alert).filter(Alert.fingerprint == fingerprint).one()
        assert (
            convert_db_alerts_to_dto_alerts([alert], session=db_session)[0].status
            == "acknowledged"
        )
        provider.delete_alertmanager_silence.assert_called_once_with("remote-uuid")
        pusher.trigger.assert_called_once_with(
            f"private-{SINGLE_TENANT_UUID}",
            "poll-alerts",
            {"fingerprints": [fingerprint]},
        )

    def test_remote_delete_and_local_commit_failure_report_unconfirmed_remote(
        self, db_session, create_alert, monkeypatch
    ):
        from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl

        fingerprint = _create_source_alert(db_session, create_alert)
        silence = _add_silence(db_session)
        provider, _ = _mock_provider(monkeypatch)

        def delete_then_fail_commit(_silence_id):
            monkeypatch.setattr(
                db_session,
                "commit",
                MagicMock(side_effect=RuntimeError("local commit failed")),
            )
            raise requests.Timeout("remote delete failed")

        provider.delete_alertmanager_silence.side_effect = delete_then_fail_commit

        with pytest.raises(Exception) as error:
            AlertmanagerSilencesBl(SINGLE_TENANT_UUID, db_session).delete_silences(
                fingerprint, SINGLE_TENANT_EMAIL
            )

        assert getattr(error.value, "status_code", None) == 500
        detail = error.value.detail
        assert detail["operationId"] == str(silence.operation_id)
        assert detail["remoteState"] == "unknown"
        assert detail["synchronizationState"] == "deletion_not_confirmed"
        assert detail["retryable"] is True
