import datetime
from unittest.mock import MagicMock, patch

import pytest
from requests.auth import HTTPBasicAuth

from keep.contextmanager.contextmanager import ContextManager
from keep.providers.models.provider_config import ProviderConfig
from keep.providers.prometheus_provider.prometheus_provider import (
    PrometheusProvider,
    PrometheusProviderAuthConfig,
)

PROMETHEUS_URL = "https://prometheus.example.com"
ALERTMANAGER_URL = "https://alertmanager.example.com"


def _build_provider(**authentication) -> PrometheusProvider:
    config = ProviderConfig(
        description="Prometheus Provider",
        authentication={"url": PROMETHEUS_URL, **authentication},
    )
    return PrometheusProvider(
        ContextManager(tenant_id="test", workflow_id="test"),
        "prometheus-test",
        config,
    )


def _response(payload=None, status_code=200, text="") -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.text = text
    response.json = MagicMock(return_value=payload)
    return response


def _create_silence(provider: PrometheusProvider) -> str:
    return provider.create_alertmanager_silence(
        matchers=[
            {
                "name": "AlertName",
                "value": "HighCPU",
                "isRegex": False,
                "isEqual": True,
            }
        ],
        starts_at=datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
        ends_at=datetime.datetime(2026, 1, 2, 4, 4, 5, tzinfo=datetime.timezone.utc),
        created_by="user@example.com",
        comment="Planned maintenance",
    )


def test_format_alert_preserves_source_identity_before_normalization():
    alert = {
        "labels": {"AlertName": "HighCPU", "environment": "Production"},
        "annotations": {},
        "status": "firing",
        "fingerprint": "abc123",
    }

    dto = PrometheusProvider._format_alert(alert)[0]

    assert dto.sourceLabels == {"AlertName": "HighCPU", "environment": "Production"}
    assert dto.sourceFingerprint == "abc123"
    assert dto.fingerprint == "abc123"
    assert dto.labels == {"alertname": "HighCPU"}
    assert dto.environment == "Production"


def test_alertmanager_settings_are_optional():
    provider = _build_provider()

    assert provider.alertmanager_configured is False
    assert provider.authentication_config.alertmanager_url is None
    assert provider.authentication_config.alertmanager_username == ""
    assert provider.authentication_config.alertmanager_password == ""
    assert provider.authentication_config.alertmanager_verify is True


def test_alertmanager_password_is_sensitive():
    field = PrometheusProviderAuthConfig.__dataclass_fields__["alertmanager_password"]

    assert field.metadata["sensitive"] is True


def test_alertmanager_configured_when_url_is_set():
    provider = _build_provider(alertmanager_url=ALERTMANAGER_URL)

    assert provider.alertmanager_configured is True


def test_create_alertmanager_silence_sends_api_v2_request():
    provider = _build_provider(
        alertmanager_url=ALERTMANAGER_URL,
        alertmanager_username="am-user",
        alertmanager_password="am-password",
        alertmanager_verify=False,
    )

    with patch(
        "keep.providers.prometheus_provider.prometheus_provider.requests.request",
        return_value=_response({"silenceID": "remote-uuid"}),
    ) as request:
        silence_id = _create_silence(provider)

    assert silence_id == "remote-uuid"
    request.assert_called_once_with(
        "POST",
        f"{ALERTMANAGER_URL}/api/v2/silences",
        json={
            "matchers": [
                {
                    "name": "AlertName",
                    "value": "HighCPU",
                    "isRegex": False,
                    "isEqual": True,
                }
            ],
            "startsAt": "2026-01-02T03:04:05+00:00",
            "endsAt": "2026-01-02T04:04:05+00:00",
            "createdBy": "user@example.com",
            "comment": "Planned maintenance",
        },
        auth=HTTPBasicAuth("am-user", "am-password"),
        verify=False,
        timeout=10,
    )


def test_delete_alertmanager_silence_sends_api_v2_request():
    provider = _build_provider(alertmanager_url=f"{ALERTMANAGER_URL}/")

    with patch(
        "keep.providers.prometheus_provider.prometheus_provider.requests.request",
        return_value=_response(),
    ) as request:
        result = provider.delete_alertmanager_silence("remote-uuid")

    assert result is None
    request.assert_called_once_with(
        "DELETE",
        f"{ALERTMANAGER_URL}/api/v2/silence/remote-uuid",
        auth=None,
        verify=True,
        timeout=10,
    )


def test_delete_alertmanager_silence_treats_not_found_as_success():
    provider = _build_provider(alertmanager_url=ALERTMANAGER_URL)

    with patch(
        "keep.providers.prometheus_provider.prometheus_provider.requests.request",
        return_value=_response(status_code=404, text="silence not found"),
    ):
        assert provider.delete_alertmanager_silence("missing-uuid") is None


def test_get_alertmanager_alerts_returns_api_v2_response():
    provider = _build_provider(alertmanager_url=ALERTMANAGER_URL)
    alerts = [{"fingerprint": "abc123", "labels": {"AlertName": "HighCPU"}}]

    with patch(
        "keep.providers.prometheus_provider.prometheus_provider.requests.request",
        return_value=_response(alerts),
    ) as request:
        result = provider.get_alertmanager_alerts()

    assert result == alerts
    request.assert_called_once_with(
        "GET",
        f"{ALERTMANAGER_URL}/api/v2/alerts",
        auth=None,
        verify=True,
        timeout=10,
    )


def test_get_alertmanager_silences_returns_api_v2_response():
    provider = _build_provider(alertmanager_url=ALERTMANAGER_URL)
    silences = [{"id": "remote-uuid", "comment": "Planned maintenance"}]

    with patch(
        "keep.providers.prometheus_provider.prometheus_provider.requests.request",
        return_value=_response(silences),
    ) as request:
        result = provider.get_alertmanager_silences()

    assert result == silences
    request.assert_called_once_with(
        "GET",
        f"{ALERTMANAGER_URL}/api/v2/silences",
        auth=None,
        verify=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    "operation,status_code",
    [
        (_create_silence, 400),
        (lambda provider: provider.delete_alertmanager_silence("remote-uuid"), 500),
        (lambda provider: provider.get_alertmanager_alerts(), 503),
        (lambda provider: provider.get_alertmanager_silences(), 502),
    ],
)
def test_alertmanager_non_2xx_errors_include_bounded_response_text(
    operation, status_code
):
    provider = _build_provider(alertmanager_url=ALERTMANAGER_URL)
    error_text = "x" * 1000

    with patch(
        "keep.providers.prometheus_provider.prometheus_provider.requests.request",
        return_value=_response(status_code=status_code, text=error_text),
    ):
        with pytest.raises(RuntimeError) as exc_info:
            operation(provider)

    message = str(exc_info.value)
    assert f"status {status_code}" in message
    assert "x" * 500 in message
    assert "x" * 501 not in message


@pytest.mark.parametrize(
    "operation",
    [
        _create_silence,
        lambda provider: provider.delete_alertmanager_silence("remote-uuid"),
        lambda provider: provider.get_alertmanager_alerts(),
        lambda provider: provider.get_alertmanager_silences(),
    ],
)
def test_alertmanager_methods_require_configuration(operation):
    provider = _build_provider()

    with patch(
        "keep.providers.prometheus_provider.prometheus_provider.requests.request"
    ) as request:
        with pytest.raises(ValueError, match="Alertmanager is not configured"):
            operation(provider)

    request.assert_not_called()
