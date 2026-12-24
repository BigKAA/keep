import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
import requests
from sqlalchemy import create_engine, event
from sqlmodel import SQLModel
from sqlmodel import Session

from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl
from keep.api.core.dependencies import SINGLE_TENANT_UUID
from keep.api.models.action_type import ActionType
from keep.api.models.alert import AlertStatus
from keep.api.models.db.alert import Alert, AlertEnrichment, LastAlert
from keep.api.models.db.alertmanager_silence import AlertmanagerSilence
from keep.api.models.db.provider import Provider
from keep.api.models.db.tenant import Tenant
from keep.api.tasks.process_event_task import process_event
from keep.api.utils.enrichment_helpers import convert_db_alerts_to_dto_alerts
from keep.providers.providers_factory import ProvidersFactory


TENANT_ID = SINGLE_TENANT_UUID
SOURCE_LABELS = {"alertname": "HighCPU", "environment": "production"}


def _add_provider(db_session, provider_id="provider-1"):
    provider = Provider(
        id=provider_id,
        tenant_id=TENANT_ID,
        name=provider_id,
        description=None,
        type="prometheus",
        installed_by="tests@keephq.dev",
        installation_time=datetime.utcnow(),
        configuration_key=f"{TENANT_ID}_prometheus_{provider_id}",
        validatedScopes={},
        provider_metadata={},
    )
    db_session.add(provider)
    db_session.commit()
    return provider


def _add_alert(
    db_session,
    fingerprint="keep-1",
    source_fingerprint="source-1",
    source_labels=None,
    provider_id="provider-1",
    status="firing",
):
    labels = SOURCE_LABELS if source_labels is None else source_labels
    alert = Alert(
        tenant_id=TENANT_ID,
        provider_type="prometheus",
        provider_id=provider_id,
        fingerprint=fingerprint,
        alert_hash=None,
        timestamp=datetime.utcnow(),
        event={
            "id": fingerprint,
            "name": fingerprint,
            "status": status,
            "severity": "critical",
            "lastReceived": datetime.now(timezone.utc).isoformat(),
            "source": ["prometheus"],
            "labels": labels,
            "sourceLabels": labels,
            "sourceFingerprint": source_fingerprint,
            "fingerprint": fingerprint,
        },
    )
    db_session.add(alert)
    db_session.flush()
    last_alert = db_session.get(LastAlert, (TENANT_ID, fingerprint))
    if last_alert is None:
        db_session.add(
            LastAlert(
                tenant_id=TENANT_ID,
                fingerprint=fingerprint,
                alert_id=alert.id,
                timestamp=alert.timestamp,
                first_timestamp=alert.timestamp,
            )
        )
    else:
        last_alert.alert_id = alert.id
        last_alert.timestamp = alert.timestamp
        db_session.add(last_alert)
    db_session.commit()
    db_session.refresh(alert)
    return alert


def _matchers(labels=None):
    return [
        {"name": name, "value": value, "isRegex": False, "isEqual": True}
        for name, value in (labels or SOURCE_LABELS).items()
    ]


def _add_silence(
    db_session,
    fingerprint="keep-1",
    provider_id="provider-1",
    source_fingerprint="source-1",
    silence_id="silence-1",
    state="active",
    ends_at=None,
    comment="Maintenance",
    origin="keep",
):
    silence = AlertmanagerSilence(
        tenant_id=TENANT_ID,
        provider_id=provider_id,
        fingerprint=fingerprint,
        source_fingerprint=source_fingerprint,
        silence_id=silence_id,
        matchers=_matchers(),
        starts_at=datetime.utcnow() - timedelta(minutes=5),
        ends_at=ends_at or datetime.utcnow() + timedelta(hours=1),
        origin=origin,
        state=state,
        created_by="tests@keephq.dev",
        comment=comment,
    )
    db_session.add(silence)
    db_session.commit()
    db_session.refresh(silence)
    return silence


def _remote_alert(
    fingerprint="source-1",
    labels=None,
    silenced_by=None,
    inhibited_by=None,
    ends_at=None,
):
    return {
        "fingerprint": fingerprint,
        "labels": SOURCE_LABELS if labels is None else labels,
        "endsAt": ends_at
        or (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
        "status": {
            "state": "suppressed" if silenced_by else "active",
            "silencedBy": silenced_by or [],
            "inhibitedBy": inhibited_by or [],
        },
    }


def _remote_silence(
    silence_id="silence-1",
    ends_at=None,
    labels=None,
    comment="External maintenance",
):
    return {
        "id": silence_id,
        "matchers": _matchers(labels),
        "startsAt": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
        "endsAt": (
            ends_at or datetime.now(timezone.utc) + timedelta(hours=1)
        ).isoformat(),
        "createdBy": "external@example.com",
        "comment": comment,
        "status": {"state": "active"},
    }


def _set_silence_enrichment(
    db_session,
    fingerprint="keep-1",
    silences=None,
    status="suppressed",
    disposable_status=False,
):
    silences = silences if silences is not None else [_remote_silence()]
    payloads = [
        {
            "operationId": "operation",
            "silenceId": silence["id"],
            "status": "active",
            "startsAt": silence["startsAt"],
            "endsAt": silence["endsAt"],
        }
        for silence in silences
    ]
    enrichments = {"alertmanagerSilences": payloads}
    if status is not None:
        enrichments["status"] = status
    if disposable_status:
        enrichments["disposable_status"] = {
            "value": status,
            "timestamp": datetime.now(timezone.utc).timestamp(),
        }
    enrichment = AlertEnrichment(
        tenant_id=TENANT_ID,
        alert_fingerprint=fingerprint,
        enrichments=enrichments,
    )
    db_session.add(enrichment)
    db_session.commit()
    return enrichment


def _get_enrichment(db_session, fingerprint="keep-1"):
    return (
        db_session.query(AlertEnrichment)
        .filter(
            AlertEnrichment.tenant_id == TENANT_ID,
            AlertEnrichment.alert_fingerprint == fingerprint,
        )
        .one_or_none()
    )


def _provider(alerts=None, silences=None):
    provider = MagicMock()
    provider.alertmanager_configured = True
    provider.get_alertmanager_alerts.return_value = alerts or []
    provider.get_alertmanager_silences.return_value = silences or []
    provider.create_alertmanager_silence.return_value = "must-not-be-created"
    return provider


def _run_reconciliation(db_session, monkeypatch, providers):
    import keep.api.bl.alertmanager_silences_bl as silences_bl

    def get_installed_provider(tenant_id, provider_id, provider_type):
        assert tenant_id == TENANT_ID
        assert provider_type == "prometheus"
        return providers[provider_id]

    pusher = MagicMock()
    elastic = MagicMock()
    monkeypatch.setattr(
        ProvidersFactory, "get_installed_provider", get_installed_provider
    )
    monkeypatch.setattr(
        silences_bl, "get_session_sync", lambda: db_session, raising=False
    )
    monkeypatch.setattr(silences_bl, "get_pusher_client", lambda: pusher, raising=False)
    monkeypatch.setattr(silences_bl, "ElasticClient", elastic, raising=False)

    AlertmanagerSilencesBl.run_reconciliation(
        logging.getLogger(__name__), session=db_session
    )
    return pusher, elastic


def test_expiration_precedes_provider_calls_and_survives_outage_without_new_alert(
    db_session, monkeypatch
):
    _add_provider(db_session)
    alert = _add_alert(db_session)
    silence = _add_silence(db_session, ends_at=datetime.utcnow() - timedelta(seconds=1))
    _set_silence_enrichment(db_session)
    alert_count = db_session.query(Alert).count()
    provider = _provider()

    def assert_expired_before_request():
        db_session.refresh(silence)
        assert silence.state == "expired"
        raise requests.Timeout("outage " + "x" * 1000)

    provider.get_alertmanager_alerts.side_effect = assert_expired_before_request
    provider.get_alertmanager_silences.side_effect = requests.Timeout("outage")

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == "expired"
    assert len(silence.last_error) <= AlertmanagerSilencesBl.ERROR_TEXT_LIMIT
    assert _get_enrichment(db_session).enrichments == {
        "status": "firing",
        "alertmanagerSilences": [],
    }
    assert db_session.query(Alert).count() == alert_count
    assert db_session.query(Alert).one().id == alert.id
    provider.get_alertmanager_alerts.assert_called_once_with()
    provider.get_alertmanager_silences.assert_called_once_with()


def test_external_silence_import_uses_source_fingerprint_and_remote_end_time(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session, fingerprint="custom-deduplicated-keep-fingerprint")
    remote_ends_at = datetime.now(timezone.utc) + timedelta(hours=2)
    provider = _provider(
        alerts=[
            _remote_alert(
                silenced_by=["external-1"],
                ends_at=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
            )
        ],
        silences=[_remote_silence("external-1", ends_at=remote_ends_at)],
    )

    pusher, elastic = _run_reconciliation(
        db_session, monkeypatch, {"provider-1": provider}
    )

    silence = db_session.query(AlertmanagerSilence).one()
    assert silence.fingerprint == "custom-deduplicated-keep-fingerprint"
    assert silence.source_fingerprint == "source-1"
    assert silence.silence_id == "external-1"
    assert silence.origin == "alertmanager"
    assert silence.state == "active"
    assert silence.ends_at == remote_ends_at.replace(tzinfo=None)
    enrichment = _get_enrichment(
        db_session, "custom-deduplicated-keep-fingerprint"
    ).enrichments
    assert enrichment["status"] == "suppressed"
    assert enrichment["alertmanagerSilences"][0]["silenceId"] == "external-1"
    provider.create_alertmanager_silence.assert_not_called()
    pusher.trigger.assert_called_once_with(
        f"private-{TENANT_ID}",
        "poll-alerts",
        {"fingerprints": ["custom-deduplicated-keep-fingerprint"]},
    )
    assert (
        elastic.return_value.index_alert.call_args.kwargs["alert"].status
        == "suppressed"
    )


def test_external_import_persists_across_reconciliation_restart(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    first = db_session.query(AlertmanagerSilence).one()
    operation_id = first.operation_id

    with Session(db_session.bind) as restarted_session:
        _run_reconciliation(restarted_session, monkeypatch, {"provider-1": provider})
        rows = restarted_session.query(AlertmanagerSilence).all()
        assert len(rows) == 1
        assert rows[0].operation_id == operation_id
        assert rows[0].state == "active"

    provider.create_alertmanager_silence.assert_not_called()


@pytest.mark.parametrize("remote_change", ["deleted", "expired"])
def test_external_delete_and_expiration_clear_keep(
    db_session, monkeypatch, remote_change
):
    _add_provider(db_session)
    _add_alert(db_session)
    silence = _add_silence(db_session, origin="alertmanager")
    _set_silence_enrichment(db_session)
    if remote_change == "deleted":
        alerts = []
        silences = []
    else:
        alerts = [_remote_alert(silenced_by=["silence-1"])]
        silences = [
            _remote_silence(ends_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        ]
    provider = _provider(alerts=alerts, silences=silences)

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == remote_change
    assert _get_enrichment(db_session).enrichments == {
        "status": "firing",
        "alertmanagerSilences": [],
    }
    provider.delete_alertmanager_silence.assert_not_called()


def test_inhibition_without_silenced_by_does_not_suppress(db_session, monkeypatch):
    _add_provider(db_session)
    _add_alert(db_session)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=[], inhibited_by=["inhibiting-alert"])],
        silences=[_remote_silence("external-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert db_session.query(AlertmanagerSilence).count() == 0
    alert = db_session.query(Alert).one()
    dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]
    assert dto.status == "firing"


def test_source_fingerprint_match_precedes_keep_fingerprint_and_labels(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session, fingerprint="keep-a", source_fingerprint="source-a")
    _add_alert(db_session, fingerprint="source-a", source_fingerprint="other-b")
    _add_alert(
        db_session,
        fingerprint="keep-c",
        source_fingerprint="other-c",
        source_labels={"alertname": "Other"},
    )
    provider = _provider(
        alerts=[
            _remote_alert(
                fingerprint="source-a",
                labels={"alertname": "Other"},
                silenced_by=["external-1"],
            )
        ],
        silences=[_remote_silence("external-1", labels={"alertname": "Other"})],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    silence = db_session.query(AlertmanagerSilence).one()
    assert silence.fingerprint == "keep-a"
    assert _get_enrichment(db_session, "source-a") is None
    assert _get_enrichment(db_session, "keep-c") is None


def test_keep_fingerprint_is_used_when_source_fingerprint_does_not_match(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session, fingerprint="keep-fingerprint", source_fingerprint="old")
    provider = _provider(
        alerts=[
            _remote_alert(
                fingerprint="keep-fingerprint",
                labels={"unrelated": "labels"},
                silenced_by=["external-1"],
            )
        ],
        silences=[_remote_silence("external-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert db_session.query(AlertmanagerSilence).one().fingerprint == "keep-fingerprint"


def test_complete_labels_match_only_one_alert(db_session, monkeypatch):
    _add_provider(db_session)
    _add_alert(db_session, source_fingerprint="old", fingerprint="keep-local")
    provider = _provider(
        alerts=[_remote_alert(fingerprint="unknown", silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    silence = db_session.query(AlertmanagerSilence).one()
    assert silence.fingerprint == "keep-local"
    assert silence.source_fingerprint == "unknown"


def test_ambiguous_complete_label_match_suppresses_no_alerts(db_session, monkeypatch):
    _add_provider(db_session)
    _add_alert(db_session, fingerprint="keep-a", source_fingerprint="source-a")
    _add_alert(db_session, fingerprint="keep-b", source_fingerprint="source-b")
    provider = _provider(
        alerts=[_remote_alert(fingerprint="unknown", silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert db_session.query(AlertmanagerSilence).count() == 0
    assert _get_enrichment(db_session, "keep-a") is None
    assert _get_enrichment(db_session, "keep-b") is None


def test_multiple_silenced_by_keep_suppression_until_last_silence_ends(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    first_end = datetime.now(timezone.utc) + timedelta(minutes=5)
    second_end = datetime.now(timezone.utc) + timedelta(hours=1)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["silence-1", "silence-2"])],
        silences=[
            _remote_silence("silence-1", ends_at=first_end),
            _remote_silence("silence-2", ends_at=second_end),
        ],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert db_session.query(AlertmanagerSilence).count() == 2
    assert _get_enrichment(db_session).enrichments["status"] == "suppressed"

    provider.get_alertmanager_silences.return_value = [
        _remote_silence(
            "silence-1", ends_at=datetime.now(timezone.utc) - timedelta(seconds=1)
        ),
        _remote_silence("silence-2", ends_at=second_end),
    ]
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    states = {
        silence.silence_id: silence.state
        for silence in db_session.query(AlertmanagerSilence).all()
    }
    assert states == {"silence-1": "expired", "silence-2": "active"}
    enrichment = _get_enrichment(db_session).enrichments
    assert enrichment["status"] == "suppressed"
    assert [item["silenceId"] for item in enrichment["alertmanagerSilences"]] == [
        "silence-2"
    ]

    provider.get_alertmanager_alerts.return_value = []
    provider.get_alertmanager_silences.return_value = []
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert _get_enrichment(db_session).enrichments == {
        "status": "firing",
        "alertmanagerSilences": [],
    }


def test_creating_operation_recovers_by_marker_without_duplicate_post(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    silence = _add_silence(db_session, silence_id=None, state="creating")
    silence.comment = f"Maintenance\nkeep-operation-id: {silence.operation_id}"
    db_session.add(silence)
    db_session.commit()
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["created-remotely"])],
        silences=[_remote_silence("created-remotely", comment=silence.comment)],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == "active"
    assert silence.silence_id == "created-remotely"
    assert db_session.query(AlertmanagerSilence).count() == 1
    assert _get_enrichment(db_session).enrichments["status"] == "suppressed"
    provider.create_alertmanager_silence.assert_not_called()


def test_delete_pending_retries_and_stale_snapshot_cannot_reactivate_it(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    silence = _add_silence(db_session, state="delete_pending")
    _set_silence_enrichment(db_session)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["silence-1"])],
        silences=[_remote_silence("silence-1")],
    )
    provider.delete_alertmanager_silence.side_effect = requests.Timeout(
        "delete " + "x" * 1000
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == "delete_pending"
    assert len(silence.last_error) <= AlertmanagerSilencesBl.ERROR_TEXT_LIMIT
    assert _get_enrichment(db_session).enrichments["status"] == "suppressed"

    provider.delete_alertmanager_silence.side_effect = None
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == "deleted"
    assert _get_enrichment(db_session).enrichments == {
        "status": "firing",
        "alertmanagerSilences": [],
    }
    assert provider.delete_alertmanager_silence.call_count == 2
    provider.create_alertmanager_silence.assert_not_called()


@pytest.mark.parametrize("failed_snapshot", ["alerts", "silences"])
def test_partial_snapshot_preserves_confirmed_remote_state_and_bounds_errors(
    db_session, monkeypatch, failed_snapshot
):
    _add_provider(db_session)
    _add_alert(db_session)
    silence = _add_silence(db_session)
    _set_silence_enrichment(db_session)
    provider = _provider(alerts=[], silences=[])
    failing_method = getattr(provider, f"get_alertmanager_{failed_snapshot}")
    failing_method.side_effect = requests.Timeout("snapshot " + "x" * 1000)

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == "active"
    assert silence.silence_id == "silence-1"
    assert len(silence.last_error) <= AlertmanagerSilencesBl.ERROR_TEXT_LIMIT
    assert _get_enrichment(db_session).enrichments["status"] == "suppressed"
    provider.get_alertmanager_alerts.assert_called_once_with()
    provider.get_alertmanager_silences.assert_called_once_with()


def test_provider_failure_is_isolated_from_other_providers(db_session, monkeypatch):
    _add_provider(db_session, "provider-1")
    _add_provider(db_session, "provider-2")
    _add_alert(db_session, provider_id="provider-1", fingerprint="keep-a")
    _add_alert(
        db_session,
        provider_id="provider-2",
        fingerprint="keep-b",
        source_fingerprint="source-b",
    )
    preserved = _add_silence(db_session, provider_id="provider-1", fingerprint="keep-a")
    failed = _provider()
    failed.get_alertmanager_alerts.side_effect = requests.Timeout("provider down")
    failed.get_alertmanager_silences.side_effect = requests.Timeout("provider down")
    healthy = _provider(
        alerts=[_remote_alert(fingerprint="source-b", silenced_by=["healthy-silence"])],
        silences=[_remote_silence("healthy-silence")],
    )

    _run_reconciliation(
        db_session,
        monkeypatch,
        {"provider-1": failed, "provider-2": healthy},
    )

    db_session.refresh(preserved)
    assert preserved.state == "active"
    assert preserved.last_error
    imported = (
        db_session.query(AlertmanagerSilence)
        .filter(AlertmanagerSilence.provider_id == "provider-2")
        .one()
    )
    assert imported.state == "active"
    assert imported.silence_id == "healthy-silence"
    assert _get_enrichment(db_session, "keep-b").enrichments["status"] == "suppressed"
    healthy.get_alertmanager_alerts.assert_called_once_with()
    healthy.get_alertmanager_silences.assert_called_once_with()


def test_reconciliation_does_not_create_alert_events_or_run_workflows(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    alert_count = db_session.query(Alert).count()
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )
    process_event_mock = MagicMock()
    workflow_manager = MagicMock()
    monkeypatch.setattr(
        "keep.api.tasks.process_event_task.process_event", process_event_mock
    )
    monkeypatch.setattr(
        "keep.workflowmanager.workflowmanager.WorkflowManager.get_instance",
        workflow_manager,
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert db_session.query(Alert).count() == alert_count
    process_event_mock.assert_not_called()
    workflow_manager.assert_not_called()


@pytest.mark.asyncio
async def test_redis_watcher_branch_runs_reconciliation(monkeypatch):
    import keep.api.tasks.process_watcher_task as watcher

    reconciliation = MagicMock()
    redis = MagicMock()
    redis.set = AsyncMock(return_value=True)
    redis.delete = AsyncMock()
    redis.eval = AsyncMock(return_value=1)
    monkeypatch.setattr(watcher, "REDIS", True)
    monkeypatch.setattr(watcher.MaintenanceWindowsBl, "recover_strategy", MagicMock())
    monkeypatch.setattr(
        watcher.DismissalExpiryBl, "check_dismissal_expiry", MagicMock()
    )
    monkeypatch.setattr(
        watcher.AlertmanagerSilencesBl,
        "run_reconciliation",
        reconciliation,
        raising=False,
    )

    await watcher.async_process_watcher({"redis": redis, "pool": None})

    reconciliation.assert_called_once_with(watcher.logger)


@pytest.mark.asyncio
async def test_file_lock_watcher_branch_runs_reconciliation(monkeypatch):
    import keep.api.tasks.process_watcher_task as watcher

    reconciliation = MagicMock()
    monkeypatch.setattr(watcher, "REDIS", False)
    monkeypatch.setattr(watcher, "FileLock", MagicMock())
    monkeypatch.setattr(watcher.MaintenanceWindowsBl, "recover_strategy", MagicMock())
    monkeypatch.setattr(
        watcher.DismissalExpiryBl, "check_dismissal_expiry", MagicMock()
    )
    monkeypatch.setattr(
        watcher.AlertmanagerSilencesBl,
        "run_reconciliation",
        reconciliation,
        raising=False,
    )
    monkeypatch.setattr(
        watcher.asyncio, "sleep", AsyncMock(side_effect=RuntimeError("stop watcher"))
    )

    with pytest.raises(RuntimeError, match="stop watcher"):
        await watcher.async_process_watcher({})

    reconciliation.assert_called_once_with(watcher.logger)


def _process_incoming_alert(fingerprint, status):
    return process_event(
        ctx={},
        tenant_id=TENANT_ID,
        provider_type="keep",
        provider_id="test",
        fingerprint=fingerprint,
        api_key_name="test",
        trace_id="test",
        event={
            "id": fingerprint,
            "name": fingerprint,
            "status": status,
            "severity": "critical",
            "lastReceived": datetime.now(timezone.utc).isoformat(),
            "source": ["keep"],
            "sourceLabels": SOURCE_LABELS,
            "sourceFingerprint": "source-1",
            "fingerprint": fingerprint,
        },
        notify_client=True,
    )


def test_repeated_firing_does_not_dispose_silence_suppression(
    db_session, create_alert, monkeypatch
):
    fingerprint = "keep-1"
    monkeypatch.setattr(
        "keep.api.tasks.process_event_task.get_pusher_client", lambda: MagicMock()
    )
    create_alert(
        fingerprint,
        AlertStatus.FIRING,
        datetime.utcnow(),
        {"source": ["keep"], "sourceLabels": SOURCE_LABELS},
    )
    _add_silence(db_session)
    _set_silence_enrichment(db_session, disposable_status=True)

    processed = _process_incoming_alert(fingerprint, "firing")

    assert processed[0].status == "suppressed"
    latest = (
        db_session.query(Alert)
        .filter(Alert.fingerprint == fingerprint)
        .order_by(Alert.timestamp.desc())
        .first()
    )
    dto = convert_db_alerts_to_dto_alerts([latest], session=db_session)[0]
    assert dto.status == "suppressed"
    assert dto.alertmanagerSilences[0]["silenceId"] == "silence-1"


def test_incoming_resolved_stays_resolved_in_process_and_dto_paths(
    db_session, create_alert, monkeypatch
):
    fingerprint = "keep-1"
    monkeypatch.setattr(
        "keep.api.tasks.process_event_task.get_pusher_client", lambda: MagicMock()
    )
    create_alert(
        fingerprint,
        AlertStatus.FIRING,
        datetime.utcnow(),
        {"source": ["keep"], "sourceLabels": SOURCE_LABELS},
    )
    _add_silence(db_session)
    _set_silence_enrichment(db_session)

    processed = _process_incoming_alert(fingerprint, "resolved")

    assert processed[0].status == "resolved"
    latest = (
        db_session.query(Alert)
        .filter(Alert.fingerprint == fingerprint)
        .order_by(Alert.timestamp.desc())
        .first()
    )
    assert latest.event["status"] == "resolved"
    dto = convert_db_alerts_to_dto_alerts([latest], session=db_session)[0]
    assert dto.status == "resolved"


@pytest.mark.parametrize("silence_kind", ["expired", "nonmatching"])
def test_expired_or_nonmatching_silence_cannot_override_source_status(
    db_session, silence_kind
):
    _add_alert(db_session)
    if silence_kind == "expired":
        silences = [
            _remote_silence(ends_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        ]
    else:
        silences = []
    _set_silence_enrichment(db_session, silences=silences, status=None)
    alert = db_session.query(Alert).one()

    dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]

    assert dto.status == "firing"


def _silences_for_status_guard(silence_kind):
    if silence_kind == "empty":
        return []
    ends_at = datetime.now(timezone.utc) + (
        timedelta(hours=1) if silence_kind == "active" else timedelta(seconds=-1)
    )
    return [_remote_silence(ends_at=ends_at)]


def _expected_manual_status(enriched_status, silence_kind):
    if enriched_status == "resolved" or silence_kind != "active":
        return enriched_status
    return "suppressed"


@pytest.mark.parametrize("enriched_status", ["resolved", "acknowledged"])
@pytest.mark.parametrize("silence_kind", ["empty", "expired", "active"])
def test_dto_preserves_manual_status_without_suppressing_silence(
    db_session, enriched_status, silence_kind
):
    _add_alert(db_session)
    _set_silence_enrichment(
        db_session,
        silences=_silences_for_status_guard(silence_kind),
        status=enriched_status,
    )
    alert = db_session.query(Alert).one()

    dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]

    assert dto.status == _expected_manual_status(enriched_status, silence_kind)


@pytest.mark.parametrize("enriched_status", ["resolved", "acknowledged"])
@pytest.mark.parametrize("silence_kind", ["empty", "expired", "active"])
def test_process_preserves_manual_status_without_suppressing_silence(
    db_session, create_alert, monkeypatch, enriched_status, silence_kind
):
    fingerprint = "keep-1"
    monkeypatch.setattr(
        "keep.api.tasks.process_event_task.get_pusher_client", lambda: MagicMock()
    )
    create_alert(
        fingerprint,
        AlertStatus.FIRING,
        datetime.utcnow(),
        {"source": ["keep"], "sourceLabels": SOURCE_LABELS},
    )
    _set_silence_enrichment(
        db_session,
        silences=_silences_for_status_guard(silence_kind),
        status=enriched_status,
    )

    processed = _process_incoming_alert(fingerprint, "firing")

    assert processed[0].status == _expected_manual_status(enriched_status, silence_kind)


def _assert_persisted_alert_status(db_session, expected_status, fingerprint="keep-1"):
    enrichment = _get_enrichment(db_session, fingerprint).enrichments
    assert enrichment["status"] == expected_status
    alert = (
        db_session.query(Alert)
        .filter(Alert.fingerprint == fingerprint)
        .order_by(Alert.timestamp.desc())
        .first()
    )
    dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]
    assert dto.status == expected_status


@pytest.mark.parametrize("independent_status", ["resolved", "acknowledged", "firing"])
def test_import_active_repeated_and_expired_lifecycle_preserves_independent_status(
    db_session, monkeypatch, independent_status
):
    _add_provider(db_session)
    _add_alert(db_session)
    _set_silence_enrichment(db_session, silences=[], status=independent_status)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    active_status = (
        independent_status if independent_status == "resolved" else "suppressed"
    )
    _assert_persisted_alert_status(db_session, active_status)

    provider.get_alertmanager_silences.return_value = [
        _remote_silence(
            "external-1",
            ends_at=datetime.now(timezone.utc) + timedelta(hours=2),
        )
    ]
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    _assert_persisted_alert_status(db_session, active_status)

    provider.get_alertmanager_silences.return_value = [
        _remote_silence(
            "external-1",
            ends_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
    ]
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    _assert_persisted_alert_status(db_session, independent_status)


def test_resolved_source_event_during_active_silence_never_restores_older_firing(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )
    monkeypatch.setattr(
        "keep.api.tasks.process_event_task.get_pusher_client", lambda: MagicMock()
    )
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    _assert_persisted_alert_status(db_session, "suppressed")

    processed = process_event(
        ctx={},
        tenant_id=TENANT_ID,
        provider_type=None,
        provider_id="provider-1",
        fingerprint="keep-1",
        api_key_name="test",
        trace_id="test",
        event={
            "id": "keep-1",
            "name": "keep-1",
            "status": "resolved",
            "severity": "critical",
            "lastReceived": datetime.now(timezone.utc).isoformat(),
            "source": ["prometheus"],
            "sourceLabels": SOURCE_LABELS,
            "sourceFingerprint": "source-1",
            "fingerprint": "keep-1",
        },
        notify_client=True,
    )
    assert processed[0].status == "resolved"

    provider.get_alertmanager_silences.return_value = [
        _remote_silence(
            "external-1",
            ends_at=datetime.now(timezone.utc) + timedelta(hours=2),
        )
    ]
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    _assert_persisted_alert_status(db_session, "resolved")

    provider.get_alertmanager_silences.return_value = [
        _remote_silence(
            "external-1",
            ends_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
    ]
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    _assert_persisted_alert_status(db_session, "resolved")


def test_recovered_creating_delete_error_survives_stale_import(db_session, monkeypatch):
    _add_provider(db_session)
    _add_alert(db_session)
    silence = _add_silence(db_session, silence_id=None, state="creating")
    silence.delete_requested = True
    silence.comment = f"Maintenance\nkeep-operation-id: {silence.operation_id}"
    db_session.add(silence)
    db_session.commit()
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["created-remotely"])],
        silences=[_remote_silence("created-remotely", comment=silence.comment)],
    )
    provider.delete_alertmanager_silence.side_effect = requests.Timeout(
        "delete failed " + "x" * 1000
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == "creating"
    assert silence.delete_requested is True
    assert silence.last_error.startswith("delete failed")
    assert len(silence.last_error) <= AlertmanagerSilencesBl.ERROR_TEXT_LIMIT
    _assert_persisted_alert_status(db_session, "firing")


@pytest.mark.parametrize("silence_kind", ["empty", "expired"])
def test_owned_stale_suppressed_restores_previous_status_in_process_and_dto(
    db_session, create_alert, monkeypatch, silence_kind
):
    fingerprint = "keep-1"
    monkeypatch.setattr(
        "keep.api.tasks.process_event_task.get_pusher_client", lambda: MagicMock()
    )
    create_alert(
        fingerprint,
        AlertStatus.FIRING,
        datetime.utcnow(),
        {"source": ["keep"], "sourceLabels": SOURCE_LABELS},
    )
    enrichment = _set_silence_enrichment(
        db_session,
        silences=_silences_for_status_guard(silence_kind),
        status="suppressed",
    )
    enrichment.enrichments = {
        **enrichment.enrichments,
        "alertmanagerPreviousStatus": "acknowledged",
    }
    db_session.add(enrichment)
    db_session.commit()
    alert = db_session.query(Alert).one()

    dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]
    processed = _process_incoming_alert(fingerprint, "firing")

    assert dto.status == "acknowledged"
    assert processed[0].status == "acknowledged"


def test_independent_suppressed_without_alertmanager_ownership_is_preserved(db_session):
    _add_alert(db_session)
    _set_silence_enrichment(db_session, silences=[], status="suppressed")
    alert = db_session.query(Alert).one()

    dto = convert_db_alerts_to_dto_alerts([alert], session=db_session)[0]

    assert dto.status == "suppressed"


def test_expiration_and_reactivation_in_one_run_rebuild_final_status_once(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    silence = _add_silence(db_session, ends_at=datetime.utcnow() - timedelta(seconds=1))
    enrichment = _set_silence_enrichment(db_session, status="suppressed")
    enrichment.enrichments = {
        **enrichment.enrichments,
        "alertmanagerPreviousStatus": "firing",
    }
    db_session.add(enrichment)
    db_session.commit()
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["silence-1"])],
        silences=[_remote_silence("silence-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(silence)
    assert silence.state == "active"
    _assert_persisted_alert_status(db_session, "suppressed")


def test_concurrent_remote_identity_conflict_reloads_existing_row(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )
    original_flush = db_session.flush
    conflict_inserted = False

    def insert_competing_row():
        nonlocal conflict_inserted
        if not conflict_inserted:
            conflict_inserted = True
            with Session(db_session.bind) as competing_session:
                _add_silence(
                    competing_session,
                    silence_id="external-1",
                    origin="alertmanager",
                )
        original_flush()

    monkeypatch.setattr(db_session, "flush", insert_competing_row)

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    rows = db_session.query(AlertmanagerSilence).all()
    assert len(rows) == 1
    assert rows[0].silence_id == "external-1"
    assert rows[0].state == "active"
    _assert_persisted_alert_status(db_session, "suppressed")


def test_reconciliation_uses_latest_alerts_and_cached_silence_rows(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    for index in range(75):
        db_session.add(
            Alert(
                tenant_id=TENANT_ID,
                provider_type="prometheus",
                provider_id="provider-1",
                fingerprint="keep-1",
                alert_hash=None,
                timestamp=datetime.utcnow() - timedelta(hours=index + 1),
                event={
                    "status": "firing",
                    "sourceFingerprint": f"historical-{index}",
                    "sourceLabels": {"history": str(index)},
                },
            )
        )
    db_session.commit()
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )
    latest_sizes = []
    original_latest = AlertmanagerSilencesBl._latest_provider_alerts

    def track_latest(self, provider_id):
        result = original_latest(self, provider_id)
        latest_sizes.append(len(result))
        return result

    monkeypatch.setattr(AlertmanagerSilencesBl, "_latest_provider_alerts", track_latest)
    silence_selects = 0
    alert_selects = []

    def count_queries(conn, cursor, statement, parameters, context, executemany):
        nonlocal silence_selects
        normalized = " ".join(statement.lower().split())
        if (
            "from alertmanagersilence" in normalized
            and "alertmanagersilence.provider_id =" in normalized
        ):
            silence_selects += 1
        if "from alert " in normalized:
            alert_selects.append(normalized)

    event.listen(db_session.bind, "before_cursor_execute", count_queries)
    try:
        _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    finally:
        event.remove(db_session.bind, "before_cursor_execute", count_queries)

    assert latest_sizes == [1]
    assert silence_selects == 3
    assert any("join lastalert" in query for query in alert_selects)


def test_reconciliation_does_not_load_alerts_without_silenced_by(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    provider = _provider(alerts=[_remote_alert(silenced_by=[])])
    alert_selects = 0

    def count_alerts(conn, cursor, statement, parameters, context, executemany):
        nonlocal alert_selects
        normalized = " ".join(statement.lower().split())
        if "from alert " in normalized:
            alert_selects += 1

    event.listen(db_session.bind, "before_cursor_execute", count_alerts)
    try:
        _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    finally:
        event.remove(db_session.bind, "before_cursor_execute", count_alerts)

    assert alert_selects == 0


def test_provider_batches_resume_from_next_pending_provider(db_session, monkeypatch):
    _add_provider(db_session, "provider-1")
    _add_provider(db_session, "provider-2")
    _add_alert(db_session, provider_id="provider-1", fingerprint="keep-a")
    _add_alert(
        db_session,
        provider_id="provider-2",
        fingerprint="keep-b",
        source_fingerprint="source-b",
    )
    first = _provider(
        alerts=[_remote_alert(silenced_by=["silence-a"])],
        silences=[_remote_silence("silence-a")],
    )
    second = _provider(
        alerts=[_remote_alert(fingerprint="source-b", silenced_by=["silence-b"])],
        silences=[_remote_silence("silence-b")],
    )
    providers = {"provider-1": first, "provider-2": second}
    monkeypatch.setattr(
        AlertmanagerSilencesBl, "RECONCILIATION_PROVIDER_BATCH_SIZE", 1, raising=False
    )
    monkeypatch.setattr(AlertmanagerSilencesBl, "_provider_cursor", 0, raising=False)

    _run_reconciliation(db_session, monkeypatch, providers)
    assert {row.provider_id for row in db_session.query(AlertmanagerSilence).all()} == {
        "provider-1"
    }

    _run_reconciliation(db_session, monkeypatch, providers)
    assert {row.provider_id for row in db_session.query(AlertmanagerSilence).all()} == {
        "provider-1",
        "provider-2",
    }


def test_reconciliation_batches_poll_alerts_per_tenant(db_session, monkeypatch):
    _add_provider(db_session)
    _add_alert(db_session, fingerprint="keep-a", source_fingerprint="source-a")
    _add_alert(db_session, fingerprint="keep-b", source_fingerprint="source-b")
    provider = _provider(
        alerts=[
            _remote_alert(fingerprint="source-a", silenced_by=["silence-a"]),
            _remote_alert(fingerprint="source-b", silenced_by=["silence-b"]),
        ],
        silences=[
            _remote_silence("silence-a"),
            _remote_silence("silence-b"),
        ],
    )

    pusher, _ = _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    pusher.trigger.assert_called_once_with(
        f"private-{TENANT_ID}",
        "poll-alerts",
        {"fingerprints": ["keep-a", "keep-b"]},
    )


class _LeaseRedis:
    def __init__(self, renew=True):
        self.value = None
        self.expires_at = None
        self.renew = renew
        self.owners = []

    def _current_value(self):
        if self.expires_at is not None and time.monotonic() >= self.expires_at:
            self.value = None
            self.expires_at = None
        return self.value

    async def set(self, key, value, ex, nx):
        if nx and self._current_value() is not None:
            return None
        self.value = value
        self.expires_at = time.monotonic() + ex
        self.owners.append(value)
        return True

    async def delete(self, key):
        self.value = None
        self.expires_at = None

    async def eval(self, script, key_count, key, owner, ttl):
        if self._current_value() != owner:
            return 0
        if "del" in script.lower():
            await self.delete(key)
            return 1
        if self.renew:
            self.expires_at = time.monotonic() + ttl
            return 1
        return 0


async def _wait_for_thread_event(event):
    for _ in range(200):
        if event.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Watcher work did not start")


@pytest.mark.asyncio
async def test_redis_lease_expiry_cannot_delete_new_owner_lock(monkeypatch):
    import keep.api.tasks.process_watcher_task as watcher

    redis = _LeaseRedis(renew=False)
    finish_first = threading.Event()
    first_started = threading.Event()
    calls = 0

    def reconcile(logger):
        nonlocal calls
        calls += 1
        if calls == 1:
            first_started.set()
            assert finish_first.wait(timeout=10)

    monkeypatch.setattr(watcher, "REDIS", True)
    monkeypatch.setattr(watcher, "WATCHER_LOCK_TTL", 1, raising=False)
    monkeypatch.setattr(watcher, "WATCHER_RENEW_INTERVAL", 0.1, raising=False)
    monkeypatch.setattr(watcher.MaintenanceWindowsBl, "recover_strategy", MagicMock())
    monkeypatch.setattr(
        watcher.DismissalExpiryBl, "check_dismissal_expiry", MagicMock()
    )
    monkeypatch.setattr(watcher.AlertmanagerSilencesBl, "run_reconciliation", reconcile)

    first = asyncio.create_task(
        watcher.async_process_watcher({"redis": redis, "pool": None})
    )
    await _wait_for_thread_event(first_started)
    await asyncio.sleep(1.1)
    await watcher.async_process_watcher({"redis": redis, "pool": None})
    assert len(redis.owners) == 2
    await redis.set("lock:watcher:process", "new-owner", ex=10, nx=True)
    finish_first.set()
    await first

    assert redis._current_value() == "new-owner"


@pytest.mark.asyncio
async def test_redis_lease_renews_during_blocked_reconciliation(monkeypatch):
    import keep.api.tasks.process_watcher_task as watcher

    redis = _LeaseRedis(renew=True)
    finish = threading.Event()
    started = threading.Event()

    def reconcile(logger):
        started.set()
        assert finish.wait(timeout=10)

    monkeypatch.setattr(watcher, "REDIS", True)
    monkeypatch.setattr(watcher, "WATCHER_LOCK_TTL", 1, raising=False)
    monkeypatch.setattr(watcher, "WATCHER_RENEW_INTERVAL", 0.1, raising=False)
    monkeypatch.setattr(watcher.MaintenanceWindowsBl, "recover_strategy", MagicMock())
    monkeypatch.setattr(
        watcher.DismissalExpiryBl, "check_dismissal_expiry", MagicMock()
    )
    monkeypatch.setattr(watcher.AlertmanagerSilencesBl, "run_reconciliation", reconcile)

    task = asyncio.create_task(
        watcher.async_process_watcher({"redis": redis, "pool": None})
    )
    await _wait_for_thread_event(started)
    await asyncio.sleep(1.2)

    assert redis._current_value() == redis.owners[0]
    finish.set()
    await task
    assert redis._current_value() is None


@pytest.mark.parametrize("delete_intent", [False, True])
def test_import_before_create_response_merges_remote_identity(
    db_session, monkeypatch, delete_intent
):
    _add_provider(db_session)
    _add_alert(db_session)
    original = _add_silence(db_session, silence_id=None, state="creating")
    original.delete_requested = delete_intent
    original.comment = f"Maintenance\nkeep-operation-id: {original.operation_id}"
    db_session.add(original)
    db_session.commit()
    remote = _remote_silence("external-1", comment=original.comment)
    remote_map = AlertmanagerSilencesBl._remote_silence_snapshot([remote])
    bl = AlertmanagerSilencesBl(TENANT_ID, db_session)

    bl._import_remote_alert_silences(
        "provider-1",
        [_remote_alert(silenced_by=["external-1"])],
        remote_map,
        set(),
    )
    assert db_session.query(AlertmanagerSilence).count() == 2

    bl._persist_created_remote_id(original, "external-1")
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1", comment=original.comment)],
    )
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(original)
    managed = (
        db_session.query(AlertmanagerSilence)
        .filter(AlertmanagerSilence.silence_id == "external-1")
        .one()
    )
    assert original.state == "deleted"
    assert managed.operation_id != original.operation_id
    assert managed.state == ("deleted" if delete_intent else "active")
    assert managed.delete_requested is delete_intent
    assert (
        db_session.query(AlertmanagerSilence).filter_by(state="creating").count() == 0
    )
    _assert_persisted_alert_status(
        db_session, "firing" if delete_intent else "suppressed"
    )
    provider.create_alertmanager_silence.assert_not_called()


def test_creating_recovery_merges_existing_remote_identity(db_session):
    _add_provider(db_session)
    _add_alert(db_session)
    original = _add_silence(db_session, silence_id=None, state="creating")
    original.comment = f"Maintenance\nkeep-operation-id: {original.operation_id}"
    db_session.add(original)
    db_session.commit()
    remote = _remote_silence("external-1", comment=original.comment)
    remote_map = AlertmanagerSilencesBl._remote_silence_snapshot([remote])
    bl = AlertmanagerSilencesBl(TENANT_ID, db_session)
    bl._import_remote_alert_silences(
        "provider-1",
        [_remote_alert(silenced_by=["external-1"])],
        remote_map,
        set(),
    )

    bl._recover_creating_operations("provider-1", remote_map)

    db_session.refresh(original)
    assert original.state == "deleted"
    assert (
        db_session.query(AlertmanagerSilence)
        .filter(AlertmanagerSilence.silence_id == "external-1")
        .count()
        == 1
    )
    assert (
        db_session.query(AlertmanagerSilence).filter_by(state="creating").count() == 0
    )


def test_enrichment_write_race_uses_database_lock_and_preserves_independent_status(
    tmp_path, monkeypatch
):
    engine = create_engine(
        f"sqlite:///{tmp_path}/enrichment-race.db",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr("keep.api.core.db.engine", engine)
    monkeypatch.setattr("keep.api.core.db_utils.create_db_engine", lambda: engine)
    with Session(engine) as session:
        session.add(
            Tenant(
                id=TENANT_ID,
                name="test-tenant",
                created_by="tests@keephq.dev",
            )
        )
        session.commit()
        _add_provider(session)
        _add_alert(session)
        _add_silence(session)
        session.add(
            AlertEnrichment(
                tenant_id=TENANT_ID,
                alert_fingerprint="keep-1",
                enrichments={"status": "acknowledged", "alertmanagerSilences": []},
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
        result = original_known(
            self, fingerprint, provider_id, states, for_update=for_update
        )
        if threading.current_thread().name == "create-thread":
            create_read.set()
            assert allow_create_write.wait(timeout=10)
        return result

    monkeypatch.setattr(
        AlertmanagerSilencesBl, "_known_silences", pause_after_create_read
    )

    with Session(engine) as create_session, Session(engine) as delete_session:
        create_alert_row = create_session.get(Alert, _add_alert_id(create_session))
        delete_alert_row = delete_session.get(Alert, create_alert_row.id)
        create_bl = AlertmanagerSilencesBl(TENANT_ID, create_session)
        delete_bl = AlertmanagerSilencesBl(TENANT_ID, delete_session)
        delete_silence = delete_session.query(AlertmanagerSilence).one()

        def create_rebuild():
            threading.current_thread().name = "create-thread"
            create_bl._rebuild_enrichment(
                create_alert_row, "system", ActionType.ALERTMANAGER_SILENCE
            )

        def delete_rebuild():
            threading.current_thread().name = "delete-thread"
            delete_started.set()
            delete_silence.state = "deleted"
            delete_silence.updated_at = datetime.utcnow()
            delete_session.add(delete_silence)
            delete_session.commit()
            delete_bl._rebuild_enrichment(
                delete_alert_row, "system", ActionType.ALERTMANAGER_UNSILENCE
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            create_future = executor.submit(create_rebuild)
            if not create_read.wait(timeout=2):
                create_future.result(timeout=1)
                raise AssertionError("Create did not reach the state-read barrier")
            delete_future = executor.submit(delete_rebuild)
            assert delete_started.wait(timeout=10)
            time.sleep(0.1)
            allow_create_write.set()
            create_future.result(timeout=10)
            delete_future.result(timeout=10)

    with Session(engine) as session:
        enrichment = session.query(AlertEnrichment).one()
        silence = session.query(AlertmanagerSilence).one()
        assert silence.state == "deleted"
        assert silence.local_sync_pending is False
        assert enrichment.enrichments["status"] == "acknowledged"
    engine.dispose()


def _add_alert_id(session):
    return session.query(Alert).one().id


def test_provider_cache_excludes_terminal_history(db_session, monkeypatch):
    _add_provider(db_session)
    _add_alert(db_session)
    for index in range(20):
        _add_silence(
            db_session,
            silence_id=f"deleted-{index}",
            state="deleted",
        )
    _add_silence(db_session, silence_id=None, state="active")
    provider = _provider()
    cache_sizes = []
    original = AlertmanagerSilencesBl._provider_silences

    def track_cache(self, provider_id):
        rows = original(self, provider_id)
        cache_sizes.append(len(rows))
        return rows

    monkeypatch.setattr(AlertmanagerSilencesBl, "_provider_silences", track_cache)

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert set(cache_sizes) == {1}


def test_pending_delete_budget_defers_and_rotates_work(db_session, monkeypatch):
    _add_provider(db_session)
    _add_alert(db_session)
    silences = [
        _add_silence(
            db_session,
            silence_id=f"pending-{index}",
            state="delete_pending",
        )
        for index in range(5)
    ]
    provider = _provider(
        silences=[_remote_silence(f"pending-{index}") for index in range(5)]
    )
    monkeypatch.setattr(
        AlertmanagerSilencesBl, "RECONCILIATION_OPERATION_BATCH_SIZE", 2, raising=False
    )
    monkeypatch.setattr(AlertmanagerSilencesBl, "_operation_cursors", {}, raising=False)

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    assert sum(row.state == "deleted" for row in silences) == 2
    assert sum(row.state == "delete_pending" for row in silences) == 3

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    assert all(row.state == "deleted" for row in silences)
    assert provider.delete_alertmanager_silence.call_count == 5


def test_notification_budget_keeps_deferred_local_work_pending(db_session, monkeypatch):
    _add_provider(db_session)
    silences = []
    for index in range(3):
        fingerprint = f"keep-{index}"
        _add_alert(
            db_session, fingerprint=fingerprint, source_fingerprint=f"source-{index}"
        )
        silence = _add_silence(
            db_session,
            fingerprint=fingerprint,
            source_fingerprint=f"source-{index}",
            silence_id=None,
            state="active",
        )
        silence.local_sync_pending = True
        db_session.add(silence)
        silences.append(silence)
    db_session.commit()
    provider = _provider()
    monkeypatch.setattr(
        AlertmanagerSilencesBl,
        "RECONCILIATION_NOTIFICATION_BATCH_SIZE",
        2,
        raising=False,
    )
    monkeypatch.setattr(
        AlertmanagerSilencesBl, "_notification_cursors", {}, raising=False
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert sum(not row.local_sync_pending for row in silences) == 2
    assert sum(row.local_sync_pending for row in silences) == 1

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})
    assert all(not row.local_sync_pending for row in silences)
    for silence in silences:
        _assert_persisted_alert_status(db_session, "suppressed", silence.fingerprint)


def test_successful_import_survives_later_conflict_and_cache_matches_db(
    tmp_path, monkeypatch
):
    engine = create_engine(
        f"sqlite:///{tmp_path}/import-conflict.db",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr("keep.api.core.db.engine", engine)
    monkeypatch.setattr("keep.api.core.db_utils.create_db_engine", lambda: engine)
    with Session(engine) as setup_session:
        setup_session.add(
            Tenant(
                id=TENANT_ID,
                name="test-tenant",
                created_by="tests@keephq.dev",
            )
        )
        setup_session.commit()
        _add_provider(setup_session)
        _add_alert(setup_session, fingerprint="keep-a", source_fingerprint="source-a")
        _add_alert(setup_session, fingerprint="keep-b", source_fingerprint="source-b")
    db_session = Session(engine)
    provider = _provider(
        alerts=[
            _remote_alert(fingerprint="source-a", silenced_by=["silence-a"]),
            _remote_alert(fingerprint="source-b", silenced_by=["silence-b"]),
        ],
        silences=[
            _remote_silence("silence-a"),
            _remote_silence("silence-b"),
        ],
    )
    original_flush = db_session.flush
    flush_count = 0
    caches = []
    original_import = AlertmanagerSilencesBl._import_remote_alert_silences

    def conflict_on_second_flush():
        nonlocal flush_count
        flush_count += 1
        if any(
            getattr(row, "silence_id", None) == "silence-b" for row in db_session.new
        ):
            with Session(db_session.bind) as competing_session:
                _add_silence(
                    competing_session,
                    fingerprint="keep-b",
                    source_fingerprint="source-b",
                    silence_id="silence-b",
                    origin="alertmanager",
                )
        original_flush()

    def capture_cache(self, *args):
        affected = original_import(self, *args)
        caches.append(
            {
                row.silence_id
                for rows in self._silence_cache.values()
                for row in rows
                if row.silence_id
            }
        )
        return affected

    monkeypatch.setattr(db_session, "flush", conflict_on_second_flush)
    monkeypatch.setattr(
        AlertmanagerSilencesBl, "_import_remote_alert_silences", capture_cache
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    persisted = {
        row.silence_id
        for row in db_session.query(AlertmanagerSilence).all()
        if row.silence_id
    }
    assert persisted == {"silence-a", "silence-b"}
    assert caches[-1] == persisted
    db_session.close()
    engine.dispose()


def test_recovery_conflict_replaces_cache_and_rebuilds_managed_row(
    tmp_path, monkeypatch
):
    engine = create_engine(
        f"sqlite:///{tmp_path}/recovery-cache.db",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr("keep.api.core.db.engine", engine)
    monkeypatch.setattr("keep.api.core.db_utils.create_db_engine", lambda: engine)
    with Session(engine) as setup_session:
        setup_session.add(
            Tenant(id=TENANT_ID, name="test-tenant", created_by="tests@keephq.dev")
        )
        setup_session.commit()
        _add_provider(setup_session)
        _add_alert(setup_session)
        original = _add_silence(setup_session, silence_id=None, state="creating")
        original.comment = f"Maintenance\nkeep-operation-id: {original.operation_id}"
        setup_session.add(original)
        setup_session.commit()
        operation_id = original.operation_id

    db_session = Session(engine)
    original = db_session.get(AlertmanagerSilence, operation_id)
    remote = _remote_silence("external-1", comment=original.comment)
    remote_map = AlertmanagerSilencesBl._remote_silence_snapshot([remote])
    bl = AlertmanagerSilencesBl(TENANT_ID, db_session)
    original_commit = db_session.commit
    conflict_inserted = False

    def inject_commit_conflict():
        nonlocal conflict_inserted
        if not conflict_inserted and original.silence_id == "external-1":
            conflict_inserted = True
            with Session(engine) as competing_session:
                _add_silence(
                    competing_session,
                    silence_id="external-1",
                    origin="alertmanager",
                )
        original_commit()

    monkeypatch.setattr(db_session, "commit", inject_commit_conflict)

    bl._recover_creating_operations("provider-1", remote_map)
    cached_ids = {
        row.silence_id for row in bl._provider_silences("provider-1") if row.silence_id
    }
    assert cached_ids == {"external-1"}
    bl._sync_reconciled_alert("keep-1")

    managed = bl._query_remote_identity("keep-1", "provider-1", "external-1")
    assert managed.local_sync_pending is False
    _assert_persisted_alert_status(db_session, "suppressed")
    db_session.close()
    engine.dispose()


def test_deleted_managed_delete_intent_enters_remote_delete_retry(
    db_session, monkeypatch
):
    _add_provider(db_session)
    _add_alert(db_session)
    original = _add_silence(db_session, silence_id=None, state="creating")
    original.delete_requested = True
    managed = _add_silence(
        db_session,
        silence_id="external-1",
        state="deleted",
        origin="alertmanager",
    )
    db_session.add_all([original, managed])
    db_session.commit()
    bl = AlertmanagerSilencesBl(TENANT_ID, db_session)

    bl._merge_remote_identity_conflict(original, managed)
    provider = _provider(
        alerts=[_remote_alert(silenced_by=["external-1"])],
        silences=[_remote_silence("external-1")],
    )

    _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    db_session.refresh(managed)
    assert managed.state == "deleted"
    provider.delete_alertmanager_silence.assert_called_once_with("external-1")


def test_global_expiration_budget_rotates_and_persists_deferred_work(
    db_session, monkeypatch
):
    _add_provider(db_session)
    silences = []
    for index in range(3):
        fingerprint = f"keep-{index}"
        _add_alert(
            db_session, fingerprint=fingerprint, source_fingerprint=f"source-{index}"
        )
        silences.append(
            _add_silence(
                db_session,
                fingerprint=fingerprint,
                source_fingerprint=f"source-{index}",
                silence_id=f"expired-{index}",
                ends_at=datetime.utcnow() - timedelta(seconds=1),
            )
        )
    provider = _provider()
    provider.get_alertmanager_silences.side_effect = requests.Timeout("outage")
    monkeypatch.setattr(
        AlertmanagerSilencesBl,
        "RECONCILIATION_NOTIFICATION_BATCH_SIZE",
        2,
        raising=False,
    )
    monkeypatch.setattr(
        AlertmanagerSilencesBl, "_notification_cursors", {}, raising=False
    )

    pusher, _ = _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert sum(row.state == "expired" for row in silences) == 2
    assert sum(row.state == "active" for row in silences) == 1, [
        (row.state, row.local_sync_pending) for row in silences
    ]
    assert any(row.local_sync_pending for row in silences), [
        (row.state, row.local_sync_pending) for row in silences
    ]
    assert len(pusher.trigger.call_args.args[2]["fingerprints"]) <= 2

    for _ in range(2):
        _run_reconciliation(db_session, monkeypatch, {"provider-1": provider})

    assert all(row.state == "expired" for row in silences)
    assert all(not row.local_sync_pending for row in silences)
    for silence in silences:
        _assert_persisted_alert_status(db_session, "firing", silence.fingerprint)
