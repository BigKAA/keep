"""
Route tests for alert endpoints whose path parameter has a suffix: the
audit trail, the history and the assign routes.

Regression for the audit finding: these routes declared a plain
"{fingerprint}" parameter, which only captures a single path segment, so
a fingerprint containing "/" produced a URL that no route matched (404).
The routes now declare "{fingerprint:path}", like the comment routes
already did; the tests quote the fingerprint the way the UI's
encodeURIComponent does (quote(fp, safe="")).

Covers:
- fingerprint "ns/app/svc" (slashes) and "weird?a=b#c" ("?" and "#");
- the audit groups filter and the limit on such a fingerprint;
- 404 for an unknown fingerprint that merely extends the path.

GET /alerts/{fingerprint} (no suffix) is intentionally out of scope here:
a "{fingerprint:path}" variant of it would swallow the suffix routes
declared after it (e.g. /alerts/ns/app/svc/audit would match
{fingerprint:path} = "ns/app/svc/audit" and 404 inside the handler).
"""

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest

from keep.api.bl.alertmanager_silences_bl import AlertmanagerSilencesBl
from keep.api.core.db import get_enrichment
from keep.api.core.dependencies import SINGLE_TENANT_UUID
from keep.api.models.action_type import ActionType
from keep.api.models.alert import AlertStatus
from tests.fixtures.client import client, test_app  # noqa: F401

AUTH = {"x-api-key": "some-key"}  # unknown key in NO_AUTH -> single tenant admin

TRIGGERED = ActionType.TIGGERED.value  # "alert was triggered"
MANUAL_RESOLVE = ActionType.MANUAL_RESOLVE.value  # "alert manually resolved"


def _fingerprint(prefix="fp-suffix-routes"):
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _audit(client, fingerprint, params=None, headers=AUTH):
    return client.get(
        f"/alerts/{quote(fingerprint, safe='')}/audit", params=params, headers=headers
    )


def _history(client, fingerprint, headers=AUTH):
    return client.get(f"/alerts/{quote(fingerprint, safe='')}/history", headers=headers)


def _assign(client, fingerprint, headers=AUTH):
    last_received = datetime.now(timezone.utc).isoformat()
    return client.post(
        f"/alerts/{quote(fingerprint, safe='')}/assign/{last_received}",
        headers=headers,
    )


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_audit_works_with_slashed_fingerprint(
    db_session, client, test_app, create_alert
):
    fp = "ns/app/svc"
    create_alert(fp, AlertStatus.FIRING, datetime.now(timezone.utc))

    response = _audit(client, fp)

    assert response.status_code == 200
    entries = response.json()
    assert len(entries) == 1
    assert entries[0]["fingerprint"] == fp
    assert entries[0]["action"] == TRIGGERED

    # the same fingerprint addressed with the groups filter and the limit
    filtered = _audit(client, fp, {"groups": "transitions", "limit": 1})
    assert filtered.status_code == 200
    assert len(filtered.json()) == 1
    assert filtered.json()[0]["action"] == TRIGGERED

    # a longer fingerprint that merely extends the path is a distinct alert
    other = fp + "/more"
    create_alert(other, AlertStatus.FIRING, datetime.now(timezone.utc))
    other_audit = _audit(client, other)
    assert other_audit.status_code == 200
    assert [entry["fingerprint"] for entry in other_audit.json()] == [other]
    assert _audit(client, fp).json()[0]["fingerprint"] == fp


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_audit_works_with_special_characters_fingerprint(
    db_session, client, test_app, create_alert
):
    fp = "weird?a=b#c"
    create_alert(fp, AlertStatus.FIRING, datetime.now(timezone.utc))

    response = _audit(client, fp)

    assert response.status_code == 200
    entries = response.json()
    assert len(entries) == 1
    assert entries[0]["fingerprint"] == fp


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_audit_unknown_slashed_fingerprint_is_404(db_session, client, test_app):
    response = _audit(client, "ghost/missing/svc")

    assert response.status_code == 404
    assert response.json() == {"detail": "Alert not found"}


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_history_works_with_slashed_fingerprint(
    db_session, client, test_app, create_alert
):
    fp = "ns/app/svc"
    create_alert(fp, AlertStatus.FIRING, datetime.now(timezone.utc))

    response = _history(client, fp)

    assert response.status_code == 200
    history = response.json()
    assert len(history) == 1
    assert history[0]["fingerprint"] == fp


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_history_works_with_special_characters_fingerprint(
    db_session, client, test_app, create_alert
):
    fp = "weird?a=b#c"
    create_alert(fp, AlertStatus.FIRING, datetime.now(timezone.utc))

    response = _history(client, fp)

    assert response.status_code == 200
    assert [alert["fingerprint"] for alert in response.json()] == [fp]


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_assign_works_with_slashed_fingerprint(
    db_session, client, test_app, create_alert
):
    fp = "ns/app/svc"
    create_alert(fp, AlertStatus.FIRING, datetime.now(timezone.utc))

    response = _assign(client, fp)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

    # the assignment wrote an enrichment for the slashed fingerprint
    enrichment = get_enrichment(SINGLE_TENANT_UUID, fp)
    assert enrichment is not None
    assert "assignees" in enrichment.enrichments


@pytest.mark.parametrize("test_app", ["NO_AUTH"], indirect=True)
def test_silence_routes_work_with_slashed_fingerprint(
    db_session, client, test_app, create_alert, monkeypatch
):
    fp = "ns/app/svc"
    create_alert(fp, AlertStatus.FIRING, datetime.now(timezone.utc))
    calls = []

    monkeypatch.setattr(
        AlertmanagerSilencesBl,
        "get_silences",
        lambda self, fingerprint: {"fingerprint": fingerprint, "silences": []},
    )
    monkeypatch.setattr(
        AlertmanagerSilencesBl,
        "create_silence",
        lambda self, fingerprint, silence, user_email: (
            calls.append(("create", fingerprint)) or {"fingerprint": fingerprint}
        ),
    )
    monkeypatch.setattr(
        AlertmanagerSilencesBl,
        "delete_silences",
        lambda self, fingerprint, user_email: (
            calls.append(("delete", fingerprint)) or {"fingerprint": fingerprint}
        ),
    )

    # Plain slashes, matching buildAlertFingerprintPath in the UI.
    url = f"/alerts/{fp}/alertmanager-silence"

    get_response = client.get(url, headers=AUTH)
    assert get_response.status_code == 200
    assert get_response.json() == {"fingerprint": fp, "silences": []}

    post_response = client.post(
        url,
        json={
            "endsAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            "comment": "maintenance",
        },
        headers=AUTH,
    )
    assert post_response.status_code == 201
    assert post_response.json() == {"fingerprint": fp}

    delete_response = client.delete(url, headers=AUTH)
    assert delete_response.status_code == 200
    assert delete_response.json() == {"fingerprint": fp}
    assert calls == [("create", fp), ("delete", fp)]
