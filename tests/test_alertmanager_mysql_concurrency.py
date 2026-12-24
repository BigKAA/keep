import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text
from sqlmodel import SQLModel
from sqlmodel import Session

from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl
from keep.api.core.dependencies import SINGLE_TENANT_UUID
from keep.api.models.action_type import ActionType
from keep.api.models.alertmanager_silence import AlertmanagerSilenceCreate
from keep.api.models.db.alert import Alert, AlertEnrichment
from keep.api.models.db.alertmanager_silence import AlertmanagerSilence
from keep.api.models.db.provider import Provider
from keep.api.models.db.tenant import Tenant
from keep.providers.providers_factory import ProvidersFactory


pytestmark = pytest.mark.skipif(
    not os.environ.get("ALERTMANAGER_TEST_MYSQL_URL"),
    reason="Real MySQL test URL is not configured",
)


def _mysql_engine(monkeypatch):
    engine = create_engine(
        os.environ["ALERTMANAGER_TEST_MYSQL_URL"], pool_pre_ping=True
    )
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr("keep.api.core.db.engine", engine)
    monkeypatch.setattr("keep.api.core.db_utils.create_db_engine", lambda: engine)
    with Session(engine) as session:
        isolation = session.execute(text("SELECT @@transaction_isolation")).scalar()
        assert isolation == "REPEATABLE-READ"
        session.add(
            Tenant(
                id=SINGLE_TENANT_UUID,
                name="test-tenant",
                created_by="tests@keephq.dev",
            )
        )
        session.commit()
        session.add(
            Provider(
                id="test",
                tenant_id=SINGLE_TENANT_UUID,
                name="test",
                description=None,
                type="prometheus",
                installed_by="tests@keephq.dev",
                installation_time=datetime.utcnow(),
                configuration_key="test-secret",
                validatedScopes={},
                provider_metadata={},
            )
        )
        session.commit()
    return engine


def _add_mysql_alert(session, fingerprint="keep-fingerprint"):
    session.add(
        Alert(
            tenant_id=SINGLE_TENANT_UUID,
            provider_type="prometheus",
            provider_id="test",
            fingerprint=fingerprint,
            alert_hash=None,
            event={
                "id": fingerprint,
                "name": fingerprint,
                "status": "firing",
                "severity": "critical",
                "lastReceived": datetime.now(timezone.utc).isoformat(),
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


def test_mysql_repeatable_read_initial_create_race(monkeypatch):
    engine = _mysql_engine(monkeypatch)
    with Session(engine) as session:
        _add_mysql_alert(session)
    provider = MagicMock()
    provider.alertmanager_configured = True
    provider.create_alertmanager_silence.return_value = "remote-initial"
    monkeypatch.setattr(
        ProvidersFactory, "get_installed_provider", lambda **kwargs: provider
    )
    original_known = AlertmanagerSilencesBl._known_silences
    first_read_barrier = threading.Barrier(2)
    read_sessions = set()

    def synchronize_first_read(
        self, fingerprint, provider_id, states=None, for_update=False
    ):
        result = original_known(
            self, fingerprint, provider_id, states, for_update=for_update
        )
        if id(self.session) not in read_sessions:
            read_sessions.add(id(self.session))
            first_read_barrier.wait(timeout=15)
        return result

    monkeypatch.setattr(
        AlertmanagerSilencesBl, "_known_silences", synchronize_first_read
    )
    request = AlertmanagerSilenceCreate(
        endsAt=datetime.now(timezone.utc) + timedelta(hours=1),
        comment="Concurrent create",
    )

    def create_in_session():
        with Session(engine) as session:
            try:
                AlertmanagerSilencesBl(SINGLE_TENANT_UUID, session).create_silence(
                    "keep-fingerprint", request, "tests@keephq.dev"
                )
                return 201
            except Exception as error:
                return getattr(error, "status_code", 500)

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda _: create_in_session(), range(2)))

    assert sorted(statuses) == [201, 409]
    with Session(engine) as session:
        assert session.query(AlertmanagerSilence).count() == 1
    assert provider.create_alertmanager_silence.call_count == 1
    engine.dispose()


def test_mysql_repeatable_read_enrichment_race(monkeypatch):
    engine = _mysql_engine(monkeypatch)
    with Session(engine) as session:
        _add_mysql_alert(session)
        session.add(
            AlertmanagerSilence(
                tenant_id=SINGLE_TENANT_UUID,
                provider_id="test",
                fingerprint="keep-fingerprint",
                source_fingerprint="source-fingerprint",
                silence_id="remote-active",
                matchers=[],
                starts_at=datetime.utcnow(),
                ends_at=datetime.utcnow() + timedelta(hours=1),
                origin="keep",
                state="active",
                created_by="tests@keephq.dev",
                comment="Maintenance",
            )
        )
        session.add(
            AlertEnrichment(
                tenant_id=SINGLE_TENANT_UUID,
                alert_fingerprint="keep-fingerprint",
                enrichments={
                    "status": "acknowledged",
                    "alertmanagerSilences": [],
                },
            )
        )
        session.commit()

    create_read = threading.Event()
    allow_create_write = threading.Event()
    delete_started = threading.Event()
    original_known = AlertmanagerSilencesBl._known_silences

    def pause_after_create_read(
        self, fingerprint, provider_id, states=None, for_update=False
    ):
        if threading.current_thread().name == "create-thread":
            create_read.set()
            assert allow_create_write.wait(timeout=15)
        return original_known(
            self, fingerprint, provider_id, states, for_update=for_update
        )

    monkeypatch.setattr(
        AlertmanagerSilencesBl, "_known_silences", pause_after_create_read
    )

    with Session(engine) as create_session, Session(engine) as delete_session:
        create_alert = create_session.query(Alert).one()
        delete_alert = delete_session.query(Alert).one()
        delete_silence = delete_session.query(AlertmanagerSilence).one()
        create_bl = AlertmanagerSilencesBl(SINGLE_TENANT_UUID, create_session)
        delete_bl = AlertmanagerSilencesBl(SINGLE_TENANT_UUID, delete_session)

        def create_rebuild():
            threading.current_thread().name = "create-thread"
            return create_bl._rebuild_enrichment(
                create_alert, "system", ActionType.ALERTMANAGER_SILENCE
            )

        def delete_rebuild():
            threading.current_thread().name = "delete-thread"
            delete_started.set()
            delete_silence.state = "deleted"
            delete_silence.updated_at = datetime.utcnow()
            delete_session.add(delete_silence)
            delete_session.commit()
            delete_bl._rebuild_enrichment(
                delete_alert, "system", ActionType.ALERTMANAGER_UNSILENCE
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            create_future = executor.submit(create_rebuild)
            assert create_read.wait(timeout=15)
            delete_future = executor.submit(delete_rebuild)
            assert delete_started.wait(timeout=15)
            time.sleep(0.2)
            allow_create_write.set()
            assert create_future.result(timeout=15) == "acknowledged"
            delete_future.result(timeout=15)

    with Session(engine) as session:
        enrichment = session.query(AlertEnrichment).one()
        silence = session.query(AlertmanagerSilence).one()
        assert silence.state == "deleted"
        assert silence.local_sync_pending is False
        assert enrichment.enrichments["status"] == "acknowledged"
    engine.dispose()
